"""HTTP client that sends chat completions through the model gateway.

Request shaping is explicit (``provider_style``) so we never confuse the
Azure/Foundry-native shape (deployment in path + ``api-version`` query) with the
OpenAI-compatible shape (``model`` in body). URL construction is pure and
unit-tested; the exact APIM/proxy/Foundry path prefix is parameterized so it can
be fixed at integration time without code changes.
"""
from __future__ import annotations

import base64
import asyncio
import hashlib
import json
import math
import re
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, aclosing, asynccontextmanager, nullcontext
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, Literal, TYPE_CHECKING
from urllib.parse import quote

import httpx

from .response_metadata import (
    gateway_dispatch_started, gateway_response_received, log_claude_gateway_response,
    log_image_gateway_response, log_mistral_ocr_gateway_response,
)
from ..config import (
    SHARED_GATEWAY_SCOPES,
    GatewayAuthMode,
    GatewayProviderStyle,
    Settings,
)
from ..decisions import (
    MAX_RESPONSE_BYTES, DecisionExecution, DecisionRequest, decision_body, decision_usage,
    gateway_refusal, gateway_request_id, read_json, validate_answers,
)
from ..chat_timing import current_chat_timing
from ..genai_telemetry import ModelSpan, ModelTelemetry
from ..model_evidence import CapturedModelCall, begin_model_call
from ..request_constraints import (
    constrain_tool_parameters, contains_tool_output, fresh_session_required, tools_allowed,
)
from ..http_retry import parse_retry_after
from ..hard_quota.coverage import AttemptEnvelope
from ..hard_quota.dispatch import DispatchLease, admitted_dispatch, current_dispatch_owner
from ..hard_quota.models import QuotaError, Surface
from ..model_traits import (
    is_anthropic_messages_deployment,
    is_reasoning_deployment,
    supports_sampling,
)
from ..admin_pending import admin_pending_admitted
from ..safety import MessageSafety, parse_safety
from ..usage.native import capture_usage
from .anthropic import (
    ANTHROPIC_API,
    ANTHROPIC_VERSION,
    MAX_TOKENS_STOP,
    AnthropicStreamState,
    anthropic_json_to_chat,
    build_anthropic_payload,
    parse_anthropic_event,
    require_text_only,
)
from .priority import PRIORITY_HEADER, get_request_priority
from .attempts import (
    GatewayCapabilityVerifier, bounded_http_client, no_replay_selected, prepare_attempt,
    versioned_target,
)
from ..shared_gateway_contract import SharedGatewayManifest, load_shared_gateway_manifest
from ..thin_gateway_contract import (
    APPS_SPEECH_PATH, CLAUDE_MESSAGES_PATH, DECISION_OPERATION_PATH, AppsFluxImageError,
    AppsSpeechRequestError, ClaudeMessagesBinding, ThinGatewayManifest, apps_flux_image_body, apps_speech_body,
    thin_gateway_operation,
    TRANSCRIPTION_BACKEND_TIMEOUT_SECONDS, TRANSCRIPTION_MAX_BODY_BYTES, TRANSCRIPTION_MAX_FILE_BYTES,
    TRANSCRIPTION_MAX_USAGE_RESPONSE_BYTES, TRANSCRIPTION_MAX_USAGE_SECONDS,
    TRANSCRIPTION_OPERATION_PATH,
)

if TYPE_CHECKING:
    from ..catalog import ModelCatalog, ModelEntry

# Azure OpenAI reasoning models (the GPT-5 family and the o-series) reject the
# classic Chat Completions sampling/limit parameters. The predicate lives in
# ``model_traits`` because the catalog serializes the same answer to the web app;
# a second copy here would drift and the UI would start offering controls this
# module strips. See that module for the full rationale.
_is_reasoning_deployment = is_reasoning_deployment

# Sampling parameters the Chat Completions API rejects for reasoning models.
_REASONING_UNSUPPORTED_PARAMS = (
    "temperature",
    "top_p",
    "presence_penalty",
    "frequency_penalty",
    "logprobs",
    "top_logprobs",
    "logit_bias",
)


# Request-body fields the gateway always builds itself. A caller-supplied value
# for any of these would replace the server's history, routing, prompt authority
# or retention posture, so they are stripped from ``params`` before the server
# value is written -- and the server value is written LAST, so ordering can never
# silently reintroduce the override.
#
# ``tools``/``tool_choice``/``parallel_tool_calls`` are deliberately NOT here:
# the agent runtime legitimately supplies a per-iteration tool schema through
# ``params`` (agents/runtime.py), and it already strips those same keys from
# *caller* params before doing so. External callers cannot reach these at all
# because the chat router validates ``params`` against a strict allowlist
# (routers/chat.py::ChatParams).
_SERVER_OWNED_BODY_KEYS = (
    "messages",
    "model",
    "input",
    "instructions",
    "include",
    "previous_response_id",
    "store",
    "stream",
    "stream_options",
)

_CHAT_PILOT_MAX_OUTPUT_TOKENS = 1024
_CHAT_PILOT_REQUIRED_OUTPUT_TOKENS = 256
_CHAT_PILOT_OUTPUT_TOKEN_FIELDS = ("max_tokens", "max_completion_tokens", "max_output_tokens")
_CLAUDE_MESSAGES_TIMEOUT = httpx.Timeout(150.0, read=240.0)
_CLAUDE_UNKNOWN_OUTCOME = "the outcome is unknown and the request may have been billed."
_CLAUDE_MESSAGES_ERRORS = {
    400: "Claude Messages rejected this request or requires an explicit placement.",
    403: "Claude Messages is not authorized for this model and placement.",
    408: f"Claude Messages timed out; {_CLAUDE_UNKNOWN_OUTCOME}",
    411: "Claude Messages rejected the request framing.",
    413: "Claude Messages request exceeds the gateway size limit.",
    415: "Claude Messages rejected the request format.",
    504: f"Claude Messages timed out; {_CLAUDE_UNKNOWN_OUTCOME}",
}
_CLAUDE_DENIALS: dict[tuple[int, str | None], str] = {
    (400, "explicit_placement_required"): "Claude Messages requires an explicit model placement.",
    (403, "model_placement_not_granted"): "This Claude model and placement are not available.",
    (403, "bridge_caller_or_operation_not_authorized"): "Claude Messages is not authorized for this application.",
    (403, "quota_exceeded"): "The Claude Messages gateway quota has been exhausted.",
    (503, "claude_bridge_disabled"): "Claude Messages is disabled at the gateway.",
}


class _JsonObjectPairs(list[tuple[str, Any]]):
    def __init__(self, pairs: list[tuple[str, Any]]) -> None:
        super().__init__(
            (key, value) for key, value in pairs
            if key in _CHAT_PILOT_OUTPUT_TOKEN_FIELDS
        )


def _require_chat_pilot_output_tokens(
    payload: Any, *, expected_field: str | None = None,
) -> None:
    """Require one integer 256-token field in the final pilot request body."""
    if isinstance(payload, (str, bytes, bytearray)):
        try:
            payload = json.loads(payload, object_pairs_hook=_JsonObjectPairs)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise ModelGatewayError(
                400, "Isolated chat-pilot requests require exactly 256 output tokens.",
                shared_gateway=True,
            ) from exc

    if isinstance(payload, _JsonObjectPairs):
        fields = [
            (key, value) for key, value in payload
            if key in _CHAT_PILOT_OUTPUT_TOKEN_FIELDS
        ]
    elif isinstance(payload, dict):
        fields = [
            (key, payload[key]) for key in _CHAT_PILOT_OUTPUT_TOKEN_FIELDS if key in payload
        ]
    else:
        fields = []

    if (
        len(fields) != 1
        or fields[0][0] == "max_output_tokens"
        or (expected_field is not None and fields[0][0] != expected_field)
        or type(fields[0][1]) is not int
        or fields[0][1] != _CHAT_PILOT_REQUIRED_OUTPUT_TOKENS
    ):
        raise ModelGatewayError(
            400, "Isolated chat-pilot requests require exactly 256 output tokens.",
            shared_gateway=True,
        )


def _without_server_owned(params: dict[str, Any] | None) -> dict[str, Any]:
    """Copy ``params`` without any field the gateway owns (see above)."""
    out = constrain_tool_parameters(params)
    for key in _SERVER_OWNED_BODY_KEYS:
        out.pop(key, None)
    return out


def _normalize_params_for_deployment(
    body: dict[str, Any], deployment: str, profile: ModelEntry | None = None,
) -> None:
    """In place: adapt chat params to a reasoning model's constraints.

    Translates ``max_tokens`` -> ``max_completion_tokens`` (preserving any
    caller-supplied ``max_completion_tokens``) and strips the sampling
    parameters that reasoning models reject. No-op for non-reasoning models, so
    gpt-4.1/4o and non-OpenAI deployments (e.g. DeepSeek) keep ``max_tokens``.
    """
    sampling = profile.allows_sampling(body) if profile is not None else supports_sampling(deployment)
    if not sampling:
        for key in _REASONING_UNSUPPORTED_PARAMS:
            body.pop(key, None)
    token_field = profile.maxTokensParameter if profile is not None else None
    if token_field == "max_completion_tokens" or (
        token_field is None and _is_reasoning_deployment(deployment)
    ):
        if "max_tokens" in body:
            value = body.pop("max_tokens")
            if value is not None:
                body.setdefault("max_completion_tokens", value)


def _cap_chat_pilot_output_tokens(
    body: dict[str, Any], profile: ModelEntry | None,
) -> None:
    token_fields = [
        key for key in ("max_tokens", "max_completion_tokens") if key in body
    ]
    if not token_fields:
        token_fields = [
            profile.maxTokensParameter
            if profile is not None and profile.maxTokensParameter is not None
            else "max_tokens"
        ]
        body[token_fields[0]] = _CHAT_PILOT_MAX_OUTPUT_TOKENS
    for key in token_fields:
        value = body[key]
        if type(value) is not int or value < 1:
            raise ValueError("Chat-pilot output maximum must be a positive integer.")
        body[key] = min(value, _CHAT_PILOT_MAX_OUTPUT_TOKENS)


# --- Responses API -------------------------------------------------------
#
# Azure exposes a *separate* surface, the Responses API, for a handful of
# flagship reasoning models that 400 on chat/completions. It is reached at
# ``{base}/responses`` with the deployment name carried as ``model`` IN THE BODY
# (deployment-in-path returns 404 — the opposite of chat completions). The
# request/response schema also differs (``input``/``instructions`` in, an
# ``output`` array + ``input_tokens``/``output_tokens`` usage out), so the
# gateway translates both directions to keep the rest of the app speaking the
# single chat-completions shape.
_RESPONSES_PATH = "/responses"
RESPONSES_OUTPUT_ITEMS_KEY = "_responses_output_items"
RESPONSES_MIN_OUTPUT_TOKENS = 16

# Reasoning models spend hidden "reasoning tokens" out of the same output budget
# as the visible answer, so a small ``max_output_tokens`` yields an EMPTY message
# with status ``incomplete``. This ordinary-chat floor is an application default,
# not the provider minimum or permission to increase a reviewed limit.
_RESPONSES_DEFAULT_FLOOR = 16_384


def _messages_to_responses_input(
    messages: Sequence[dict[str, Any]],
) -> tuple[str | None, list[dict[str, Any]]]:
    """Translate the internal chat/tool transcript to Responses input items.

    Every ``system`` message is concatenated (order-preserving) into the single
    Responses ``instructions`` field. Plain user/assistant turns remain messages;
    chat-style assistant ``tool_calls`` become flat ``function_call`` items and
    ``role:tool`` results become ``function_call_output`` items.

    During a live Responses tool loop, the runtime also carries the provider's
    original output items under :data:`RESPONSES_OUTPUT_ITEMS_KEY`. Replaying that
    array verbatim preserves item ordering and encrypted reasoning while
    ``store=false``; the chat-shaped fields exist only for the shared governance
    loop and are not duplicated into the provider request.
    """
    system_parts: list[str] = []
    items: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        content = m.get("content", "")
        if role == "system":
            if content:
                system_parts.append(content)
            continue

        provider_items = m.get(RESPONSES_OUTPUT_ITEMS_KEY)
        if isinstance(provider_items, list):
            items.extend(dict(item) for item in provider_items if isinstance(item, dict))
            continue

        if role == "tool":
            call_id = m.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id:
                continue
            output = content if isinstance(content, str) else json.dumps(content, default=str)
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": output,
                }
            )
            continue

        tool_calls = m.get("tool_calls")
        if role == "assistant" and isinstance(tool_calls, list):
            if content:
                items.append({"role": "assistant", "content": content})
            for call in tool_calls:
                if not isinstance(call, dict):
                    continue
                function = call.get("function")
                call_id = call.get("id")
                if (
                    not isinstance(function, dict)
                    or not isinstance(call_id, str)
                    or not call_id
                ):
                    continue
                name = function.get("name")
                arguments = function.get("arguments")
                if not isinstance(name, str) or not name:
                    continue
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call_id,
                        "name": name,
                        "arguments": arguments if isinstance(arguments, str) else "{}",
                    }
                )
            continue

        if role in {"user", "assistant"}:
            items.append({"role": role, "content": content})
    instructions = "\n\n".join(system_parts) if system_parts else None
    return instructions, items


def _flatten_responses_tools(tools: Any) -> Any:
    """Convert nested Chat Completions function tools to Responses' flat shape."""
    if not isinstance(tools, list):
        return tools
    flattened: list[Any] = []
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("type") != "function":
            flattened.append(tool)
            continue
        function = tool.get("function")
        if isinstance(function, dict):
            flattened_function = dict(function)
            flattened_function["type"] = "function"
            flattened.append(flattened_function)
        else:
            # Already-flat Responses tools pass through unchanged.
            flattened.append(dict(tool))
    return flattened


def _normalize_params_for_responses(
    params: dict[str, Any] | None, *, sampling_allowed: bool = False,
    preserve_output_limit: bool = False,
) -> dict[str, Any]:
    """Map chat-completions params onto a Responses request body.

    - ``max_output_tokens``/``max_completion_tokens``/``max_tokens`` ->
      ``max_output_tokens`` (ordinary turns get a floor to allow for reasoning).
    - ``reasoning_effort`` -> ``reasoning: {effort}``.
    - drops the sampling params reasoning models reject and the chat-only
      ``stream``/``stream_options`` keys (``stream`` is set by the builder).
    """
    out: dict[str, Any] = dict(params or {})
    if no_replay_selected() and any(
        type(out[name]) is not int or out[name] <= 0
        for name in ("max_output_tokens", "max_completion_tokens", "max_tokens")
        if name in out
    ):
        raise QuotaError("Bounded Responses requires a positive integer output maximum.")
    max_out = out.pop("max_output_tokens", None)
    for key in ("max_completion_tokens", "max_tokens"):
        value = out.pop(key, None)
        if max_out is None:
            max_out = value
    if preserve_output_limit and (type(max_out) is not int or max_out < RESPONSES_MIN_OUTPUT_TOKENS):
        raise ValueError("Missing or unsupported reviewed Responses output limit.")
    if (
        type(max_out) is int and max_out > 0
        and (preserve_output_limit or fresh_session_required() or no_replay_selected())
    ):
        out["max_output_tokens"] = max_out
    else:
        try:
            out["max_output_tokens"] = max(int(max_out), _RESPONSES_DEFAULT_FLOOR)
        except (TypeError, ValueError):
            out["max_output_tokens"] = _RESPONSES_DEFAULT_FLOOR

    effort = out.pop("reasoning_effort", None)
    if effort:
        out["reasoning"] = {"effort": effort}

    response_format = out.pop("response_format", None)
    if isinstance(response_format, dict):
        if (
            response_format.get("type") == "json_schema"
            and isinstance(response_format.get("json_schema"), dict)
        ):
            response_schema = dict(response_format["json_schema"])
            response_schema["type"] = "json_schema"
            out["text"] = {"format": response_schema}
        else:
            out["text"] = {"format": dict(response_format)}

    if "tools" in out:
        out["tools"] = _flatten_responses_tools(out["tools"])

    for key in _REASONING_UNSUPPORTED_PARAMS:
        if not sampling_allowed or key not in ("temperature", "top_p"):
            out.pop(key, None)
    out.pop("stream", None)
    out.pop("stream_options", None)
    return out


