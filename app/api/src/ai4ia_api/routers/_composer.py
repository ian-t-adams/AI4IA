"""Shared admission, replay reconciliation and persistence for direct composer actions."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..entitlements.service import EntitlementService
from ..policy.context import current_binding
from ..sessions.composer import ComposerConflict, ComposerIntent
from ..sessions.models import Message, Session
from ..sessions.repository import SessionConflictError, SessionRepository

logger = logging.getLogger(__name__)


class ComposerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sessionId: str = Field(min_length=1, max_length=128)
    intentId: UUID


def composer_allowed() -> bool:
    binding = current_binding()
    if binding is None:
        return True
    binding.require_configuration()
    return binding.restricted_profile is None and not binding.canary_required


async def check_entitlement(entitlements: EntitlementService, uid: str) -> None:
    decision = await entitlements.check(uid)
    if not decision.allowed:
        raise HTTPException(
            decision.code, decision.reason,
            headers=(
                {"Retry-After": str(decision.retry_after_seconds)}
                if decision.retry_after_seconds is not None else None
            ),
        )


async def previous(repo: SessionRepository, intent: ComposerIntent) -> list[Message] | None:
    saved = await repo.read_composer_intent(intent)
    if saved is None:
        return None
    if saved.fingerprint != intent.fingerprint:
        raise ComposerConflict("intent_mismatch")
    if saved.status != "complete":
        raise ComposerConflict(
            "intent_in_progress" if saved.status == "pending" else "intent_outcome_unknown"
        )
    rows = []
    for item in (saved.promptId, *saved.resultIds):
        row = await repo.read_chat_assistant(intent.userId, intent.sessionId, item)
        if row is None:
            raise ComposerConflict("intent_outcome_unknown")
        rows.append(row)
    return rows


async def submit_once(
    repo: SessionRepository, session: Session, intent: ComposerIntent,
    prompt: Message, prior: list[Message], run: Callable[[], Awaitable[list[Message]]],
) -> list[Message]:
    if not await repo.claim_composer_intent(intent, prompt, prior):
        saved = await previous(repo, intent)
        if saved is None:
            raise ComposerConflict()
        return saved

    uid = intent.userId
    success = False
    try:
        results = await run()
        # Order by request position, not by provider completion time.
        replied_at = max(datetime.now(timezone.utc), prompt.createdAt + timedelta(milliseconds=1))
        for i, result in enumerate(results):
            result.createdAt = replied_at + timedelta(milliseconds=i)
        await repo.finish_composer_intent(intent, prompt, results)
        success = True
    finally:
        if not success:
            # The conditional write cannot replace an acknowledged or lost-ack success.
            try:
                await repo.finish_composer_intent(intent, prompt, [])
            except ComposerConflict:
                logger.warning("Composer intent was already settled or changed.")
    if session.title == "New chat" and not any(not m.fromCommand for m in prior):
        try:
            await repo.set_generated_title_if_eligible(uid, session.id, prompt.content.strip()[:60])
        except SessionConflictError:
            logger.info("Skipped automatic title after concurrent session changes.")
    await repo.touch_session(uid, session.id)
    return [prompt, *results]
