"""Operator-only GET check inside the signed API image; no service or user store."""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import Callable

import httpx

from ..config import Settings
from ..gateway.client import ModelGatewayClient, ModelGatewayError
from ..gateway.media_attribution import media_request_id
from .catalog import load_photo_avatar_catalog
from .provider import APPS_PATH, eligibility_get, parse_features, project_state


async def _check(settings: Settings, transport: httpx.AsyncBaseTransport | None) -> dict[str, object]:
    manifest = settings.validate_shared_gateway()
    if (
        not settings.apps_gateway_enabled or not settings.shared_gateway_strict or not manifest
        or settings.apps_gateway_config_path or settings.chat_pilot_isolation_enabled
        or not manifest.base_url.endswith("/ai4ia/v1")
    ):
        return {"result": "not_configured"}
    root = manifest.base_url + APPS_PATH
    required = load_photo_avatar_catalog().requiredFeature
    checks: list[dict[str, object]] = []
    async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False) as client:
        gateway = ModelGatewayClient(settings, client)
        try:
            token = gateway.apps_speech_token_provider()
            for operation in ("features", "project"):
                try:
                    reply = await eligibility_get(client, root, operation, token)
                except (httpx.HTTPError, OSError, ModelGatewayError):
                    return {"result": "unavailable", "operation": operation, "checks": checks}
                request_id = media_request_id(reply.headers)
                checks.append({"operation": operation, "httpStatus": reply.status_code, "gatewayRequestId": request_id})
                if not request_id or reply.status_code != 200:
                    return {"result": "not_verified", "checks": checks}
                if operation == "features":
                    features = parse_features(reply.json()) if reply.content else None
                    if features is None or required not in features:
                        return {"result": "not_verified" if features is None else "not_entitled", "checks": checks}
                elif project_state(reply) != "present":
                    return {"result": "not_verified", "checks": checks}
        finally:
            await gateway.close()
    return {"result": "eligible", "checks": checks}


def main(
    argv: list[str] | None = None, *, settings_factory: Callable[[], Settings] = Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    if (sys.argv[1:] if argv is None else argv) != ["--confirm"]:
        print('{"result":"confirm_required"}')
        return 2
    try:
        result = asyncio.run(_check(settings_factory(), transport))
    except (OSError, RuntimeError, ValueError, RecursionError):
        result = {"result": "not_verified"}
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result["result"] == "eligible" else 1


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    raise SystemExit(main())