def _responses_text(obj: dict[str, Any]) -> str:
    """Concatenate visible output text and refusal fragments."""
    parts: list[str] = []
    for item in obj.get("output") or []:
        if item.get("type") != "message":
            continue
        for block in item.get("content") or []:
            if block.get("type") == "output_text" and block.get("text"):
                parts.append(block["text"])
            elif block.get("type") == "refusal" and block.get("refusal"):
                parts.append(block["refusal"])
    return "".join(parts)


def _responses_usage_to_chat(usage: dict[str, Any] | None) -> dict[str, Any] | None:
    """Translate Responses usage -> chat-completions usage keys so the existing
    ``TokenUsage.parse`` meters Responses turns unchanged. Native numeric
    evidence keeps its original paths separately from this compatibility shape."""
    if not isinstance(usage, dict):
        return capture_usage(usage, api="responses")
    mapped: dict[str, Any] = {
        "prompt_tokens": usage.get("input_tokens"),
        "completion_tokens": usage.get("output_tokens"),
        "total_tokens": usage.get("total_tokens"),
    }
    details = usage.get("output_tokens_details")
    if isinstance(details, dict) and details.get("reasoning_tokens") is not None:
        mapped["completion_tokens_details"] = {
            "reasoning_tokens": details["reasoning_tokens"]
        }
    return capture_usage(usage, api="responses", mapped=mapped)


def _responses_json_to_chat(obj: dict[str, Any]) -> dict[str, Any]:
    """Translate a non-streamed Responses body into a chat-completions shape the
    router/metering already understand. ``status`` is preserved (``incomplete``
    means the answer was truncated but the tokens were still spent + billable)."""
    output_items = [
        dict(item) for item in obj.get("output") or [] if isinstance(item, dict)
    ]
    tool_calls: list[dict[str, Any]] = []
    for item in output_items:
        if item.get("type") != "function_call":
            continue
        call_id = item.get("call_id")
        name = item.get("name")
        if not isinstance(call_id, str) or not call_id or not isinstance(name, str) or not name:
            continue
        arguments = item.get("arguments")
        tool_calls.append(
            {
                # The shared runtime keys tool results by Chat Completions' ``id``.
                # Responses requires that same value as ``function_call_output.call_id``.
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": arguments if isinstance(arguments, str) else "{}",
                },
            }
        )

    message: dict[str, Any] = {
        "role": "assistant",
        "content": _responses_text(obj) or None,
    }
    if tool_calls:
        message["tool_calls"] = tool_calls
    result: dict[str, Any] = {
        "choices": [{"message": message}],
        "_responses_status": obj.get("status"),
    }
    if obj.get("status") == "incomplete" and obj.get("incomplete_details") is not None:
        result["_responses_incomplete_reason"] = str(obj["incomplete_details"])[:200]
    if tool_calls:
        # Turn-local continuation state. The runtime replays it to Responses but
        # strips it from receipts and never persists it in the assistant message.
        result[RESPONSES_OUTPUT_ITEMS_KEY] = output_items
    usage = _responses_usage_to_chat(obj.get("usage"))
    if usage is not None:
        result["usage"] = usage
    if isinstance(obj.get("content_filters"), list):
        # Foundry's Responses extension uses a top-level content_filters array.
        # Keep it on the translated body so the shared safety normalizer sees the
        # same evidence as a direct Responses caller.
        result["content_filters"] = obj["content_filters"]
    return result


_REQUEST_FAILED = "Model gateway request failed."
_SHARED_UNKNOWN_OUTCOME = "Shared gateway request failed or timed out; outcome may be unknown."
_STREAM_FAILED = "Model stream failed."
BFL_API = "bfl"
TOOL_CALLING_APIS = frozenset({"chat", "responses"})
_KNOWN_APIS = TOOL_CALLING_APIS | frozenset({ANTHROPIC_API})


def _resolved_api(api: str, deployment: str) -> str:
    """Resolve the provider protocol, retaining a safe agent-runtime fallback.

    Chat routers pass ``ModelEntry.api`` explicitly. Agent/workflow internals
    historically carry only the resolved deployment name, so Claude names are
    also recognized here; without this fallback an agent could select Claude in
    the UI and then send its turn to the wrong provider surface.
    """
    resolved = (
        ANTHROPIC_API
        if api == "chat" and is_anthropic_messages_deployment(deployment)
        else api
    )
    if resolved not in _KNOWN_APIS:
        raise ValueError(f"unsupported model API: {resolved}")
    return resolved


