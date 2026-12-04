"""Thin gateway consumer configuration: issued canonical names, not provider targets."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import urlparse

from .shared_gateway_contract import (
    _AUDIENCE,
    _MAX_MANIFEST_BYTES,
    SharedGatewayManifestError,
    _guid,
    _object,
    _unique_keys,
)


@dataclass(frozen=True)
class ThinGatewayManifest:
    base_url: str
    caller_client_id: str
    scope: str
    models: dict[str, str]


def load_thin_gateway_manifest(
    raw: str | None, *, api_identity_client_id: str | None, require_api_identity: bool = True,
) -> ThinGatewayManifest:
    """Read issued consumer configuration, never provider targets or SKU bindings."""
    if not raw or len(raw.encode("utf-8")) > _MAX_MANIFEST_BYTES:
        raise SharedGatewayManifestError("Thin gateway configuration is missing or oversized.")
    try:
        value = json.loads(raw, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as exc:
        raise SharedGatewayManifestError("Thin gateway configuration is invalid JSON.") from exc
    value = _object(
        value, {"baseUrl", "audience", "scope", "callerClientId", "models"}, "thin gateway",
    )
    base = value["baseUrl"]
    if not isinstance(base, str) or re.fullmatch(
        r"https://[a-z0-9.-]+(?::[0-9]+)?(?:/[a-zA-Z0-9_-]+)*", base,
    ) is None:
        raise SharedGatewayManifestError("Thin gateway requires an exact HTTPS base URL.")
    parsed = urlparse(base)
    try:
        port = parsed.port
    except ValueError as exc:
        raise SharedGatewayManifestError("Thin gateway endpoint port is invalid.") from exc
    host = parsed.hostname or ""
    if (
        not host or host == "localhost" or "." not in host
        or host.endswith((".openai.azure.com", ".services.ai.azure.com", ".cognitiveservices.azure.com"))
        or re.fullmatch(r"[0-9.]+", host) is not None
        or port is not None and not 1 <= port <= 65535
    ):
        raise SharedGatewayManifestError("Thin gateway endpoint must be a gateway DNS endpoint.")
    audience, caller = value["audience"], value["callerClientId"]
    if (
        not isinstance(audience, str) or _AUDIENCE.fullmatch(audience) is None
        or value["scope"] != f"{audience}/.default"
        or not _guid(caller) or caller == "00000000-0000-0000-0000-000000000000"
        or require_api_identity and not isinstance(api_identity_client_id, str)
        or api_identity_client_id is not None and (
            not isinstance(api_identity_client_id, str)
            or caller != api_identity_client_id.lower()
        )
    ):
        raise SharedGatewayManifestError("Thin gateway audience, scope or workload identity is invalid.")
    models = value["models"]
    if (
        not isinstance(models, dict) or not 1 <= len(models) <= 128
        or any(
            not isinstance(key, str) or not 1 <= len(key) <= 128
            or not isinstance(name, str)
            or re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) is None
            or len(name) > 128
            for key, name in models.items()
        )
        or len(set(models.values())) != len(models)
    ):
        raise SharedGatewayManifestError("Thin gateway requires explicit unique canonical model names.")
    return ThinGatewayManifest(base, caller, value["scope"], dict(models))
