"""Default-off apps-lane text-to-video pilot (separate from retired video generation).

Every route requires an authenticated caller whose account is not disabled.
Capability is readable in every mode so the browser can show pending profiles;
submission additionally needs a verified pilot principal, per-request consent,
an issued placed profile and an unclaimed per-model allowance. Jobs, status and
clips are addressed only by an app-owned opaque handle and are re-checked
against the authenticated owner on every read.
"""
from __future__ import annotations

import re
from typing import Annotated, Any, AsyncIterator

from azure.core.exceptions import AzureError
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ..auth.base import AuthenticatedUser
from ..auth.dependencies import get_current_user
from ..entitlements.service import EntitlementService
from ..logging_setup import get_correlation_id
from ..usage.models import APPS_VIDEO_PROVIDER, TokenUsage, UsageTarget
from ..usage.service import UsageService
from ..video_jobs.contract import MAX_PROMPT_UNITS
from ..video_jobs.profiles import VideoOverrides
from ..video_jobs.qualification import usage_id
from ..video_jobs.service import SubmitConsent, VideoJobError, VideoJobsService
from ..video_jobs.store import RequestId


async def _private_response(response: Response) -> AsyncIterator[None]:
    response.headers["Cache-Control"] = "private, no-store"
    try:
        yield
    except (AzureError, OSError):
        # Storage exceptions can include the private path. A lost acknowledgement
        # is not proof of failure and must not prompt an automatic retry.
        raise HTTPException(status_code=503, detail="Video job state is unavailable.") from None


router = APIRouter(prefix="/api/video-jobs", tags=["video-jobs"], dependencies=[Depends(_private_response)])

_HANDLE_RE = re.compile(r"^[0-9a-f]{32}$")


class ConsentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1, max_length=32)
    nonSensitiveText: StrictBool
    externalProcessing: StrictBool


class SubmitRequest(VideoOverrides):
    model: str = Field(min_length=1, max_length=64)
    optionId: str = Field(default="default", pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")
    # Character bound here; the exact UTF-16 bound and text rules run in the service.
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT_UNITS)
    consent: ConsentBody


Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class QualificationRequest(SubmitRequest):
    release: Digest | None = None


class StartQualification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    release: Digest
    open: StrictBool


class RequestIds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    submit: RequestId
    status: RequestId
    content: RequestId


class PlaybackConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    release: Digest
    played: StrictBool
    sha256: Digest
    requestIds: RequestIds


def _service(request: Request) -> VideoJobsService:
    if request.app.state.settings.chat_pilot_isolation_enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found.")
    service: VideoJobsService | None = getattr(request.app.state, "video_jobs", None)
    if service is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found.")
    return service


async def _block_disabled(request: Request, user_id: str) -> None:
    entitlements: EntitlementService = request.app.state.entitlements
    decision = await entitlements.check(user_id)
    if not decision.allowed and decision.code == status.HTTP_403_FORBIDDEN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=decision.reason)


def _handle(value: str) -> str:
    if not _HANDLE_RE.fullmatch(value or ""):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found.")
    return value


def _http(exc: VideoJobError) -> HTTPException:
    return HTTPException(
        status_code=exc.status, detail={"code": exc.code, "message": exc.detail},
        headers={"Retry-After": str(exc.retry_after)} if exc.retry_after else None,
    )


@router.get("/capability")
async def capability(request: Request, user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    service = _service(request)
    entitlements: EntitlementService = request.app.state.entitlements
    decision = await entitlements.check(user.internal_user_id)
    if not decision.allowed and decision.code == status.HTTP_403_FORBIDDEN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=decision.reason)
    # A rate- or budget-limited caller still sees the profiles, never as available.
    return await service.capability(user, entitled=decision.allowed)