class ModelGatewayError(Exception):
    def __init__(
        self, status_code: int, detail: str, *, retry_after_seconds: int | None = None,
        shared_gateway: bool = False, provider_responded: bool = False,
        gateway_error_source: Literal["s7p", "apim"] | None = None,
    ) -> None:
        super().__init__(f"gateway error {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail
        self.retry_after_seconds = retry_after_seconds
        self.shared_gateway = shared_gateway
        self.gateway_error_source = gateway_error_source
        # True only when an actual provider HTTP response was received; a
        # pre-dispatch or transport (unknown-outcome) failure leaves it False.
        self.provider_responded = provider_responded

    @property
    def shared_throttling_message(self) -> str | None:
        if not self.shared_gateway or self.status_code != 429:
            return None
        if self.retry_after_seconds is not None:
            return f"Model gateway throttled this request. Try again in {self.retry_after_seconds} seconds."
        return "Model gateway throttled this request. Try again later."


class TranscriptionGatewayError(ModelGatewayError):
    """Fixed user-safe messages; gateway response bodies are never surfaced."""

    def __init__(
        self, status: int, *, reason: str | None = None, retry_after_seconds: int | None = None,
    ) -> None:
        detail = {
            (404, "model_operation_not_enabled"): "Transcription is not available through the gateway.",
            (411, "content_length_required"): "Transcription requires a fixed-length upload.",
            (413, "request_too_large"): "Transcription upload exceeds the gateway limit.",
            (415, "multipart_required"): "Transcription requires a multipart audio upload.",
            (415, "unsupported_content_encoding"): "Compressed transcription uploads are not supported.",
            (503, "transcription_disabled"): "Transcription is currently disabled by the gateway.",
        }.get((status, reason or ""), "Transcription request failed.")
        if status == 429 or status >= 500:
            delay = (
                f" in {retry_after_seconds} seconds" if retry_after_seconds is not None else " later"
            )
            detail += f" Try again{delay}; this request was not retried."
        super().__init__(
            status, detail, shared_gateway=True, retry_after_seconds=retry_after_seconds,
        )


def _thin_transcription_body(
    *, audio: bytes, filename: str, content_type: str, data: dict[str, str],
) -> tuple[bytes, dict[str, str]]:
    media_type = content_type.strip().lower()
    language = data.get("language")
    if (
        not audio or data["response_format"] != "json"
        or re.fullmatch(r"audio/[a-z0-9!#$&^_.+-]+|video/webm|video/mp4", media_type) is None
        or language is not None and (
            not 1 <= len(language) <= 8 or not language.isalpha() or not language.isascii()
        )
    ):
        raise ModelGatewayError(400, "Unsupported transcription upload.", shared_gateway=True)
    if len(audio) > TRANSCRIPTION_MAX_FILE_BYTES:
        raise TranscriptionGatewayError(413, reason="request_too_large")
    safe_name = "".join(
        ch if 0x20 <= ord(ch) < 0x7f and ch not in '"\\' else "_" for ch in filename
    )[:255] or "audio"
    multipart = httpx.Request(
        "POST", "https://multipart.invalid", data=data,
        files={"file": (safe_name, audio, media_type)},
    )
    body = multipart.read()
    if len(body) > TRANSCRIPTION_MAX_BODY_BYTES:
        raise TranscriptionGatewayError(413, reason="request_too_large")
    return body, {
        "Content-Type": multipart.headers["content-type"],
        "Content-Length": str(len(body)),
    }


class ClaudeMessagesError(ModelGatewayError):
    """Apps bridge errors with fixed, body-independent text safe for chat."""

    def __init__(
        self, status: int, *, reason: str | None = None, retry_after_seconds: int | None = None,
    ) -> None:
        default = (
            f"Claude Messages request failed; {_CLAUDE_UNKNOWN_OUTCOME}" if status >= 500 else _REQUEST_FAILED
        )
        detail = _CLAUDE_DENIALS.get(
            (status, reason), _CLAUDE_MESSAGES_ERRORS.get(status, default),
        )
        super().__init__(status, detail, shared_gateway=True, retry_after_seconds=retry_after_seconds)


def _validate_claude_json(payload: dict[str, Any]) -> None:
    # Count JSON lexical tokens without scanning inside quoted prompt text.
    budget = 65_536

    def visit(value: Any, depth: int) -> None:
        nonlocal budget
        if isinstance(value, (dict, list, tuple)):
            if depth > 64:
                raise ClaudeMessagesError(400)
            budget -= 2 + max(0, len(value) - 1)
            if isinstance(value, dict):
                if any(not isinstance(key, str) for key in value):
                    raise ClaudeMessagesError(400)
                budget -= 2 * len(value)
                children = value.values()
            else:
                children = value
            if budget < 0:
                raise ClaudeMessagesError(413)
            for child in children:
                visit(child, depth + 1)
        else:
            budget -= 1
            if budget < 0:
                raise ClaudeMessagesError(413)

    visit(payload, 1)


def _retry_after_seconds(response: httpx.Response, *, shared: bool = False) -> int | None:
    raw = response.headers.get("retry-after", "").strip()
    if not raw or len(raw) > 128 or not raw.isascii():
        return None
    if shared and not raw.isdigit():
        try:
            parsedate_to_datetime(raw)
        except (ValueError, TypeError, OverflowError):
            return None
    delay = parse_retry_after(raw)
    if delay is None or (shared and not math.isfinite(delay)) or delay > 86_400:
        return None
    return max(0, math.ceil(delay))


_INVALID_EMBEDDING = "Embedding response did not contain one float vector per input."


def _embedding_vectors(body: Any, count: int) -> list[list[float]] | None:
    """Input-aligned float vectors, or ``None`` unless there is exactly one per input.

    The request asks for ``encoding_format=float``; a base64 string, a missing or
    non-numeric vector, or a short/duplicated ``data`` list is refused rather than
    returned for the caller to store or silently drop.
    """
    data = body.get("data") if isinstance(body, dict) else None
    if (
        not isinstance(data, list) or len(data) != count
        or not all(isinstance(item, dict) for item in data)
    ):
        return None
    indexes = [item.get("index") for item in data]
    if any(index is not None for index in indexes):
        if any(type(index) is not int for index in indexes) or sorted(indexes) != list(range(count)):
            return None
        data = sorted(data, key=lambda item: item["index"])
    vectors: list[list[float]] = []
    for item in data:
        embedding = item.get("embedding")
        if not isinstance(embedding, list) or not embedding or not all(
            type(value) in (int, float) and math.isfinite(value) for value in embedding
        ):
            return None
        vectors.append([float(value) for value in embedding])
    return vectors


@dataclass
class GatewayRequest:
    url: str
    headers: dict[str, str]
    json: dict[str, Any]


@dataclass
class ChatChunk:
    """A single streamed SSE event: ``delta`` is the assistant text increment;
    ``raw`` is the original ``data:`` payload for passthrough; ``done`` marks the
    terminal ``[DONE]`` sentinel; ``usage`` carries the token-usage object when a
    chunk reports it (the final, empty-``choices`` usage chunk emitted when
    ``stream_options.include_usage`` is set)."""

    delta: str = ""
    raw: str = ""
    done: bool = False
    usage: dict[str, Any] | None = None
    # Annotate-only content-safety verdicts reported on this chunk, if any.
    # Azure reports prompt annotations early and completion annotations later in
    # the stream, so callers merge across chunks (``safety.merge_safety``).
    safety: MessageSafety | None = None
    incomplete: bool = False
    incompleteReason: str | None = None
    # Turn-local Responses continuation state. Never emitted to the browser.
    response_output_items: list[dict[str, Any]] | None = None


def _default_chat_path(style: GatewayProviderStyle) -> str:
    if style == GatewayProviderStyle.azure_openai_native:
        return "/deployments/{deployment}/chat/completions"
    return "/chat/completions"


def _default_embeddings_path(style: GatewayProviderStyle) -> str:
    if style == GatewayProviderStyle.azure_openai_native:
        return "/deployments/{deployment}/embeddings"
    return "/embeddings"


def _default_images_path(style: GatewayProviderStyle) -> str:
    if style == GatewayProviderStyle.azure_openai_native:
        return "/deployments/{deployment}/images/generations"
    return "/images/generations"


def _default_image_edits_path(style: GatewayProviderStyle) -> str:
    if style == GatewayProviderStyle.azure_openai_native:
        return "/deployments/{deployment}/images/edits"
    return "/images/edits"


def _default_speech_path(style: GatewayProviderStyle) -> str:
    if style == GatewayProviderStyle.azure_openai_native:
        return "/deployments/{deployment}/audio/speech"
    return "/audio/speech"


def _default_transcription_path(style: GatewayProviderStyle) -> str:
    if style == GatewayProviderStyle.azure_openai_native:
        return "/deployments/{deployment}/audio/transcriptions"
    return "/audio/transcriptions"


def _stateful_responses_body(body: dict[str, Any]) -> bool:
    return body.get("store") is not False or any(
        field in body for field in ("previous_response_id", "background", "conversation")
    )


def shared_gateway_options_for(
    gateway: object, deployment: str, api: str, *, scope: str, streaming: bool = False,
) -> dict[str, Any]:
    """Resolve internal callers against the actual client's opted-in catalog."""
    if not isinstance(gateway, ModelGatewayClient):
        return {}
    return gateway.shared_gateway_options(deployment, api, scope=scope, streaming=streaming)


class ModelGatewayClient:
    def __init__(
        self, settings: Settings, http_client: httpx.AsyncClient | None = None, *,
        attempt_verifier: GatewayCapabilityVerifier | None = None,
        shared_gateway_token_provider: Callable[[str], Awaitable[str]] | None = None,
    ) -> None:
        self._thin_manifest = settings.validate_shared_gateway()
        self._base = settings.model_gateway_url.rstrip("/")
        self._shared_enabled = settings.shared_gateway_enabled
        self._thin_mode = settings.shared_gateway_consumer_mode == "thin"
        self._apps_gateway = settings.apps_gateway_enabled
        self._thin_transcription = settings.apps_gateway_transcription_enabled
        self._apps_ocr_large_body = settings.apps_gateway_document_ocr_large_body_enabled
        self._strict = settings.shared_gateway_strict
        self._thin_catalog: ModelCatalog | None = None
        self._thin_legacy_deployments: frozenset[str] = frozenset()
        self._thin_unselected_deployments: frozenset[str] = frozenset()
        self._claude_bindings: dict[str, ClaudeMessagesBinding] = {}
        self._admin_pending_deployments: frozenset[str] = (
            self._thin_manifest.admin_pending_deployments if self._thin_manifest is not None else frozenset()
        )
        if self._thin_manifest is not None:
            from ..catalog import load_catalog

            catalog = load_catalog(
                settings.model_catalog_path, settings.data_residency, settings.claude_runtime_enabled,
            )
            self._thin_legacy_deployments = frozenset(
                option.deploymentName for entry in catalog.models
                if entry.id in self._thin_manifest.models for option in entry.options
            )
            self._thin_unselected_deployments = frozenset(
                option.deploymentName for entry in catalog.models
                if entry.id not in self._thin_manifest.models for option in entry.options
            )
            self._thin_catalog = settings.gateway_consumer_catalog(catalog)
            if settings.apps_gateway_claude_messages_enabled:
                self._claude_bindings = {
                    item.option_name: item for item in self._thin_manifest.claude_messages
                    if item.qualified or item.pending
                    or settings.apps_gateway_claude_unqualified_placements_enabled
                }
        self._shared_deployments = settings.shared_gateway_deployment_set
        self._shared_scopes = settings.shared_gateway_scope_set
        self._shared_manifest: SharedGatewayManifest | None = (
            load_shared_gateway_manifest(
                settings.shared_gateway_activation_manifest,
                api_identity_client_id=settings.api_identity_client_id,
                pilot_mode=settings.chat_pilot_isolation_enabled,
            )
            if self._shared_enabled and not self._thin_mode
            else None
        )
        self._shared_token_provider = shared_gateway_token_provider
        self._shared_credential = None
        if self._shared_enabled and shared_gateway_token_provider is None:
            auth_manifest = self._thin_manifest or self._shared_manifest
            if auth_manifest is None:
                raise RuntimeError("Shared gateway contract is unavailable.")
            from azure.identity.aio import ManagedIdentityCredential

            self._shared_credential = ManagedIdentityCredential(
                client_id=auth_manifest.caller_client_id,
            )
        self._style = settings.gateway_provider_style
        self._api_version = settings.gateway_api_version
        self._auth_mode = settings.model_gateway_auth_mode
        self._api_key = settings.model_gateway_api_key
        self._api_key_header = settings.model_gateway_api_key_header
        self._timeout = settings.gateway_timeout_seconds
        self._chat_path = settings.gateway_chat_path or _default_chat_path(self._style)
        self._embeddings_path = _default_embeddings_path(self._style)
        self._images_path = _default_images_path(self._style)
        self._image_edits_path = _default_image_edits_path(self._style)
        self._speech_path = _default_speech_path(self._style)
        self._transcription_path = _default_transcription_path(self._style)
        self._stream_include_usage = settings.gateway_stream_include_usage
        self._image_api_version = settings.gateway_image_api_version
        self._image_edit_api_version = settings.gateway_image_edit_api_version
        self._image_timeout = settings.gateway_image_timeout_seconds
        self._audio_api_version = settings.gateway_audio_api_version
        self._audio_timeout = settings.gateway_audio_timeout_seconds
        self._http = http_client
        self._chat_pilot_isolation = settings.chat_pilot_isolation_enabled
        self._hard_quota_enabled = settings.hard_quota_enabled
        self._model_telemetry = ModelTelemetry(settings, apps_catalog=self._thin_catalog)
        self._group_policy_enabled = settings.group_policy_enabled
        self._attempt_verifier = attempt_verifier
        settings.validate_gateway_attempts_v1()
        self._attempt_staged = settings.gateway_attempts_v1_staged
        self._catalog_path = settings.model_catalog_path
        self._claude_enabled = settings.claude_runtime_enabled
        self._data_residency = settings.data_residency

    def apps_toolbox_token_provider(self) -> Callable[[], Awaitable[str]]:
        manifest = self._thin_manifest
        if not self._apps_gateway or manifest is None or not manifest.foundry_toolbox_mcp_path:
            raise RuntimeError("Apps gateway toolbox authentication is unavailable.")
        if self._shared_credential is not None:
            from azure.identity.aio import get_bearer_token_provider

            # Reuse the lane's credential; the bearer policy refreshes before expiry.
            return get_bearer_token_provider(self._shared_credential, manifest.scope)
        return lambda: self._shared_token(manifest)

    def apps_content_understanding_token_provider(self) -> Callable[[], Awaitable[str]]:
        manifest = self._thin_manifest
        if not self._apps_gateway or manifest is None or not manifest.content_understanding_path:
            raise RuntimeError("Apps gateway Content Understanding authentication is unavailable.")
        if self._shared_credential is not None:
            from azure.identity.aio import get_bearer_token_provider

            # Same lane credential and scope; the bearer policy refreshes before expiry.
            return get_bearer_token_provider(self._shared_credential, manifest.scope)
        return lambda: self._shared_token(manifest)

    def apps_video_jobs_binding(self) -> tuple[str, Callable[[], Awaitable[str]]]:
        """Issued apps base and the lane's existing workload token; nothing user-scoped."""
        manifest = self._thin_manifest
        if not self._apps_gateway or not self._strict or manifest is None:
            raise RuntimeError("Apps gateway video jobs authentication is unavailable.")
        if self._shared_credential is not None:
            from azure.identity.aio import get_bearer_token_provider

            return manifest.base_url, get_bearer_token_provider(self._shared_credential, manifest.scope)
        return manifest.base_url, lambda: self._shared_token(manifest)

    def apps_speech_token_provider(self) -> Callable[[], Awaitable[str]]:
        manifest = self._thin_manifest
        if not self._apps_gateway or not self._strict or manifest is None:
            raise RuntimeError("Apps gateway Speech authentication is unavailable.")
        return lambda: self._shared_token(manifest)

    def shared_gateway_options(
        self, deployment: str, api: str, *, scope: str, streaming: bool = False,
    ) -> dict[str, Any]:
        if scope not in SHARED_GATEWAY_SCOPES:
            raise ValueError(f"Unknown shared gateway scope {scope!r}.")
        if self._thin_selected(deployment):
            self._require_thin_operation(deployment, api)
            return {"shared_gateway_eligible": True}
        if (
            not self._shared_enabled or self._chat_pilot_isolation
            or scope not in self._shared_scopes
            or deployment not in self._shared_deployments
            or api not in {"chat", "responses", "embedding"}
        ):
            return {}
        from ..catalog import load_catalog
        from ..hard_quota.dispatch import current_dispatch_catalog

        catalog = current_dispatch_catalog() or load_catalog(
            self._catalog_path, self._data_residency, self._claude_enabled,
        )
        entry = catalog.for_deployment(deployment)
        options = [
            option for option in (catalog.eligible_options(entry) if entry else [])
            if option.deploymentName == deployment
        ]
        catalog_api = (
            "embedding" if entry is not None and entry.category == "embedding"
            else entry.api if entry is not None and entry.conversational else None
        )
        if catalog_api != api or len(options) != 1:
            raise ModelGatewayError(
                400, "This model or operation is not eligible for shared routing.",
                shared_gateway=True,
            )
        return {
            "shared_gateway_eligible": True,
            "shared_gateway_sku": options[0].sku,
        }

    def _request_catalog(self) -> ModelCatalog:
        from ..catalog import load_catalog

        return self._thin_catalog or load_catalog(self._catalog_path)

    def _thin_selected(self, deployment: str) -> bool:
        if not self._thin_mode:
            return False
        if self._thin_manifest is None:
            raise ModelGatewayError(503, "Thin gateway configuration is unavailable.", shared_gateway=True)
        if deployment in self._thin_manifest.models.values() or deployment in self._claude_bindings:
            # Admin-pending for a non-admin falls through to the unissued-name refusal.
            if deployment not in self._admin_pending_deployments or admin_pending_admitted():
                return True
        if self._strict:
            raise ModelGatewayError(
                400, "Model not issued by shared gateway; strict mode forbids legacy routing.",
                shared_gateway=True,
            )
        if deployment in self._thin_legacy_deployments or deployment not in self._thin_unselected_deployments:
            raise ModelGatewayError(
                400, "Thin gateway requires an issued canonical name; this target is unavailable.",
                shared_gateway=True,
            )
        return False

    def _require_thin_operation(self, deployment: str, api: str) -> None:
        catalog = self._thin_catalog
        profile = catalog.for_deployment(deployment) if catalog is not None else None
        if deployment in self._claude_bindings:
            if api == ANTHROPIC_API and catalog is not None and profile is not None and any(
                option.deploymentName == deployment for option in catalog.eligible_options(profile)
            ):
                return
            raise ClaudeMessagesError(403, reason="model_placement_not_granted")
        expected = "embedding" if profile is not None and profile.category == "embedding" else (
            profile.api if profile is not None else None
        )
        if api not in {"chat", "responses", "embedding"} or api != expected:
            raise ModelGatewayError(
                400, "Thin gateway model or operation is unavailable.", shared_gateway=True,
            )
        self._require_thin_path(deployment, thin_gateway_operation(profile) if profile else None)

    def _require_thin_path(self, deployment: str, path: str | None) -> None:
        manifest = self._thin_manifest
        profile = self._thin_catalog.for_deployment(deployment) if self._thin_catalog else None
        if (
            manifest is None or profile is None or path is None
            or path != thin_gateway_operation(profile)
            or manifest.model_operations is not None
            and path not in manifest.model_operations.get(profile.id, frozenset())
        ):
            raise ModelGatewayError(
                400, "Thin gateway model or operation is unavailable.", shared_gateway=True,
            )

    def _guard_thin_params(
        self, deployment: str, api: str, params: dict[str, Any] | None,
    ) -> None:
        if self._thin_selected(deployment):
            self._require_thin_operation(deployment, api)
            if api == "responses" and params is not None and (
                any(key in params for key in ("previous_response_id", "background", "conversation"))
                or "store" in params and params["store"] is not False
            ):
                raise ModelGatewayError(
                    400, "Thin gateway only supports stateless Responses.", shared_gateway=True,
                )

    async def close(self) -> None:
        if self._shared_credential is not None:
            await self._shared_credential.close()

    def chat_pilot_model_key(
        self, api: str, deployment: str, sku: str | None, *,
        streaming: bool = True, model_id: str | None = None,
    ) -> str | None:
        if not self._chat_pilot_isolation or self._shared_manifest is None:
            return None
        try:
            resolved_api = _resolved_api(api, deployment)
        except ValueError:
            return None
        if resolved_api != "chat":
            return None
        path = "/chat/completions"
        if streaming and not self._shared_manifest.operations.get(path, False):
            return None
        model_key = self._shared_manifest.resolve_model_key(deployment, sku, path)
        if model_id is not None and model_key != model_id:
            return None
        return model_key

    def _guard_chat_pilot_dispatch(
        self, api: str, deployment: str, eligible: bool, sku: str | None, *,
        streaming: bool,
    ) -> None:
        if not self._chat_pilot_isolation:
            return
        try:
            resolved_api = _resolved_api(api, deployment)
        except ValueError:
            resolved_api = ""
        if (
            not eligible
            or resolved_api not in {"chat", "responses"}
            or self.chat_pilot_model_key(
                resolved_api, deployment, sku, streaming=streaming,
            ) is None
        ):
            raise ModelGatewayError(
                400,
                "This operation is not eligible for isolated shared-gateway chat.",
                shared_gateway=True,
            )

    async def _shared_request(
        self, req: GatewayRequest, *, deployment: str, api: str, eligible: bool,
        sku: str | None,
    ) -> tuple[GatewayRequest, str | None]:
        if self._thin_selected(deployment):
            self._require_thin_operation(deployment, api)
            manifest = self._thin_manifest
            if manifest is None:
                raise ModelGatewayError(503, "Thin gateway configuration is unavailable.", shared_gateway=True)
            if api == "responses" and _stateful_responses_body(req.json):
                raise ModelGatewayError(
                    400, "Thin gateway only supports stateless Responses.", shared_gateway=True,
                )
            if self._apps_gateway and req.json.get("stream") is True:
                raise ModelGatewayError(
                    400, "Apps gateway streaming is not qualified.", shared_gateway=True,
                )
            if no_replay_selected():
                raise QuotaError("Shared routing is unavailable for no-replay dispatches.")
            binding = self._claude_bindings.get(deployment)
            path = (
                CLAUDE_MESSAGES_PATH if binding else
                {"chat": "/chat/completions", "responses": "/responses", "embedding": "/embeddings"}[api]
            )
            headers = {"Content-Type": "application/json"}
            body = {**req.json, "model": binding.model if binding else deployment}
            if api == "embedding":
                body["encoding_format"] = "float"
            if binding is not None:
                headers["anthropic-version"] = ANTHROPIC_VERSION
                headers["x-claude-placement"] = binding.placement
            token = await self._shared_token(manifest)
            headers["Authorization"] = f"Bearer {token}"
            return GatewayRequest(
                url=f"{manifest.base_url}{path}",
                headers=headers,
                json=body,
            ), manifest.base_url
        self._guard_chat_pilot_dispatch(
            api, deployment, eligible, sku, streaming=req.json.get("stream") is True,
        )
        if not self._shared_enabled or not eligible:
            return req, None
        if not self._chat_pilot_isolation and (
            deployment not in self._shared_deployments
            or api == "responses" and _stateful_responses_body(req.json)
        ):
            # Explicit per-deployment opt-in: unlisted deployments and stateful
            # Responses deliberately stay on the legacy proxy path.
            return req, None
        manifest = self._shared_manifest
        if manifest is None:
            raise ModelGatewayError(
                503, "Shared gateway contract is unavailable.", shared_gateway=True,
            )
        if api not in {"chat", "responses", "embedding"}:
            raise ModelGatewayError(400, "This operation is not eligible for shared routing.")
        path = {
            "chat": "/chat/completions", "responses": "/responses", "embedding": "/embeddings",
        }[api]
        if api == "embedding" and path not in manifest.operations:
            return req, None
        if no_replay_selected():
            raise QuotaError("Shared routing is unavailable for no-replay dispatches.")
        body = dict(req.json)
        if api == "responses" and _stateful_responses_body(body):
            raise ModelGatewayError(
                400, "Only stateless Responses requests are eligible for shared routing."
            )
        model_key = (
            manifest.resolve_model_key(deployment, sku, path)
            if self._chat_pilot_isolation
            else manifest.resolve_shared_model_key(deployment, sku, path)
        )
        if model_key is None:
            raise ModelGatewayError(
                400, "This model or operation is not eligible for shared routing.",
                shared_gateway=True,
            )
        model_paths = manifest.model_operations.get(model_key)
        if (
            model_paths is None
            or path not in model_paths
            or path not in manifest.operations
            or sku is None
            or sku not in manifest.model_skus.get(model_key, frozenset())
        ):
            raise ModelGatewayError(
                400, "This model or operation is not eligible for shared routing.",
                shared_gateway=True,
            )
        if body.get("stream") is True and not manifest.operations[path]:
            raise ModelGatewayError(
                400, "Streaming is not enabled for this shared gateway operation.",
                shared_gateway=True,
            )
        body["model"] = model_key
        token = await self._shared_token(manifest)
        shared_req = GatewayRequest(
            url=f"{manifest.base_url}{path}",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            json=body,
        )
        shared_req.headers["Authorization"] = "Bearer " + token
        return shared_req, manifest.base_url

    async def _shared_token(self, manifest: SharedGatewayManifest | ThinGatewayManifest) -> str:
        if self._shared_token_provider is not None:
            token = await self._shared_token_provider(manifest.scope)
        elif self._shared_credential is not None:
            from azure.core.exceptions import AzureError

            try:
                token = (await self._shared_credential.get_token(manifest.scope)).token
            except AzureError as exc:
                raise ModelGatewayError(
                    503, "Shared gateway authentication is unavailable.",
                    shared_gateway=True,
                ) from exc
        else:
            raise ModelGatewayError(
                503, "Shared gateway authentication is unavailable.",
                shared_gateway=True,
            )
        if not token or "\r" in token or "\n" in token:
            raise ModelGatewayError(
                503, "Shared gateway authentication is unavailable.",
                shared_gateway=True,
            )
        return token

    async def _shared_provider_target(
        self, *, deployment: str, scope: str, sku: str | None = None,
        streaming: bool = False, edit: bool = False,
    ) -> tuple[str, str, str] | None:
        """Resolve one opted-in provider operation to ``(url, token, base_url)``.

        Returns ``None`` (stay on the exact legacy request) unless shared routing
        is on (non-pilot), ``scope`` is opted in, the deployment is listed and the
        manifest declares the operation. Once selected, every other mismatch
        fails closed; no-replay refuses before token acquisition.
        """
        from ..config import shared_gateway_edit_route, shared_gateway_route
        from ..shared_gateway_contract import PROVIDER_PATHS

        if self._thin_selected(deployment):
            profile = self._thin_catalog.for_deployment(deployment) if self._thin_catalog else None
            path = thin_gateway_operation(profile) if profile else None
            if not edit and not streaming and (
                scope == "images" and path in {"/images/generations", "/mai/images/generations"}
                or scope == "document_ocr" and path == "/deployments/{deployment}/document/ocr"
                or scope == "speech" and path == APPS_SPEECH_PATH
                or scope == "decision" and path == DECISION_OPERATION_PATH
            ):
                self._require_thin_path(deployment, path)
                if scope == "document_ocr" and (
                    self._thin_manifest is None
                    or self._thin_manifest.model_operations is None
                ):
                    raise ModelGatewayError(
                        400, "Thin gateway OCR requires an issued operation.", shared_gateway=True,
                    )
                if no_replay_selected():
                    raise QuotaError("Shared routing is unavailable for no-replay dispatches.")
                manifest = self._thin_manifest
                if manifest is None:
                    raise ModelGatewayError(503, "Thin gateway configuration is unavailable.", shared_gateway=True)
                token = await self._shared_token(manifest)
                native_path = path.replace("{deployment}", quote(deployment, safe=""))
                return f"{manifest.base_url}{native_path}", token, manifest.base_url
            raise ModelGatewayError(
                400, "This operation is not supported by the thin gateway consumer.", shared_gateway=True,
            )
        if (
            not self._shared_enabled or self._chat_pilot_isolation
            or scope not in self._shared_scopes
            or deployment not in self._shared_deployments
        ):
            return None
        manifest = self._shared_manifest
        if manifest is None:
            raise ModelGatewayError(
                503, "Shared gateway contract is unavailable.", shared_gateway=True,
            )
        from ..catalog import load_catalog
        from ..hard_quota.dispatch import current_dispatch_catalog

        catalog = current_dispatch_catalog() or load_catalog(
            self._catalog_path, self._data_residency, self._claude_enabled,
        )
        entry = catalog.for_deployment(deployment)
        route = shared_gateway_edit_route(entry) if edit else shared_gateway_route(entry)
        if route is None or route[1] != scope or route[0] not in PROVIDER_PATHS:
            raise ModelGatewayError(
                400, "This model or operation is not eligible for shared routing.",
                shared_gateway=True,
            )
        path = route[0]
        if path not in manifest.operations:
            return None
        if no_replay_selected():
            raise QuotaError("Shared routing is unavailable for no-replay dispatches.")
        options = [
            option for option in (catalog.eligible_options(entry) if entry else [])
            if option.deploymentName == deployment
        ]
        model_key = (
            manifest.resolve_shared_model_key(deployment, options[0].sku, path)
            if len(options) == 1 else None
        )
        if (
            model_key is None
            or sku is not None and options[0].sku != sku
            or manifest.model_kinds.get(model_key) != "deployment-name"
            or manifest.model_deployments.get(model_key) != deployment
            or streaming
        ):
            raise ModelGatewayError(
                400, "This model or operation is not eligible for shared routing.",
                shared_gateway=True,
            )
        token = await self._shared_token(manifest)
        native_path = path.replace("{deployment}", quote(deployment, safe=""))
        return f"{manifest.base_url}{native_path}", token, manifest.base_url

    async def _shared_provider_request(
        self, req: GatewayRequest, *, deployment: str, scope: str,
        extra_headers: dict[str, str] | None = None, native_model: bool = False,
        sku: str | None = None,
    ) -> tuple[GatewayRequest, str | None]:
        """Route one provider-native JSON operation over the 2.2.0 shared lane.

        Default-off (see ``_shared_provider_target``). The body is validated by
        the gateway, not rewritten here; the legacy query (api-version) is
        preserved verbatim. There is no failover, retry or fallback to legacy
        once selected.
        """
        target = await self._shared_provider_target(
            deployment=deployment, scope=scope, sku=sku,
            streaming=req.json.get("stream") is True,
        )
        if target is None:
            return req, None
        url, token, base_url = target
        body = dict(req.json)
        if native_model or self._thin_mode:
            body["model"] = deployment
        query = "" if self._thin_mode else httpx.URL(req.url).query.decode("ascii")
        return GatewayRequest(
            url=url + (f"?{query}" if query else ""),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
                **(extra_headers or {}),
            },
            json=body,
        ), base_url

    async def _shared_multipart_request(
        self, url: str, headers: dict[str, str], *, deployment: str, scope: str,
        edit: bool = False,
    ) -> tuple[str, dict[str, str], str | None]:
        """Route one multipart provider operation over the 2.2.0 shared lane.

        The form fields and files are forwarded unchanged and unparsed, and no
        Content-Type is set so httpx writes the multipart boundary. Only the
        target URL (legacy query preserved) and the bearer credential change.
        """
        target = await self._shared_provider_target(
            deployment=deployment, scope=scope, edit=edit,
        )
        if target is None:
            return url, headers, None
        shared_url, token, base_url = target
        query = httpx.URL(url).query.decode("ascii")
        return (
            shared_url + (f"?{query}" if query else ""),
            {"Authorization": f"Bearer {token}"},
            base_url,
        )

    @property
    def attempt_capability(self) -> AttemptEnvelope | None:
        """Availability only; admission requires the exact prepared request proof."""
        capability = self._attempt_verifier.capability if self._attempt_staged and self._attempt_verifier else None
        if capability is None:
            return None
        capability.validate(self._base)
        return capability.envelope

    def attempt_capability_for(self, api: str) -> AttemptEnvelope | None:
        """Provider-aware availability, still not a prepared request proof."""
        return self.attempt_capability if api in {"chat", "responses", "embedding"} else None

    async def decide(
        self, *, deployment: str, request: DecisionRequest, execution: DecisionExecution,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        from ..catalog import load_catalog
        from ..hard_quota.dispatch import current_dispatch_catalog

        # The apps lane resolves only its issued name; the legacy path keeps its catalog.
        if self._thin_selected(deployment):
            if self._thin_catalog is None:
                raise ModelGatewayError(503, "Thin gateway configuration is unavailable.", shared_gateway=True)
            catalog = self._thin_catalog
        else:
            catalog = current_dispatch_catalog() or load_catalog(self._catalog_path)
        entry = catalog.for_deployment(deployment)
        if (
            entry is None or entry.api != "decision" or entry.category != "decision"
            or not any(o.deploymentName == deployment for o in catalog.eligible_options(entry))
        ):
            raise ModelGatewayError(400, "Decision model is unavailable.")
        payload = request.native(deployment)
        url = f"{self._base}/deployments/{deployment}/systemone"
        headers = {**self._auth_headers(correlation_id), "Accept-Encoding": "identity"}
        shared_req, shared_gateway_url = await self._shared_provider_request(
            GatewayRequest(url=url, headers=headers, json=payload),
            deployment=deployment, scope="decision",
            extra_headers={"Accept-Encoding": "identity"},
        )
        if shared_gateway_url is not None:
            url, headers = shared_req.url, shared_req.headers
        telemetry = self._model_telemetry.start(deployment, "decision")
        try:
            async with asyncio.timeout(min(self._timeout, 60)), AsyncExitStack() as stack:
                client = self._http or await stack.enter_async_context(
                    self._new_client(
                        timeout=min(self._timeout, 60), follow_redirects=False
                    )
                )
                async with admitted_dispatch(
                    "decision", payload, deployment=deployment, target=url,
                    required=self._hard_quota_enabled, policy_required=self._group_policy_enabled,
                ) as admission:
                    telemetry.request(admission.payload)
                    # Serialize once: the checked bytes are exactly the bytes sent.
                    body = decision_body(admission.payload)
                    send_headers = {**headers, "Content-Type": "application/json"}
                    execution.dispatched = True
                    with telemetry.http_scope():
                        async with client.stream(
                            "POST", url, headers=telemetry.headers(send_headers, url),
                            content=body, follow_redirects=False,
                        ) as response:
                            telemetry.http_response(response)
                            execution.provider_completed = response.status_code == 200
                            if shared_gateway_url is not None:
                                execution.gateway_request_id = gateway_request_id(response.headers)
                            if shared_gateway_url is not None and 300 <= response.status_code < 400:
                                raise ModelGatewayError(502, _REQUEST_FAILED, shared_gateway=True)
                            if response.status_code != 200:
                                refusal = (
                                    gateway_refusal(response.status_code, response.headers)
                                    if shared_gateway_url is not None else None
                                )
                                if refusal is not None:
                                    execution.gateway_refusal = refusal
                                    raise ModelGatewayError(
                                        response.status_code, "Decision gateway refused the request.",
                                        shared_gateway=True,
                                    )
                                if response.status_code == 429:
                                    retry = response.headers.get("retry-after", "").strip()
                                    if len(retry) <= 128 and (retry.isascii() and retry.isdigit() or "," in retry):
                                        delay = parse_retry_after(retry)
                                        if delay is not None and math.isfinite(delay) and 0 <= delay <= 86400:
                                            execution.retry_after_seconds = math.ceil(delay)
                                raise ModelGatewayError(
                                    response.status_code, "Decision provider rejected the request.",
                                    shared_gateway=shared_gateway_url is not None,
                                )
                            if response.headers.get("content-encoding", "identity") != "identity":
                                raise ValueError("Unexpected Decision response encoding.")
                            if response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                                raise ValueError("Unexpected Decision content type.")
                            content = bytearray()
                            async for chunk in response.aiter_raw():
                                if len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                                    raise ValueError("Decision response exceeds 64 KiB.")
                                content.extend(chunk)
                    raw = read_json(bytes(content))
                    if not isinstance(raw, dict):
                        raise ValueError("Invalid Decision response.")
                    execution.usage = decision_usage(raw.get("usage"))
                    model = raw.get("model")
                    if not isinstance(model, str) or not model.strip() or len(model) > 128:
                        raise ValueError("Invalid reported Decision model.")
                    answers = validate_answers(raw.get("answers"), request.questions)
                    if "usage" in raw and not execution.usage.known:
                        raise ValueError("Invalid Decision usage.")
                    usage = execution.usage
                    native_usage = {
                        "prompt_tokens": usage.prompt, "completion_tokens": usage.completion,
                        "total_tokens": usage.total,
                    } if usage.known else None
                    admission.report(native_usage)
                    telemetry.usage(native_usage, completed=True)
                    telemetry.response_metadata(raw)
                    return {
                        "reportedModel": model, "answers": answers,
                        "usage": {
                            "inputTokens": usage.prompt if usage.known else None,
                            "outputTokens": usage.completion if usage.known else None,
                            "totalTokens": usage.total if usage.known else None,
                            "known": usage.known,
                        },
                    }
        except (ValueError, UnicodeError, RecursionError) as exc:
            telemetry.error(exc)
            raise ModelGatewayError(
                502, "Decision provider returned an invalid response.",
                shared_gateway=shared_gateway_url is not None,
            ) from exc
        except (httpx.HTTPError, TimeoutError) as exc:
            telemetry.error(exc)
            raise ModelGatewayError(
                502, "Decision request failed or timed out; outcome may be unknown.",
                shared_gateway=shared_gateway_url is not None,
            ) from exc
        except BaseException as exc:
            telemetry.error(exc)
            raise
        finally:
            telemetry.finish()

    def _validate_apps_gateway_body_size(self, size: int, *, scope: str | None) -> None:
        large_ocr = scope == "document_ocr" and self._apps_ocr_large_body
        limit = 44_040_192 if large_ocr else 1024 * 1024
        if size > limit:
            label = "42 MiB" if large_ocr else "1 MiB"
            raise ModelGatewayError(
                413, f"Apps gateway request exceeds the {label} limit.", shared_gateway=True,
            )

    async def _post(
        self, client: httpx.AsyncClient, url: str, *, surface: Surface,
        deployment: str, payload: dict[str, Any], api: str = "chat",
        evidence: CapturedModelCall | None = None, telemetry: ModelSpan | None = None,
        gateway_url: str | None = None,
        scope: str | None = None,
        usage_verified: bool = True,
        on_response: Callable[[httpx.Response], None] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        if self._strict and gateway_url is None:
            raise ModelGatewayError(400, "Strict mode forbids legacy routing.", shared_gateway=True)
        if no_replay_selected() and set(kwargs) - {"headers", "json"}:
            raise QuotaError("Unsupported bounded gateway transport options.")
        dispatch_gateway_url = gateway_url or self._base
        if no_replay_selected():
            url = versioned_target(
                dispatch_gateway_url, url, surface=surface, deployment=deployment, api=api,
            )
        async with prepare_attempt(
            surface, payload, deployment=deployment, target=url,
            gateway_url=dispatch_gateway_url,
            owner=current_dispatch_owner(), verifier=self._attempt_verifier,
            credential_header=(
                "Authorization" if gateway_url is not None else self._api_key_header
            ),
            has_credential=(
                gateway_url is not None
                or self._auth_mode == GatewayAuthMode.api_key and bool(self._api_key)
            ),
            staged=self._attempt_staged, api=api,
        ) as attempt, admitted_dispatch(
            surface, json.loads(attempt.body) if attempt else payload,
            deployment=deployment, target=url, required=self._hard_quota_enabled,
            observe=evidence.report_admission if evidence is not None else None,
            policy_required=self._group_policy_enabled,
        ) as admission:
            if "json" in kwargs:
                kwargs["json"] = admission.payload
            claude = self._claude_bindings.get(deployment) if api == ANTHROPIC_API else None
            deny_reason = None
            if self._apps_gateway:
                if claude is not None:
                    if admission.payload.get("stream") is not False or admission.payload.get("model") != claude.model:
                        raise ClaudeMessagesError(400)
                    _validate_claude_json(admission.payload)
                try:
                    body_bytes = json.dumps(
                        admission.payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
                    ).encode("utf-8")
                except (TypeError, ValueError):
                    if claude is not None:
                        raise ClaudeMessagesError(400) from None
                    raise
                self._validate_apps_gateway_body_size(len(body_bytes), scope=scope)
                if claude is not None:
                    kwargs.pop("json")
                    kwargs["content"] = body_bytes
                    kwargs["timeout"] = _CLAUDE_MESSAGES_TIMEOUT
            if telemetry is not None:
                telemetry.request(admission.payload)
            async with AsyncExitStack() as stack:
                if attempt is not None:
                    client = await stack.enter_async_context(bounded_http_client(self._timeout))
                    kwargs["headers"] = attempt.claim(admission.payload, kwargs.get("headers", {}))
                    kwargs.pop("json", None)
                    kwargs["content"] = attempt.body
                    kwargs["follow_redirects"] = False
                if telemetry is not None:
                    kwargs["headers"] = telemetry.headers(kwargs.get("headers", {}), url)
                with telemetry.http_scope() if telemetry is not None else nullcontext():
                    if self._apps_gateway:
                        gateway_dispatch_started()
                    if gateway_url is not None:
                        kwargs["follow_redirects"] = False
                        if self._chat_pilot_isolation and surface == "chat" and api == "chat":
                            self._require_chat_pilot_dispatch_output_tokens(
                                attempt.body if attempt is not None else admission.payload,
                                deployment,
                            )
                        response = await stack.enter_async_context(
                            client.stream("POST", url, **kwargs)
                        )
                        if telemetry is not None:
                            telemetry.http_response(response)
                        if self._apps_gateway:
                            gateway_response_received(response.status_code, response.headers)
                        if on_response is not None:
                            on_response(response)
                        if claude is not None:
                            deny_reason = log_claude_gateway_response(
                                response.status_code, response.headers,
                                model=claude.model, placement=claude.placement,
                            )
                        if 300 <= response.status_code < 400:
                            if claude is not None:
                                raise ClaudeMessagesError(502)
                            raise ModelGatewayError(502, _REQUEST_FAILED, shared_gateway=True)
                        if claude is None or response.is_success:
                            await response.aread()
                        if self._apps_gateway and surface == "image":
                            log_image_gateway_response(
                                response.status_code, response.headers, deployment=deployment,
                                response_bytes=len(response.content),
                            )
                    else:
                        if self._chat_pilot_isolation and surface == "chat" and api == "chat":
                            self._require_chat_pilot_dispatch_output_tokens(
                                attempt.body if attempt is not None else admission.payload,
                                deployment,
                            )
                        response = await client.post(url, **kwargs)
                        if telemetry is not None:
                            telemetry.http_response(response)
                        if on_response is not None:
                            on_response(response)
                if self._apps_gateway and response.is_error:
                    if surface == "transcription":
                        raise TranscriptionGatewayError(
                            response.status_code, reason=response.headers.get("x-gw-error"),
                            retry_after_seconds=_retry_after_seconds(response, shared=True),
                        )
                    if claude is not None:
                        raise ClaudeMessagesError(
                            response.status_code, reason=deny_reason,
                            retry_after_seconds=_retry_after_seconds(response, shared=True),
                        )
                    raise ModelGatewayError(
                        response.status_code, _REQUEST_FAILED,
                        retry_after_seconds=_retry_after_seconds(response, shared=True),
                        shared_gateway=True,
                        gateway_error_source=(
                            "apim" if "apim-request-id" in response.headers else "s7p"
                        ),
                    )
                if attempt is not None:
                    attempt.check_response(response)
            if (admission.reservation is not None or admission.workflow_observed) and response.is_success:
                usage = None
                if usage_verified and surface in {"chat", "embedding"}:
                    try:
                        body = response.json()
                    except ValueError:
                        return response  # caller reports malformed output; hold the bound
                    if isinstance(body, dict):
                        if body.get("status") == "failed" or body.get("type") == "error":
                            return response
                        usage = body.get("usage")
                        if api == "responses":
                            usage = _responses_usage_to_chat(usage)
                        elif api == ANTHROPIC_API:
                            usage = anthropic_json_to_chat(body).get("usage")
                        elif surface == "embedding" and isinstance(usage, dict):
                            usage = {**usage, "completion_tokens": 0}
                        elif surface == "chat":
                            usage = capture_usage(usage, api="chat")
                admission.report(usage)
                if evidence is not None:
                    evidence.report_usage(usage, completed=True)
            return response

    @asynccontextmanager
    async def _stream_request(
        self, client: httpx.AsyncClient, req: GatewayRequest, *, deployment: str,
        evidence: CapturedModelCall | None, telemetry: ModelSpan | None = None,
        api: str = "chat",
        gateway_url: str | None = None,
    ) -> AsyncIterator[tuple[httpx.Response, DispatchLease]]:
        if self._strict and gateway_url is None:
            raise ModelGatewayError(400, "Strict mode forbids legacy routing.", shared_gateway=True)
        url = versioned_target(
            gateway_url or self._base, req.url, surface="chat", deployment=deployment, api=api,
        ) if no_replay_selected() else req.url
        dispatch_gateway_url = gateway_url or self._base
        async with prepare_attempt(
            "chat", req.json, deployment=deployment, target=url,
            gateway_url=dispatch_gateway_url,
            owner=current_dispatch_owner(), verifier=self._attempt_verifier,
            credential_header=(
                "Authorization" if gateway_url is not None else self._api_key_header
            ),
            has_credential=(
                gateway_url is not None
                or self._auth_mode == GatewayAuthMode.api_key and bool(self._api_key)
            ),
            staged=self._attempt_staged, api=api,
        ) as attempt, admitted_dispatch(
            "chat", json.loads(attempt.body) if attempt else req.json,
            deployment=deployment, target=url, required=self._hard_quota_enabled,
            observe=evidence.report_admission if evidence is not None else None,
            policy_required=self._group_policy_enabled,
        ) as admission:
            if telemetry is not None:
                telemetry.request(admission.payload)
            async with AsyncExitStack() as stack:
                headers = req.headers
                body_args: dict[str, Any] = {"json": admission.payload}
                if gateway_url is not None:
                    body_args["follow_redirects"] = False
                if attempt is not None:
                    client = await stack.enter_async_context(bounded_http_client(self._timeout))
                    headers = attempt.claim(admission.payload, headers)
                    body_args = {"content": attempt.body, "follow_redirects": False}
                if telemetry is not None:
                    headers = telemetry.headers(headers, url)
                with telemetry.http_scope() if telemetry is not None else nullcontext():
                    if self._chat_pilot_isolation and api == "chat":
                        self._require_chat_pilot_dispatch_output_tokens(
                            attempt.body if attempt is not None else admission.payload,
                            deployment,
                        )
                    response = await stack.enter_async_context(client.stream(
                        "POST", url, headers=headers, **body_args,
                    ))
                if telemetry is not None:
                    telemetry.http_response(response)
                if attempt is not None:
                    attempt.check_response(response)
                if gateway_url is not None and 300 <= response.status_code < 400:
                    raise ModelGatewayError(502, _STREAM_FAILED, shared_gateway=True)
                yield response, admission

    def _auth_headers(self, correlation_id: str | None) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if correlation_id:
            headers["x-correlation-id"] = correlation_id
        if self._auth_mode == GatewayAuthMode.api_key and self._api_key:
            headers[self._api_key_header] = self._api_key
        elif self._auth_mode == GatewayAuthMode.bearer and self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        self._apply_priority(headers)
        return headers

    def _apply_priority(self, headers: dict[str, str]) -> None:
        """Stamp the server-derived SimpleL7Proxy priority band, if any.

        The band comes from a ContextVar written only by the auth dependency —
        never copied from the inbound request — so a caller cannot promote itself
        into the reserved worker pool. When the feature is off the band is None
        and no header is sent, leaving the proxy on its own default.
        """
        band = get_request_priority()
        if band is not None:
            headers[PRIORITY_HEADER] = str(band)

    def _auth_headers_multipart(self, correlation_id: str | None) -> dict[str, str]:
        """Auth headers WITHOUT a Content-Type: httpx sets the multipart/form-data
        boundary itself for file uploads (transcription). Forcing application/json
        here would corrupt the multipart body."""
        headers: dict[str, str] = {}
        if correlation_id:
            headers["x-correlation-id"] = correlation_id
        if self._auth_mode == GatewayAuthMode.api_key and self._api_key:
            headers[self._api_key_header] = self._api_key
        elif self._auth_mode == GatewayAuthMode.bearer and self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        self._apply_priority(headers)
        return headers

    def _require_chat_pilot_dispatch_output_tokens(
        self, payload: Any, deployment: str,
    ) -> None:

        profile = self._request_catalog().for_deployment(deployment)
        normalized = {"max_tokens": _CHAT_PILOT_REQUIRED_OUTPUT_TOKENS}
        _normalize_params_for_deployment(normalized, deployment, profile)
        _require_chat_pilot_output_tokens(payload, expected_field=next(iter(normalized)))

    def build_request(
        self,
        *,
        deployment: str,
        messages: Sequence[dict[str, Any]],
        params: dict[str, Any] | None = None,
        stream: bool = False,
        include_usage: bool = False,
        correlation_id: str | None = None,
    ) -> GatewayRequest:
        path = self._chat_path.format(deployment=deployment)
        url = f"{self._base}{path if path.startswith('/') else '/' + path}"
        if self._chat_pilot_isolation:
            _require_chat_pilot_output_tokens(params)

        # Caller params first, then every server-owned field, so a crafted
        # ``params`` can neither replace the server-built history nor smuggle in
        # an alternate deployment/stream posture.
        body: dict[str, Any] = {
            **_without_server_owned(params),
            "messages": list(messages),
        }

        profile = self._request_catalog().for_deployment(deployment)
        if profile is not None and profile.api == "decision":
            raise ValueError("Decision deployments cannot serve chat.")
        if profile is not None and profile.conversational and not profile.supportsTools:
            require_text_only(messages, body, profile="catalog")
        _normalize_params_for_deployment(body, deployment, profile)
        if self._chat_pilot_isolation:
            _cap_chat_pilot_output_tokens(body, profile)
            self._require_chat_pilot_dispatch_output_tokens(body, deployment)
        if stream:
            body["stream"] = True
            # Set after merging caller params so it can't be accidentally
            # overridden; only requested when streaming + enabled.
            if include_usage:
                body["stream_options"] = {"include_usage": True}
            else:
                body.pop("stream_options", None)
        if self._style == GatewayProviderStyle.azure_openai_native:
            url = f"{url}?api-version={self._api_version}"
        else:
            body["model"] = deployment

        headers = self._auth_headers(correlation_id)

        return GatewayRequest(url=url, headers=headers, json=body)

    def build_anthropic_request(
        self,
        *,
        deployment: str,
        messages: Sequence[dict[str, Any]],
        params: dict[str, Any] | None = None,
        stream: bool = False,
        correlation_id: str | None = None,
    ) -> GatewayRequest:
        """Build the internal gateway request for a Claude Messages turn.

        The apps bridge uses an issued logical placement and canonical model.
        The legacy transport retains its proxy-facing deployment route.
        """

        profile = self._request_catalog().for_deployment(deployment)
        if self._apps_gateway:
            self._require_thin_operation(deployment, ANTHROPIC_API)
            binding = self._claude_bindings.get(deployment)
            if stream or binding is None or profile is None or self._thin_manifest is None:
                raise ClaudeMessagesError(400)
            try:
                body = build_anthropic_payload(
                    deployment=binding.model, messages=messages,
                    params=constrain_tool_parameters(params), stream=False, profile=profile,
                )
            except ValueError:
                raise ClaudeMessagesError(400) from None
            if profile.maxOutputTokens is not None:
                body["max_tokens"] = min(body["max_tokens"], profile.maxOutputTokens)
            return GatewayRequest(
                url=f"{self._thin_manifest.base_url}{CLAUDE_MESSAGES_PATH}", headers={}, json=body,
            )
        if profile is not None and profile.api == "decision":
            raise ValueError("Decision deployments cannot serve chat.")
        if profile is not None and not profile.runtimeEnabled:
            raise ValueError("The selected model is runtime-disabled.")
        if profile is not None and profile.deploymentTarget == "external-claude" and not self._claude_enabled:
            raise ValueError("External Claude is disabled.")
        path = self._chat_path.format(deployment=deployment)
        url = f"{self._base}{path if path.startswith('/') else '/' + path}"
        return GatewayRequest(
            url=url,
            headers=self._auth_headers(correlation_id),
            json=build_anthropic_payload(
                deployment=deployment,
                messages=messages,
                params=constrain_tool_parameters(params),
                stream=stream,
                profile=profile,
            ),
        )

    def build_responses_request(
        self,
        *,
        deployment: str,
        messages: Sequence[dict[str, Any]],
        params: dict[str, Any] | None = None,
        stream: bool = False,
        correlation_id: str | None = None,
        preserve_output_limit: bool = False,
    ) -> GatewayRequest:
        """Build a Responses API request (``POST {base}/responses``).

        Unlike chat completions, the deployment is the ``model`` field IN THE
        BODY for BOTH provider styles (deployment-in-path 404s on this surface);
        the Azure-native style still appends ``api-version``.
        """
        url = f"{self._base}{_RESPONSES_PATH}"
        instructions, input_items = _messages_to_responses_input(messages)

        profile = self._request_catalog().for_deployment(deployment)
        if profile is not None and profile.api == "decision":
            raise ValueError("Decision deployments cannot serve chat.")
        body: dict[str, Any] = {
            # Caller params FIRST so every server-owned field below wins. This
            # surface is the sharper of the two: ``model``, ``input`` and
            # ``store`` are all real Responses fields, so spreading caller params
            # last would let a caller re-target the deployment, replace the
            # server-built input, and switch provider retention back on.
            **_normalize_params_for_responses(
                _without_server_owned(params),
                sampling_allowed=profile is not None and profile.allows_sampling(params),
                preserve_output_limit=preserve_output_limit,
            ),
            "model": deployment,
            "input": input_items,
            # Opt OUT of provider-side conversation storage. ``store`` defaults to
            # TRUE on this surface (unlike chat completions, which has no such
            # concept), so every Responses turn otherwise leaves a 30-day copy of
            # the user's prompt and the model's output retrievable from
            # ``GET /responses/{id}`` outside the app. Verified live, not assumed.
            # AI4IA keeps conversation state in Cosmos, scoped per user, and this
            # client re-sends the full history each turn rather than chaining with
            # ``previous_response_id`` -- so the retained copy buys nothing and is
            # purely a second, ungoverned store of user content.
            # If turn chaining is ever added, do NOT flip this back: request
            # ``include: ["reasoning.encrypted_content"]`` and pass the encrypted
            # reasoning items forward, which is the stateless-mode equivalent.
            "store": False,
        }
        if instructions:
            body["instructions"] = instructions
        if body.get("tools"):
            # Provider storage remains off. Encrypted reasoning is the documented
            # stateless continuation mechanism for reasoning-model tool loops.
            body["include"] = ["reasoning.encrypted_content"]
        if stream:
            body["stream"] = True
        if self._style == GatewayProviderStyle.azure_openai_native:
            url = f"{url}?api-version={self._api_version}"
        return GatewayRequest(
            url=url, headers=self._auth_headers(correlation_id), json=body
        )

    def build_embed_request(
        self,
        *,
        deployment: str,
        inputs: Sequence[str],
        correlation_id: str | None = None,
    ) -> GatewayRequest:
        """Build the embeddings request, routed through the same gateway/auth as
        chat (APIM forwards any path to the Foundry data plane)."""
        path = self._embeddings_path.format(deployment=deployment)
        url = f"{self._base}{path if path.startswith('/') else '/' + path}"
        body: dict[str, Any] = {"input": list(inputs)}
        if self._style == GatewayProviderStyle.azure_openai_native:
            url = f"{url}?api-version={self._api_version}"
        else:
            body["model"] = deployment
        return GatewayRequest(url=url, headers=self._auth_headers(correlation_id), json=body)

    def build_image_request(
        self,
        *,
        deployment: str,
        prompt: str,
        size: str | None = None,
        n: int = 1,
        extra: dict[str, Any] | None = None,
        api: str = "chat",
        correlation_id: str | None = None,
        model_id: str | None = None,
        apps_lane: bool = False,
    ) -> GatewayRequest:
        """Build an image-generation request. Uses the image-specific api-version
        (image models may track a different supported version than chat) and the
        same gateway/auth path the chat + embeddings calls use.

        ``extra`` is for trusted, internally-constructed parameters only; the
        public router builds it from an explicit allowlist and never forwards
        arbitrary client keys. ``model_id`` is the catalog model id; provider
        behavior keys on it rather than on an opaque deployment name.
        """
        path = self._images_path.format(deployment=deployment)
        url = f"{self._base}{path if path.startswith('/') else '/' + path}"
        if api == BFL_API and apps_lane:
            # The gateway owns every provider field; send only the issued name.
            try:
                body = apps_flux_image_body(
                    model=deployment, prompt=prompt, n=n, size=size, extra=extra,
                )
            except AppsFluxImageError as exc:
                raise ModelGatewayError(400, str(exc), shared_gateway=True) from None
        elif api == BFL_API:
            body = {
                "model": deployment.lower(),
                "prompt": prompt,
                "num_images": n,
                "output_format": "png",
                # Server-owned: callers cannot relax the provider safety posture.
                "safety_tolerance": 2,
            }
            if size:
                width, height = size.split("x", maxsplit=1)
                body["width"] = int(width)
                body["height"] = int(height)
        elif api == "mai":
            if n != 1:
                raise ValueError("MAI generation supports exactly one image per request.")
            width, height = (size or "1024x1024").split("x", maxsplit=1)
            body = {
                "model": deployment,
                "prompt": prompt,
                "width": int(width),
                "height": int(height),
            }
            if (model_id or "").lower().startswith("mai-image-2.6") or deployment.lower().startswith(
                "mai-image-2.6"
            ):
                # Provider-side search is not an approved image tool capability.
                body["web_grounding"] = False
                body["auto_aspect_ratio"] = False
        else:
            body = {"prompt": prompt, "n": n, **(extra or {})}
            if size:
                body["size"] = size
        if self._style == GatewayProviderStyle.azure_openai_native:
            url = f"{url}?api-version={self._image_api_version}"
        elif api != BFL_API:
            body["model"] = deployment
        return GatewayRequest(url=url, headers=self._auth_headers(correlation_id), json=body)

    async def generate_image(
        self,
        *,
        deployment: str,
        prompt: str,
        size: str | None = None,
        n: int = 1,
        extra: dict[str, Any] | None = None,
        api: str = "chat",
        correlation_id: str | None = None,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        """Generate one or more images; returns the parsed provider JSON
        (``{data: [{b64_json}], usage, ...}``). Uses the longer image timeout."""
        apps_lane = self._thin_selected(deployment)
        if apps_lane:
            profile = self._thin_catalog.for_deployment(deployment) if self._thin_catalog else None
            if profile is None or profile.category != "image" or profile.api != api:
                raise ModelGatewayError(
                    400, "Thin gateway image model or operation is unavailable.", shared_gateway=True,
                )
        req = self.build_image_request(
            deployment=deployment,
            prompt=prompt,
            size=size,
            n=n,
            extra=extra,
            api=api,
            correlation_id=correlation_id,
            model_id=model_id,
            apps_lane=apps_lane,
        )
        req, shared_gateway_url = await self._shared_provider_request(
            req, deployment=deployment, scope="images",
        )
        if self._http is not None:
            client, owned = self._http, False
        else:
            client, owned = self._new_client(timeout=self._image_timeout), True
        telemetry = self._model_telemetry.start(deployment, "image", extended=True)
        try:
            if shared_gateway_url is not None:
                try:
                    resp = await self._post(
                        client, surface="image", deployment=deployment, payload=req.json,
                        url=req.url, gateway_url=shared_gateway_url,
                        headers=req.headers, json=req.json, timeout=self._image_timeout,
                        telemetry=telemetry,
                    )
                except (httpx.HTTPError, TimeoutError):
                    raise ModelGatewayError(
                        502, _SHARED_UNKNOWN_OUTCOME, shared_gateway=True,
                    ) from None
            else:
                resp = await self._post(
                    client, surface="image", deployment=deployment, payload=req.json,
                    url=req.url, headers=req.headers, json=req.json, timeout=self._image_timeout,
                    telemetry=telemetry,
                )
            if resp.status_code >= 400:
                raise ModelGatewayError(
                    resp.status_code, _REQUEST_FAILED if shared_gateway_url else resp.text,
                    retry_after_seconds=(
                        _retry_after_seconds(resp, shared=True) if shared_gateway_url else None
                    ),
                    shared_gateway=shared_gateway_url is not None,
                )
            if shared_gateway_url is None:
                result = resp.json()
                telemetry.completed_response(result)
                return result
            try:
                result = resp.json()
            except ValueError:
                result = None
            if not isinstance(result, dict):
                # Legacy lets this escape unmetered; shared keeps that accounting
                # but fails as a sanitized, flagged terminal error.
                raise ModelGatewayError(
                    502, _REQUEST_FAILED, shared_gateway=True, provider_responded=True,
                )
            telemetry.completed_response(result)
            return result
        except BaseException as exc:
            telemetry.error(exc)
            raise
        finally:
            telemetry.finish()
            if owned:
                await client.aclose()

    def image_edit_url(self, deployment: str) -> str:
        """The image-edit endpoint URL (path + edit api-version for native)."""
        path = self._image_edits_path.format(deployment=deployment)
        url = f"{self._base}{path if path.startswith('/') else '/' + path}"
        if self._style == GatewayProviderStyle.azure_openai_native:
            url = f"{url}?api-version={self._image_edit_api_version}"
        return url

    async def edit_image(
        self,
        *,
        deployment: str,
        prompt: str,
        image: bytes,
        image_content_type: str,
        mask: bytes | None = None,
        size: str | None = None,
        quality: str | None = None,
        n: int = 1,
        api: str = "chat",
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        """Edit one image through the Azure OpenAI ``images/edits`` operation.

        The request is multipart/form-data (the provider rejects JSON): the source
        ``image`` file, an optional PNG ``mask`` whose alpha-zero pixels mark the
        region to change, and the text fields. The bytes cross the governed
        gateway unparsed; the shared admission seam sees a digest descriptor of
        the files, never the files themselves. Returns the parsed provider JSON
        (``{data: [{b64_json}], usage, ...}``). Uses the longer image timeout.
        """
        if api != "chat":
            raise ValueError("Image edits use the Azure OpenAI image surface only.")
        if image_content_type not in {"image/png", "image/jpeg"}:
            raise ValueError("Image edits accept only PNG or JPEG sources.")
        url = self.image_edit_url(deployment)
        data: dict[str, str] = {"prompt": prompt, "n": str(n)}
        if size:
            data["size"] = size
        if quality:
            data["quality"] = quality
        if self._style != GatewayProviderStyle.azure_openai_native:
            data["model"] = deployment
        extension = "png" if image_content_type == "image/png" else "jpg"
        files: list[tuple[str, tuple[str, bytes, str]]] = [
            ("image", (f"image.{extension}", image, image_content_type)),
        ]
        if mask is not None:
            files.append(("mask", ("mask.png", mask, "image/png")))
        payload: dict[str, Any] = {
            "operation": "images/edits",
            **{key: value for key, value in data.items() if key != "model"},
            "image": {
                "sha256": hashlib.sha256(image).hexdigest(),
                "bytes": len(image),
                "contentType": image_content_type,
            },
            "mask": (
                {"sha256": hashlib.sha256(mask).hexdigest(), "bytes": len(mask)}
                if mask is not None else None
            ),
        }
        url, headers, shared_gateway_url = await self._shared_multipart_request(
            url, self._auth_headers_multipart(correlation_id),
            deployment=deployment, scope="image_edits", edit=True,
        )
        if self._http is not None:
            client, owned = self._http, False
        else:
            client, owned = self._new_client(timeout=self._image_timeout), True
        telemetry = self._model_telemetry.start(deployment, "image_edits", extended=True)
        try:
            try:
                resp = await self._post(
                    client, url, surface="image", deployment=deployment, payload=payload,
                    gateway_url=shared_gateway_url,
                    headers=headers, data=data, files=files, timeout=self._image_timeout,
                    telemetry=telemetry,
                )
            except (httpx.HTTPError, TimeoutError):
                if shared_gateway_url is None:
                    raise
                raise ModelGatewayError(
                    502, _SHARED_UNKNOWN_OUTCOME, shared_gateway=True,
                ) from None
            if resp.status_code >= 400:
                raise ModelGatewayError(
                    resp.status_code, _REQUEST_FAILED if shared_gateway_url else resp.text,
                    shared_gateway=shared_gateway_url is not None,
                )
            try:
                result = resp.json()
                telemetry.completed_response(result)
                return result
            except ValueError:
                if shared_gateway_url is None:
                    raise
                # A 200 the provider answered stays a provider-completed outcome
                # (ImageEditService meters it); only the decoder detail is dropped.
                raise ValueError(_REQUEST_FAILED) from None
        except BaseException as exc:
            telemetry.error(exc)
            raise
        finally:
            telemetry.finish()
            if owned:
                await client.aclose()

    def build_document_ocr_request(
        self,
        *,
        deployment: str,
        data: bytes,
        content_type: str,
        correlation_id: str | None = None,
    ) -> GatewayRequest:
        """Build a Mistral document/OCR request through the governed gateway.

        The apps lane binds the manifest-owned canonical name in both path and
        body and drops the legacy query. The gateway owns the provider version;
        this request never establishes the version actually used.
        """

        url = (
            f"{self._base}/deployments/{deployment}/document/ocr"
            f"?api-version={self._api_version}"
        )
        media_type = (content_type or "application/octet-stream").split(";", 1)[
            0
        ].strip()
        encoded = base64.b64encode(data).decode("ascii")
        is_image = media_type.startswith("image/")
        url_key = "image_url" if is_image else "document_url"
        body = {
            "model": deployment.lower(),
            "document": {
                "type": url_key,
                url_key: f"data:{media_type};base64,{encoded}",
            },
            "include_image_base64": False,
            "table_format": "markdown",
        }
        return GatewayRequest(
            url=url,
            headers=self._auth_headers(correlation_id),
            json=body,
        )

    async def analyze_document(
        self,
        *,
        deployment: str,
        data: bytes,
        content_type: str,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        req = self.build_document_ocr_request(
            deployment=deployment,
            data=data,
            content_type=content_type,
            correlation_id=correlation_id,
        )
        req, shared_gateway_url = await self._shared_provider_request(
            req, deployment=deployment, scope="document_ocr",
        )
        if self._http is not None:
            client, owned = self._http, False
        else:
            client, owned = self._new_client(timeout=self._image_timeout), True
        telemetry = self._model_telemetry.start(deployment, "document", extended=True)
        # Captured only when a provider/gateway HTTP response was actually
        # received; a pure transport failure leaves this empty and nothing is
        # logged, since there is no gateway metadata to report.
        gw_response: dict[str, Any] = {}

        def _capture_gw_response(resp: httpx.Response) -> None:
            gw_response["status"] = resp.status_code
            gw_response["headers"] = resp.headers

        pages: int | None = None
        try:
            if shared_gateway_url is not None:
                try:
                    response = await self._post(
                        client, req.url, surface="document", deployment=deployment,
                        payload=req.json, gateway_url=shared_gateway_url,
                        scope="document_ocr",
                        headers=req.headers, json=req.json, timeout=self._image_timeout,
                        telemetry=telemetry, on_response=_capture_gw_response,
                    )
                except (httpx.HTTPError, TimeoutError):
                    raise ModelGatewayError(
                        502, _SHARED_UNKNOWN_OUTCOME, shared_gateway=True,
                    ) from None
            else:
                response = await self._post(
                    client, req.url, surface="document", deployment=deployment, payload=req.json,
                    headers=req.headers,
                    json=req.json,
                    timeout=self._image_timeout,
                    telemetry=telemetry,
                    on_response=_capture_gw_response,
                )
            if response.status_code >= 400:
                # The provider body can echo the base64 document back at us, so
                # only a bounded prefix is carried; callers reduce this further to
                # a status-only message before anything is logged or persisted.
                raise ModelGatewayError(
                    response.status_code,
                    _REQUEST_FAILED if shared_gateway_url else response.text[:200],
                    shared_gateway=shared_gateway_url is not None,
                    provider_responded=True,
                )
            try:
                parsed = response.json()
            except ValueError as exc:
                # A 2xx with a non-JSON body means the provider ran (and will bill)
                # but we cannot read the result. Surface it as a gateway error so
                # the Mistral client records a provider-completed failure instead of
                # letting a raw JSONDecodeError escape as an opaque ingest crash.
                raise ModelGatewayError(
                    502, "malformed provider document response",
                    shared_gateway=shared_gateway_url is not None,
                    provider_responded=True,
                ) from exc
            if shared_gateway_url is not None and not isinstance(parsed, dict):
                # Same answered-but-unreadable outcome for JSON that is not an
                # object; the legacy path keeps returning it unchanged.
                raise ModelGatewayError(
                    502, "malformed provider document response",
                    shared_gateway=True, provider_responded=True,
                )
            if isinstance(parsed, dict) and isinstance(parsed.get("pages"), list):
                pages = len(parsed["pages"])
            telemetry.completed_response(parsed)
            return parsed
        except BaseException as exc:
            telemetry.error(exc)
            raise
        finally:
            if "status" in gw_response:
                log_mistral_ocr_gateway_response(
                    gw_response["status"], gw_response.get("headers", {}),
                    deployment=deployment, request_bytes=len(data), pages=pages,
                )
            telemetry.finish()
            if owned:
                await client.aclose()

    def build_speech_request(
        self,
        *,
        deployment: str,
        text: str,
        voice: str,
        response_format: str,
        extra: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> GatewayRequest:
        """Build a text-to-speech request. JSON body ``{input, voice,
        response_format, model}``; uses the audio api-version. The deployment is
        carried in the path for Azure-native style, but the ``model`` field is
        ALSO required in the body: gpt-4o-mini-tts speech (on the 2025 audio
        api-version) rejects the request with ``missing_required_parameter``
        otherwise. openai-compatible style relies on ``model`` in the body."""
        path = self._speech_path.format(deployment=deployment)
        url = f"{self._base}{path if path.startswith('/') else '/' + path}"
        body: dict[str, Any] = {
            "input": text,
            "voice": voice,
            "response_format": response_format,
            "model": deployment,
            **(extra or {}),
        }
        if self._style == GatewayProviderStyle.azure_openai_native:
            url = f"{url}?api-version={self._audio_api_version}"
        return GatewayRequest(url=url, headers=self._auth_headers(correlation_id), json=body)

    async def synthesize_speech(
        self,
        *,
        deployment: str,
        text: str,
        voice: str,
        response_format: str,
        extra: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> bytes:
        """Synthesize speech; returns the raw audio bytes (mp3/wav/...). Uses the
        audio timeout (synthesis can take longer than a chat turn)."""
        req = self.build_speech_request(
            deployment=deployment,
            text=text,
            voice=voice,
            response_format=response_format,
            extra=extra,
            correlation_id=correlation_id,
        )
        if self._thin_selected(deployment):
            # Apps lane: exactly model/input/voice/response_format, one attempt.
            try:
                exact = apps_speech_body(
                    model=deployment, text=text, voice=voice,
                    response_format=response_format, extra=extra,
                )
            except AppsSpeechRequestError as exc:
                raise ModelGatewayError(
                    400, f"invalid_speech_request: {exc}", shared_gateway=True,
                ) from None
            req = GatewayRequest(url=req.url, headers=req.headers, json=exact)
        req, shared_gateway_url = await self._shared_provider_request(
            req, deployment=deployment, scope="speech",
        )
        if self._http is not None:
            client, owned = self._http, False
        else:
            client, owned = self._new_client(timeout=self._audio_timeout), True
        telemetry = self._model_telemetry.start(deployment, "speech", extended=True)
        try:
            try:
                resp = await self._post(
                    client, req.url, surface="speech", deployment=deployment, payload=req.json,
                    gateway_url=shared_gateway_url, headers=req.headers, json=req.json,
                    timeout=self._audio_timeout, telemetry=telemetry,
                )
            except (httpx.HTTPError, TimeoutError):
                if shared_gateway_url is None:
                    raise
                raise ModelGatewayError(
                    502, _SHARED_UNKNOWN_OUTCOME, shared_gateway=True,
                ) from None
            if resp.status_code >= 400:
                raise ModelGatewayError(
                    resp.status_code, _REQUEST_FAILED if shared_gateway_url else resp.text,
                    shared_gateway=shared_gateway_url is not None,
                )
            # Binary audio passes through byte-for-byte on either route.
            telemetry.completed_response()
            return resp.content
        except BaseException as exc:
            telemetry.error(exc)
            raise
        finally:
            telemetry.finish()
            if owned:
                await client.aclose()

    def transcription_url(self, deployment: str) -> str:
        """The transcription endpoint URL (path + audio api-version for native)."""
        path = self._transcription_path.format(deployment=deployment)
        url = f"{self._base}{path if path.startswith('/') else '/' + path}"
        if self._style == GatewayProviderStyle.azure_openai_native:
            url = f"{url}?api-version={self._audio_api_version}"
        return url

    async def transcribe(
        self,
        *,
        deployment: str,
        audio: bytes,
        filename: str,
        content_type: str,
        language: str | None = None,
        response_format: str = "json",
        prompt: str | None = None,
        temperature: float | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        """Send multipart audio once. Apps-lane transcription uses only its issued path,
        fixed framing and JSON text; legacy compatible routes retain ``model``."""
        url = self.transcription_url(deployment)
        data: dict[str, str] = {"response_format": response_format}
        if language:
            data["language"] = language
        if prompt is not None:
            data["prompt"] = prompt
        if temperature is not None:
            if not math.isfinite(temperature) or not 0 <= temperature <= 1:
                raise ModelGatewayError(400, "Invalid transcription temperature.")
            data["temperature"] = str(temperature)
        thin = self._thin_selected(deployment)
        post_kwargs: dict[str, Any]
        if thin:
            manifest = self._thin_manifest
            if (
                not self._thin_transcription
                or not self._apps_gateway or manifest is None
                or manifest.model_operations is None
            ):
                raise ModelGatewayError(400, "Transcription is unavailable.", shared_gateway=True)
            self._require_thin_path(deployment, TRANSCRIPTION_OPERATION_PATH)
            catalog = self._request_catalog()
            profile = catalog.for_deployment(deployment)
            if profile is None or not catalog.available(profile):
                raise ModelGatewayError(400, "Transcription is unavailable.", shared_gateway=True)
            body, headers = _thin_transcription_body(
                audio=audio, filename=filename, content_type=content_type, data=data,
            )
            if no_replay_selected():
                raise QuotaError("Shared routing is unavailable for no-replay dispatches.")
            headers["Authorization"] = f"Bearer {await self._shared_token(manifest)}"
            url = f"{manifest.base_url}{TRANSCRIPTION_OPERATION_PATH.format(deployment=deployment)}"
            shared_gateway_url = manifest.base_url
            post_kwargs = {"headers": headers, "content": body}
        else:
            if self._style != GatewayProviderStyle.azure_openai_native:
                data["model"] = deployment
            files = {"file": (filename, audio, content_type)}
            url, headers, shared_gateway_url = await self._shared_multipart_request(
                url, self._auth_headers_multipart(correlation_id),
                deployment=deployment, scope="transcription",
            )
            post_kwargs = {"headers": headers, "data": data, "files": files}
        metadata = {key: value for key, value in data.items() if not thin or key != "prompt"}
        if thin and prompt is not None:
            metadata["promptDigest"] = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        if self._http is not None:
            client, owned = self._http, False
        else:
            client, owned = self._new_client(timeout=self._audio_timeout), True
        timeout = (
            httpx.Timeout(self._audio_timeout, read=max(self._audio_timeout, TRANSCRIPTION_BACKEND_TIMEOUT_SECONDS))
            if thin else self._audio_timeout
        )
        telemetry = self._model_telemetry.start(deployment, "transcription", extended=True)
        try:
            try:
                resp = await self._post(
                    client, url, surface="transcription", deployment=deployment,
                    payload={**metadata, "audioDigest": hashlib.sha256(audio).hexdigest(),
                             "filename": filename, "contentType": content_type},
                    gateway_url=shared_gateway_url,
                    timeout=timeout, telemetry=telemetry, **post_kwargs,
                )
            except (httpx.HTTPError, TimeoutError):
                if shared_gateway_url is None:
                    raise
                raise ModelGatewayError(
                    502, _SHARED_UNKNOWN_OUTCOME, shared_gateway=True,
                ) from None
            if resp.status_code >= 400:
                raise ModelGatewayError(
                    resp.status_code, _REQUEST_FAILED if shared_gateway_url else resp.text,
                    shared_gateway=shared_gateway_url is not None,
                )
            # response_format=json -> JSON object. A non-JSON 200 means an upstream
            # misroute (e.g. an HTML error page); only trust plain text when text
            # was explicitly requested, otherwise treat it as a gateway failure.
            try:
                result = resp.json()
            except ValueError:
                if response_format == "text":
                    telemetry.completed_response()
                    return {"text": resp.text}
                raise ModelGatewayError(
                    502, "Unexpected non-JSON transcription response",
                    shared_gateway=shared_gateway_url is not None,
                ) from None
            if thin:
                if not isinstance(result, dict) or not isinstance(result.get("text"), str):
                    raise ModelGatewayError(502, "Transcription returned no text.", shared_gateway=True)
                telemetry.completed_response(result)
                reply = {"text": result["text"]}
                if (
                    resp.is_success
                    and len(resp.content) <= TRANSCRIPTION_MAX_USAGE_RESPONSE_BYTES
                    and resp.headers.get("content-encoding", "").strip().lower() in {"", "identity"}
                ):
                    usage = result.get("usage")
                    seconds = usage.get("seconds") if isinstance(usage, dict) else None
                    if (
                        isinstance(seconds, (int, float)) and not isinstance(seconds, bool)
                        and 0 <= seconds <= TRANSCRIPTION_MAX_USAGE_SECONDS
                    ):
                        reply["audio_seconds"] = seconds
                return reply
            if shared_gateway_url is None or isinstance(result, dict):
                telemetry.completed_response(result)
                return result
            if response_format == "text":
                telemetry.completed_response()
                return {"text": resp.text}
            # Legacy returns any JSON value; the shared lane accepts only an object.
            raise ModelGatewayError(502, _REQUEST_FAILED, shared_gateway=True)
        except BaseException as exc:
            telemetry.error(exc)
            raise
        finally:
            telemetry.finish()
            if owned:
                await client.aclose()

    def _client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._http is not None:
            return self._http, False
        return self._new_client(timeout=self._timeout), True

    def _new_client(
        self, *, timeout: float, follow_redirects: bool = False,
    ) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=follow_redirects,
            trust_env=not (self._chat_pilot_isolation or self._thin_mode),
        )

    async def complete(
        self,
        *,
        deployment: str,
        messages: Sequence[dict[str, Any]],
        params: dict[str, Any] | None = None,
        correlation_id: str | None = None,
        api: str = "chat",
        shared_gateway_eligible: bool = False,
        shared_gateway_sku: str | None = None,
        preserve_output_limit: bool = False,
    ) -> dict[str, Any]:
        resolved_api = _resolved_api(api, deployment)
        apps_claude = resolved_api == ANTHROPIC_API and self._apps_gateway
        self._guard_thin_params(deployment, resolved_api, params)
        self._guard_chat_pilot_dispatch(
            resolved_api, deployment, shared_gateway_eligible, shared_gateway_sku,
            streaming=False,
        )
        if resolved_api == "responses":
            req = self.build_responses_request(
                deployment=deployment,
                messages=messages,
                params=params,
                stream=False,
                correlation_id=correlation_id,
                preserve_output_limit=preserve_output_limit,
            )
        elif resolved_api == ANTHROPIC_API:
            req = self.build_anthropic_request(
                deployment=deployment,
                messages=messages,
                params=params,
                stream=False,
                correlation_id=correlation_id,
            )
        else:
            req = self.build_request(
                deployment=deployment,
                messages=messages,
                params=params,
                stream=False,
                correlation_id=correlation_id,
            )
        req, shared_gateway_url = await self._shared_request(
            req,
            deployment=deployment,
            api=resolved_api,
            eligible=shared_gateway_eligible,
            sku=shared_gateway_sku,
        )

        evidence = begin_model_call(deployment, resolved_api, catalog=self._request_catalog())
        if evidence is not None:
            evidence.request(req.json)
        client, owned = self._client()
        timing = current_chat_timing()
        timing_started = timing.gateway_started() if timing is not None else None
        telemetry = self._model_telemetry.start(deployment, resolved_api)
        try:
            try:
                resp = await self._post(
                    client, req.url, surface="chat", deployment=deployment, payload=req.json,
                    api=resolved_api, evidence=evidence, telemetry=telemetry,
                    gateway_url=shared_gateway_url,
                    usage_verified=(
                        shared_gateway_url is None
                        or bool(
                            self._shared_manifest
                            and self._shared_manifest.terminal_usage_verified
                        )
                    ),
                    headers=req.headers, json=req.json,
                )
            except httpx.HTTPError as exc:
                if apps_claude:
                    status = 504 if isinstance(exc, httpx.TimeoutException) else 502
                    raise ClaudeMessagesError(status) from None
                # A shared transport failure is an unknown outcome; flag it so no
                # caller treats it as a pre-dispatch failure and replays.
                raise ModelGatewayError(
                    502, _REQUEST_FAILED, shared_gateway=shared_gateway_url is not None,
                ) from exc
            if resp.status_code >= 400:
                retry_after = _retry_after_seconds(resp, shared=True) if shared_gateway_url else None
                raise ModelGatewayError(
                    resp.status_code,
                    _REQUEST_FAILED if shared_gateway_url else resp.text,
                    retry_after_seconds=retry_after,
                    shared_gateway=shared_gateway_url is not None,
                )
            try:
                data = resp.json()
            except ValueError as exc:
                if apps_claude:
                    raise ClaudeMessagesError(502) from None
                raise ModelGatewayError(
                    502, _REQUEST_FAILED, shared_gateway=shared_gateway_url is not None,
                ) from exc
            if not isinstance(data, dict):
                if apps_claude:
                    raise ClaudeMessagesError(502)
                raise ModelGatewayError(
                    502, _REQUEST_FAILED, shared_gateway=shared_gateway_url is not None,
                )
            if apps_claude and (
                data.get("type") != "message" or not isinstance(data.get("content"), list)
            ):
                raise ClaudeMessagesError(502)
            telemetry.response_metadata(data)
            if evidence is not None:
                evidence.response_metadata(data)
            if (
                shared_gateway_url is not None
                and self._shared_manifest is not None
                and not self._shared_manifest.terminal_usage_verified
            ):
                data.pop("usage", None)
            if not tools_allowed() and contains_tool_output(data):
                raise ModelGatewayError(502, "Provider returned a tool on a tool-free request.")
            if resolved_api == "responses":
                if data.get("status") == "failed":
                    err = (data.get("error") or {}).get("message") or "responses failed"
                    raise ModelGatewayError(502, err, shared_gateway=shared_gateway_url is not None)
                data = _responses_json_to_chat(data)
            elif resolved_api == ANTHROPIC_API:
                if data.get("type") == "error":
                    err = (data.get("error") or {}).get("message")
                    raise ModelGatewayError(502, err or _REQUEST_FAILED)
                data = anthropic_json_to_chat(data)
            elif "usage" in data:
                data["usage"] = capture_usage(data["usage"], api="chat")
            _remove_reasoning_content(data)
            if evidence is not None:
                evidence.report_usage(data.get("usage"), completed=True)
            telemetry.usage(data.get("usage"), completed=True)
            return data
        except BaseException as exc:
            if isinstance(exc, ModelGatewayError) and self._thin_selected(deployment):
                exc.shared_gateway = True
            telemetry.error(exc)
            raise
        finally:
            telemetry.finish(evidence)
            if timing is not None and timing_started is not None:
                timing.gateway_finished(timing_started)
            if owned:
                await client.aclose()

    async def embed(
        self,
        *,
        deployment: str,
        inputs: Sequence[str],
        correlation_id: str | None = None,
    ) -> list[list[float]]:
        """Return one embedding vector per input, order-aligned to ``inputs``."""
        if not inputs:
            return []
        req = self.build_embed_request(
            deployment=deployment, inputs=inputs, correlation_id=correlation_id
        )
        options = self.shared_gateway_options(deployment, "embedding", scope="embeddings")
        req, shared_gateway_url = await self._shared_request(
            req, deployment=deployment, api="embedding",
            eligible=options.get("shared_gateway_eligible", False),
            sku=options.get("shared_gateway_sku"),
        )
        client, owned = self._client()
        telemetry = self._model_telemetry.start(deployment, "embedding", extended=True)
        try:
            try:
                resp = await self._post(
                    client, req.url, surface="embedding", deployment=deployment, payload=req.json,
                    headers=req.headers, json=req.json,
                    gateway_url=shared_gateway_url,
                    telemetry=telemetry,
                )
            except httpx.HTTPError as exc:
                # Same convention as chat: a transport failure is an unknown
                # outcome, surfaced as a gateway error and never retried here.
                raise ModelGatewayError(
                    502, _REQUEST_FAILED, shared_gateway=shared_gateway_url is not None,
                ) from exc
            if resp.status_code >= 400:
                raise ModelGatewayError(
                    resp.status_code, _REQUEST_FAILED if shared_gateway_url else resp.text,
                    retry_after_seconds=(
                        _retry_after_seconds(resp, shared=True) if shared_gateway_url else None
                    ),
                    shared_gateway=shared_gateway_url is not None,
                )
            try:
                body = resp.json()
            except ValueError:
                body = None
            vectors = _embedding_vectors(body, len(inputs))
            if vectors is None:
                raise ModelGatewayError(
                    502, _INVALID_EMBEDDING, shared_gateway=shared_gateway_url is not None,
                    provider_responded=True,
                )
            telemetry.completed_response(body)
            return vectors
        except BaseException as exc:
            telemetry.error(exc)
            raise
        finally:
            telemetry.finish()
            if owned:
                await client.aclose()

    async def stream(
        self,
        *,
        deployment: str,
        messages: Sequence[dict[str, Any]],
        params: dict[str, Any] | None = None,
        correlation_id: str | None = None,
        api: str = "chat",
        shared_gateway_eligible: bool = False,
        shared_gateway_sku: str | None = None,
    ) -> AsyncGenerator[ChatChunk, None]:
        if self._apps_gateway:
            data = await self.complete(
                deployment=deployment, messages=messages, params=params,
                correlation_id=correlation_id, api=api,
                shared_gateway_eligible=shared_gateway_eligible,
                shared_gateway_sku=shared_gateway_sku,
            )
            choices = data.get("choices") or []
            for choice in choices:
                message = choice.get("message") or {}
                delta = dict(message)
                delta.pop("role", None)
                if isinstance(delta.get("tool_calls"), list):
                    delta["tool_calls"] = [
                        {**call, "index": index}
                        for index, call in enumerate(delta["tool_calls"])
                    ]
                chunk_choice: dict[str, Any] = {"delta": delta}
                if _resolved_api(api, deployment) == ANTHROPIC_API:
                    reason = choice.get("finish_reason")
                    if reason in ("stop", "length", "tool_calls", "pause_turn", "refusal"):
                        chunk_choice["finish_reason"] = reason
                yield ChatChunk(
                    delta=message.get("content") or "",
                    raw=json.dumps({"choices": [chunk_choice]}),
                    safety=parse_safety(data),
                )
            yield ChatChunk(
                done=True, raw="[DONE]", usage=data.get("usage"),
                incomplete=data.get("_responses_status") == "incomplete",
                incompleteReason=data.get("_responses_incomplete_reason"),
                response_output_items=data.get(RESPONSES_OUTPUT_ITEMS_KEY),
            )
            return
        timing = current_chat_timing()
        timing_started = timing.gateway_started() if timing is not None else None
        client: httpx.AsyncClient | None = None
        owned = False
        telemetry: ModelSpan | None = None
        evidence: CapturedModelCall | None = None
        try:
            resolved_api = _resolved_api(api, deployment)
            self._guard_thin_params(deployment, resolved_api, params)
            self._guard_chat_pilot_dispatch(
                resolved_api, deployment, shared_gateway_eligible, shared_gateway_sku,
                streaming=True,
            )
            telemetry = self._model_telemetry.start(deployment, resolved_api)

            evidence = begin_model_call(deployment, resolved_api, catalog=self._request_catalog())
            if resolved_api == "responses":
                async with aclosing(
                    self._stream_responses(
                        deployment=deployment,
                        messages=messages,
                        params=params,
                        correlation_id=correlation_id,
                        evidence=evidence,
                        telemetry=telemetry,
                        shared_gateway_eligible=shared_gateway_eligible,
                        shared_gateway_sku=shared_gateway_sku,
                    )
                ) as response_stream:
                    async for chunk in response_stream:
                        if evidence is not None:
                            evidence.report_usage(chunk.usage, completed=chunk.done)
                        telemetry.usage(chunk.usage, completed=chunk.done)
                        yield chunk
                return
            if resolved_api == ANTHROPIC_API:
                async with aclosing(
                    self._stream_anthropic(
                        deployment=deployment,
                        messages=messages,
                        params=params,
                        correlation_id=correlation_id,
                        evidence=evidence,
                        telemetry=telemetry,
                    )
                ) as anthropic_stream:
                    async for chunk in anthropic_stream:
                        if not tools_allowed() and chunk.raw:
                            raw = json.loads(chunk.raw)
                            if contains_tool_output(raw):
                                raise ModelGatewayError(
                                    502, "Provider returned a tool on a tool-free request."
                                )
                        if evidence is not None:
                            evidence.report_usage(chunk.usage, completed=chunk.done)
                        telemetry.usage(chunk.usage, completed=chunk.done)
                        yield chunk
                return
            client, owned = self._client()
            # Request token usage in the stream when enabled, but never let an
            # unsupported ``stream_options`` break streaming: if the FIRST attempt
            # is rejected with 400 (before any bytes are yielded), retry once
            # without it. 400 is the unsupported-parameter signal; other statuses
            # (401/403/429/5xx) are not param-related and propagate immediately.
            attempts = (
                [True, False]
                if (
                    self._stream_include_usage
                    and not no_replay_selected()
                    and not self._thin_selected(deployment)
                    and not (
                        self._shared_enabled
                        and shared_gateway_eligible
                        and resolved_api in {"chat", "responses"}
                    )
                )
                else [self._stream_include_usage]
            )
            for attempt_idx, include_usage in enumerate(attempts):
                req = self.build_request(
                    deployment=deployment,
                    messages=messages,
                    params=params,
                    stream=True,
                    include_usage=include_usage,
                    correlation_id=correlation_id,
                )
                req, shared_gateway_url = await self._shared_request(
                    req,
                    deployment=deployment,
                    api=resolved_api,
                    eligible=shared_gateway_eligible,
                    sku=shared_gateway_sku,
                )
                if evidence is not None:
                    evidence.request(req.json)
                is_last = attempt_idx == len(attempts) - 1
                async with self._stream_request(
                    client, req, deployment=deployment, evidence=evidence, telemetry=telemetry,
                    gateway_url=shared_gateway_url,
                ) as (resp, admission):
                    if resp.status_code >= 400:
                        body = await resp.aread()
                        detail = body.decode("utf-8", "replace")
                        if (
                            shared_gateway_url is None
                            and include_usage and not is_last and resp.status_code == 400
                        ):
                            # Likely stream_options unsupported; fall back cleanly.
                            continue
                        retry_after = _retry_after_seconds(resp, shared=True) if shared_gateway_url else None
                        raise ModelGatewayError(
                            resp.status_code,
                            _STREAM_FAILED if shared_gateway_url else detail,
                            retry_after_seconds=retry_after,
                            shared_gateway=shared_gateway_url is not None,
                        )
                    async for line in resp.aiter_lines():
                        chunk = parse_sse_line(line, telemetry=telemetry, evidence=evidence)
                        if chunk is not None:
                            if (
                                shared_gateway_url is not None
                                and self._shared_manifest is not None
                                and not self._shared_manifest.terminal_usage_verified
                            ):
                                chunk.usage = None
                            admission.report(chunk.usage, complete=chunk.done)
                            if evidence is not None:
                                evidence.report_usage(chunk.usage, completed=chunk.done)
                            telemetry.usage(chunk.usage, completed=chunk.done)
                            yield chunk
                            if chunk.done:
                                return
                    return
        except httpx.HTTPError as exc:
            if telemetry is not None:
                telemetry.error(exc)
            raise ModelGatewayError(
                502, _STREAM_FAILED, shared_gateway=self._thin_selected(deployment),
            ) from exc
        except BaseException as exc:
            if isinstance(exc, ModelGatewayError) and self._thin_selected(deployment):
                exc.shared_gateway = True
            if telemetry is not None:
                telemetry.error(exc)
            raise
        finally:
            if telemetry is not None:
                telemetry.finish(evidence)
            if timing is not None and timing_started is not None:
                timing.gateway_finished(timing_started)
            if owned and client is not None:
                await client.aclose()

    async def _stream_anthropic(
        self,
        *,
        deployment: str,
        messages: Sequence[dict[str, Any]],
        params: dict[str, Any] | None = None,
        correlation_id: str | None = None,
        evidence: CapturedModelCall | None = None,
        telemetry: ModelSpan | None = None,
    ) -> AsyncGenerator[ChatChunk, None]:
        """Translate Claude Messages SSE frames into chat-shaped chunks."""
        client, owned = self._client()
        state = AnthropicStreamState()
        try:
            req = self.build_anthropic_request(
                deployment=deployment,
                messages=messages,
                params=params,
                stream=True,
                correlation_id=correlation_id,
            )
            if evidence is not None:
                evidence.request(req.json)
            async with self._stream_request(
                client, req, deployment=deployment, evidence=evidence, telemetry=telemetry,
                api=ANTHROPIC_API,
            ) as (resp, admission):
                if resp.status_code >= 400:
                    body = await resp.aread()
                    raise ModelGatewayError(
                        resp.status_code, body.decode("utf-8", "replace")
                    )
                data_buf: list[str] = []
                async for line in resp.aiter_lines():
                    if line.startswith("data:"):
                        data_buf.append(line[len("data:") :].lstrip())
                        continue
                    if line == "" and data_buf:
                        event = parse_anthropic_event("\n".join(data_buf), state, telemetry=telemetry, evidence=evidence)
                        data_buf = []
                        if event is None:
                            continue
                        if event.error:
                            raise ModelGatewayError(502, _STREAM_FAILED)
                        chunk = ChatChunk(
                            delta=event.delta,
                            raw=event.raw,
                            usage=event.usage,
                            done=event.done,
                            incomplete=event.incomplete,
                            incompleteReason=MAX_TOKENS_STOP if event.incomplete else None,
                        )
                        admission.report(chunk.usage, complete=chunk.done)
                        yield chunk
                        if chunk.done:
                            return
                if data_buf:
                    event = parse_anthropic_event("\n".join(data_buf), state, telemetry=telemetry, evidence=evidence)
                    if event is not None:
                        if event.error:
                            raise ModelGatewayError(502, _STREAM_FAILED)
                        admission.report(event.usage, complete=event.done)
                        yield ChatChunk(
                            delta=event.delta,
                            raw=event.raw,
                            usage=event.usage,
                            done=event.done,
                            incomplete=event.incomplete,
                            incompleteReason=MAX_TOKENS_STOP if event.incomplete else None,
                        )
        except httpx.HTTPError as exc:
            raise ModelGatewayError(502, _STREAM_FAILED) from exc
        finally:
            if owned:
                await client.aclose()

    async def _stream_responses(
        self,
        *,
        deployment: str,
        messages: Sequence[dict[str, Any]],
        params: dict[str, Any] | None = None,
        correlation_id: str | None = None,
        evidence: CapturedModelCall | None = None,
        telemetry: ModelSpan | None = None,
        shared_gateway_eligible: bool = False,
        shared_gateway_sku: str | None = None,
    ) -> AsyncGenerator[ChatChunk, None]:
        """Stream a Responses turn, translating its SSE events into the synthetic
        chat-shaped ``ChatChunk`` stream the router already consumes.

        Responses SSE frames are ``data:`` lines (Azure also emits ``event:``
        lines, which we ignore) terminated by a blank line, with NO ``[DONE]``
        sentinel — ``response.completed``/``response.incomplete`` are terminal and
        carry usage. We accumulate the (possibly multi-line) ``data:`` payload per
        frame before parsing.
        """
        client, owned = self._client()
        try:
            req = self.build_responses_request(
                deployment=deployment,
                messages=messages,
                params=params,
                stream=True,
                correlation_id=correlation_id,
            )
            req, shared_gateway_url = await self._shared_request(
                req,
                deployment=deployment,
                api="responses",
                eligible=shared_gateway_eligible,
                sku=shared_gateway_sku,
            )
            if evidence is not None:
                evidence.request(req.json)
            async with self._stream_request(
                client, req, deployment=deployment, evidence=evidence, telemetry=telemetry,
                api="responses", gateway_url=shared_gateway_url,
            ) as (resp, admission):
                if resp.status_code >= 400:
                    body = await resp.aread()
                    raise ModelGatewayError(
                        resp.status_code,
                        _STREAM_FAILED if shared_gateway_url else body.decode("utf-8", "replace"),
                        retry_after_seconds=(
                            _retry_after_seconds(resp, shared=True) if shared_gateway_url else None
                        ),
                        shared_gateway=shared_gateway_url is not None,
                    )
                data_buf: list[str] = []
                async for line in resp.aiter_lines():
                    if line.startswith("data:"):
                        data_buf.append(line[len("data:") :].lstrip())
                        continue
                    if line == "":
                        # Frame boundary: flush the accumulated data payload.
                        if data_buf:
                            chunk = _parse_responses_event("\n".join(data_buf), telemetry=telemetry, evidence=evidence)
                            data_buf = []
                            if chunk is not None:
                                if (
                                    shared_gateway_url is not None
                                    and self._shared_manifest is not None
                                    and not self._shared_manifest.terminal_usage_verified
                                ):
                                    chunk.usage = None
                                admission.report(chunk.usage, complete=chunk.done and not chunk.incomplete)
                                yield chunk
                                if chunk.done:
                                    return
                    # ``event:``/comment lines carry no payload — ignore them.
                # Flush a trailing frame not followed by a blank line.
                if data_buf:
                    chunk = _parse_responses_event("\n".join(data_buf), telemetry=telemetry, evidence=evidence)
                    if chunk is not None:
                        if (
                            shared_gateway_url is not None
                            and self._shared_manifest is not None
                            and not self._shared_manifest.terminal_usage_verified
                        ):
                            chunk.usage = None
                        admission.report(chunk.usage, complete=chunk.done and not chunk.incomplete)
                        yield chunk
        except httpx.HTTPError as exc:
            raise ModelGatewayError(502, _STREAM_FAILED) from exc
        finally:
            if owned:
                await client.aclose()


def _remove_reasoning_content(payload: dict[str, Any]) -> bool:
    """Keep native numerical usage, never deliver or retain private reasoning."""
    changed = False
    for choice in payload.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        for key in ("message", "delta"):
            part = choice.get(key)
            if isinstance(part, dict) and "reasoning_content" in part:
                part.pop("reasoning_content")
                changed = True
    return changed


def parse_sse_line(
    line: str, *, telemetry: ModelSpan | None = None, evidence: CapturedModelCall | None = None,
) -> ChatChunk | None:
    """Parse one SSE line into a ChatChunk (None for blanks/comments)."""
    if not line or not line.startswith("data:"):
        return None
    payload = line[len("data:") :].strip()
    if not payload:
        return None
    if payload == "[DONE]":
        return ChatChunk(done=True, raw=payload)
    try:
        obj = json.loads(payload)
    except json.JSONDecodeError:
        return ChatChunk(raw=payload)
    if isinstance(obj, dict) and _remove_reasoning_content(obj):
        payload = json.dumps(obj)
    if telemetry is not None and isinstance(obj, dict):
        telemetry.response_metadata(obj)
    if evidence is not None and isinstance(obj, dict):
        evidence.response_metadata(obj)
    if not tools_allowed() and contains_tool_output(obj):
        raise ModelGatewayError(502, "Provider returned a tool on a tool-free request.")
    delta = ""
    for choice in obj.get("choices", []):
        piece = (choice.get("delta") or {}).get("content")
        if piece:
            delta += piece
    # The final usage chunk (when include_usage is set) has empty ``choices`` and
    # a populated ``usage`` object; surface it so the caller can meter the turn.
    return ChatChunk(
        delta=delta, raw=payload, usage=capture_usage(obj.get("usage"), api="chat"),
        safety=parse_safety(obj),
    )


def _parse_responses_event(
    payload: str, *, telemetry: ModelSpan | None = None, evidence: CapturedModelCall | None = None,
) -> ChatChunk | None:
    """Translate one Responses SSE frame payload into a chat-shaped ChatChunk.

    Routes by the event's ``type``:
      * ``response.output_text.delta`` -> a text increment, mirrored into a
        chat-shaped ``raw`` so the existing frontend (which reads
        ``choices[].delta.content``) renders it unchanged.
      * ``response.output_item.done`` -> capture the provider output item and, for
        a function call, mirror one complete chat-shaped tool-call fragment.
      * ``response.completed`` / ``response.incomplete`` -> terminal; carry the
        mapped usage. ``incomplete`` (reasoning ran out the output budget) is NOT
        an error — the tokens were spent, so it must still meter + persist the
        partial answer.
      * ``response.failed`` -> raise so the router surfaces an error turn.
    Other event types (created/in_progress/reasoning/etc.) carry no user-visible
    delta and are dropped.
    """
    if not payload:
        return None
    try:
        obj = json.loads(payload)
    except json.JSONDecodeError:
        return None
    if telemetry is not None and isinstance(obj, dict):
        telemetry.response_metadata(obj)
    if evidence is not None and isinstance(obj, dict):
        evidence.response_metadata(obj)
    if not tools_allowed() and contains_tool_output(obj):
        raise ModelGatewayError(502, "Provider returned a tool on a tool-free request.")
    etype = obj.get("type")
    if etype in {"response.output_text.delta", "response.refusal.delta"}:
        piece = obj.get("delta") or ""
        if not piece:
            return None
        return ChatChunk(
            delta=piece,
            raw=json.dumps({"choices": [{"delta": {"content": piece}}]}),
        )
    if etype == "response.output_item.done":
        item = obj.get("item")
        if not isinstance(item, dict):
            return None
        raw = ""
        if item.get("type") == "function_call":
            call_id = item.get("call_id")
            name = item.get("name")
            if isinstance(call_id, str) and call_id and isinstance(name, str) and name:
                arguments = item.get("arguments")
                output_index = obj.get("output_index")
                index = (
                    output_index
                    if isinstance(output_index, int) and not isinstance(output_index, bool)
                    else 0
                )
                raw = json.dumps(
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": index,
                                            "id": call_id,
                                            "type": "function",
                                            "function": {
                                                "name": name,
                                                "arguments": (
                                                    arguments
                                                    if isinstance(arguments, str)
                                                    else "{}"
                                                ),
                                            },
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                )
        return ChatChunk(raw=raw, response_output_items=[dict(item)])
    if etype in ("response.completed", "response.incomplete"):
        response = obj.get("response") or {}
        usage = _responses_usage_to_chat(response.get("usage"))
        raw_output = response.get("output")
        output_items = (
            [dict(item) for item in raw_output if isinstance(item, dict)]
            if isinstance(raw_output, list)
            else None
        )
        return ChatChunk(
            done=True,
            usage=usage,
            safety=parse_safety(response),
            incomplete=etype == "response.incomplete",
            incompleteReason=(
                str(response.get("incomplete_details") or "")[:200]
                if etype == "response.incomplete"
                else None
            ),
            # The terminal response is authoritative for ordering and replaces any
            # per-item snapshots collected while the stream was in progress.
            response_output_items=output_items,
        )
    if etype in {"response.failed", "error"}:
        err = (((obj.get("response") or {}).get("error")) or {}).get("message")
        if not err and isinstance(obj.get("error"), dict):
            err = obj["error"].get("message")
        raise ModelGatewayError(502, err or "responses stream failed")
    return None
