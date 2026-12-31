"""Chat-only video proposal. The browser owns review and the separate consent POST."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from azure.core.exceptions import AzureError
from pydantic import Field

from ..agents.tool_exec import ToolContext
from ..auth.base import AuthenticatedUser
from ..policy.context import tool_allowed
from ..request_constraints import tools_still_allowed
from ..sessions.models import MessageAttachment, VideoDraft
from .contract import MAX_PROMPT_UNITS, MAX_REQUEST_BYTES
from .issuance import UNKNOWN_ESTIMATE, estimate, requested_estimate
from .profiles import VideoOverrides, profile
from .service import VideoJobError, VideoJobsService, validate_prompt
from .transport import encode_submit_body

logger = logging.getLogger(__name__)
DRAFT_VIDEO_TOOL_NAME = "draft_video"
UNAVAILABLE = "Video generation is unavailable."
Handler = Callable[[dict[str, Any], ToolContext], Awaitable[dict[str, Any]]]


class DraftRequest(VideoOverrides):
    model: str = Field(min_length=1, max_length=64)
    optionId: str = Field(default="default", min_length=1, max_length=64)
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT_UNITS)


async def draft_profiles(state: Any, user: AuthenticatedUser) -> dict[str, dict[str, Any]]:
    service: VideoJobsService | None = getattr(state, "video_jobs", None)
    if (
        service is None or service.mode != "paid" or state.settings.chat_pilot_isolation_enabled
        or state.settings.apps_video_qualification_release is not None or not tool_allowed(DRAFT_VIDEO_TOOL_NAME)
        or not (await state.entitlements.check(user.internal_user_id)).allowed
    ):
        return {}
    try:
        view = await service.capability(user)
    except (VideoJobError, AzureError, OSError):
        logger.warning("Video draft capability unavailable")
        return {}
    if not view["submitAvailable"] or not view["callerMaySubmit"]:
        return {}
    return {
        row["id"]: row for row in view["profiles"]
        if row["status"] == "available" and row["submissionAllowed"] and row["dataBoundary"]
    }


def draft_schema(profiles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    parameters = DraftRequest.model_json_schema()
    props = parameters["properties"]
    props["model"]["enum"] = list(profiles)
    for key in VideoOverrides.model_fields:
        controls = [row["controls"][key] for row in profiles.values() if key in row["controls"]]
        if key != "durationSeconds" and not controls:
            del props[key]
            continue
        # The submission contract requires omission, never an explicit null.
        choices = [s for s in props[key]["anyOf"] if s["type"] != "null"]
        props[key] = choices[0] if len(choices) == 1 else {"anyOf": choices}
        if controls and isinstance(controls[0], (tuple, list)):
            props[key]["enum"] = list(dict.fromkeys(value for values in controls for value in values))
    hints = []
    for name, row in profiles.items():
        options = ", ".join(o["id"] for o in row["options"] if o.get("submissionAllowed", True))
        hints.append(f"{name}: optionId {options}; controls {', '.join(row['controls'])}")
    return {"type": "function", "function": {
        "name": DRAFT_VIDEO_TOOL_NAME,
        "description": (
            "Prepare an editable video draft for the user. Never generates, submits or consents. "
            "Use only the requested scene in plain text, no links, history, files or memory. "
            "Omit optional settings for defaults. The user reviews pricing and consents in Video. "
            + "; ".join(hints)
        ),
        "parameters": parameters,
    }}


def build_video_draft_capability(
    state: Any, user: AuthenticatedUser, profiles: dict[str, dict[str, Any]], sink: list[MessageAttachment],
) -> tuple[list[dict[str, Any]], dict[str, Handler]]:
    if not profiles:
        return [], {}

    async def prepare(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        live = await draft_profiles(state, user)
        if not live or not await tools_still_allowed():
            return {"error": UNAVAILABLE}
        try:
            request = DraftRequest.model_validate(args)
            item = profile(request.model)
            if item is None or item.id not in profiles or item.id not in live:
                return {"error": UNAVAILABLE}
            if not all(any(
                o["id"] == request.optionId and o.get("submissionAllowed", True)
                for o in offered[item.id]["options"]
            ) for offered in (profiles, live)):
                return {"error": "That video option is unavailable."}
            validate_prompt(request.prompt)
            if request.negativePrompt is not None:
                validate_prompt(request.negativePrompt)
            selected = item.select(request.optionId, request)
            if len(encode_submit_body(selected.body(item.id, request.prompt))) > MAX_REQUEST_BYTES:
                return {"error": "The video draft is too large."}
        except (ValueError, VideoJobError):
            return {"error": "Use a plain-text scene and supported settings for that video profile."}

        service: VideoJobsService = state.video_jobs
        settings = selected.settings()
        binding = service.prices.get(selected.price_key(item.id))
        price = estimate(binding, service.clock())
        if binding and binding.per_second:
            price = requested_estimate(price, settings.durationSeconds)
        elif selected != item.option(request.optionId):
            price = UNKNOWN_ESTIMATE
        quote = price.public()
        draft = VideoDraft(
            model=item.id, fullName=item.full_name, prompt=request.prompt, optionId=selected.id,
            settings=settings, negativePrompt=request.negativePrompt, estimatedUsd=quote["usd"],
            validFrom=quote["validFrom"], validUntil=quote["validUntil"],
        )
        sink.append(MessageAttachment(
            id=uuid4().hex, kind="video_draft", mimeType="application/json", videoDraft=draft,
        ))
        return {
            "status": "draft", "submitted": False, "model": item.id, "optionId": selected.id,
            "settings": settings.model_dump(), "estimate": quote,
            "next": "Review the private draft and consent in Video. No video was generated.",
        }

    return [draft_schema(profiles)], {DRAFT_VIDEO_TOOL_NAME: prepare}
