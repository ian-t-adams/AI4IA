"""Apps video jobs for members and pilots: one submit, bounded polling, private playback.

Polling is driven by the owner's status requests, never a background loop or a
retry: the service polls at most once per request and no sooner
than ``max(5 s, Retry-After)`` after the previous call, and stops waiting ten
minutes after acceptance. "Stop waiting" is local only. The browser only ever
sees an app-owned opaque handle; the raw gateway job ID stays in the owner's
private record, and the record's owner is verified again after every await.
Prompts, raw IDs, credentials and media are never logged.

The private job Blob's ETag fences each worker. An abandoned claim expires
closed: no other worker can know whether a lost response required a longer wait.
"""
from __future__ import annotations

import hmac
import logging
import re
import secrets
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, Literal, Mapping
from uuid import UUID

from azure.core.exceptions import AzureError

from ..admin_pending import admin_pending_admitted
from ..auth.base import AuthenticatedUser
from ..auth.identity import verified_entra_identity
from ..config import Settings
from ..gateway.media_attribution import MediaFeature, media_headers
from ..policy.context import current_binding
from ..policy.dispatch import authorize_dispatch
from ..policy.models import ADMIN_OPERATIONS, PolicyError, PolicyRequest
from ..policy.service import PolicyService
from ..usage.models import APPS_VIDEO_PROVIDER
from ..usage.service import telemetry_identifier
from . import contract, qualification as gates
from .allowance import PaidAllowance, PaidAllowanceExhausted, parse_paid_models
from .idempotency import mint_idempotency_key
from .issuance import (
    UNKNOWN_ESTIMATE, Estimate, PriceBinding, estimate, load_issued_profiles, load_video_prices, requested_estimate,
)
from .media import validate_mp4
from .profiles import (
    PROFILES, DurationRange, VideoDuration, VideoOption, VideoOverrides, VideoProfile, profile, video_catalog,
)
from .store import ACTIVE, VideoJobRecord, VideoJobStore
from .transport import VideoGatewayError, VideoJobsTransport, encode_submit_body

if TYPE_CHECKING:
    from ..usage.service import UsageService

logger = logging.getLogger(__name__)

MAX_PROMPT_UNITS = contract.MAX_PROMPT_UNITS
MIN_POLL_SECONDS = contract.MIN_POLL_SECONDS
MAX_WAIT = timedelta(seconds=contract.MAX_WAIT_SECONDS)
JOB_LIFETIME = timedelta(seconds=contract.JOB_LIFETIME_SECONDS)
CLAIM_WINDOW = timedelta(seconds=120)
CONSENT_VERSION = "fal-text-v1"
# Gateway-owner prompt rule: strictly text, so no link, path, address or
# reference handle rides in a prompt.
_REFUSED_CHARS_RE = re.compile(r"[\\@]|//|<<<|>>>")
_REFUSED_TOKENS_RE = re.compile(r"https:|http:|ftp:|file:|blob:|data:|cid:|www\.|%2f|%3a", re.IGNORECASE)
# Domain- or IP-like: a letter/digit, ".", then 2-63 letters or 1-3 digits at a word boundary.
_HOST_LIKE_RE = re.compile(r"(?<=[^\W_])\.(?:[^\W\d_]{2,63}|\d{1,3})\b")
# Control, format and unpaired-surrogate characters (Unicode Cc/Cf/Cs).
_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Cs"})
# Gateway fixed-v1 rule for ordinary member prompts: decimals ("2.5 meters") and
# words such as "metadata:" are text; links, schemes, hosts and handles are not.
_MEMBER_REFUSED_RE = re.compile(r"[\\@]|//|<<<|>>>|www\.|%2f|%3a", re.IGNORECASE)
_MEMBER_SCHEME_RE = re.compile(r"\b(?:https?|ftp|file|data|blob|mailto|cid):", re.IGNORECASE)
# A dotted name needs a letters-only label of 2-63 after the dot, so decimals pass.
_MEMBER_DOMAIN_RE = re.compile(r"(?<=[^\W_])\.[^\W\d_]{2,63}\b")
_MEMBER_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")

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


def _validate_text(prompt: str) -> None:
    if not prompt.strip():
        raise VideoJobError(422, "invalid_prompt", "Describe the video to generate.")
    if prompt_units(prompt) > MAX_PROMPT_UNITS:
        raise VideoJobError(422, "invalid_prompt", f"The prompt is limited to {MAX_PROMPT_UNITS} characters.")
    if any(unicodedata.category(char) in _REFUSED_CATEGORIES for char in prompt):
        raise VideoJobError(
            422, "invalid_prompt", "The prompt contains an unsupported character, such as a line break.",
        )


_PLAIN_TEXT_ONLY = "Video generation accepts plain text only; remove links, addresses, paths, @ and \\ characters."


def validate_prompt(prompt: str) -> None:
    _validate_text(prompt)
    if _REFUSED_CHARS_RE.search(prompt) or _REFUSED_TOKENS_RE.search(prompt) or _HOST_LIKE_RE.search(prompt):
        raise VideoJobError(422, "invalid_prompt", _PLAIN_TEXT_ONLY)


