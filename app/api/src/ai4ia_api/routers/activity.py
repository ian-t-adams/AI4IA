"""Authenticated Activity reads. Identity is never accepted from query parameters."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from ..activity import (
    ActivityAction, ActivityPage, ActivityReader, action_for, activity_window,
    decode_cursor, encode_cursor,
)
from ..auth.base import AuthenticatedUser
from ..auth.dependencies import get_current_user

router = APIRouter(prefix="/api/activity", tags=["activity"])


def reader_for(request: Request) -> ActivityReader:
    if not request.app.state.settings.activity_enabled:
        raise HTTPException(404, "Activity is not enabled.")
    return request.app.state.activity


@router.get("", response_model=ActivityPage)
async def list_activity(
    request: Request,
    response: Response,
    limit: int = Query(default=25, ge=1, le=50),
    cursor: str | None = Query(default=None, max_length=2048),
    user: AuthenticatedUser = Depends(get_current_user),
) -> ActivityPage:
    reader = reader_for(request)
    response.headers["Cache-Control"] = "no-store"
    since, now = activity_window()
    through, before = now, None
    if cursor:
        try:
            through, before = decode_cursor(cursor)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if through > now or through < since:
            raise HTTPException(422, "Activity cursor expired or invalid.")
    rows = await reader.rows(
        user.internal_user_id, since, through, before=before, limit=limit + 1,
    )
    selected = rows[:limit]
    items = []
    for row in selected:
        if not row.visible:
            continue
        if row.id.startswith("ledger:") and row.correlationId:
            receipts = await reader.rows(
                user.internal_user_id, since, through, correlation=row.correlationId,
                receipts_only=True, limit=1,
            )
            if receipts and receipts[0].visible and receipts[0].sessionId == row.sessionId:
                continue
        items.append(await action_for(reader, user.internal_user_id, row, since, through))
    return ActivityPage(
        items=items, retainedSince=since, through=through,
        nextCursor=encode_cursor(through, selected[-1]) if len(rows) > limit else None,
    )


@router.get("/{action_id}", response_model=ActivityAction)
async def get_activity(
    action_id: str, request: Request, response: Response,
    user: AuthenticatedUser = Depends(get_current_user),
) -> ActivityAction:
    reader = reader_for(request)
    response.headers["Cache-Control"] = "no-store"
    since, through = activity_window()
    rows = await reader.rows(user.internal_user_id, since, through, lookup=action_id, limit=1)
    if not rows or not rows[0].visible:
        raise HTTPException(404, "Activity not found.")
    return await action_for(reader, user.internal_user_id, rows[0], since, through)
