"""Single-use run-ref ledger for the provider-free gateway video proof CLI.

Uses only the existing durable image Blob store's create-only write; it holds
no user field. Without an atomic create the claim fails closed.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Protocol, runtime_checkable

from ..library.blob_store import BlobStore

APP_ID = "ai4ia"
GATEWAY_PROOF_RUN_PREFIX = "_ai4ia-control/video-jobs/gateway-proof-runs/"


@runtime_checkable
class CreateOnlyBlobStore(Protocol):
    async def create(self, path: str, data: bytes, content_type: str | None = None) -> bool: ...


class GatewayProofRunLedger:
    def __init__(self, blob: BlobStore) -> None:
        self._blob = blob

    async def claim_gateway_proof_run(self, run_ref: str, when: datetime) -> bool:
        """Create-only marker for one proof run-ref; False when already used."""
        if not isinstance(self._blob, CreateOnlyBlobStore):
            return False  # no atomic create: fail closed
        body = json.dumps({"app": APP_ID, "runRef": run_ref, "claimedAt": when.isoformat()}).encode("utf-8")
        return await self._blob.create(f"{GATEWAY_PROOF_RUN_PREFIX}{run_ref}.json", body, "application/json")

    async def close(self) -> None:
        await self._blob.close()