@router.post("", status_code=status.HTTP_202_ACCEPTED)
async def submit(
    body: SubmitRequest, request: Request, user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    return await _submit(body, request, user, qualification=False)


@router.post("/qualify", status_code=status.HTTP_202_ACCEPTED)
async def qualify(
    body: QualificationRequest, request: Request, user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    """One gated qualification attempt; refused unless the sole admin pilot holds an open gate."""
    return await _submit(body, request, user, qualification=True, release=body.release)


@router.post("/qualification/start", status_code=status.HTTP_204_NO_CONTENT)
async def start_qualification(
    body: StartQualification, request: Request, user: AuthenticatedUser = Depends(get_current_user),
) -> Response:
    if not body.open:
        raise HTTPException(422, "Explicit approval is required.")
    try:
        await _service(request).start_qualification(user, body.release)
    except VideoJobError as exc:
        raise _http(exc) from exc
    return Response(status_code=204, headers={"Cache-Control": "private, no-store"})


@router.post("/{handle}/accept-playback", status_code=status.HTTP_204_NO_CONTENT)
async def accept_playback(
    handle: str, body: PlaybackConfirmation, request: Request, user: AuthenticatedUser = Depends(get_current_user),
) -> Response:
    if not body.played:
        raise HTTPException(422, "Playback confirmation is required.")
    ids = body.requestIds
    try:
        await _service(request).accept_playback(
            user, _handle(handle), release=body.release, sha256=body.sha256,
            request_ids=(ids.submit, ids.status, ids.content), usage=request.app.state.usage,
        )
    except VideoJobError as exc:
        raise _http(exc) from exc
    return Response(status_code=204, headers={"Cache-Control": "private, no-store"})


async def _submit(
    body: SubmitRequest, request: Request, user: AuthenticatedUser, *, qualification: bool,
    release: str | None = None,
) -> dict[str, Any]:
    service = _service(request)
    entitlements: EntitlementService = request.app.state.entitlements
    decision = await entitlements.check(user.internal_user_id)
    if not decision.allowed:
        raise HTTPException(
            status_code=decision.code, detail=decision.reason,
            headers=(
                {"Retry-After": str(decision.retry_after_seconds)}
                if decision.retry_after_seconds is not None else None
            ),
        )
    consent = SubmitConsent(
        version=body.consent.version, non_sensitive_text=body.consent.nonSensitiveText,
        external_processing=body.consent.externalProcessing,
    )
    try:
        record = await service.submit(
            user, model_id=body.model, option_id=body.optionId, prompt=body.prompt,
            overrides=body, consent=consent, qualification=qualification, release=release,
        )
    except VideoJobError as exc:
        raise _http(exc) from exc
    if record.failure == "not_sent":
        return service.public(record)
    metering: UsageService = request.app.state.usage
    # One submission whose provider charge is unknown: never zero, never a cap.
    target = UsageTarget(provider=APPS_VIDEO_PROVIDER, deployment=record.model, target=record.model)
    usage = TokenUsage(known=False, complete=False, calls=1)
    if record.qualificationRelease:
        recorded = await metering.record_operation_once(
            record_id=usage_id(record.handle), user_id=user.internal_user_id, session_id="video-generation",
            model_id=record.model, target=target, usage=usage, status="complete" if record.gatewayJobId else "error",
            provider_completed=False, correlation_id=get_correlation_id(), resource_ref=record.handle[:8],
        )
        if not recorded:
            raise HTTPException(503, "Video accounting was not confirmed. Do not resubmit.")
    else:
        await metering.record_completion(
            user_id=user.internal_user_id, session_id="video-generation", model_id=record.model,
            target=target, usage=usage, status="complete" if record.gatewayJobId else "error",
            provider_completed=False, correlation_id=get_correlation_id(), resource_ref=record.handle[:8],
        )
    return service.public(record)


@router.get("")
async def list_jobs(request: Request, user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    service = _service(request)
    await _block_disabled(request, user.internal_user_id)
    try:
        records = await service.jobs(user)
    except VideoJobError as exc:
        raise _http(exc) from exc
    return {"jobs": [service.public(record) for record in records]}


@router.get("/{handle}")
async def job_status(
    handle: str, request: Request, user: AuthenticatedUser = Depends(get_current_user), *, poll: bool = True,
) -> dict[str, Any]:
    service = _service(request)
    await _block_disabled(request, user.internal_user_id)
    try:
        record = await service.status(user, _handle(handle), poll=poll)
    except VideoJobError as exc:
        raise _http(exc) from exc
    return service.public(record)


@router.post("/{handle}/stop-waiting")
async def stop_waiting(handle: str, request: Request, user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    """Stops local waiting only; the provider job is neither cancelled nor refunded."""
    service = _service(request)
    await _block_disabled(request, user.internal_user_id)
    try:
        record = await service.stop_waiting(user, _handle(handle))
    except VideoJobError as exc:
        raise _http(exc) from exc
    return service.public(record)


async def _clip(handle: str, request: Request, user: AuthenticatedUser, disposition: str) -> Response:
    service = _service(request)
    await _block_disabled(request, user.internal_user_id)
    try:
        data = await service.clip(user, _handle(handle))
    except VideoJobError as exc:
        raise _http(exc) from exc
    return Response(
        content=data, media_type="video/mp4",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Length": str(len(data)),
            "Content-Disposition": f'{disposition}; filename="video-{handle[:8]}.mp4"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{handle}/content")
async def clip_content(handle: str, request: Request, user: AuthenticatedUser = Depends(get_current_user)) -> Response:
    return await _clip(handle, request, user, "inline")


@router.get("/{handle}/download")
async def clip_download(handle: str, request: Request, user: AuthenticatedUser = Depends(get_current_user)) -> Response:
    return await _clip(handle, request, user, "attachment")
