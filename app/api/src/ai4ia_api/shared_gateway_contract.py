"""Strict, secretless validation for the resolved shared gateway v2 manifest."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
import json
import re
from urllib.parse import urlparse, urlsplit


_PATHS = frozenset({"/chat/completions", "/responses", "/embeddings"})
# 2.2.0 lane only: provider-native JSON operations under the native deployment
# path. The literal ``{deployment}`` token is substituted by the client with the
# manifest's exact deployment-name target; streaming is never allowed.
PROVIDER_PATHS = frozenset({
    "/deployments/{deployment}/chat/completions",
    "/deployments/{deployment}/images/generations",
    "/deployments/{deployment}/document/ocr",
    "/deployments/{deployment}/systemone",
    "/deployments/{deployment}/audio/speech",
    "/deployments/{deployment}/images/edits",
    "/deployments/{deployment}/audio/transcriptions",
})
# Provider paths whose body is multipart/form-data; forwarded unparsed.
MULTIPART_PATHS = frozenset({
    "/deployments/{deployment}/images/edits",
    "/deployments/{deployment}/audio/transcriptions",
})
_MODEL_KEY = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_HOST = re.compile(r"^[a-z0-9.-]+$")
_BASE_URL = re.compile(r"^https://[a-z0-9.-]+(?::[0-9]+)?/openai/v1$")
# 2.2.0 dedicated lane: one lowercase DNS-label segment followed by /v1. No dots, so
# no traversal; the client appends only allowlisted operation paths.
_PATH_PREFIX_V22 = re.compile(r"^/[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?/v1$")
_BASE_URL_V22 = re.compile(
    r"^https://[a-z0-9.-]+(?::[0-9]+)?(/[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?/v1)$"
)
_AUDIENCE = re.compile(r"^api://[A-Za-z0-9._-]+$")
_MODEL_SKUS = frozenset({
    "GlobalStandard", "DataZoneStandard", "Standard", "ProvisionedManaged",
    "GlobalProvisionedManaged", "DataZoneProvisionedManaged",
})
_MAX_MANIFEST_BYTES = 65536
_V21_REQUIRED_FORBIDDEN_HEADERS = frozenset({
    "api-key", "x-llmmodel", "s7p-model-override", "x-backend-affinity",
    "x-s7ppriority", "x-policycyclecounter", "s7pdebug",
    "x-ms-client-principal-id", "x-userid",
})


class SharedGatewayManifestError(ValueError):
    """The configured manifest is incomplete, unresolved, or unsupported."""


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


@dataclass(frozen=True)
class SharedGatewayManifest:
    base_url: str
    caller_client_id: str
    scope: str
    operations: dict[str, bool]
    model_operations: dict[str, frozenset[str]]
    model_kinds: dict[str, str]
    model_deployments: dict[str, str]
    model_skus: dict[str, frozenset[str]]
    model_target_counts: dict[str, int]
    terminal_usage_verified: bool
    forbidden_headers: frozenset[str]
    contract_version: str = "2.0.0"
    status: str = "resolved"
    capabilities: dict[str, SharedGatewayCapability] = field(default_factory=dict)

    def matching_model_keys(self, deployment: str, sku: str | None, path: str) -> tuple[str, ...]:
        if sku is None:
            return ()
        return tuple(sorted(
            key
            for key, target in self.model_deployments.items()
            if target == deployment
            and sku in self.model_skus[key]
            and path in self.model_operations[key]
        ))

    def resolve_model_key(self, deployment: str, sku: str | None, path: str) -> str | None:
        matches = self.matching_model_keys(deployment, sku, path)
        return matches[0] if len(matches) == 1 else None

    def resolve_shared_model_key(
        self, deployment: str, sku: str | None, path: str,
    ) -> str | None:
        """Non-pilot binding: the exact deployment-name entry, else one unique alias."""
        if sku is None:
            return None
        model_key = deployment.lower()
        if (
            self.model_kinds.get(model_key) != "deployment-name"
            or self.model_deployments.get(model_key) != deployment
            or sku not in self.model_skus.get(model_key, frozenset())
        ):
            aliases = [
                key for key, target in self.model_deployments.items()
                if self.model_kinds[key] == "alias"
                and target == deployment
                and path in self.model_operations[key]
                and sku in self.model_skus[key]
            ]
            if len(aliases) != 1:
                return None
            model_key = aliases[0]
        if (
            path not in self.model_operations.get(model_key, frozenset())
            or path not in self.operations
            or sku not in self.model_skus.get(model_key, frozenset())
        ):
            return None
        return model_key

    def unresolved_opt_ins(self, deployments: Iterable[str]) -> list[str]:
        """Opted-in deployment names that resolve for no manifest SKU and operation."""
        skus = {sku for values in self.model_skus.values() for sku in values}
        return [
            deployment for deployment in sorted(set(deployments))
            if not any(
                self.resolve_shared_model_key(deployment, sku, path)
                for sku in skus
                for path in self.operations
            )
        ]

    def validate_pilot_routing(self) -> None:
        if self.status != "resolved" or any(
            capability.enabled for capability in self.capabilities.values()
        ):
            raise SharedGatewayManifestError(
                "The isolated chat pilot requires a resolved chat-only gateway contract."
            )
        if (
            set(self.operations) != {"/chat/completions"}
            or len(self.model_deployments) != 1
        ):
            raise SharedGatewayManifestError(
                "The isolated chat pilot requires exactly one model alias and POST /chat/completions only."
            )
        model_key = next(iter(self.model_deployments))
        if (
            self.model_kinds[model_key] != "alias"
            or self.model_operations[model_key] != frozenset({"/chat/completions"})
            or len(self.model_skus[model_key]) != 1
            or self.model_target_counts[model_key] != 1
        ):
            raise SharedGatewayManifestError(
                "The isolated chat pilot requires one alias bound to one deployment and SKU."
            )
        for deployment in set(self.model_deployments.values()):
            skus = {
                sku
                for key, target in self.model_deployments.items()
                if target == deployment
                for sku in self.model_skus[key]
            }
            for sku in skus:
                for path in self.operations:
                    if len(self.matching_model_keys(deployment, sku, path)) > 1:
                        raise SharedGatewayManifestError(
                            "The isolated chat-pilot model, SKU, and operation binding is ambiguous."
                        )


@dataclass(frozen=True)
class SharedGatewayCapability:
    enabled: bool
    base_url: str | None
    models: dict[str, dict]


def _object(value: object, required: set[str], label: str) -> dict:
    if not isinstance(value, dict) or set(value) != required:
        raise SharedGatewayManifestError(f"Shared gateway manifest {label} shape is invalid.")
    return value


def _guid(value: object) -> bool:
    return isinstance(value, str) and _GUID.fullmatch(value) is not None


def load_shared_gateway_manifest(
    raw: str | None, *, api_identity_client_id: str | None,
    require_api_identity: bool = True, pilot_mode: bool = False,
) -> SharedGatewayManifest:
    if not isinstance(raw, str) or not raw:
        raise SharedGatewayManifestError("A resolved shared gateway contract v2 manifest is required.")
    try:
        manifest_bytes = raw.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise SharedGatewayManifestError("Shared gateway manifest encoding is invalid.") from exc
    if len(manifest_bytes) > _MAX_MANIFEST_BYTES:
        raise SharedGatewayManifestError("Shared gateway manifest exceeds 65536 UTF-8 bytes.")
    try:
        manifest = json.loads(
            raw, object_pairs_hook=_unique_keys if pilot_mode else None
        )
    except SharedGatewayManifestError:
        raise
    except (TypeError, ValueError) as exc:
        raise SharedGatewayManifestError("Shared gateway manifest JSON is invalid.") from exc

    version = manifest.get("contractVersion") if isinstance(manifest, dict) else None
    if version == "2.2.0" and pilot_mode:
        raise SharedGatewayManifestError(
            "The isolated chat pilot does not accept a shared gateway 2.2 contract."
        )
    if version in ("2.1.0", "2.2.0"):
        if not pilot_mode:
            manifest = json.loads(raw, object_pairs_hook=_unique_keys)
        loaded = _load_v21(
            manifest, api_identity_client_id=api_identity_client_id,
            require_api_identity=require_api_identity, contract_version=version,
        )
    else:
        top = _object(
            manifest,
            {
                "contractVersion", "status", "gateway", "auth", "operations", "models",
                "retry", "responses", "streaming", "correlation", "privacy", "bypass",
            },
            "top-level",
        )
        if top["contractVersion"] != "2.0.0" or top["status"] != "resolved":
            raise SharedGatewayManifestError("Only a resolved shared gateway contract v2 is enableable.")

        loaded = _load_common(
            top, api_identity_client_id=api_identity_client_id,
            require_api_identity=require_api_identity,
        )
    if pilot_mode:
        loaded.validate_pilot_routing()
    return loaded


def _load_common(
    top: dict, *, api_identity_client_id: str | None, require_api_identity: bool,
    extra_gateway_fields: set[str] | None = None, lane_path_prefix: bool = False,
) -> SharedGatewayManifest:
    gateway = _object(
        top["gateway"],
        {"baseUrl", "allowedHosts", "pathPrefix"} | (extra_gateway_fields or set()),
        "gateway",
    )
    base_url = gateway["baseUrl"]
    path_prefix = gateway["pathPrefix"]
    if lane_path_prefix:
        lane = _BASE_URL_V22.fullmatch(base_url) if isinstance(base_url, str) else None
        prefix_ok = (
            lane is not None
            and isinstance(path_prefix, str)
            and _PATH_PREFIX_V22.fullmatch(path_prefix) is not None
            and lane.group(1) == path_prefix
        )
    else:
        prefix_ok = (
            isinstance(base_url, str)
            and _BASE_URL.fullmatch(base_url) is not None
            and path_prefix == "/openai/v1"
        )
    if (
        not prefix_ok
        or not isinstance(gateway["allowedHosts"], list)
        or not gateway["allowedHosts"]
        or any(
            not isinstance(host, str) or _HOST.fullmatch(host) is None
            for host in gateway["allowedHosts"]
        )
        or len(set(gateway["allowedHosts"])) != len(gateway["allowedHosts"])
    ):
        raise SharedGatewayManifestError("Shared gateway endpoint or host allowlist is invalid.")
    parsed_base = urlparse(base_url)
    try:
        port = parsed_base.port
    except ValueError as exc:
        raise SharedGatewayManifestError("Shared gateway endpoint port is invalid.") from exc
    if (
        (parsed_base.hostname or "") not in gateway["allowedHosts"]
        or port is not None and not 1 <= port <= 65535
    ):
        raise SharedGatewayManifestError("Shared gateway endpoint is not in its exact host allowlist.")

    auth = _object(
        top["auth"],
        {
            "tenantId", "issuer", "audience", "scope", "accessTokenVersion",
            "callerClientId", "credential",
        },
        "auth",
    )
    tenant_id = auth["tenantId"]
    caller_client_id = auth["callerClientId"]
    audience = auth["audience"]
    if (
        not _guid(tenant_id)
        or not _guid(caller_client_id)
        or auth["issuer"] != f"https://login.microsoftonline.com/{tenant_id}/v2.0"
        or not isinstance(audience, str)
        or _AUDIENCE.fullmatch(audience) is None
        or auth["scope"] != f"{audience}/.default"
        or type(auth["accessTokenVersion"]) is not int
        or auth["accessTokenVersion"] != 2
        or auth["credential"] != "managed-identity"
        or (
            require_api_identity
            and (
                not isinstance(api_identity_client_id, str)
                or not _guid(api_identity_client_id.lower())
            )
        )
        or (
            api_identity_client_id is not None
            and (
                not isinstance(api_identity_client_id, str)
                or caller_client_id != api_identity_client_id.lower()
            )
        )
    ):
        raise SharedGatewayManifestError(
            "Shared gateway token issuer, audience, version, credential or API identity is invalid."
        )

    operations_value = top["operations"]
    if not isinstance(operations_value, list) or not operations_value:
        raise SharedGatewayManifestError("Shared gateway operation allowlist is empty.")
    operations: dict[str, bool] = {}
    for operation in operations_value:
        item = _object(operation, {"method", "path", "stream"}, "operation")
        if (
            item["method"] != "POST"
            or not isinstance(item["path"], str)
            or not (
                item["path"] in _PATHS
                or lane_path_prefix and item["path"] in PROVIDER_PATHS
            )
            or not isinstance(item["stream"], str)
            or item["stream"] not in {"forbidden", "allowed"}
            or item["path"] not in {"/chat/completions", "/responses"}
            and item["stream"] != "forbidden"
            or item["path"] in operations
        ):
            raise SharedGatewayManifestError("Shared gateway operation allowlist is unsupported.")
        operations[item["path"]] = item["stream"] == "allowed"

    models_value = top["models"]
    if not isinstance(models_value, dict) or not models_value:
        raise SharedGatewayManifestError("Shared gateway model allowlist is empty.")
    model_operations: dict[str, frozenset[str]] = {}
    model_kinds: dict[str, str] = {}
    model_deployments: dict[str, str] = {}
    model_skus: dict[str, frozenset[str]] = {}
    model_target_counts: dict[str, int] = {}
    for model_key, model in models_value.items():
        if not isinstance(model_key, str) or _MODEL_KEY.fullmatch(model_key) is None:
            raise SharedGatewayManifestError("Shared gateway model keys must be exact lowercase names.")
        item = _object(model, {"kind", "operations", "targets"}, "model")
        model_paths = item["operations"]
        targets = item["targets"]
        if (
            not isinstance(item["kind"], str)
            or item["kind"] not in {"deployment-name", "alias"}
            or not isinstance(model_paths, list)
            or not model_paths
            or any(not isinstance(path, str) or path not in operations for path in model_paths)
            or len(set(model_paths)) != len(model_paths)
            or not isinstance(targets, list)
            or not targets
        ):
            raise SharedGatewayManifestError("Shared gateway model allowlist entry is invalid.")
        for target in targets:
            if (
                not isinstance(target, dict)
                or set(target) != {"deployment", "sku"}
                or not isinstance(target["deployment"], str)
                or not target["deployment"]
                or not isinstance(target["sku"], str)
                or target["sku"] not in _MODEL_SKUS
            ):
                raise SharedGatewayManifestError("Shared gateway model target is invalid.")
        target_names = {target["deployment"] for target in targets}
        if len(target_names) != 1:
            raise SharedGatewayManifestError(
                "Shared gateway v2 models cannot spill across deployment names."
            )
        if (
            item["kind"] == "deployment-name"
            and model_key != next(iter(target_names)).lower()
        ):
            raise SharedGatewayManifestError(
                "Shared gateway deployment-name keys must match their target."
            )
        model_operations[model_key] = frozenset(model_paths)
        model_kinds[model_key] = item["kind"]
        model_deployments[model_key] = next(iter(target_names))
        model_skus[model_key] = frozenset(target["sku"] for target in targets)
        model_target_counts[model_key] = len(targets)

    retry = _object(
        top["retry"],
        {
            "owner", "clientSdkMaxRetries", "clientAppFailover",
            "replayAfterFirstByte", "retryAfterHonored",
        },
        "retry",
    )
    if (
        retry["owner"] != "gateway"
        or type(retry["clientSdkMaxRetries"]) is not int
        or retry["clientSdkMaxRetries"] != 0
        or retry["clientAppFailover"] is not False
        or retry["replayAfterFirstByte"] is not False
        or retry["retryAfterHonored"] is not True
    ):
        raise SharedGatewayManifestError("Shared gateway retry ownership is unsupported.")

    responses = _object(top["responses"], {"storeRequired", "forbiddenFields"}, "responses")
    forbidden_fields = {"previous_response_id", "background", "conversation"}
    if (
        responses["storeRequired"] is not False
        or not isinstance(responses["forbiddenFields"], list)
        or any(not isinstance(field, str) for field in responses["forbiddenFields"])
        or set(responses["forbiddenFields"]) != forbidden_fields
        or len(responses["forbiddenFields"]) != len(forbidden_fields)
    ):
        raise SharedGatewayManifestError("Shared gateway Responses contract is unsupported.")

    streaming = _object(
        top["streaming"], {"format", "cancellation", "terminalUsage"}, "streaming",
    )
    if (
        streaming["format"] != "text/event-stream"
        or streaming["cancellation"] != "client-disconnect"
        or not isinstance(streaming["terminalUsage"], str)
        or streaming["terminalUsage"] not in {"unverified", "verified"}
    ):
        raise SharedGatewayManifestError("Shared gateway streaming contract is unsupported.")

    correlation = _object(
        top["correlation"], {"responseHeader", "servedBackendGuaranteed"}, "correlation",
    )
    if (
        correlation["responseHeader"] != "x-S7P-ID"
        or correlation["servedBackendGuaranteed"] is not False
    ):
        raise SharedGatewayManifestError("Shared gateway correlation contract is unsupported.")

    privacy = _object(
        top["privacy"],
        {"reviewCapture", "userAttribution", "forbiddenRequestHeaders"},
        "privacy",
    )
    forbidden_headers = privacy["forbiddenRequestHeaders"]
    if (
        privacy["reviewCapture"] != "off"
        or privacy["userAttribution"] != "disabled"
        or not isinstance(forbidden_headers, list)
        or any(not isinstance(name, str) or not name for name in forbidden_headers)
        or len(set(name.lower() for name in forbidden_headers)) != len(forbidden_headers)
        or {"authorization", "content-type"} & {name.lower() for name in forbidden_headers}
    ):
        raise SharedGatewayManifestError("Shared gateway privacy contract is unsupported.")

    bypass = _object(
        top["bypass"],
        {"automaticDirectFallback", "operatorBypass", "captureDenyPreservedOnBypass"},
        "bypass",
    )
    if (
        bypass["automaticDirectFallback"] is not False
        or bypass["operatorBypass"] != "clear-base-url-with-logged-marker"
        or bypass["captureDenyPreservedOnBypass"] is not True
    ):
        raise SharedGatewayManifestError("Shared gateway bypass contract is unsupported.")

    return SharedGatewayManifest(
        base_url=base_url,
        caller_client_id=caller_client_id,
        scope=auth["scope"],
        operations=operations,
        model_operations=model_operations,
        model_kinds=model_kinds,
        model_deployments=model_deployments,
        model_skus=model_skus,
        model_target_counts=model_target_counts,
        terminal_usage_verified=streaming["terminalUsage"] == "verified",
        forbidden_headers=frozenset(name.lower() for name in forbidden_headers),
    )


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise SharedGatewayManifestError("Shared gateway duplicate JSON key.")
        result[key] = value
    return result


def _load_v21(
    manifest: object, *, api_identity_client_id: str | None, require_api_identity: bool,
    contract_version: str = "2.1.0",
) -> SharedGatewayManifest:
    lane = contract_version == "2.2.0"
    top = _object(
        manifest,
        {
            "contractVersion", "status", "gateway", "auth", "operations", "models",
            "retry", "responses", "streaming", "correlation", "privacy", "bypass",
            "capabilities",
        },
        "2.1 top-level",
    )
    if top["status"] not in ("resolved", "schema-only"):
        raise SharedGatewayManifestError("Shared gateway 2.1 status is invalid.")
    gateway = top["gateway"]
    if not isinstance(gateway, dict):
        raise SharedGatewayManifestError("Shared gateway 2.1 gateway shape is invalid.")
    extras = set(gateway) & {"anthropicBaseUrl", "videoBaseUrl"}
    if lane and extras:
        raise SharedGatewayManifestError(
            "Shared gateway 2.2 lanes carry chat/Responses only; family URLs are not allowed."
        )
    common = _load_common(
        top, api_identity_client_id=api_identity_client_id,
        require_api_identity=require_api_identity, extra_gateway_fields=extras,
        lane_path_prefix=lane,
    )
    for key, deployment in common.model_deployments.items():
        if (
            any(ord(char) < 32 or ord(char) == 127 for char in deployment)
            or common.model_kinds[key] == "alias" and key == deployment.lower()
        ):
            raise SharedGatewayManifestError("Shared gateway 2.1 top-level model binding is invalid.")
    if not _V21_REQUIRED_FORBIDDEN_HEADERS <= common.forbidden_headers:
        raise SharedGatewayManifestError("Shared gateway 2.1 required forbidden headers are missing.")
    base = urlparse(common.base_url)
    for name in extras:
        path = "/anthropic/v1" if name == "anthropicBaseUrl" else "/video/v1"
        value = gateway[name]
        if (
            not isinstance(value, str)
            or re.fullmatch(r"https://[a-z0-9.-]+(?::[0-9]+)?" + path, value) is None
            or urlparse(value).netloc != base.netloc
        ):
            raise SharedGatewayManifestError("Shared gateway 2.1 family URL is invalid.")

    capabilities = _object(
        top["capabilities"], {"claudeMessages", "videoJobs"}, "2.1 capabilities",
    )
    templates = {
        "claudeMessages": {
            "messages": {"method": "POST", "path": "/messages", "stream": "allowed"},
        },
        "videoJobs": {
            "submit": {"method": "POST", "path": "/jobs"},
            "status": {"method": "GET", "path": "/jobs/{id}"},
            "content": {"method": "GET", "path": "/jobs/{id}/content"},
        },
    }
    parsed: dict[str, SharedGatewayCapability] = {}
    for name, template in templates.items():
        family = _object(capabilities[name], {"enabled", "operations", "models"}, name)
        models = family["models"]
        if (
            type(family["enabled"]) is not bool
            or family["operations"] != template
            or not isinstance(models, dict)
            or lane and (family["enabled"] or models)
        ):
            raise SharedGatewayManifestError("Shared gateway 2.1 capability is invalid.")
        paths = {operation["path"] for operation in template.values()}
        for key, model in models.items():
            if not isinstance(key, str) or _MODEL_KEY.fullmatch(key) is None:
                raise SharedGatewayManifestError("Shared gateway 2.1 model key is invalid.")
            item = _object(model, {"kind", "operations", "targets"}, "2.1 model")
            targets = item["targets"]
            operations = item["operations"]
            if (
                item["kind"] not in ("deployment-name", "alias")
                or not isinstance(operations, list)
                or any(not isinstance(path, str) for path in operations)
                or len(operations) != len(paths)
                or set(operations) != paths
                or not isinstance(targets, list)
                or not targets
            ):
                raise SharedGatewayManifestError("Shared gateway 2.1 model is invalid.")
            deployments: set[str] = set()
            seen: list[dict] = []
            for target in targets:
                target = _object(target, {"deployment", "sku", "backend"}, "2.1 target")
                deployment, sku, backend = (
                    target["deployment"], target["sku"], target["backend"]
                )
                if (
                    not isinstance(deployment, str) or not deployment
                    or any(ord(char) < 32 or ord(char) == 127 for char in deployment)
                    or not isinstance(sku, str) or sku not in _MODEL_SKUS
                    or not isinstance(backend, str)
                    or re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", backend) is None
                    or target in seen
                ):
                    raise SharedGatewayManifestError("Shared gateway 2.1 target is invalid.")
                deployments.add(deployment)
                seen.append(target)
            if len(deployments) != 1 or (
                (key == next(iter(deployments)).lower()) != (item["kind"] == "deployment-name")
            ):
                raise SharedGatewayManifestError("Shared gateway 2.1 model binding is invalid.")
        url_field = "anthropicBaseUrl" if name == "claudeMessages" else "videoBaseUrl"
        if family["enabled"] and (
            top["status"] != "resolved" or url_field not in gateway or not models
        ):
            raise SharedGatewayManifestError("Shared gateway 2.1 enabled family is incomplete.")
        parsed[name] = SharedGatewayCapability(
            enabled=family["enabled"], base_url=gateway.get(url_field), models=models,
        )

    hosts = gateway["allowedHosts"]
    audience_host = urlsplit(top["auth"]["audience"]).hostname or ""
    audience_placeholder = audience_host == "example.invalid" or audience_host.endswith(".example.invalid")
    if top["status"] == "schema-only":
        if (
            any(family.enabled for family in parsed.values())
            or any(
                host != "example.invalid" and not host.endswith(".example.invalid") for host in hosts
            )
            or top["auth"]["tenantId"] != "00000000-0000-0000-0000-000000000000"
            or common.caller_client_id != "00000000-0000-0000-0000-000000000000"
            or not audience_placeholder
        ):
            raise SharedGatewayManifestError("Shared gateway schema-only contract must be synthetic and off.")
    elif (
        any(host == "example.invalid" or host.endswith(".example.invalid") for host in hosts)
        or top["auth"]["tenantId"] == "00000000-0000-0000-0000-000000000000"
        or common.caller_client_id == "00000000-0000-0000-0000-000000000000"
        or audience_placeholder
    ):
        raise SharedGatewayManifestError("Shared gateway resolved contract contains placeholders.")
    return replace(
        common, contract_version=contract_version, status=top["status"], capabilities=parsed,
    )
