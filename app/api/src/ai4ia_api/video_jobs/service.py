"""Apps-lane text-to-video pilot: one submit, bounded polling, gated content.

Polling is driven by the owner's status requests, never a background loop or a
retry: the service calls the gateway at most once per request and no sooner
than ``max(5 s, Retry-After)`` after the previous call, and stops waiting ten
minutes after acceptance. "Stop waiting" is local only. The browser only ever
sees an app-owned opaque handle; the raw gateway job ID stays in the owner's
private record, and the record's owner is verified again after every await.
Prompts, raw IDs, credentials and media are never logged.

Serialization of a job's poll and stop uses an in-process lock, and Blob
records have no compare-and-swap. Multi-replica polling is therefore NOT
qualified: enabling any non-off mode requires a single serving API replica.
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Literal, Mapping
from uuid import UUID

from ..auth.base import AuthenticatedUser
from ..config import Settings
from . import contract
from .allowance import PaidAllowance, PaidAllowanceExhausted, parse_paid_models
from .idempotency import mint_idempotency_key
from .issuance import PriceBinding, estimate, load_issued_profiles, load_video_prices
from .profiles import PROFILES, VideoProfile, profile
from .store import ACTIVE, VideoJobRecord, VideoJobStore
from .transport import VideoGatewayError, VideoJobsTransport, encode_submit_body

logger = logging.getLogger(__name__)

MAX_PROMPT_UNITS = contract.MAX_PROMPT_UNITS
MIN_POLL_SECONDS = contract.MIN_POLL_SECONDS
MAX_WAIT = timedelta(seconds=contract.MAX_WAIT_SECONDS)
JOB_LIFETIME = timedelta(seconds=contract.JOB_LIFETIME_SECONDS)
CONSENT_VERSION = "fal-text-v1"
# Gateway-owner prompt rule: strictly text, so no link, path, address or
# reference handle rides in a prompt.
_REFUSED_CHARS_RE = re.compile(r"[\\@]|//|<<<|>>>")
_REFUSED_TOKENS_RE = re.compile(r"https:|http:|ftp:|file:|blob:|data:|cid:|www\.|%2f|%3a", re.IGNORECASE)
# Domain- or IP-like: a letter/digit, ".", then 2-63 letters or 1-3 digits at a word boundary.
_HOST_LIKE_RE = re.compile(r"(?<=[^\W_])\.(?:[^\W\d_]{2,63}|\d{1,3})\b")
# Control, format and unpaired-surrogate characters (Unicode Cc/Cf/Cs).
_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Cs"})

Mode = Literal["off", "read_only", "paid"]
ProfileStatus = Literal["available", "held", "not_issued"]


class VideoJobError(Exception):
    """Safe public refusal; ``code`` is a fixed identifier, ``detail`` fixed text."""

    def __init__(self, status: int, code: str, detail: str, *, retry_after: int | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.retry_after = retry_after


def prompt_units(prompt: str) -> int:
    return len(prompt.encode("utf-16-le", "surrogatepass")) // 2


def validate_prompt(prompt: str) -> None:
    if not prompt.strip():
        raise VideoJobError(422, "invalid_prompt", "Describe the video to generate.")
    if prompt_units(prompt) > MAX_PROMPT_UNITS:
        raise VideoJobError(422, "invalid_prompt", f"The prompt is limited to {MAX_PROMPT_UNITS} characters.")
    if any(unicodedata.category(char) in _REFUSED_CATEGORIES for char in prompt):
        raise VideoJobError(
            422, "invalid_prompt", "The prompt contains an unsupported character, such as a line break.",
        )
    if _REFUSED_CHARS_RE.search(prompt) or _REFUSED_TOKENS_RE.search(prompt) or _HOST_LIKE_RE.search(prompt):
        raise VideoJobError(
            422, "invalid_prompt",
            "Video generation accepts plain text only; remove links, addresses, paths, @ and \\ characters.",
        )


def _guid(value: str | None) -> str | None:
    try:
        return str(UUID(value)) if value else None
    except ValueError:
        return None


def parse_pilot_principals(value: str | None) -> frozenset[tuple[str, str]]:
    """``<tenantGuid>/<objectGuid>`` pairs, comma separated; empty admits nobody."""
    if value is None or not value.strip():
        return frozenset()
    principals: set[tuple[str, str]] = set()
    for item in value.split(","):
        tenant, _, obj = item.strip().partition("/")
        pair = (_guid(tenant), _guid(obj))
        if pair[0] is None or pair[1] is None:
            raise ValueError("pilot principals must be <tenantGuid>/<objectGuid> pairs")
        principals.add((pair[0], pair[1]))
    return frozenset(principals)


@dataclass(frozen=True, slots=True)
class SubmitConsent:
    version: str
    non_sensitive_text: bool
    external_processing: bool


@dataclass
class VideoJobsService:
    settings: Settings
    transport: VideoJobsTransport | None
    store: VideoJobStore
    issued: tuple[VideoProfile, ...] = ()
    # Gateway price data, independent of issuance: estimates show in every mode.
    prices: Mapping[str, PriceBinding] = field(default_factory=dict)
    pilot_principals: frozenset[tuple[str, str]] = frozenset()
    # None means zero allowance: every paid submission is refused.
    allowance: PaidAllowance | None = None
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    mint_key: Callable[[], str] = mint_idempotency_key
    _locks: dict[tuple[str, str], asyncio.Lock] = field(default_factory=dict, init=False, repr=False)

    @classmethod
    def build(
        cls, settings: Settings, transport: VideoJobsTransport | None, store: VideoJobStore,
    ) -> VideoJobsService:
        models = parse_paid_models(settings.apps_video_jobs_paid_models)
        try:
            prices = load_video_prices()
        except (OSError, ValueError):
            # Off-mode startup never fails on price data; estimates stay unknown.
            # Non-off modes refuse startup in Settings.validate_apps_video_jobs.
            logger.warning("video price package unavailable; estimates are unknown")
            prices = {}
        return cls(
            settings=settings, transport=transport, store=store, issued=load_issued_profiles(), prices=prices,
            pilot_principals=parse_pilot_principals(settings.apps_video_jobs_pilot_principals),
            allowance=PaidAllowance(models, store) if models else None,
        )

    # --- Posture ---------------------------------------------------------

    @property
    def mode(self) -> Mode:
        mode = self.settings.apps_video_jobs_mode
        lane = self.settings.apps_gateway_enabled and self.settings.shared_gateway_strict
        if mode == "off" or not lane or self.transport is None:
            return "off"
        return "paid" if mode == "paid" else "read_only"

    def _issued(self, profile_id: str) -> VideoProfile | None:
        return next((item for item in self.issued if item.id == profile_id), None)

    def caller_may_submit(self, user: AuthenticatedUser) -> bool:
        if user.provider != "entra":
            return False
        pair = (_guid(user.tid), _guid(user.oid))
        return pair[0] is not None and pair[1] is not None and pair in self.pilot_principals

    @property
    def policy_held(self) -> bool:
        # Group policy has no reviewed grant for the video surface, so its
        # dispatch authorization would refuse; hold rather than loosen policy.
        return self.settings.group_policy_enabled

    async def _profile_status(self, item: VideoProfile, entitled: bool) -> tuple[ProfileStatus, bool]:
        issued = self._issued(item.id)
        if issued is None:
            return "not_issued", False
        held = (
            self.mode != "paid" or self.policy_held or not entitled
            or item.data_boundary is None or self.allowance is None
            or not await self.allowance.available(item.id)
        )
        return ("held" if held else "available"), not held

    async def capability(self, user: AuthenticatedUser, *, entitled: bool = True) -> dict[str, Any]:
        now = self.clock()
        may_submit = self.caller_may_submit(user)
        profiles: list[dict[str, Any]] = []
        any_available = False
        for item in PROFILES:
            status, open_ = await self._profile_status(item, entitled)
            any_available = any_available or open_
            profiles.append({
                "id": item.id,
                "family": item.family,
                "fullName": item.full_name,
                "dataBoundary": item.data_boundary,
                "settings": item.display_settings(),
                "status": status,
                "submissionAllowed": open_ and may_submit,
                "estimate": estimate(self.prices.get(item.id), now).public(),
            })
        mode = self.mode
        submit_available = mode == "paid" and any_available and may_submit
        if self.settings.apps_video_jobs_mode != "off" and mode == "off":
            reason = "lane_unavailable"
        elif mode == "off":
            reason = "off"
        elif mode == "read_only":
            reason = "read_only"
        elif not self.issued:
            reason = "not_issued"
        elif self.policy_held:
            reason = "policy_held"
        elif not entitled:
            reason = "entitlement_limited"
        elif not may_submit:
            reason = "not_pilot"
        else:
            reason = "available" if any_available else "held"
        return {
            "mode": mode,
            "submitAvailable": submit_available,
            "readAvailable": mode != "off",
            "callerMaySubmit": may_submit,
            "reason": reason,
            "providerNotice": contract.PAID_VIDEO_PROCESSING_NOTICE,
            "consentVersion": CONSENT_VERSION,
            "maxPromptLength": MAX_PROMPT_UNITS,
            "minPollSeconds": MIN_POLL_SECONDS,
            "maxWaitSeconds": int(MAX_WAIT.total_seconds()),
            "jobLifetimeSeconds": int(JOB_LIFETIME.total_seconds()),
            "profiles": profiles,
        }

    def require_reads(self) -> None:
        if self.mode == "off":
            raise VideoJobError(404, "unavailable", "Video generation is unavailable.")

    # --- Submit ----------------------------------------------------------

    async def submit(
        self, user: AuthenticatedUser, *, model_id: str, prompt: str, consent: SubmitConsent,
    ) -> VideoJobRecord:
        if self.mode != "paid" or self.transport is None:
            raise VideoJobError(404, "unavailable", "Video generation is unavailable.")
        if not self.caller_may_submit(user):
            raise VideoJobError(403, "not_pilot", "Video generation is limited to pilot participants.")
        if self.policy_held:
            raise VideoJobError(403, "policy_held", "Video generation is not available under group policy.")
        item = profile(model_id)
        issued = self._issued(model_id)
        if item is None or issued is None:
            raise VideoJobError(404, "unavailable", "That video model is not available.")
        if item.data_boundary is None:
            raise VideoJobError(409, "profile_held", "That video model is not yet available.")
        if self.allowance is None or not self.allowance.configured(item.id):
            raise VideoJobError(403, "allowance_exhausted", "No paid video allowance is configured.")
        if not (
            consent.version == CONSENT_VERSION and consent.non_sensitive_text and consent.external_processing
        ):
            raise VideoJobError(400, "consent_required", "Confirm the external processing notice to continue.")
        validate_prompt(prompt)
        body = item.body(prompt)
        if len(encode_submit_body(body)) > contract.MAX_REQUEST_BYTES:
            raise VideoJobError(422, "invalid_prompt", "The request is too large to send.")
        owner = user.internal_user_id
        from ..hard_quota.dispatch import admitted_dispatch

        async with admitted_dispatch(
            "video", body, deployment=None, target="apps:/video/jobs",
            required=self.settings.hard_quota_enabled, policy_required=self.settings.group_policy_enabled,
        ) as admission:
            try:
                # Durable, create-only, before egress: consumed even if the outcome is unknown.
                await self.allowance.claim(item.id, self.clock())
            except PaidAllowanceExhausted as exc:
                admission.outcome = "error"
                raise VideoJobError(
                    403, "allowance_exhausted", "The paid video allowance for this model is used up.",
                ) from exc
            now = self.clock()
            price = estimate(self.prices.get(item.id), now)
            record = VideoJobRecord(
                handle=secrets.token_hex(16), owner=owner, model=item.id, family=item.family,
                status="unknown", acceptedAt=now, deadlineAt=now + MAX_WAIT,
                expiresAt=now + JOB_LIFETIME, nextPollAt=now + timedelta(seconds=MIN_POLL_SECONDS),
                estimateUsd=price.usd, estimateValidFrom=price.valid_from,
                estimateValidUntil=price.valid_until, priceId=price.price_id,
            )
            # Persisted before egress: a crash or cancellation leaves a visible
            # unknown job, never a silent resubmission.
            await self.store.put(record)
            await self.store.add_handle(owner, record.handle)
            key = self.mint_key()
            try:
                job = await self.transport.submit(body, idempotency_key=key)
            except VideoGatewayError as exc:
                logger.info("video job submit outcome kind=%s status=%s", exc.kind, exc.status)
                if exc.kind == "unknown_outcome":
                    admission.outcome = "unknown"
                    record.failure = "outcome_unknown"
                else:
                    admission.outcome = "error"
                    record.status = "failed"
                    record.failure = exc.kind if exc.kind in {"not_sent", "throttled", "rejected"} else "unavailable"
            else:
                admission.outcome = "complete"
                record.gatewayJobId = job.id
                # Anchored to the response, not the request start.
                record.nextPollAt = self.clock() + timedelta(seconds=max(MIN_POLL_SECONDS, job.retry_after or 0))
                if job.status == "failed":
                    record.status = "failed"
                elif job.status == "expired":
                    record.status = "expired"
                elif job.status == "queued":
                    record.status = "queued"
                else:
                    # in_progress, or success already at acceptance: the next
                    # owner poll confirms it before the single content fetch.
                    record.status = "in_progress"
        await self.store.put(record)
        logger.info("video job recorded family=%s status=%s", record.family, record.status)
        return record

    # --- Reads -----------------------------------------------------------

    async def _owned(self, owner: str, handle: str) -> VideoJobRecord:
        record = await self.store.get(owner, handle)
        if record is None:
            raise VideoJobError(404, "not_found", "Not found.")
        return record

    def _expired(self, record: VideoJobRecord) -> bool:
        return record.status == "expired" or self.clock() >= record.expiresAt

    async def _live(self, owner: str, handle: str) -> VideoJobRecord:
        """Owner-checked record; an expired job is gone (410) whatever its last status."""
        record = await self._owned(owner, handle)
        if self._expired(record):
            raise VideoJobError(410, "expired", "This video job has expired.")
        return record

    async def jobs(self, owner: str) -> list[VideoJobRecord]:
        self.require_reads()
        records: list[VideoJobRecord] = []
        for handle in await self.store.handles(owner):
            record = await self.store.get(owner, handle)
            if record is not None and not self._expired(record):
                records.append(record)
        return records

    async def status(self, owner: str, handle: str) -> VideoJobRecord:
        record = await self._status(owner, handle)
        if self._expired(record):
            raise VideoJobError(410, "expired", "This video job has expired.")
        return record

    async def _status(self, owner: str, handle: str) -> VideoJobRecord:
        self.require_reads()
        record = await self._live(owner, handle)
        if record.status not in ACTIVE:
            return record
        lock = self._locks.setdefault((owner, handle), asyncio.Lock())
        async with lock:
            record = await self._live(owner, handle)
            if record.status not in ACTIVE or record.gatewayJobId is None or self.transport is None:
                return record
            now = self.clock()
            if now >= record.deadlineAt:
                record.status = "timed_out"
                await self.store.put(record)
                return record
            if now < record.nextPollAt:
                return record
            job_id = record.gatewayJobId
            try:
                job = await self.transport.status(job_id, expected_model=record.model)
            except VideoGatewayError as exc:
                logger.info("video job status kind=%s status=%s", exc.kind, exc.status)
                error = exc
                return await self._after_await(
                    owner, handle, job_id, lambda current: self._status_error(current, error),
                )
            return await self._after_await(owner, handle, job_id, lambda current: self._status_ok(
                current, job.status, job.retry_after,
            ))

    async def _after_await(
        self, owner: str, handle: str, job_id: str, apply: Callable[[VideoJobRecord], Any],
    ) -> VideoJobRecord:
        """Re-read and re-verify the owner's record after a gateway await."""
        current = await self._owned(owner, handle)
        if current.gatewayJobId != job_id:
            raise VideoJobError(404, "not_found", "Not found.")
        if current.status not in ACTIVE:
            return current  # e.g. the owner stopped waiting meanwhile
        apply(current)
        await self.store.put(current)
        return current

    def _next_poll(self, retry_after: int | None) -> datetime:
        # Anchored to the response time; never sooner than max(5 s, Retry-After).
        return self.clock() + timedelta(seconds=max(MIN_POLL_SECONDS, retry_after or 0))

    def _status_error(self, record: VideoJobRecord, exc: VideoGatewayError) -> None:
        if exc.kind == "not_found":
            record.status, record.failure = "failed", "unknown_job"
        elif exc.kind == "expired":
            record.status = "expired"
        elif exc.kind in {"invalid_response", "redirect"}:
            # Unknown shape/status: stop, show unknown, never resubmit.
            record.status, record.failure = "unknown", "unknown_status"
        else:
            # Transient read failure: a later owner poll may read again; nothing is resubmitted.
            record.nextPollAt = self._next_poll(exc.retry_after)

    def _status_ok(self, record: VideoJobRecord, status: str, retry_after: int | None) -> None:
        record.nextPollAt = self._next_poll(retry_after)
        if status in {"queued", "in_progress"}:
            record.status = status  # type: ignore[assignment]
        elif status == "failed":
            record.status = "failed"
        elif status == "expired":
            record.status = "expired"
        else:
            # Succeeded, but media is unqualified (contract.CONTENT_QUALIFIED):
            # no content request is ever made.
            record.status = "content_held"

    async def stop_waiting(self, owner: str, handle: str) -> VideoJobRecord:
        self.require_reads()
        # Same lock as polling: a stop issued during an in-flight poll waits for
        # it and is then applied, never overwritten by that poll's result.
        lock = self._locks.setdefault((owner, handle), asyncio.Lock())
        async with lock:
            record = await self._live(owner, handle)
            if record.status in ACTIVE:
                record.status = "stopped"
                await self.store.put(record)
            return record

    async def clip(self, owner: str, handle: str) -> bytes:
        """Fixed refusal: no clip is ever fetched or stored (contract.CONTENT_QUALIFIED)."""
        self.require_reads()
        record = await self._live(owner, handle)
        if record.status == "content_held":
            raise VideoJobError(409, "content_held", "The video is not available.")
        raise VideoJobError(409, "not_ready", "The video is not ready.")

    def public(self, record: VideoJobRecord) -> dict[str, Any]:
        now = self.clock()
        item = profile(record.model)
        return {
            "handle": record.handle,
            "model": record.model,
            "family": record.family,
            "fullName": item.full_name if item else record.model,
            "status": record.status,
            "acceptedAt": record.acceptedAt.isoformat(),
            "deadlineAt": record.deadlineAt.isoformat(),
            "expiresAt": record.expiresAt.isoformat(),
            "nextPollSeconds": max(0, int((record.nextPollAt - now).total_seconds() + 0.999))
            if record.status in ACTIVE else 0,
            "elapsedSeconds": max(0, int((now - record.acceptedAt).total_seconds())),
            "clipAvailable": False,
            "estimate": {
                "usd": record.estimateUsd,
                "known": record.estimateUsd is not None,
                "validFrom": record.estimateValidFrom.isoformat() if record.estimateValidFrom else None,
                "validUntil": record.estimateValidUntil.isoformat() if record.estimateValidUntil else None,
            },
            "costKnown": False,
            "failure": record.failure,
        }

    async def close(self) -> None:
        await self.store.close()
