"""Owner-scoped durable records for apps-lane video jobs.

Records live in the existing private per-user Blob layout under
``{owner}/video-jobs/``. The path is composed from the authenticated owner, and
each record's own owner/app/handle must match again on every read. The paid
allowance ledger is release-wide control data holding no user field.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..library.blob_store import BlobNotFoundError, BlobStore

APP_ID = "ai4ia"
JOB_DIR = "video-jobs"
MAX_INDEXED_JOBS = 20
PAID_LEDGER_PREFIX = "_ai4ia-control/video-jobs/paid/"

LocalStatus = Literal[
    # No local "succeeded": the gateway's success is shown as content_held while
    # media is unqualified (contract.CONTENT_QUALIFIED).
    "queued", "in_progress", "content_held", "failed", "expired",
    "unknown", "stopped", "timed_out",
]
ACTIVE = frozenset({"queued", "in_progress"})


class VideoJobRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handle: str = Field(pattern=r"^[0-9a-f]{32}$")
    owner: str = Field(min_length=1, max_length=256)
    app: Literal["ai4ia"] = APP_ID
    # Private: never serialized to the browser. None when no usable handle came back.
    gatewayJobId: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    model: str
    family: str
    status: LocalStatus
    acceptedAt: datetime
    deadlineAt: datetime
    expiresAt: datetime
    nextPollAt: datetime
    estimateUsd: float | None = None
    estimateValidFrom: datetime | None = None
    estimateValidUntil: datetime | None = None
    priceId: str | None = None
    failure: str | None = None


class _Index(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner: str
    app: Literal["ai4ia"] = APP_ID
    handles: list[str] = Field(default_factory=list, max_length=MAX_INDEXED_JOBS)


def _record_path(owner: str, handle: str) -> str:
    return f"{owner}/{JOB_DIR}/{handle}.json"


def _index_path(owner: str) -> str:
    return f"{owner}/{JOB_DIR}/index.json"


@runtime_checkable
class CreateOnlyBlobStore(Protocol):
    async def create(self, path: str, data: bytes, content_type: str | None = None) -> bool: ...


class VideoJobStore:
    def __init__(self, blob: BlobStore) -> None:
        self._blob = blob

    async def claim_paid_slot(self, slot: str, when: datetime) -> bool:
        """Create-only claim; False when already claimed. Never overwrites."""
        if not isinstance(self._blob, CreateOnlyBlobStore):
            return False  # no atomic create: fail closed
        body = json.dumps({"app": APP_ID, "slot": slot, "claimedAt": when.isoformat()}).encode("utf-8")
        return await self._blob.create(f"{PAID_LEDGER_PREFIX}{slot}.json", body, "application/json")

    async def paid_slot_claimed(self, slot: str) -> bool:
        try:
            await self._blob.get(f"{PAID_LEDGER_PREFIX}{slot}.json")
        except BlobNotFoundError:
            return False
        return True

    async def put(self, record: VideoJobRecord) -> None:
        await self._blob.put(
            _record_path(record.owner, record.handle),
            record.model_dump_json().encode("utf-8"), "application/json",
        )

    async def get(self, owner: str, handle: str) -> VideoJobRecord | None:
        try:
            raw = await self._blob.get(_record_path(owner, handle))
        except BlobNotFoundError:
            return None
        try:
            record = VideoJobRecord.model_validate(json.loads(raw))
        except (ValueError, ValidationError):
            return None
        if record.owner != owner or record.app != APP_ID or record.handle != handle:
            return None
        return record

    async def handles(self, owner: str) -> list[str]:
        try:
            raw = await self._blob.get(_index_path(owner))
        except BlobNotFoundError:
            return []
        try:
            index = _Index.model_validate(json.loads(raw))
        except (ValueError, ValidationError):
            return []
        return index.handles if index.owner == owner and index.app == APP_ID else []

    async def add_handle(self, owner: str, handle: str) -> None:
        # Best effort: a lost concurrent update only drops a job from the list,
        # never its record, which stays reachable by its handle.
        handles = [handle, *(item for item in await self.handles(owner) if item != handle)]
        index = _Index(owner=owner, handles=handles[:MAX_INDEXED_JOBS])
        await self._blob.put(_index_path(owner), index.model_dump_json().encode("utf-8"), "application/json")

    async def close(self) -> None:
        await self._blob.close()
