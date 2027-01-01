"""One empty submit from the signed, non-pilot workload. No route or startup hook."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys

from azure.core.exceptions import AzureError
from azure.identity.aio import ManagedIdentityCredential
from pydantic_settings import SettingsConfigDict

from ..config import Environment, Settings
from ..gateway.client import ModelGatewayClient
from ..gateway.media_attribution import media_request_id
from ..library.blob_store import AzureBlobStore
from . import contract
from .idempotency import mint_idempotency_key
from .transport import HttpVideoJobsTransport, VideoGatewayError, bounded_submit_reply

_MARKER = "_ai4ia-control/video-jobs/header-observation/v1.json"
_OBSERVED = b'{"result":"observed"}'


class _WorkloadSettings(Settings):
    model_config = SettingsConfigDict(env_file=None)


async def _require_isolation() -> None:
    # Even expired or empty pilot rows disqualify this revision.
    if any(
        name.upper().startswith(("AI4IA_APPS_VIDEO_", "AI4IA_APPS_MEDIA_"))
        or name.upper() == "AI4IA_APPS_GATEWAY_CONFIG_PATH"
        for name in os.environ
    ):
        raise VideoGatewayError("not_sent")


async def _observe() -> str | None:
    await _require_isolation()
    settings = _WorkloadSettings()
    account = settings.image_blob_account_url
    if (
        settings.env != Environment.prod or settings.allow_dev_auth or settings.chat_pilot_isolation_enabled
        or not settings.apps_gateway_enabled or not settings.shared_gateway_strict
        or not account or not re.fullmatch(r"https://[a-z0-9]{3,24}\.blob\.core\.windows\.net/?", account)
        or settings.image_blob_container != "images"
    ):
        return None
    manifest = settings.validate_shared_gateway()
    if not manifest or not manifest.base_url.endswith("/ai4ia/v1"):
        return None
    gateway = ModelGatewayClient(settings)
    try:
        base, token = gateway.apps_video_jobs_binding()
        if base != manifest.base_url:
            return None
        # One immutable slot, not one per argument, key, replica or invocation.
        async with ManagedIdentityCredential(client_id=manifest.caller_client_id) as credential:
            store = AzureBlobStore(account, settings.image_blob_container, credential=credential)
            try:
                if not await store.create(_MARKER, b'{"claimed":true}', "application/json"):
                    return None
            finally:
                await store.close()

        transport = HttpVideoJobsTransport(base, token)
        async with transport.submit_response(
            b"{}", idempotency_key=mint_idempotency_key(), before_send=_require_isolation,
        ) as response:
            request_id = media_request_id(response.headers)
            if (
                response.status_code != 200 or not request_id or contract.ERROR_HEADER in response.headers
                or response.headers.get("Content-Type") != "application/json"
                or response.headers.get("Cache-Control") != "no-store"
                or await bounded_submit_reply(response, len(_OBSERVED)) != _OBSERVED
            ):
                return None
            return request_id
    finally:
        await gateway.close()


def main(argv: list[str] | None = None) -> int:
    if (sys.argv[1:] if argv is None else argv) != ["--confirm"]:
        print('{"result":"refused"}')
        return 2
    # Azure SDK setup can log the managed identity before the first request.
    previous_level = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        request_id = asyncio.run(asyncio.wait_for(_observe(), timeout=30))
    except (AzureError, OSError, RuntimeError, ValueError, VideoGatewayError):
        request_id = None
    finally:
        logging.disable(previous_level)
    if not request_id:
        print('{"result":"not_verified"}')
        return 1
    print(json.dumps({"result": "observed", "gatewayRequestId": request_id}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
