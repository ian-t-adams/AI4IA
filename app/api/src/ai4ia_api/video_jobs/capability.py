"""Chat-only video proposal. The browser owns review and the separate consent POST."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from azure.core.exceptions import AzureError
from pydantic import BaseModel, ConfigDict, Field

from ..agents.tool_exec import ToolContext
from ..auth.base import AuthenticatedUser
from ..policy.context import tool_allowed
from ..request_constraints import tools_still_allowed
from ..sessions.models import MessageAttachment, VideoDraft
from .contract import MAX_PROMPT_UNITS
from .profiles import VideoSettings
from .service import VideoJobError, VideoJobsService, validate_member_prompt, validate_prompt

logger = logging.getLogger(__name__)
DRAFT_VIDEO_TOOL_NAME = "draft_video"
UNAVAILABLE = "Video generation is unavailable."
Handler = Callable[[dict[str, Any], ToolContext], Awaitable[dict[str, Any]]]


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    model: str = Field(min_length=1, max_length=64)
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
    parameters["properties"]["model"]["enum"] = list(profiles)
    return {"type": "function", "function": {
        "name": DRAFT_VIDEO_TOOL_NAME,
        "description": (
            "Prepare an editable video draft for the user. Never generates, submits or consents. "
            "Use only the requested scene in plain text, no links, history, files or memory. "
            "Choose a profile with fixed defaults. Only the user can change settings, review pricing "
            "and consent in Video."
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
        service: VideoJobsService = state.video_jobs
        try:
            request = DraftRequest.model_validate(args)
            if request.model not in profiles or request.model not in live:
                return {"error": UNAVAILABLE}
            check = validate_member_prompt if service.member_access else validate_prompt
            check(request.prompt)
        except (ValueError, VideoJobError):
            return {"error": "Provide only a plain-text scene and an available video profile."}

        # The public capability projects the fixed default and its current quote at profile level.
        row = live[request.model]
        quote = row["estimate"]
        draft = VideoDraft(
            model=request.model, fullName=row["fullName"], prompt=request.prompt,
            settings=VideoSettings.model_validate(row["settings"]), estimatedUsd=quote["usd"],
            validFrom=quote["validFrom"], validUntil=quote["validUntil"],
        )
        sink.append(MessageAttachment(
            id=uuid4().hex, kind="video_draft", mimeType="application/json", videoDraft=draft,
        ))
        return {
            "status": "draft", "submitted": False, "model": draft.model,
            "settings": draft.settings.model_dump(), "estimate": quote,
            "next": "Review the private draft and consent in Video. No video was generated.",
        }

    return [draft_schema(profiles)], {DRAFT_VIDEO_TOOL_NAME: prepare}
