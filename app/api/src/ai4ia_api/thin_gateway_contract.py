"""Thin gateway consumer configuration: issued canonical names, not provider targets."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import urlparse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .catalog import DeploymentOption, ModelCatalog, ModelEntry

from .shared_gateway_contract import (
    _AUDIENCE,
    _MAX_MANIFEST_BYTES,
    SharedGatewayManifestError,
    _guid,
    _object,
    _unique_keys,
)

CLAUDE_MESSAGES_PATH = "/messages"
_CLAUDE_PLACEMENTS = {"global", "us-data-zone"}


@dataclass(frozen=True)
class ClaudeMessagesBinding:
    model: str
    placement: str
    qualified: bool

    @property
    def option_name(self) -> str:
        return f"{self.model}--{self.placement}"

    def matches(self, option: DeploymentOption) -> bool:
        if self.placement == "global":
            return option.sku == "GlobalStandard"
        return (
            self.placement == "us-data-zone"
            and option.sku == "DataZoneStandard" and option.residency == "us"
        )


@dataclass(frozen=True)
class ThinGatewayManifest:
    base_url: str
    caller_client_id: str
    scope: str
    models: dict[str, str]
    model_operations: dict[str, frozenset[str]] | None = None
    claude_messages: tuple[ClaudeMessagesBinding, ...] = ()

    def claude_models(
        self, catalog: ModelCatalog, *, allow_unqualified: bool, max_tokens: int,
    ) -> list[ModelEntry]:
        from .catalog import DeploymentOption

        entries: dict[str, ModelEntry] = {}
        for binding in self.claude_messages:
            entry = catalog.get(binding.model)
            source = [
                option for option in entry.options if binding.matches(option)
            ] if entry is not None else []
            if (
                entry is None or not entry.runtimeEnabled or not entry.conversational
                or entry.api != "anthropic" or entry.deploymentTarget != "external-claude"
                or len(source) != 1
            ):
                raise SharedGatewayManifestError(
                    "Apps Claude Messages grant does not match an enabled catalog model and placement."
                )
            if not (binding.qualified or allow_unqualified):
                continue
            # The bridge issues a processing placement, not a region/deployment name.
            option = DeploymentOption(
                deploymentName=binding.option_name, region="gateway", sku="gateway",
                dataZone="US" if binding.placement == "us-data-zone" else None,
            )
            previous = entries.get(entry.id)
            cap = min(max_tokens, entry.maxOutputTokens or max_tokens)
            entries[entry.id] = entry.model_copy(update={
                "options": [*(previous.options if previous is not None else []), option],
                "maxOutputTokens": cap,
                "defaultMaxOutputTokens": (
                    min(entry.defaultMaxOutputTokens, cap) if entry.defaultMaxOutputTokens else None
                ),
            })
        return list(entries.values())


# Draft gateway audio contract (planetexpress-gateway b9c026d1). The deployment is
# fixed in the path, so only the exact ``whisper`` key/canonical name may use it,
# and only when AI4IA_APPS_GATEWAY_TRANSCRIPTION_ENABLED admits it.
WHISPER_TRANSCRIPTION_KEY = "whisper"
WHISPER_TRANSCRIPTION_PATH = "/deployments/whisper/audio/transcriptions"
TRANSCRIPTION_MAX_FILE_BYTES = 25_000_000
TRANSCRIPTION_MAX_BODY_BYTES = 25_016_384


def thin_gateway_operation(entry: ModelEntry) -> str | None:
    if entry.category == "transcription" and entry.id == WHISPER_TRANSCRIPTION_KEY:
        return WHISPER_TRANSCRIPTION_PATH
    if entry.category == "document-ocr" and entry.api == "mistral_ocr":
        return "/deployments/{deployment}/document/ocr"
    if entry.category == "embedding":
        return "/embeddings"
    if entry.category == "tts" and entry.api == "chat":
        return "/audio/speech"
    if entry.category == "image":
        return {
            "chat": "/images/generations", "bfl": "/images/generations",
            "mai": "/mai/images/generations",
        }.get(entry.api)
    if entry.conversational:
        return {
            "chat": "/chat/completions", "responses": "/responses",
            "mai": "/mai/chat/completions",
            "anthropic": CLAUDE_MESSAGES_PATH,
        }.get(entry.api)
    return None


def _claude_messages(value: object, reserved_names: set[str]) -> tuple[ClaudeMessagesBinding, ...]:
    if not isinstance(value, dict) or not 1 <= len(value) <= 128:
        raise SharedGatewayManifestError("Apps Claude Messages model allowlist is invalid.")
    bindings = []
    for model, placements in value.items():
        if (
            not isinstance(model, str) or len(model) > 96
            or re.fullmatch(r"claude-[a-z0-9]+(?:-[a-z0-9]+)*", model) is None
            or model in reserved_names
            or not isinstance(placements, dict) or not placements
            or not placements.keys() <= _CLAUDE_PLACEMENTS
        ):
            raise SharedGatewayManifestError("Apps Claude Messages model or placement is invalid.")
        for placement, qualified in placements.items():
            if type(qualified) is not bool:
                raise SharedGatewayManifestError("Apps Claude Messages qualification must be Boolean.")
            bindings.append(ClaudeMessagesBinding(model, placement, qualified))
    return tuple(bindings)


def load_thin_gateway_manifest(
    raw: str | None, *, api_identity_client_id: str | None, require_api_identity: bool = True,
    allow_transcription: bool = False,
) -> ThinGatewayManifest:
    """Read issued consumer configuration, never provider targets or SKU bindings."""
    if not raw or len(raw.encode("utf-8")) > _MAX_MANIFEST_BYTES:
        raise SharedGatewayManifestError("Thin gateway configuration is missing or oversized.")
    try:
        value = json.loads(raw, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as exc:
        raise SharedGatewayManifestError("Thin gateway configuration is invalid JSON.") from exc
    required = {"baseUrl", "audience", "scope", "callerClientId", "models"}
    value = _object(
        value, required | ({"modelOperations", "claudeMessages"} & value.keys()
                           if isinstance(value, dict) else set()),
        "thin gateway",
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
    operations = value.get("modelOperations")
    parsed_operations = None
    if "modelOperations" in value:
        allowed = {
            "/chat/completions", "/responses", "/embeddings",
            "/images/generations", "/mai/images/generations",
            "/mai/chat/completions",
            "/audio/speech",
            "/deployments/{deployment}/document/ocr",
        } | ({WHISPER_TRANSCRIPTION_PATH} if allow_transcription else set())
        if (
            not isinstance(operations, dict) or set(operations) != set(models)
            or any(
                not isinstance(paths, list) or not paths
                or any(not isinstance(path, str) or path not in allowed for path in paths)
                or len(set(paths)) != len(paths)
                for paths in operations.values()
            )
        ):
            raise SharedGatewayManifestError("Thin gateway model operation allowlist is invalid.")
        parsed_operations = {key: frozenset(paths) for key, paths in operations.items()}
        if any(
            WHISPER_TRANSCRIPTION_PATH in paths and (
                key != WHISPER_TRANSCRIPTION_KEY or models[key] != WHISPER_TRANSCRIPTION_KEY
                or len(paths) != 1
            )
            for key, paths in parsed_operations.items()
        ):
            raise SharedGatewayManifestError(
                "Thin gateway transcription is fixed to the exact whisper deployment path."
            )
    elif allow_transcription:
        raise SharedGatewayManifestError(
            "Thin gateway transcription requires an explicit per-model operation allowlist."
        )
    claude_messages = (
        _claude_messages(value["claudeMessages"], set(models) | set(models.values()))
        if "claudeMessages" in value else ()
    )
    return ThinGatewayManifest(base, caller, value["scope"], dict(models), parsed_operations, claude_messages)