def validate_member_prompt(prompt: str) -> None:
    """The gateway's fixed-v1 refusals, prechecked locally so a refused prompt is never sent or charged."""
    _validate_text(prompt)
    if (
        _MEMBER_REFUSED_RE.search(prompt) or _MEMBER_SCHEME_RE.search(prompt)
        or _MEMBER_DOMAIN_RE.search(prompt) or _MEMBER_IPV4_RE.search(prompt)
    ):
        raise VideoJobError(422, "invalid_prompt", _PLAIN_TEXT_ONLY)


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
    policy: PolicyService | None = None
    issued: tuple[VideoProfile, ...] = ()
    # Gateway price data, independent of issuance: estimates show in every mode.
    prices: Mapping[str, PriceBinding] = field(default_factory=dict)
    pilot_principals: frozenset[tuple[str, str]] = frozenset()
    # None means zero allowance: every paid submission is refused.
    allowance: PaidAllowance | None = None
    # Default-off member access, fixed at build: no release ledger, enrollment or window.
    member_access: bool = False
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    mint_key: Callable[[], str] = mint_idempotency_key

    @classmethod
    def build(
        cls, settings: Settings, transport: VideoJobsTransport | None, store: VideoJobStore,
    ) -> VideoJobsService:
        models = parse_paid_models(settings.apps_video_jobs_paid_models)
        window = settings.video_qualification
        if window != store.window or (window is None and settings.apps_video_qualification_window is not None):
            raise RuntimeError("Video control storage must match the approved window.")
        try:
            prices = load_video_prices()
        except (OSError, ValueError):
            # Off-mode startup never fails on price data; estimates stay unknown.
            # Non-off modes refuse startup in Settings.validate_apps_video_jobs.
            logger.warning("video price package unavailable; estimates are unknown")
            prices = {}
        return cls(
            settings=settings, transport=transport, store=store,
            issued=load_issued_profiles(), prices=prices,
            pilot_principals=parse_pilot_principals(settings.apps_video_jobs_pilot_principals),
            allowance=PaidAllowance(models, store) if models else None,
            member_access=settings.apps_video_member_access,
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

    @property
    def _member_mode(self) -> bool:
        # Either half selects the strict member path; only both together, revalidated, can admit.
        return self.member_access or self.settings.apps_video_member_access

    def caller_may_submit(self, user: AuthenticatedUser) -> bool:
        if user.provider != "entra":
            return False
        window = self.settings.video_qualification
        if window != self.store.window:
            return False
        if self._member_mode:
            # Members replace enrolled pilots: verified home-tenant identity, no list or code.
            return window is None and self._member(user)
        if window is not None and (
            not window.active(self.clock()) or not admin_pending_admitted()
            or not self.settings.group_policy_enabled or not self.settings.usage_metering_enabled
            or not self.settings.entitlements_enabled or user.subject not in self.settings.admin_subject_set
            or self.settings.apps_video_jobs_pilot_principals != f"{user.tid}/{user.oid}"
            or window.raw != self.settings.apps_video_qualification_window
            or window.release != self.settings.apps_video_qualification_release
            or self._principal(user) != window.principal
        ):
            return False
        pair = (_guid(user.tid), _guid(user.oid))
        return pair[0] is not None and pair[1] is not None and pair in self.pilot_principals

    def _member(self, user: AuthenticatedUser) -> bool:
        settings = self.settings
        tenant = settings.entra_tenant_id
        return (
            self.member_access and settings.apps_video_member_access and verified_entra_identity(user, settings)
            and bool(tenant) and user.tenant_id == tenant and user.tid == tenant
            and bool(user.oid) and user.subject == user.oid
        )

    def _member_permitted(self, model: str) -> bool:
        """Every member invariant, rechecked on each decision rather than cached at build."""
        settings = self.settings
        return (
            self.member_access and settings.apps_video_member_access and self.mode == "paid"
            and self.allowance is not None and self.allowance.configured(model) and not self.pilot_principals
            and settings.apps_video_qualification_release is None and settings.apps_video_qualification_window is None
            and settings.video_qualification is None and self.store.window is None
            and settings.group_policy_enabled and settings.entitlements_enabled and settings.usage_metering_enabled
            and not settings.hard_quota_enabled and not settings.chat_pilot_isolation_enabled
            and not settings.apps_gateway_config_path
            and contract.MEMBER_FEATURES <= settings.media_attribution_features
        )

    def _delivery_headers(self, feature: MediaFeature, model: str, owner: str, handle: str) -> dict[str, str]:
        """Pilot sends keep their optional labels; a member send must carry the complete, verified set."""
        headers = media_headers(self.settings, feature, owner, handle)
        if not self._member_mode:
            return headers
        if (
            not self._member_permitted(model) or len(headers) != 4 or headers.get("x-gw-feature") != feature
            or headers.get("x-gw-session") != f"vid.{handle}"
            or headers.get("x-gw-end-user") != telemetry_identifier("user", owner)
            or not re.fullmatch(r"00-(?!0{32}-)[0-9a-f]{32}-(?!0{16}-)[0-9a-f]{16}-01", headers.get("traceparent", ""))
        ):
            raise VideoJobError(403, "policy_held", "Video delivery is not available under this policy.")
        return headers

    async def _authorize(
        self, user: AuthenticatedUser, model: str, *, qualification: bool, final: bool = False,
    ) -> None:
        binding = current_binding()
        required = self.settings.group_policy_enabled
        release = self.settings.apps_video_qualification_release
        denied = VideoJobError(403, "policy_held", "Video generation is not available under this policy.")
        if (
            not self.caller_may_submit(user) or self.mode == "off" or self.settings.chat_pilot_isolation_enabled
            or self.settings.hard_quota_enabled or self._issued(model) is None
            or self._issued(model) != profile(model)
            or (self.settings.env == "prod" and not required)
            or (qualification != (release is not None))
            or (not qualification and self._member_mode and not self._member_permitted(model))
            or (qualification and (
                not required or not gates.valid_release(release) or not admin_pending_admitted()
                or len(self.pilot_principals) != 1 or self.settings.auth_provider != "entra"
            ))
            or (required and (
                binding is None or binding.user != user or self.policy is None
                or not self.policy.enabled or binding.service is not self.policy
            ))
        ):
            raise denied
        try:
            catalog = self.policy.video_catalog if self.policy else video_catalog(
                self.settings.data_residency.strip().lower(), self.issued,
            )
            if catalog.resolve_deployment(model) is None:
                raise denied
            if qualification and binding is not None:
                actor = await binding.resolve()
                if not any(
                    binding.service.decide(actor, PolicyRequest(operation, legacy_admin=True)).allowed
                    for operation in ADMIN_OPERATIONS
                ):
                    raise denied
            await authorize_dispatch(
                "video", deployment=model, expected_owner=user.internal_user_id, service=self.policy,
                required=required, payload={"model": model}, final=final,
            )
        except PolicyError as exc:
            raise VideoJobError(
                exc.status_code, "policy_held", denied.detail, retry_after=exc.decision.retry_after_seconds,
            ) from exc

    # --- Qualification gates ---------------------------------------------

    def _principal(self, user: AuthenticatedUser) -> str | None:
        release = self.settings.apps_video_qualification_release
        pair = (_guid(user.tid), _guid(user.oid))
        if (
            not gates.valid_release(release) or pair[0] is None or pair[1] is None
            or pair not in self.pilot_principals or len(self.pilot_principals) != 1
        ):
            return None
        assert release is not None
        return gates.principal_digest(release, pair[0], pair[1])

    async def _read_gates(self, release: str, principal: str) -> dict[str, tuple[gates.Gate, str]] | None:
        present: dict[str, tuple[gates.Gate, str]] = {}
        for item in PROFILES:
            found = await self.store.read_gate(item.id)
            if found == gates.MALFORMED:
                return None
            if found is not None:
                gate, _ = found
                if gate.release != release or not hmac.compare_digest(gate.principal, principal):
                    return None
                present[item.id] = found
        window = self.settings.video_qualification
        if window is not None and present:
            order = gates.PILOT_ORDER[:len(present)]
            if (set(order) != set(present) or not set(present).issubset(window.video_grant.allow)
                    or await self.store.window_marker() != window.marker()):
                return None
            for model in order:
                gate, _ = present[model]
                if (
                    not window.active(gate.issuedAt) or gate.expiresAt != window.end
                    or gate.windowEndsAt != window.end
                    or (model != order[-1] and gate.state != "accepted")
                    or (gate.acceptedAt is not None and not window.active(gate.acceptedAt))
                ):
                    return None
        return present

    async def _gate_history(
        self, user: AuthenticatedUser, *, handle: str | None = None,
    ) -> gates.OpenGate | gates.Busy | None:
        """The one pending gate for this release and caller, after an exact history check.

        ``handle=None`` looks for an open gate; otherwise for the gate this
        attempt consumed. Every other gate must be operator-accepted with its
        job delivered, the first model must come first, every gate must sit in
        the first gate's single release window, and the authorization's ledger
        must equal that history. Anything else halts (None); another pending
        gate or an unaccepted previous attempt is ``"busy"``.
        """
        release, principal = self.settings.apps_video_qualification_release, self._principal(user)
        if release is None or principal is None or self.allowance is None:
            return None
        present = await self._read_gates(release, principal)
        if present is None:
            return None
        pending = [mid for mid, (gate, _) in present.items() if gate.state in {"open", "consumed"}]
        if len(pending) != 1:
            return "busy" if pending else None
        target = pending[0]
        gate, etag = present[target]
        if handle is None and gate.state == "consumed":
            return "busy"
        if gate.state != ("open" if handle is None else "consumed") or gate.handle != handle:
            return None
        if not gate.bound(model=target, release=release, principal=principal, now=self.clock()):
            return None
        prior = {mid: item for mid, (item, _) in present.items() if mid != target}
        if (target == gates.FIRST_MODEL) == bool(prior) or (
            target != gates.FIRST_MODEL and gates.FIRST_MODEL not in prior
        ):
            return None
        if not gates.one_window(prior.values(), gate):
            return None
        for item in prior.values():
            if item.state != "accepted" or not await self._delivered(user.internal_user_id, item):
                return None
        expected = set(prior) | ({target} if handle is not None else set())
        if (
            await self.allowance.claimed_models() != expected
            or await self.allowance.claimed_total() != len(expected)
        ):
            return None
        # Those reads are slow: the deadline is rechecked against a fresh clock.
        if not gate.live(self.clock()):
            return None
        return gates.OpenGate(gate, etag)

    async def _delivered(self, owner: str, gate: gates.Gate) -> bool:
        found = await self.store.read(owner, gate.handle) if gate.handle else None
        window = self.settings.video_qualification
        return found is not None and found[0].qualification and found[0].model == gate.model and (
            found[0].status == "succeeded" and found[0].clipDigest is not None
            and found[0].qualificationWindowEndsAt == gate.windowEndsAt
            and (window is None or found[0].qualificationRelease == window.release)
        )

    async def _qualification_active(self, owner: str) -> bool:
        now = self.clock()
        for handle in await self.store.handles(owner):
            found = await self.store.read(owner, handle)
            if found is None or not found[0].qualification or self._expired(found[0]):
                continue
            if (found[0].status in ACTIVE and now < found[0].deadlineAt) or self._current(found[0]):
                return True
        return False

    async def _qualification_offer(self, user: AuthenticatedUser) -> gates.Gate | None:
        try:
            found = await self._gate_history(user)
            if not isinstance(found, gates.OpenGate) or self.allowance is None:
                return None
            await self._authorize(user, found.gate.model, qualification=True)
            if (
                await self._qualification_active(user.internal_user_id)
                or not await self.allowance.available(found.gate.model, total=gates.MAX_ATTEMPTS)
                or not found.gate.live(self.clock())
            ):
                return None
        except (VideoJobError, AzureError, OSError):
            return None  # uncertain or refused: no offer
        return found.gate

    async def _close_gate(self, user: AuthenticatedUser, model: str, handle: str) -> gates.Gate:
        """Consume the caller's open gate for exactly this model, once, before any claim."""
        busy = VideoJobError(409, "qualification_busy", "Another qualification attempt is open.")
        denied = VideoJobError(403, "policy_held", "Video generation is not available under this policy.")
        found = await self._gate_history(user)
        if found is None:
            raise denied
        if found == "busy" or await self._qualification_active(user.internal_user_id):
            raise busy
        if found.gate.model != model:
            raise denied
        if self.allowance is None or not await self.allowance.available(model, total=gates.MAX_ATTEMPTS):
            raise VideoJobError(403, "allowance_exhausted", "The paid video allowance for this model is used up.")
        now = self.clock()
        if not found.gate.live(now):
            raise denied
        closed = found.gate.model_copy(update={"state": "consumed", "handle": handle, "consumedAt": now})
        if not await self.store.close_gate(closed, etag=found.etag):
            raise busy
        return closed

    async def _gate_confirmed(self, user: AuthenticatedUser, record: VideoJobRecord) -> bool:
        """Fresh pre-egress proof: this attempt alone consumed a still-valid gate on intact history."""
        found = await self._gate_history(user, handle=record.handle)
        return isinstance(found, gates.OpenGate) and found.gate.model == record.model and (
            record.qualificationWindowEndsAt is not None
            and found.gate.windowEndsAt == record.qualificationWindowEndsAt
            and found.gate.live(self.clock())
        )

    # --- Signed, admin-operated qualification (not ordinary generation) -------

    def _window(self, user: AuthenticatedUser, release: str) -> gates.PilotWindow:
        window = self.settings.video_qualification
        if (
            window is None or window.release != release or self.mode != "paid"
            or not self.caller_may_submit(user) or self.allowance is None
            or any(not self.allowance.configured(model) or not estimate(self.prices.get(model), self.clock()).known
                   for model in window.video_grant.allow)
        ):
            raise VideoJobError(403, "policy_held", "Video qualification is not approved for this request.")
        return window

    async def _can_start(self, window: gates.PilotWindow, owner: str) -> bool:
        return (
            await self.store.window_marker() is None
            and await self._read_gates(window.release, window.principal) == {}
            and self.allowance is not None and not await self.allowance.claimed_models()
            and await self.allowance.claimed_total() == 0 and not await self._qualification_active(owner)
        )

    async def _pilot_view(self, user: AuthenticatedUser, release: str) -> dict[str, Any] | None:
        window = self._window(user, release)
        await self._authorize(user, gates.FIRST_MODEL, qualification=True)
        present = await self._read_gates(release, window.principal)
        if present is None:
            return None
        step = max(1, len(present))
        model = gates.PILOT_ORDER[step - 1]
        result: dict[str, Any] = {
            "release": release, "model": model, "step": step, "total": gates.MAX_ATTEMPTS,
            "prompt": gates.PROMPT, "expiresAt": window.end.isoformat(),
        }
        if not present:
            if not await self._can_start(window, user.internal_user_id):
                return None
            result["phase"] = "start"
        else:
            gate, _ = present[model]
            if gate.state == "open" and await self._qualification_offer(user) == gate:
                result["phase"] = "submit"
            elif gate.state == "consumed" and gate.handle:
                job = await self.status(user, gate.handle, poll=False)
                if not await self._gate_confirmed(user, job):
                    return None
                result.update(phase="review", job=self.public(job))
            elif (
                len(present) == gates.MAX_ATTEMPTS and gate.state == "accepted"
                and self.allowance is not None and await self.allowance.claimed_models() == set(present)
                and await self.allowance.claimed_total() == gates.MAX_ATTEMPTS
                and all([await self._delivered(user.internal_user_id, g) for g, _ in present.values()])
            ):
                result["phase"] = "complete"
            else:
                return None
        await self._authorize(user, model, qualification=True)
        self._window(user, release)
        return result

    async def _open_next(self, user: AuthenticatedUser, release: str, index: int) -> None:
        model = gates.PILOT_ORDER[index]
        window = self._window(user, release)
        await self._authorize(user, model, qualification=True)
        history = await self._read_gates(release, window.principal)
        if (
            history is None or set(history) != set(gates.PILOT_ORDER[:index])
            or any(g.state != "accepted" for g, _ in history.values())
            or await self.store.window_marker() != window.marker()
        ):
            raise VideoJobError(409, "qualification_busy", "The qualification history changed.")
        self._window(user, release)
        gate = gates.Gate(
            schema=gates.GATE_SCHEMA, app="ai4ia", release=release, model=model, principal=window.principal,
            issuedAt=self.clock(), expiresAt=window.end, windowEndsAt=window.end, state="open",
        )
        if not gate.live(self.clock()) or not await self.store.open_gate(gate):
            raise VideoJobError(409, "qualification_busy", "The qualification step was not opened.")

    async def start_qualification(self, user: AuthenticatedUser, release: str) -> None:
        window = self._window(user, release)
        await self._authorize(user, gates.FIRST_MODEL, qualification=True)
        if not await self._can_start(window, user.internal_user_id):
            raise VideoJobError(409, "qualification_busy", "The qualification window cannot be reopened.")
        await self._authorize(user, gates.FIRST_MODEL, qualification=True, final=True)
        self._window(user, release)
        if not await self.store.start_window(window):
            raise VideoJobError(409, "qualification_busy", "The qualification window was already claimed.")
        await self._open_next(user, release, 0)

    async def accept_playback(
        self, user: AuthenticatedUser, handle: str, *, release: str, sha256: str,
        request_ids: tuple[str, str, str], usage: UsageService,
    ) -> None:
        window = self._window(user, release)
        owner = user.internal_user_id
        job, version = await self._live(owner, handle)
        refused = VideoJobError(409, "qualification_held", "Playback or usage could not be confirmed.")
        if (
            not job.qualification or job.qualificationRelease != release or job.status != "succeeded"
            or job.qualificationWindowEndsAt != window.end or job.clipDigest != sha256
            or request_ids != (job.submitRequestId, job.statusRequestId, job.contentRequestId)
        ):
            raise refused
        await self.clip(user, handle)
        # Only one attempt can be awaiting review. Match the full operation ID,
        # not the short display reference or an estimated charge.
        row = (await usage.summarize_session(owner, "video-generation", limit=1)).latest
        if (
            row is None or row.id != gates.usage_id(handle) or row.userId != owner
            or row.sessionId != "video-generation" or row.deployment != job.model or row.target != job.model
            or row.provider != APPS_VIDEO_PROVIDER or row.model != job.model or row.status != "complete"
            or row.calls != 1 or row.resourceRef != handle[:8] or row.costKnown
        ):
            raise refused
        found = await self._gate_history(user, handle=handle)
        if not isinstance(found, gates.OpenGate) or found.gate.model != job.model:
            raise refused
        await self._authorize(user, job.model, qualification=True, final=True)
        _, current = await self._live(owner, handle)
        self._window(user, release)
        now = self.clock()
        if current != version or not found.gate.live(now):
            raise refused
        accepted = found.gate.model_copy(update={"state": "accepted", "acceptedAt": now})
        if not await self.store.close_gate(accepted, etag=found.etag):
            raise refused
        following = gates.PILOT_ORDER.index(job.model) + 1
        if following < len(window.video_grant.allow):
            await self._open_next(user, release, following)

    def _quote(
        self, model: VideoProfile, option: VideoOption, seconds: VideoDuration, now: datetime,
    ) -> tuple[Estimate, Estimate]:
        binding = self.prices.get(option.price_key(model.id))
        price = estimate(binding, now)
        if binding and binding.per_second:
            return requested_estimate(price, seconds), price
        if option != model.option(option.id):
            return UNKNOWN_ESTIMATE, UNKNOWN_ESTIMATE
        return price, UNKNOWN_ESTIMATE

    def _member_quote(self, model: VideoProfile, now: datetime) -> Estimate:
        """fixed-v1 dispatches only inside the gateway's price window, so a member needs a current estimate."""
        option = model.option("default")
        return self._quote(model, option, option.settings().durationSeconds, now)[0]

    def _option_view(
        self, model: VideoProfile, option: VideoOption, now: datetime, *, fixed: bool = False,
    ) -> dict[str, Any]:
        settings = option.settings()
        price, rate = self._quote(model, option, settings.durationSeconds, now)
        result: dict[str, Any] = {"id": option.id, "settings": settings.model_dump(), "estimate": price.public()}
        if option.durations is not None and not fixed:
            durations = option.durations
            result["durations"] = (
                {"min": durations.min, "max": durations.max, "step": durations.step}
                if isinstance(durations, DurationRange) else {"values": durations}
            )
            result["rate"] = rate.public()
        return result

    async def capability(self, user: AuthenticatedUser, *, entitled: bool = True) -> dict[str, Any]:
        now = self.clock()
        may_submit = self.caller_may_submit(user)
        profiles: list[dict[str, Any]] = []
        any_available = False
        policy_held = False
        qualifying = self.settings.apps_video_qualification_release is not None
        # fixed-v1: members get each profile's default settings, with no option, duration or control.
        fixed = self._member_mode
        for item in PROFILES:
            status: ProfileStatus = "not_issued" if self._issued(item.id) is None else "held"
            if (
                status == "held" and self.mode == "paid" and entitled and may_submit and not qualifying
                and self.allowance is not None and self.allowance.configured(item.id)
            ):
                try:
                    await self._authorize(user, item.id, qualification=False)
                except VideoJobError:
                    policy_held = True
                else:
                    # Members use no release ledger; the gateway enforces its own rate. Without a
                    # current estimate the charge can't be disclosed and fixed-v1 refuses the send.
                    if self._member_mode:
                        if self._member_quote(item, now).known:
                            status = "available"
                    elif await self.allowance.available(item.id):
                        status = "available"
            open_ = status == "available"
            any_available = any_available or open_
            offered = (item.option("default"),) if fixed else item.options
            options = [self._option_view(item, option, now, fixed=fixed) for option in offered]
            default = next(row for row in options if row["id"] == "default")
            profiles.append({
                "id": item.id,
                "family": item.family,
                "fullName": item.full_name,
                "dataBoundary": item.data_boundary,
                "options": options,
                "controls": {} if fixed else dict(item.controls),
                "settings": default["settings"],
                "status": status,
                "submissionAllowed": open_ and may_submit,
                "estimate": default["estimate"],
            })
        mode = self.mode
        offer = None
        pilot = None
        if qualifying and mode == "paid" and entitled and may_submit:
            if self.settings.video_qualification is None:
                offer = await self._qualification_offer(user)
            else:
                try:
                    pilot = await self._pilot_view(user, self.settings.video_qualification.release)
                except VideoJobError:
                    pilot = None
        submitting = pilot is not None and pilot["phase"] == "submit"
        submit_available = mode == "paid" and any_available and may_submit
        if self.settings.apps_video_jobs_mode != "off" and mode == "off":
            reason = "lane_unavailable"
        elif mode == "off":
            reason = "off"
        elif mode == "read_only":
            reason = "read_only"
        elif not self.issued:
            reason = "not_issued"
        elif qualifying or (policy_held and not any_available):
            reason = "policy_held"
        elif not entitled:
            reason = "entitlement_limited"
        elif not may_submit:
            reason = "not_pilot"
        else:
            reason = "available" if any_available else "held"
        return {
            "mode": mode,
            "qualificationModel": offer.model if offer else pilot["model"] if pilot and submitting else None,
            "qualificationExpiresAt": offer.expiresAt.astimezone(timezone.utc).isoformat()
            if offer else pilot["expiresAt"] if pilot and submitting else None,
            **({"qualificationPilot": pilot} if pilot else {}),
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
        qualification: bool = False, option_id: str = "default", overrides: VideoOverrides = VideoOverrides(),
        release: str | None = None,
    ) -> VideoJobRecord:
        if self.mode != "paid" or self.transport is None:
            raise VideoJobError(404, "unavailable", "Video generation is unavailable.")
        if not self.caller_may_submit(user):
            raise VideoJobError(403, "not_pilot", "Video generation is limited to pilot participants.")
        if self.settings.video_qualification is not None or release is not None:
            if not qualification or not release:
                raise VideoJobError(403, "policy_held", "An approved qualification window is required.")
            self._window(user, release)
        item = profile(model_id)
        issued = self._issued(model_id)
        if item is None or issued is None:
            raise VideoJobError(404, "unavailable", "That video model is not available.")
        if item.data_boundary is None:
            raise VideoJobError(409, "profile_held", "That video model is not yet available.")
        await self._authorize(user, item.id, qualification=qualification)
        if self.allowance is None or not self.allowance.configured(item.id):
            raise VideoJobError(403, "allowance_exhausted", "No paid video allowance is configured.")
        if not (
            consent.version == CONSENT_VERSION and consent.non_sensitive_text and consent.external_processing
        ):
            raise VideoJobError(400, "consent_required", "Confirm the external processing notice to continue.")
        member = self._member_mode and not qualification
        check = validate_member_prompt if member else validate_prompt
        check(prompt)
        if qualification and prompt != gates.PROMPT:
            raise VideoJobError(422, "invalid_prompt", "Qualification accepts only the approved synthetic prompt.")
        customized = option_id != "default" or bool(overrides.model_fields_set & VideoOverrides.model_fields.keys())
        if qualification and customized:
            raise VideoJobError(422, "invalid_settings", "Qualification uses only the default video settings.")
        if member and customized:
            # Members send only model, prompt and consent. Even a default-valued override is invalid.
            raise VideoJobError(422, "invalid_settings", "Member video uses each model's fixed default settings.")
        try:
            option = item.select(option_id, overrides)
        except ValueError as exc:
            raise VideoJobError(422, "invalid_settings", "Those settings are not available for this model.") from exc
        if overrides.negativePrompt is not None:
            check(overrides.negativePrompt)
        body = option.body(item.id, prompt)
        if len(encode_submit_body(body)) > contract.MAX_REQUEST_BYTES:
            raise VideoJobError(422, "invalid_prompt", "The request is too large to send.")
        if member and not self._member_quote(item, self.clock()).known:
            raise VideoJobError(
                409, "profile_held", "That video model is on hold until a current price estimate is available.",
            )
        owner = user.internal_user_id
        handle = secrets.token_hex(16)
        from ..hard_quota.dispatch import admitted_dispatch

        async with admitted_dispatch(
            "video", body, deployment=item.id, target="apps:/video/jobs",
            required=self.settings.hard_quota_enabled, policy_required=self.settings.group_policy_enabled,
        ) as admission:
            try:
                window = None
                if qualification:
                    # Closed first: a lost or refused gate never costs the one-per-model claim.
                    window = (await self._close_gate(user, item.id, handle)).windowEndsAt
                if self._member_mode:
                    # No release ledger for members. Prove the whole delivery path can be
                    # attributed before the first send; each actual send resolves its own
                    # fresh binding and trace after the token await.
                    for feature in sorted(contract.MEMBER_FEATURES):
                        self._delivery_headers(feature, item.id, owner, handle)
                else:
                    # Durable, create-only, before egress: consumed even if the outcome is unknown.
                    await self.allowance.claim(
                        item.id, self.clock(), total=gates.MAX_ATTEMPTS if qualification else contract.PAID_MAX_TOTAL,
                    )
            except PaidAllowanceExhausted as exc:
                admission.outcome = "error"
                raise VideoJobError(
                    403, "allowance_exhausted", "The paid video allowance for this model is used up.",
                ) from exc
            except VideoJobError:
                admission.outcome = "error"
                raise
            now = self.clock()
            settings = option.settings()
            price, _ = self._quote(item, option, settings.durationSeconds, now)
            record = VideoJobRecord(
                handle=handle, owner=owner, model=item.id, family=item.family, settings=settings,
                status="unknown", acceptedAt=now, deadlineAt=now + MAX_WAIT,
                qualification=qualification, qualificationWindowEndsAt=window, claimUntil=now + CLAIM_WINDOW,
                qualificationRelease=release,
                expiresAt=now + JOB_LIFETIME, nextPollAt=now + timedelta(seconds=MIN_POLL_SECONDS),
                estimateUsd=price.usd, estimateValidFrom=price.valid_from,
                estimateValidUntil=price.valid_until, priceId=price.price_id,
            )
            # Persisted before egress: a crash or cancellation leaves a visible
            # unknown job, never a silent resubmission.
            version = await self.store.write(record, etag=None)
            if version is None:
                raise VideoJobError(409, "conflict", "Video job already exists.")
            await self.store.add_handle(owner, record.handle)
            key = self.mint_key()

            async def before_submit() -> dict[str, str]:
                await self._guard_send(user, record, version)
                if self.mode != "paid" or not self._current(record):
                    raise VideoGatewayError("not_sent")
                if qualification and release is None and not await self._gate_confirmed(user, record):
                    raise VideoGatewayError("not_sent")
                if member and not self._member_quote(item, self.clock()).known:
                    raise VideoGatewayError("not_sent")
                return {} if qualification else self._delivery_headers("video-create", item.id, owner, record.handle)

            try:
                job = await self.transport.submit(
                    admission.payload, idempotency_key=key, before_send=before_submit,
                    signed_qualification=record.qualificationRelease is not None,
                )
            except VideoGatewayError as exc:
                code = exc.gateway_error_code
                logger.info("video job submit outcome kind=%s status=%s%s", exc.kind, exc.status,
                            f" gatewayErrorCode={code}" if code else "")
                record.submitRequestId = exc.request_id
                if exc.kind == "unknown_outcome":
                    admission.outcome = "unknown"
                    record.failure = "outcome_unknown"
                else:
                    admission.outcome = "error"
                    record.status = "failed"
                    record.failure = code or (
                        exc.kind if exc.kind in {"not_sent", "throttled", "rejected"} else "unavailable"
                    )
            else:
                admission.outcome = "complete"
                record.submitRequestId = job.request_id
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
        record = await self._finish(record, version)
        logger.info("video job recorded family=%s status=%s", record.family, record.status)
        return record

    # --- Reads -----------------------------------------------------------

    def _visible(self, record: VideoJobRecord) -> bool:
        window = self.settings.video_qualification
        return not record.qualification or (
            admin_pending_admitted() and record.qualificationRelease == (window.release if window else None)
        )

    async def _live(self, owner: str, handle: str) -> tuple[VideoJobRecord, str]:
        found = await self.store.read(owner, handle)
        if found is None or not self._visible(found[0]):
            raise VideoJobError(404, "not_found", "Not found.")
        if self._expired(found[0]):
            raise VideoJobError(410, "expired", "This video job has expired.")
        return found

    def _expired(self, record: VideoJobRecord) -> bool:
        return record.status == "expired" or self.clock() >= record.expiresAt

    def _current(self, record: VideoJobRecord) -> bool:
        return record.claimUntil is not None and self.clock() < min(
            record.claimUntil, record.deadlineAt, record.expiresAt,
        )

    async def _guard_send(self, user: AuthenticatedUser, record: VideoJobRecord, version: str) -> None:
        policy = self.settings.group_policy_json
        if record.qualificationRelease and not await self._gate_confirmed(user, record):
            raise VideoGatewayError("not_sent")
        await self._authorize(user, record.model, qualification=record.qualification, final=True)
        current, etag = await self._live(record.owner, record.handle)
        if record.qualificationRelease:
            self._window(user, record.qualificationRelease)
        if (
            version != etag or not self._current(current) or policy != self.settings.group_policy_json
            or (self.settings.group_policy_enabled and (
                user.policy_claims is None or not user.policy_claims.expires_at
                or user.policy_claims.expires_at <= datetime.now(timezone.utc).timestamp()
            ))
        ):
            raise VideoJobError(409, "conflict", "The video job is no longer waiting.")

    async def _finish(self, record: VideoJobRecord, version: str) -> VideoJobRecord:
        current, etag = await self._live(record.owner, record.handle)
        if version == etag:
            if not self._current(current):
                record = current
                record.status = "timed_out" if self.clock() >= current.deadlineAt else "unknown"
                record.failure = "outcome_unknown"
            record.claimUntil = None
            if await self.store.write(record, etag=version):
                return record
        return (await self._live(record.owner, record.handle))[0]

    async def jobs(self, user: AuthenticatedUser) -> list[VideoJobRecord]:
        self.require_reads()
        owner = user.internal_user_id
        records: list[VideoJobRecord] = []
        for handle in await self.store.handles(owner):
            found = await self.store.read(owner, handle)
            if found is None or not self._visible(found[0]) or self._expired(found[0]):
                continue
            record, _ = found
            if record.qualification or record.status == "succeeded":
                try:
                    await self._authorize(user, record.model, qualification=record.qualification)
                except VideoJobError:
                    continue
            records.append(record)
        return records

    async def status(self, user: AuthenticatedUser, handle: str, *, poll: bool = True) -> VideoJobRecord:
        record = await self._status(user, handle, poll=poll)
        if self._expired(record):
            raise VideoJobError(410, "expired", "This video job has expired.")
        return record

    async def _status(self, user: AuthenticatedUser, handle: str, *, poll: bool) -> VideoJobRecord:
        self.require_reads()
        owner = user.internal_user_id
        record, etag = await self._live(owner, handle)
        if record.qualification or record.status in ACTIVE or record.status == "succeeded":
            await self._authorize(user, record.model, qualification=record.qualification)
        if not poll or record.status not in ACTIVE or record.gatewayJobId is None or self.transport is None:
            return record
        now = self.clock()
        if now >= record.deadlineAt or (record.claimUntil is not None and not self._current(record)):
            return await self._finish(record, etag)
        if record.claimUntil is not None or now < record.nextPollAt:
            return record
        record.claimUntil = min(now + CLAIM_WINDOW, record.deadlineAt)
        version = await self.store.write(record, etag=etag)
        if version is None:
            return (await self._live(owner, handle))[0]

        async def before_poll() -> dict[str, str]:
            await self._guard_send(user, record, version)
            return {} if record.qualification else self._delivery_headers(
                "video-status", record.model, owner, record.handle,
            )

        try:
            job = await self.transport.status(
                record.gatewayJobId, expected_model=record.model, before_send=before_poll,
            )
        except VideoGatewayError as exc:
            logger.info("video job status kind=%s status=%s", exc.kind, exc.status)
            record.statusRequestId = exc.request_id
            self._status_error(record, exc)
        else:
            record.statusRequestId = job.request_id
            self._status_ok(record, job.status, job.retry_after)
            if job.status == "succeeded" and self._content_permitted(record):
                await self._fetch_clip(user, record, version)
        return await self._finish(record, version)

    def _content_permitted(self, record: VideoJobRecord) -> bool:
        qualifying = self.settings.apps_video_qualification_release is not None
        if not self.settings.group_policy_enabled:
            return False
        if record.qualification:
            return qualifying and admin_pending_admitted() and self.mode == "paid"
        if self._member_mode:
            # Member playback is the owner's own job under the same live member permit.
            return not qualifying and self._member_permitted(record.model)
        return not qualifying and record.model in contract.QUALIFIED_MODELS

    async def _fetch_clip(self, user: AuthenticatedUser, record: VideoJobRecord, version: str) -> None:
        if not record.gatewayJobId or self.transport is None:
            raise VideoJobError(409, "content_held", "The video is not available.")

        async def guard() -> None:
            await self._guard_send(user, record, version)
            if not self._current(record) or not self._content_permitted(record):
                raise VideoJobError(409, "content_held", "The video is not available.")

        async def before_content() -> dict[str, str]:
            await guard()
            return {} if record.qualification else self._delivery_headers(
                "video-content", record.model, record.owner, record.handle,
            )

        try:
            await guard()
            if record.qualification and not (record.submitRequestId and record.statusRequestId):
                record.failure = "missing_request_id"
                return
            clip = await self.transport.content(
                record.gatewayJobId, before_send=before_content,
                allow_audio=record.audio_requested,
            )
            record.contentRequestId = clip.request_id
            await guard()
        except VideoGatewayError as exc:
            record.contentRequestId = exc.request_id
            record.failure = "video_content_unverified" if exc.kind == "video_content_unverified" else "content_held"
            return
        except VideoJobError as exc:
            if exc.status != 409:
                raise
            record.failure = "content_held"
            return
        if record.qualification and not record.contentRequestId:
            record.failure = "missing_request_id"
            return
        if not await self.store.save_clip(record, clip.data):
            record.failure = "storage_unverified"
            return
        record.status = "succeeded"

    def _next_poll(self, retry_after: int | None) -> datetime:
        # Anchored to the response time; never sooner than max(5 s, Retry-After).
        return self.clock() + timedelta(seconds=max(MIN_POLL_SECONDS, retry_after or 0))

    def _status_error(self, record: VideoJobRecord, exc: VideoGatewayError) -> None:
        if exc.kind == "not_found":
            record.status, record.failure = "failed", "unknown_job"
        elif exc.kind == "expired":
            record.status = "expired"
        elif exc.kind == "video_content_unverified":
            record.status, record.failure = "content_held", exc.kind
        elif record.qualificationRelease or exc.kind in {"invalid_response", "redirect"}:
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
            # Only a successful private write and readback can promote this.
            record.status = "content_held"

    async def stop_waiting(self, user: AuthenticatedUser, handle: str) -> VideoJobRecord:
        self.require_reads()
        for _ in range(4):
            record, etag = await self._live(user.internal_user_id, handle)
            if record.qualification:
                await self._authorize(user, record.model, qualification=True)
            if record.status not in ACTIVE and record.claimUntil is None:
                return record
            record.status, record.claimUntil = "stopped", None
            if await self.store.write(record, etag=etag):
                return record
        raise VideoJobError(409, "conflict", "The job changed while stopping.")

    async def clip(self, user: AuthenticatedUser, handle: str) -> bytes:
        """Reauthorize the owner on both sides of a private, digest-bound read."""
        self.require_reads()
        record, version = await self._live(user.internal_user_id, handle)
        if record.status == "succeeded" and self._content_permitted(record):
            await self._authorize(user, record.model, qualification=record.qualification)
            data = await self.store.read_clip(record)
            if data is None:
                raise VideoJobError(409, "content_held", "The video is not available.")
            try:
                validate_mp4(data, allow_audio=record.audio_requested)
            except ValueError as exc:
                raise VideoJobError(409, "content_held", "The video is not available.") from exc
            _, latest = await self._live(user.internal_user_id, handle)
            await self._authorize(user, record.model, qualification=record.qualification, final=True)
            if latest != version or not self._content_permitted(record) or self._expired(record):
                raise VideoJobError(409, "content_held", "The video is not available.")
            return data
        if record.status == "content_held":
            raise VideoJobError(409, "content_held", "The video is not available.")
        raise VideoJobError(409, "not_ready", "The video is not ready.")

    def public(self, record: VideoJobRecord) -> dict[str, Any]:
        now = self.clock()
        item = profile(record.model)
        # Keep the stored job shape and the public rejection category backward compatible.
        refusal = record.failure in contract.QUALIFICATION_SUBMIT_ERRORS
        return {
            "handle": record.handle,
            "model": record.model,
            "family": record.family,
            "settings": record.settings.model_dump() if record.settings else None,
            "fullName": item.full_name if item else record.model,
            "status": record.status,
            "acceptedAt": record.acceptedAt.isoformat(),
            "deadlineAt": record.deadlineAt.isoformat(),
            "expiresAt": record.expiresAt.isoformat(),
            "nextPollSeconds": max(MIN_POLL_SECONDS if record.claimUntil else 0,
                                   int((record.nextPollAt - now).total_seconds() + 0.999))
            if record.status in ACTIVE else 0,
            "elapsedSeconds": max(0, int((now - record.acceptedAt).total_seconds())),
            "clipAvailable": record.status == "succeeded" and bool(record.clipDigest)
            and self._content_permitted(record) and not self._expired(record),
            **({
                "qualification": True,
                **({"gatewayErrorCode": record.failure} if (
                    refusal and record.qualificationRelease and record.submitRequestId and record.status == "failed"
                ) else {}),
                "requestIds": {
                    "submit": record.submitRequestId, "status": record.statusRequestId,
                    "content": record.contentRequestId,
                },
            } if record.qualification and admin_pending_admitted() else {}),
            "estimate": {
                "usd": record.estimateUsd,
                "known": record.estimateUsd is not None,
                "validFrom": record.estimateValidFrom.isoformat() if record.estimateValidFrom else None,
                "validUntil": record.estimateValidUntil.isoformat() if record.estimateValidUntil else None,
            },
            "costKnown": False,
            "failure": "rejected" if refusal else record.failure,
        }

    async def close(self) -> None:
        await self.store.close()
