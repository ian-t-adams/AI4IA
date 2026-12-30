"""Owner-scoped durable records for apps-lane video jobs.

Records live in the existing private per-user Blob layout under
``{owner}/video-jobs/``. The path is composed from the authenticated owner, and
each record's own owner/app/handle must match again on every read. The paid
allowance ledger holds no user field. Signed browser controls share one
operator authorization across replicas and deployments, not one per release.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Annotated, Literal, Protocol, runtime_checkable

from azure.core.exceptions import AzureError
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from ..library.blob_store import BlobNotFoundError, BlobStore
from .contract import GATEWAY_REQUEST_ID_RE, MAX_CONTENT_BYTES
from .profiles import VideoSettings
from .qualification import MALFORMED, Gate, Malformed, PilotWindow, gate_path, parse_gate

RequestId = Annotated[str, Field(pattern=GATEWAY_REQUEST_ID_RE)]
Handle = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]

APP_ID = "ai4ia"
JOB_DIR = "video-jobs"
MAX_INDEXED_JOBS = 20
PAID_LEDGER_PREFIX = "_ai4ia-control/video-jobs/paid/"

LocalStatus = Literal[
    "queued", "in_progress", "succeeded", "content_held", "failed", "expired",
    "unknown", "stopped", "timed_out",
]
ACTIVE = frozenset({"queued", "in_progress"})


class VideoJobRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handle: Handle
    owner: str = Field(min_length=1, max_length=256)
    app: Literal["ai4ia"] = APP_ID
    # Private: never serialized to the browser. None when no usable handle came back.
    gatewayJobId: Handle | None = None
    model: str
    family: str
    settings: VideoSettings | None = None
    status: LocalStatus
    acceptedAt: datetime
    deadlineAt: datetime
    expiresAt: datetime
    nextPollAt: datetime
    claimUntil: datetime | None = None
    qualification: StrictBool = False
    # App-written at admission from the gate this attempt consumed: the release
    # window cutoff that every later gate must still repeat.
    qualificationWindowEndsAt: datetime | None = None
    qualificationRelease: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    submitRequestId: RequestId | None = None
    statusRequestId: RequestId | None = None
    contentRequestId: RequestId | None = None
    clipDigest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    estimateUsd: float | None = None
    estimateValidFrom: datetime | None = None
    estimateValidUntil: datetime | None = None
    priceId: str | None = None
    failure: str | None = None

    @property
    def audio_requested(self) -> bool:
        return self.settings is not None and self.settings.audio is True


class _Index(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner: str
    app: Literal["ai4ia"] = APP_ID
    handles: list[Handle] = Field(default_factory=list, max_length=MAX_INDEXED_JOBS)


def _record_path(owner: str, handle: str) -> str:
    return f"{owner}/{JOB_DIR}/{handle}.json"


def _index_path(owner: str) -> str:
    return f"{owner}/{JOB_DIR}/index.json"


def _clip_path(record: VideoJobRecord) -> str:
    return f"{record.owner}/{JOB_DIR}/{record.handle}.mp4"


@runtime_checkable
class CreateOnlyBlobStore(Protocol):
    async def create(self, path: str, data: bytes, content_type: str | None = None) -> bool: ...


@runtime_checkable
class VersionedBlobStore(Protocol):
    async def get_versioned(self, path: str) -> tuple[bytes, str]: ...
    async def write_if_current(self, path: str, data: bytes, *, etag: str | None) -> str | None: ...


class VideoJobStore:
    def __init__(self, blob: BlobStore, *, window: PilotWindow | None = None) -> None:
        self._blob = blob
        self._window = window

    @property
    def window(self) -> PilotWindow | None:
        return self._window

    def _paid_path(self, slot: str) -> str:
        prefix = self.window.control_prefix + "paid/" if self.window else PAID_LEDGER_PREFIX
        return f"{prefix}{slot}.json"

    async def claim_paid_slot(self, slot: str, when: datetime) -> bool:
        """Create-only claim; False when already claimed. Never overwrites."""
        if not isinstance(self._blob, CreateOnlyBlobStore):
            return False  # no atomic create: fail closed
        body = json.dumps({"app": APP_ID, "slot": slot, "claimedAt": when.isoformat()}).encode("utf-8")
        return await self._blob.create(self._paid_path(slot), body, "application/json")

    async def save_clip(self, record: VideoJobRecord, data: bytes) -> bool:
        if not isinstance(self._blob, CreateOnlyBlobStore) or not 0 < len(data) <= MAX_CONTENT_BYTES:
            return False
        try:
            if not await self._blob.create(_clip_path(record), data, "video/mp4"):
                return False
        except (AzureError, OSError):
            return False
        record.clipDigest = hashlib.sha256(data).hexdigest()
        if await self.read_clip(record) is None:
            record.clipDigest = None
            return False
        return True

    async def read_clip(self, record: VideoJobRecord) -> bytes | None:
        try:
            data = await self._blob.get(_clip_path(record))
        except (BlobNotFoundError, AzureError, OSError):
            return None
        if not 0 < len(data) <= MAX_CONTENT_BYTES or hashlib.sha256(data).hexdigest() != record.clipDigest:
            return None
        return data

    async def paid_slot_claimed(self, slot: str) -> bool:
        try:
            await self._blob.get(self._paid_path(slot))
        except BlobNotFoundError:
            return False
        return True

    @property
    def _versioned(self) -> VersionedBlobStore:
        if not isinstance(self._blob, VersionedBlobStore):
            raise RuntimeError("Video jobs require versioned storage.")
        return self._blob

    async def write(self, record: VideoJobRecord, *, etag: str | None) -> str | None:
        return await self._versioned.write_if_current(
            _record_path(record.owner, record.handle), record.model_dump_json().encode(), etag=etag,
        )

    async def read(self, owner: str, handle: str) -> tuple[VideoJobRecord, str] | None:
        try:
            raw, etag = await self._versioned.get_versioned(_record_path(owner, handle))
        except BlobNotFoundError:
            return None
        try:
            record = VideoJobRecord.model_validate(json.loads(raw))
        except (ValueError, ValidationError):
            return None
        if record.owner != owner or record.app != APP_ID or record.handle != handle:
            return None
        return record, etag

    async def read_gate(self, model: str) -> tuple[Gate, str] | Malformed | None:
        """An operator-written qualification gate; None when absent."""
        try:
            raw, etag = await self._versioned.get_versioned(gate_path(model, self.window))
        except BlobNotFoundError:
            return None
        gate = parse_gate(raw, model)
        return MALFORMED if gate is None else (gate, etag)

    async def close_gate(self, gate: Gate, *, etag: str) -> bool:
        """Compare-and-swap only: never creates, reopens or replaces a changed gate."""
        path = gate_path(gate.model, self.window)
        return await self._versioned.write_if_current(path, gate.dump(), etag=etag) is not None

    async def window_marker(self) -> bytes | None:
        if self.window is None:
            raise RuntimeError("A signed video authorization is required.")
        try:
            return (await self._versioned.get_versioned(self.window.control_prefix + "window.json"))[0]
        except BlobNotFoundError:
            return None

    async def start_window(self, window: PilotWindow) -> bool:
        if self.window != window:
            return False
        path = window.control_prefix + "window.json"
        return await self._versioned.write_if_current(path, window.marker(), etag=None) is not None

    async def open_gate(self, gate: Gate) -> bool:
        path = gate_path(gate.model, self.window)
        return await self._versioned.write_if_current(path, gate.dump(), etag=None) is not None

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
        path = _index_path(owner)
        for _ in range(4):
            try:
                raw, etag = await self._versioned.get_versioned(path)
            except BlobNotFoundError:
                index, etag = _Index(owner=owner), None
            else:
                try:
                    index = _Index.model_validate_json(raw)
                except ValidationError:
                    raise OSError("Invalid video index.") from None
                if index.owner != owner:
                    raise OSError("Invalid video index owner.")
            handles = [handle, *(item for item in index.handles if item != handle)]
            index.handles = handles[:MAX_INDEXED_JOBS]
            if await self._versioned.write_if_current(path, index.model_dump_json().encode(), etag=etag):
                return
        raise OSError("Concurrent video index update.")

    async def close(self) -> None:
        await self._blob.close()
