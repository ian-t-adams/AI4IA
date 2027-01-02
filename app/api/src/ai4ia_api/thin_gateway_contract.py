"""Thin gateway consumer configuration: issued canonical names, not provider targets."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import urlparse
from typing import Literal, TYPE_CHECKING

if TYPE_CHECKING:
    from .catalog import DeploymentOption, ModelCatalog, ModelEntry

from .admin_pending import ADMIN_PENDING
from .images.source import MAX_TOTAL_B64_CHARS, PNG_SIGNATURE, ImageSourceError, inspect_image
from .shared_gateway_contract import (
    _AUDIENCE,
    _MAX_MANIFEST_BYTES,
    SharedGatewayManifestError,
    _guid,
    _object,
    _unique_keys,
)

CLAUDE_MESSAGES_PATH = "/messages"
FOUNDRY_TOOLBOX_MCP_PATH = "/foundry/toolboxes/ai4ia-toolbox/mcp"
CONTENT_UNDERSTANDING_PATH = "/contentunderstanding"
_CLAUDE_PLACEMENTS = {"global", "us-data-zone"}
TRANSCRIPTION_OPERATION_PATH = "/deployments/{deployment}/audio/transcriptions"
TRANSCRIPTION_MAX_BODY_BYTES = 26_214_400
TRANSCRIPTION_MAX_FILE_BYTES = 25_000_000
TRANSCRIPTION_BACKEND_TIMEOUT_SECONDS = 240.0
TRANSCRIPTION_MAX_USAGE_RESPONSE_BYTES = 1_048_576
TRANSCRIPTION_MAX_USAGE_SECONDS = 86_400
# Native nonstreaming Decision on the apps base, issued only per model.
DECISION_OPERATION_PATH = "/deployments/{deployment}/systemone"

# Apps-lane speech contract (gateway workstream C): POST {baseUrl}/audio/speech
# with exactly model, input, voice and an optional response_format. Any other
# field (instructions, speed, stream_format, stream=true) is refused upstream as
# invalid_speech_request, so the app refuses it before egress.
APPS_SPEECH_PATH = "/audio/speech"
APPS_SPEECH_MAX_INPUT_CHARS = 4000
APPS_SPEECH_VOICES = frozenset({
    "alloy", "ash", "ballad", "cedar", "coral", "echo", "fable",
    "marin", "nova", "onyx", "sage", "shimmer", "verse",
})
APPS_SPEECH_FORMATS = frozenset({"aac", "flac", "mp3", "opus", "wav"})


class AppsSpeechRequestError(ValueError):
    """A speech request outside the apps-lane allowlist; never sent."""


def apps_speech_body(
    *, model: str, text: str, voice: str, response_format: str | None,
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    """The exact apps-lane speech wire body, or ``AppsSpeechRequestError``."""
    extra = dict(extra or {})
    if extra.pop("stream", False) is not False or extra:
        raise AppsSpeechRequestError("Speech supports only input, voice and response_format.")
    if not isinstance(text, str) or not text.strip() or len(text) > APPS_SPEECH_MAX_INPUT_CHARS:
        raise AppsSpeechRequestError("Speech input must be nonblank and at most 4000 characters.")
    if voice not in APPS_SPEECH_VOICES:
        raise AppsSpeechRequestError("Unsupported speech voice.")
    body: dict[str, object] = {"model": model, "input": text, "voice": voice}
    if response_format is not None:
        if response_format not in APPS_SPEECH_FORMATS:
            raise AppsSpeechRequestError("Unsupported speech response format.")
        body["response_format"] = response_format
    return body


# Apps-lane FLUX.2 generation: the gateway translates an OpenAI-shaped
# ``/images/generations`` body and owns every provider field (safety, output
# format, dimensions). The app sends only model, prompt, n=1 and an optional size.
APPS_FLUX_SIZES = frozenset({"1024x1024", "1024x1536", "1536x1024"})


class AppsFluxImageError(ValueError):
    """A FLUX request or response outside the apps-lane contract."""

    def __init__(self, message: str, reason: Literal[
        "invalid_request", "error_envelope", "invalid_data", "empty_data", "multiple_images",
        "invalid_item", "url_only", "missing_inline", "oversize", "invalid_base64", "not_png", "invalid_png",
    ] = "invalid_request") -> None:
        super().__init__(message)
        self.reason = reason


def apps_flux_image_body(
    *, model: str, prompt: str, n: int, size: str | None,
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    """The exact apps-lane FLUX wire body, or ``AppsFluxImageError`` (never sent)."""
    if extra:
        raise AppsFluxImageError("FLUX generation accepts only prompt and size.")
    if n != 1:
        raise AppsFluxImageError("FLUX generation supports exactly one image per request.")
    if not isinstance(prompt, str) or not prompt.strip():
        raise AppsFluxImageError("FLUX generation requires a nonblank prompt.")
    body: dict[str, object] = {"model": model, "prompt": prompt, "n": 1}
    if size is not None:
        if size not in APPS_FLUX_SIZES:
            raise AppsFluxImageError("Unsupported FLUX image size.")
        body["size"] = size
    return body


def parse_apps_flux_image(result: object) -> str:
    """Return the single PNG ``b64_json`` payload, or ``AppsFluxImageError``.

    URLs are never fetched: a URL-only, empty, multi-item or non-PNG response
    fails closed.
    """
    import base64
    import binascii

    data = result.get("data") if isinstance(result, dict) else None
    shape_error = "FLUX generation must return exactly one image."
    if not isinstance(data, list):
        if isinstance(result, dict) and "error" in result:
            raise AppsFluxImageError(shape_error, "error_envelope")
        raise AppsFluxImageError(shape_error, "invalid_data")
    if len(data) != 1:
        raise AppsFluxImageError(shape_error, "multiple_images" if data else "empty_data")
    if not isinstance(data[0], dict):
        raise AppsFluxImageError(shape_error, "invalid_item")
    payload = data[0].get("b64_json")
    if not isinstance(payload, str) or not payload:
        raise AppsFluxImageError(
            "FLUX generation returned no inline image.", "url_only" if "url" in data[0] else "missing_inline",
        )
    if len(payload) > MAX_TOTAL_B64_CHARS:
        raise AppsFluxImageError("Generated image was unexpectedly large.", "oversize")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        raise AppsFluxImageError("FLUX generation returned an invalid image payload.", "invalid_base64") from None
    if not raw.startswith(PNG_SIGNATURE):
        raise AppsFluxImageError("FLUX generation returned a non-PNG image.", "not_png")
    try:
        inspect_image(raw)
    except ImageSourceError:
        raise AppsFluxImageError("FLUX generation returned a malformed PNG.", "invalid_png") from None
    return payload


@dataclass(frozen=True)
class ClaudeMessagesBinding:
    model: str
    placement: str
    qualified: bool
    # Issued but awaiting live proof: callable only by verified admins.
    pending: bool = False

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
    foundry_toolbox_mcp_path: str | None = None
    content_understanding_path: str | None = None
    # Catalog ids of mapped chat/Responses and Decision models awaiting live proof.
    admin_pending: frozenset[str] = frozenset()

    @property
    def admin_pending_deployments(self) -> frozenset[str]:
        """Issued names and Claude placements that only verified admins may reach."""
        return frozenset(
            {self.models[key] for key in self.admin_pending}
            | {binding.option_name for binding in self.claude_messages if binding.pending}
        )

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
            if not (binding.qualified or binding.pending or allow_unqualified):
                continue
            # The bridge issues a processing placement, not a region/deployment name.
            option = DeploymentOption(
                deploymentName=binding.option_name, region="gateway", sku="gateway",
                dataZone="US" if binding.placement == "us-data-zone" else None,
                adminPending=binding.pending,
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


def thin_gateway_operation(entry: ModelEntry) -> str | None:
    if entry.category == "transcription" and entry.format == "OpenAI" and entry.api == "chat":
        return TRANSCRIPTION_OPERATION_PATH
    if entry.category == "document-ocr" and entry.api == "mistral_ocr":
        return "/deployments/{deployment}/document/ocr"
    if entry.category == "embedding":
        return "/embeddings"
    if entry.category == "tts" and entry.api == "chat":
        return APPS_SPEECH_PATH
    if entry.category == "decision" and entry.api == "decision" and entry.format == "Microsoft":
        return DECISION_OPERATION_PATH
    if entry.category == "image":
        return {
            "chat": "/images/generations", "bfl": "/images/generations",
            "mai": "/mai/images/generations",
        }.get(entry.api)
    if entry.conversational:
        return {
            "chat": "/chat/completions", "responses": "/responses",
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
            if type(qualified) is not bool and qualified != ADMIN_PENDING:
                raise SharedGatewayManifestError(
                    "Apps Claude Messages qualification must be Boolean or admin-pending."
                )
            bindings.append(ClaudeMessagesBinding(
                model, placement, qualified is True, pending=qualified == ADMIN_PENDING,
            ))
    return tuple(bindings)


def _admin_pending(
    value: object, models: dict[str, str], operations: dict[str, frozenset[str]] | None,
) -> frozenset[str]:
    """Only mapped chat/Responses or exclusively bound Decision models can be pending."""
    if (
        not isinstance(value, list) or not 1 <= len(value) <= 128
        or any(not isinstance(key, str) or key not in models for key in value)
        or len(set(value)) != len(value)
        or operations is None
        or any(
            not operations[key] <= {"/chat/completions", "/responses"}
            and operations[key] != {DECISION_OPERATION_PATH}
            for key in value
        )
    ):
        raise SharedGatewayManifestError(
            "Apps admin-pending list must name unique, mapped chat, Responses or Decision models."
        )
    return frozenset(value)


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
        value, required | ({"modelOperations", "claudeMessages", "foundryToolboxMcpPath", "contentUnderstandingPath",
                            "adminPending"}
                           & value.keys()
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
            "/deployments/{deployment}/document/ocr", APPS_SPEECH_PATH, DECISION_OPERATION_PATH,
        } | ({TRANSCRIPTION_OPERATION_PATH} if allow_transcription else set())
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
            TRANSCRIPTION_OPERATION_PATH in paths and len(paths) != 1
            for paths in parsed_operations.values()
        ):
            raise SharedGatewayManifestError(
                "Thin gateway transcription requires an exclusive operation binding."
            )
        if any(
            DECISION_OPERATION_PATH in paths and len(paths) != 1
            for paths in parsed_operations.values()
        ):
            raise SharedGatewayManifestError(
                "Thin gateway Decision requires an exclusive operation binding."
            )
    elif allow_transcription:
        raise SharedGatewayManifestError(
            "Thin gateway transcription requires an explicit per-model operation allowlist."
        )
    claude_messages = (
        _claude_messages(value["claudeMessages"], set(models) | set(models.values()))
        if "claudeMessages" in value else ()
    )
    toolbox_path = value.get("foundryToolboxMcpPath")
    if "foundryToolboxMcpPath" in value and toolbox_path != FOUNDRY_TOOLBOX_MCP_PATH:
        raise SharedGatewayManifestError("Apps gateway requires the exact AI4IA Foundry toolbox MCP path.")
    cu_path = value.get("contentUnderstandingPath")
    if "contentUnderstandingPath" in value and cu_path != CONTENT_UNDERSTANDING_PATH:
        raise SharedGatewayManifestError("Apps gateway requires the exact Content Understanding path.")
    admin_pending = (
        _admin_pending(value["adminPending"], models, parsed_operations)
        if "adminPending" in value else frozenset()
    )
    return ThinGatewayManifest(
        base, caller, value["scope"], dict(models), parsed_operations, claude_messages, toolbox_path,
        cu_path, admin_pending,
    )
