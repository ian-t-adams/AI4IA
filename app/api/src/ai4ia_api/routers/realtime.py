"""Voice Live: a governed WebSocket relay for real-time speech-to-speech.

The browser cannot reach the upstream Azure realtime endpoint directly without
either leaking the gateway credential or bypassing the model gateway (and with it
all governance). The Next.js HTTP proxy can't proxy WebSockets either. So the
browser opens a WebSocket to the API's external ingress at ``/api/voice/live`` and
this relay:

1. refuses immediately when the feature is disabled (default OFF -> inert),
2. validates the browser ``Origin`` against a configurable allowlist (WS handshakes
   are not CORS-preflighted, so the relay must check Origin itself),
3. extracts + validates the caller's token from a WebSocket subprotocol (a
   browser-direct WS can't set an ``Authorization`` header, and bypasses the
   proxy that injects ``X-Dev-User``),
4. resolves the realtime deployment from the catalog (the browser never sees it),
5. runs the entitlement gate BEFORE opening the upstream socket,
6. opens the upstream WS using the selected gateway transport,
   pumps text+binary frames in both directions until either side closes
   (with an optional hard clamp), then meters one classified "unknown" call.

The event protocol itself stays client-driven (the relay is a mostly-transparent
pump): the browser sends ``session.update`` / ``input_audio_buffer.append`` and
receives ``response.audio.delta`` etc. The relay owns only the connection,
governance, metering, and the server-authoritative instructions injected into the
client's ``session.update``: the bound persona or saved conversation instructions
(when there are any) followed by the versioned voice delivery guidance, plus the
tool allowlist. It never drives the turn-by-turn conversation shape.
"""
from __future__ import annotations

from ..hard_quota.dispatch import admitted_dispatch, clear_admission_owner, set_admission_owner

import base64
import binascii
import json
import logging
import re
import time
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Callable, Literal, Protocol
from urllib.parse import quote

import aiohttp
import anyio
from anyio.lowlevel import checkpoint_if_cancelled
from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from ..agents.agent_catalog import AgentSpec
from ..agents.tool_exec import ToolContext, ToolExecutor
from ..agents.tools import ToolRegistry
from ..agents.consent import tool_contract_hash
from ..auth.base import AuthCredentials, AuthError, AuthenticatedUser
from ..catalog import DeploymentOption, ModelCatalog
from ..config import Environment, GatewayAuthMode, Settings, SpeechTransport, speech_apps_realtime_base
from ..conversations.policy import resolve_conversation_policy
from ..gateway.media_attribution import media_headers, observe_media_response
from ..gateway_tracing import client_operation, inject_trace_headers
from ..logging_setup import emit_custom_event, emit_security_block, new_correlation_id, set_correlation_id
from ..realtime_canary import (
    SETUP_INPUT, SETUP_MAX_SECONDS, RealtimeSetup, RealtimeSetupRejected,
    current_realtime_setup, realtime_setup_scope,
)
from .. import realtime_flow as _flow
from ..realtime_protocol import (
    RealtimeProtocol,
    rewrite_ga_upstream_frame,
    rewrite_openai_client_frame,
)
from .. import realtime_avatar as _avatar
from ..realtime_avatar import (
    OUTPUT_STOP_EVENT_TYPES,
    AvatarRefusal,
    LiveAvatarSession,
    client_frame_is_activity,
    connect_refused_error,
    open_live_avatar,
    refused_client_event,
    valid_record_id,
)
from ..photo_avatars.live import mark_live_avatar_verification_failed
from ..sessions.repository import SessionNotFoundError
from ..sessions.models import Message, MessageRole, MessageSource, MessageStatus
from ..policy.context import (
    bind_authenticated, clear_policy_context, current_binding, require_policies,
)
from ..policy.models import EffectivePolicy, PolicyDecision, PolicyError, PolicyRequest
from ..publishing.execution import bind_execution, prepare_execution, publication_evidence
from ..publishing.models import PublicationError
from ..publishing.refs import AssetVersionRef
from ..receipts import (
    with_trace_summary,
    ReceiptAvatarCost, ReceiptAvatarEvidence, ReceiptRuntime, ReceiptToolCall, build_receipt,
    enforce_receipt_budget, json_payload, safe_tool_label, text_payload,
)
from ..trace_summary import summary_outcome
from ..voice_delivery import (
    VOICE_DELIVERY_GUIDANCE_VERSION, VOICE_DELIVERY_RECEIPT_NOTE, compose_voice_instructions,
)
from ..voice_provider_catalog import (
    AZURE_OPENAI_PROVIDER_ID,
    SPEECH_APPS_REALTIME_API_VERSION,
    SPEECH_VOICE_LIVE_PROVIDER_ID,
    AzureOpenAIVoiceProvider,
    SpeechEchoClientReference,
    SpeechVoiceProvider,
    VoiceProvider,
    VoiceProviderCatalog,
    VoiceProviderManagedModel,
    load_voice_provider_catalog,
)
from ..usage.models import (
    PHOTO_AVATAR_LIVE_TARGET, PHOTO_AVATAR_PROVIDER, TokenUsage, UsageStatus, UsageTarget,
)

if TYPE_CHECKING:
    from ..policy.service import PolicyService

logger = logging.getLogger(__name__)

router = APIRouter(tags=["voice-live"])

# Catalog category whose models serve the realtime relay (gpt-realtime,
# gpt-realtime-mini). Distinct from the turn-based STT/TTS categories.
REALTIME_CATEGORIES = {"realtime"}

# WebSocket subprotocols the client offers to carry credentials (a browser WS
# can't set request headers). The first token is the marker (echoed back as the
# selected subprotocol); the second is the credential.
#  - entra: ["ai4ia-bearer", "<access_token>"]
#  - dev:   ["ai4ia-dev", "<dev_user_id>"]  (honored only when dev auth is permitted)
# Subprotocol values must be RFC 7230 tokens (no "@", spaces, etc.), so the dev
# identity is base64url-encoded with a "b64u." prefix by the browser whenever it
# is not already a bare token (e.g. an email like "dev@ai4ia.local"). Bearer
# (entra) tokens are JWTs whose base64url segments + "." separators are already
# valid tokens, so they ride unencoded. decode_dev_credential() reverses this so
# the live session resolves to the SAME internal user id as the HTTP path.
BEARER_SUBPROTOCOL = "ai4ia-bearer"
DEV_SUBPROTOCOL = "ai4ia-dev"
_DEV_CREDENTIAL_B64URL_PREFIX = "b64u."


def decode_dev_credential(credential: str) -> str:
    """Reverse the browser's token-safe encoding of the dev identity.

    The browser base64url-encodes the dev user id (prefixing it with ``b64u.``)
    only when it is not already a valid WebSocket subprotocol token. A bare id
    (no prefix) is returned unchanged, keeping older clients + plain ids working.
    A malformed encoded value falls back to the raw credential rather than
    raising, so a bad encoding degrades to a denied/unknown user rather than a
    500 during the handshake.
    """
    if not credential.startswith(_DEV_CREDENTIAL_B64URL_PREFIX):
        return credential
    encoded = credential[len(_DEV_CREDENTIAL_B64URL_PREFIX) :]
    padding = "=" * (-len(encoded) % 4)
    try:
        return base64.urlsafe_b64decode(encoded + padding).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return credential

# Close codes (RFC 6455). 1008 = policy violation (denied), 1009 = message too
# big, 1011 = internal error.
WS_NORMAL_CLOSURE = 1000
WS_POLICY_VIOLATION = 1008
WS_MESSAGE_TOO_BIG = 1009
WS_INTERNAL_ERROR = 1011

# Metering session id for live-voice traffic (mirrors voice-speech/voice-transcription).
LIVE_SESSION_ID = "voice-live"


# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested without any IO).
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class AuthSubprotocol:
    marker: str
    credential: str


def parse_auth_subprotocols(offered: Sequence[str]) -> AuthSubprotocol | None:
    """Parse the offered subprotocols into a credential, or ``None`` if absent.

    Expects ``[marker, credential, ...]`` where ``marker`` is one of the known
    auth markers and ``credential`` is non-empty.
    """
    if len(offered) < 2:
        return None
    marker = offered[0].strip()
    credential = offered[1].strip()
    if marker not in (BEARER_SUBPROTOCOL, DEV_SUBPROTOCOL) or not credential:
        return None
    return AuthSubprotocol(marker=marker, credential=credential)


def origin_allowed(
    origin: str | None, allowed: Sequence[str], *, reflect_when_unset: bool
) -> bool:
    """Decide whether a handshake ``Origin`` may proceed.

    A configured allowlist is exact-match only. An empty allowlist reflects
    (allows any, including a missing Origin) only when ``reflect_when_unset`` is
    true (local dev); otherwise it rejects everything (fail-closed in deployed
    environments).
    """
    if allowed:
        return origin is not None and origin in allowed
    return reflect_when_unset


class RealtimeResolutionError(Exception):
    """Raised when a realtime deployment can't be resolved from the catalog."""


def resolve_realtime_deployment(
    catalog: ModelCatalog, model_id: str | None, region: str | None,
    *, protocol: RealtimeProtocol = RealtimeProtocol.preview,
) -> tuple[str, DeploymentOption]:
    """Resolve ``(model_id, deployment)`` for the realtime relay.

    Defaults to the first compatible ``realtime`` model when none is requested.
    An explicit unavailable pick is never silently replaced.
    """
    if not model_id:
        first = next((
            m for m in catalog.models
            if m.category in REALTIME_CATEGORIES
            and m.supports_realtime_protocol(protocol)
            and catalog.available(m)
        ), None)
        if first is None:
            raise RealtimeResolutionError("No realtime models are available.")
        model_id = first.id
    entry = catalog.get(model_id)
    if entry is None or not catalog.available(entry):
        raise RealtimeResolutionError(
            "Unknown or unavailable realtime model. Choose an available model in Voice settings."
        )
    if entry.category not in REALTIME_CATEGORIES:
        raise RealtimeResolutionError(
            "The selected model is not a realtime model. Choose one in Voice settings."
        )
    if not entry.supports_realtime_protocol(protocol):
        raise RealtimeResolutionError(
            "This realtime model requires the GA protocol. Choose an available model in Voice settings."
        )
    deployment = catalog.resolve_deployment(model_id, region=region)
    if deployment is None:
        raise RealtimeResolutionError(
            "Realtime model or region is unavailable. Choose an available model in Voice settings."
        )
    return model_id, deployment


@dataclass(slots=True)
class SpeechParameterEvidence:
    """Content-free facts about the model parameters the Speech relay owns.

    The Speech normalizer records them as it rebuilds each ``session.update``,
    and the completion telemetry reads them once. Never a value a client chose.
    """

    # The catalog reasoning effort, once a rebuilt session.update carried it.
    reasoning_effort: str | None = None
    # Client session.update frames whose numeric temperature was omitted
    # because the managed model has no sampling.
    temperature_omitted: int = 0


@dataclass(frozen=True)
class LiveVoiceProviderResolution:
    provider: VoiceProvider
    model_id: str
    deployment: DeploymentOption | None
    managed_model: VoiceProviderManagedModel | None
    usage_target: UsageTarget
    base_url: str
    api_version: str | None
    target_param: str
    target_name: str
    auth_mode: GatewayAuthMode
    api_key: str
    rewrite_client_frame: Callable[[str], str | None]
    protocol: str = "preview"
    rewrite_upstream_frame: Callable[[str], str] | None = None
    # Set only for an opted-in Live-Reference AEC session (``?echoRef=client``).
    echo_reference: SpeechEchoClientReference | None = None
    features: str | None = None
    # Speech Voice Live only: what the normalizer did with sampling and reasoning.
    parameter_evidence: SpeechParameterEvidence | None = None
    apps_speech_url: str | None = None


class LiveVoiceProviderError(Exception):
    """Raised when the browser requests an unknown or disabled voice provider."""


def _resolve_live_voice_provider(
    state,
    settings: Settings,
    provider_id: str | None,
    *,
    model: str | None,
    region: str | None,
) -> LiveVoiceProviderResolution:
    requested = (provider_id or settings.voice_default_provider_id).strip().lower()
    apps_speech = (
        requested == SPEECH_VOICE_LIVE_PROVIDER_ID and settings.speech_transport == SpeechTransport.apps_gateway
    )
    if settings.shared_gateway_strict and not apps_speech:
        raise LiveVoiceProviderError("Realtime and Voice Live are unavailable in strict shared gateway mode.")
    catalog: VoiceProviderCatalog = getattr(
        state, "voice_provider_catalog", load_voice_provider_catalog()
    )
    allowlist = set(settings.voice_provider_allowlist_list)
    if requested not in allowlist:
        raise LiveVoiceProviderError(f"Provider '{requested}' is not enabled.")
    provider = catalog.get(requested)
    if provider is None:
        raise LiveVoiceProviderError(f"Unknown voice provider: {requested}")

    if requested == AZURE_OPENAI_PROVIDER_ID:
        if not isinstance(provider, AzureOpenAIVoiceProvider):
            raise LiveVoiceProviderError("Azure OpenAI voice catalog entry is invalid.")
        protocol = settings.realtime_protocol
        model_id, deployment = resolve_realtime_deployment(
            state.catalog,
            model,
            region,
            protocol=protocol,
        )
        if protocol == RealtimeProtocol.ga:
            try:
                settings.validate_realtime_ga()
            except RuntimeError as exc:
                raise LiveVoiceProviderError("GA realtime is not fully configured.") from exc

        def rewrite_openai_frame(frame: str) -> str:
            return rewrite_openai_client_frame(
                frame, protocol=protocol, deployment=deployment.deploymentName
            )

        ga = protocol == RealtimeProtocol.ga
        return LiveVoiceProviderResolution(
            provider=provider,
            model_id=model_id,
            deployment=deployment,
            managed_model=None,
            usage_target=UsageTarget.from_deployment(deployment),
            base_url=settings.realtime_ga_base_url if ga else settings.realtime_effective_base_url,
            api_version=None if ga else settings.realtime_api_version,
            target_param="model" if ga else "deployment",
            target_name=deployment.deploymentName,
            auth_mode=GatewayAuthMode.api_key if ga else settings.model_gateway_auth_mode,
            api_key=(
                settings.realtime_ga_gateway_api_key if ga
                else settings.realtime_gateway_api_key or ""
            ),
            rewrite_client_frame=rewrite_openai_frame,
            protocol=protocol.value,
            rewrite_upstream_frame=rewrite_ga_upstream_frame if ga else None,
        )

    if requested != SPEECH_VOICE_LIVE_PROVIDER_ID:
        raise LiveVoiceProviderError(f"Unknown voice provider: {requested}")
    if not settings.speech_voice_live_enabled or settings.speech_transport == SpeechTransport.off:
        raise LiveVoiceProviderError("Speech Voice Live is disabled.")
    if not apps_speech and (
        not settings.speech_voice_live_base_url or not settings.speech_voice_live_gateway_api_key
    ):
        raise LiveVoiceProviderError("Speech Voice Live is not fully configured.")
    if not isinstance(provider, SpeechVoiceProvider):
        raise LiveVoiceProviderError("Speech Voice Live catalog entry is invalid.")

    apps_url = None
    if apps_speech:
        if not settings.apps_speech_base:
            raise LiveVoiceProviderError("Apps Speech Voice Live is not fully configured.")
        if model is not None and model != settings.speech_apps_model:
            raise LiveVoiceProviderError("Apps Speech Voice Live uses the configured model only.")
        selected_model_id = settings.speech_apps_model
        try:
            apps_origin = speech_apps_realtime_base(settings.speech_apps_realtime_origin)
        except RuntimeError:
            raise LiveVoiceProviderError("Apps Speech Voice Live is not fully configured.") from None
        # Separately configured gateway WSS origin, never the apps REST host;
        # exactly two query parameters, the model only from startup config.
        apps_url = (
            f"{apps_origin}/ai4ia-realtime/voice-live/realtime"
            f"?api-version={quote(SPEECH_APPS_REALTIME_API_VERSION, safe='')}"
            f"&model={quote(selected_model_id, safe='')}"
        )
    else:
        selected_model_id = provider.defaultManagedModelId if model is None else model
    managed = provider.get_managed_model(selected_model_id)
    if managed is None:
        raise LiveVoiceProviderError("Speech Voice Live model is not available.")
    if region is not None and region != managed.initialRegion:
        raise LiveVoiceProviderError("Speech Voice Live model is not available in that region.")
    evidence = SpeechParameterEvidence()

    def rewrite_client_frame(frame: str) -> str | None:
        return normalize_speech_client_frame(frame, provider, managed, evidence=evidence)

    return LiveVoiceProviderResolution(
        provider=provider,
        model_id=managed.id,
        deployment=None,
        managed_model=managed,
        usage_target=UsageTarget.managed_service(
            provider=SPEECH_VOICE_LIVE_PROVIDER_ID,
            target="managed_voice_live",
            region=managed.initialRegion,
        ),
        base_url="" if apps_speech else settings.speech_voice_live_base_url,
        api_version=managed.apiVersion,
        target_param="model",
        target_name=managed.id,
        auth_mode=GatewayAuthMode.none if apps_speech else GatewayAuthMode.api_key,
        api_key="" if apps_speech else settings.speech_voice_live_gateway_api_key,
        rewrite_client_frame=rewrite_client_frame,
        protocol="speech",
        parameter_evidence=evidence,
        apps_speech_url=apps_url,
    )


# Per-session opt-in for Live-Reference AEC: the browser supplies the echo
# reference as the second channel of its microphone audio. Only this exact value
# asks for it; the relay alone decides whether the catalog offers it.
ECHO_REFERENCE_QUERY_PARAM = "echoRef"
ECHO_REFERENCE_CLIENT = "client"


def apply_echo_reference(resolution: LiveVoiceProviderResolution) -> LiveVoiceProviderResolution:
    """Switch a resolved Speech session to the catalog's client echo reference.

    The session connects at the reference's own api-version with its feature
    flag, and every client ``session.update`` is rebuilt with the reference
    fields. Any other provider, or a catalog without the reference, refuses.
    """
    if resolution.apps_speech_url is not None:
        raise LiveVoiceProviderError("Apps Speech does not offer a client echo reference.")
    provider = resolution.provider
    managed = resolution.managed_model
    if not isinstance(provider, SpeechVoiceProvider) or managed is None:
        raise LiveVoiceProviderError("Echo reference needs Speech Voice Live.")
    reference = provider.capabilities.echoCancellation.clientReference
    if reference is None:
        raise LiveVoiceProviderError("Echo reference is not in the voice catalog.")
    evidence = resolution.parameter_evidence

    def rewrite_client_frame(frame: str) -> str | None:
        return normalize_speech_client_frame(
            frame, provider, managed, echo_reference=reference, evidence=evidence,
        )

    return replace(
        resolution,
        api_version=reference.apiVersion,
        features=reference.features,
        echo_reference=reference,
        rewrite_client_frame=rewrite_client_frame,
    )


# Truthy spellings accepted for the per-session ``?tools=`` opt-in, matching the
# browser's parseEnabledFlag / the server feature-flag env parsing.
_TOOLS_TRUTHY = frozenset({"1", "true", "yes", "on"})


def parse_tools_opt_in(value: str | None) -> bool:
    """Whether the browser opted into governed tools for this session (``?tools=``).

    Default OFF: an absent/empty/unrecognized value means tools are NOT requested,
    so even with the server ``realtime_tools_enabled`` flag on the relay stays a
    transparent pump until the user explicitly enables tools in the live panel.
    """
    return bool(value) and value.strip().lower() in _TOOLS_TRUTHY


def _to_ws_scheme(url: str) -> str:
    if url.startswith("https://"):
        return "wss://" + url[len("https://") :]
    if url.startswith("http://"):
        return "ws://" + url[len("http://") :]
    return url


def build_upstream_url(
    base_url: str,
    api_version: str | None,
    target_name: str,
    *,
    target_param: str = "deployment",
    features: str | None = None,
) -> str:
    """Construct a realtime WebSocket URL.

    The base already carries the APIM prefix. GA uses ``/openai/v1`` and
    ``model`` without an api-version; legacy and Speech retain their versions.
    ``features`` is only for an opted-in Speech echo-reference session, in the
    documented ``name:value`` form.
    """
    ws_base = _to_ws_scheme(base_url.rstrip("/"))
    version = f"api-version={quote(api_version, safe='')}&" if api_version is not None else ""
    flags = f"&features={quote(features, safe=':')}" if features is not None else ""
    return f"{ws_base}/realtime?{version}{target_param}={quote(target_name, safe='')}{flags}"


def _speech_locale(provider: SpeechVoiceProvider, session: dict[str, Any]) -> str:
    options = list(provider.capabilities.locale.options)
    default = provider.sessionDefaults.locale
    raw_voice = session.get("voice")
    candidates = [
        raw_voice.get("locale") if isinstance(raw_voice, dict) else None,
        session.get("locale"),
        session.get("language"),
    ]
    for raw in candidates:
        if isinstance(raw, str) and raw.strip() in options:
            return raw.strip()
    return default


def _speech_rate_text(rate: float) -> str:
    """A clamped speaking rate as the decimal string Voice Live takes, e.g. ``"1.2"``."""
    text = f"{rate:.2f}".rstrip("0")
    return f"{text}0" if text.endswith(".") else text


def _speech_session_voice(
    provider: SpeechVoiceProvider, session: dict[str, Any], locale: str
) -> dict[str, Any]:
    """The catalog voice, plus a speaking rate and an HD voice temperature if set.

    Only a number counts for either, clamped to the catalog's documented bounds.
    The temperature reaches Voice Live only for a Dragon HD voice
    (``voices.hdOptions``) and is not the model's sampling temperature. Without
    them the voice is exactly ``{type, name, locale}``, as it always was.
    """
    capabilities = provider.capabilities
    default_name = capabilities.voices.default
    allowed = set(capabilities.voices.options)
    raw = session.get("voice")
    selected = default_name
    if isinstance(raw, str):
        candidate = raw.strip()
        if candidate in allowed:
            selected = candidate
    elif isinstance(raw, dict):
        candidate_name = raw.get("name")
        candidate_type = raw.get("type")
        if isinstance(candidate_name, str):
            candidate_name = candidate_name.strip()
        if (
            isinstance(candidate_name, str)
            and candidate_name in allowed
            and (candidate_type in (None, capabilities.voices.kind))
        ):
            selected = candidate_name
    voice: dict[str, Any] = {
        "type": capabilities.voices.kind,
        "name": selected,
        "locale": locale,
    }
    if isinstance(raw, dict):
        temperature = capabilities.hdVoiceTemperature.clamp(raw.get("temperature"))
        if temperature is not None and selected in capabilities.voices.hdOptions:
            voice["temperature"] = temperature
        rate = capabilities.speakingRate.clamp(raw.get("rate"))
        if rate is not None:
            voice["rate"] = _speech_rate_text(rate)
    return voice


def _speech_turn_detection(
    provider: SpeechVoiceProvider, session: dict[str, Any]
) -> dict[str, Any]:
    default = provider.capabilities.turnDetection.default
    allowed = set(provider.capabilities.turnDetection.options)
    raw = session.get("turn_detection")
    selected = default
    raw_settings = raw if isinstance(raw, dict) else {}
    if isinstance(raw, str):
        candidate = raw.strip()
        if candidate in allowed:
            selected = candidate
    elif isinstance(raw, dict):
        for key in ("type", "mode", "kind"):
            candidate = raw.get(key)
            if isinstance(candidate, str):
                candidate = candidate.strip()
                if candidate in allowed:
                    selected = candidate
                    break
    turn_detection: dict[str, Any] = {
        "type": selected,
        "create_response": True,
        "interrupt_response": _speech_bool(
            raw_settings.get("interrupt_response", session.get("interrupt_response")),
            provider.sessionDefaults.interruptResponse,
        ),
        "auto_truncate": _speech_bool(
            raw_settings.get("auto_truncate", session.get("auto_truncate")),
            provider.sessionDefaults.autoTruncate,
        ),
    }
    threshold = raw_settings.get("threshold")
    if isinstance(threshold, (int, float)) and not isinstance(threshold, bool):
        turn_detection["threshold"] = max(0.0, min(float(threshold), 1.0))
    silence_ms = raw_settings.get("silence_duration_ms")
    if isinstance(silence_ms, (int, float)) and not isinstance(silence_ms, bool):
        turn_detection["silence_duration_ms"] = max(0, min(int(silence_ms), 60_000))
    return turn_detection


def _speech_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    return default


def _speech_simple_option(
    raw: object,
    *,
    options: Sequence[str],
    default: str,
) -> str:
    candidate: object = raw
    if isinstance(raw, dict):
        candidate = raw.get("type")
    if isinstance(candidate, str) and candidate in options:
        return candidate
    return default


def _speech_input_transcription(
    provider: SpeechVoiceProvider,
    managed_model: VoiceProviderManagedModel,
    session: dict[str, Any],
    locale: str,
) -> dict[str, Any]:
    """The managed model's transcription default, or a catalog option it supports.

    Any other requested model (an unreviewed name, the floating ``mai-transcribe``
    alias, or an option for another profile) keeps the default, like every other
    Speech session field. An upstream refusal of an accepted option reaches the
    browser unchanged: the relay never retries with a different model.
    """
    allowed = provider.input_transcription_models(managed_model)
    selected = allowed[0]
    raw = session.get("input_audio_transcription")
    candidate = raw.get("model") if isinstance(raw, dict) else None
    if isinstance(candidate, str) and candidate.strip() in allowed:
        selected = candidate.strip()
    return {"model": selected, "language": locale}


def normalize_speech_client_frame(
    frame: str,
    provider: SpeechVoiceProvider,
    managed_model: VoiceProviderManagedModel | None = None,
    *,
    echo_reference: SpeechEchoClientReference | None = None,
    evidence: SpeechParameterEvidence | None = None,
) -> str | None:
    """Parse and normalize every browser text frame for Voice Live Speech.

    Every frame is decoded before forwarding to avoid parser differentials and
    escaped event-type bypasses. Session configuration is rebuilt from catalog
    allowlists, while response.create is reduced to a configuration-free trigger so
    per-response voices, tools, endpoint ids, and other overrides cannot reach Azure.
    Malformed/non-event JSON is rejected by returning ``None``.

    The managed model's catalog owns its sampling and reasoning: a client
    ``temperature`` is omitted when the model has no sampling (the GPT-5.x
    reasoning models), and ``reasoning_effort`` is only ever the catalog's
    value, never a client's. ``evidence`` records both, content-free. The
    session voice may also carry a clamped speaking ``rate`` and, for a Dragon HD
    voice only, a clamped voice ``temperature`` (see ``_speech_session_voice``).

    With ``echo_reference`` (an opted-in Live-Reference AEC session) every
    ``session.update`` carries the client reference fields, which Azure can't
    change mid-session, and asks for sequential tool calls: from the version
    that adds client references, ``parallel_tool_calls`` defaults to true, while
    the relay's tool bridge answers one call at a time. Without it, any client
    reference field is dropped like every other unlisted field.
    """
    try:
        payload = json.loads(frame)
    except (ValueError, TypeError):
        logger.info("voice-live rejected a non-JSON Speech client frame")
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("type"), str):
        logger.info("voice-live rejected a Speech client frame without an event type")
        return None
    event_type = payload["type"]
    if event_type == RESPONSE_CREATE_TYPE:
        return json.dumps({"type": RESPONSE_CREATE_TYPE})
    if event_type != SESSION_UPDATE_TYPE:
        return json.dumps(payload)
    requested = payload.get("session")
    session = dict(requested) if isinstance(requested, dict) else {}
    selected_model = managed_model or provider.get_managed_model(
        provider.defaultManagedModelId
    )
    if selected_model is None:
        logger.error("voice-live Speech catalog has no default managed model")
        return None
    locale = _speech_locale(provider, session)
    normalized: dict[str, Any] = {
        "voice": _speech_session_voice(provider, session, locale),
        "input_audio_transcription": _speech_input_transcription(
            provider, selected_model, session, locale
        ),
        "turn_detection": _speech_turn_detection(provider, session),
        "input_audio_format": selected_model.audioFormat,
        "output_audio_format": selected_model.audioFormat,
        "input_audio_sampling_rate": selected_model.sampleRateHz,
        "modalities": ["text", "audio"],
    }
    instructions = session.get("instructions")
    if isinstance(instructions, str):
        normalized["instructions"] = instructions
    temperature = session.get("temperature")
    if isinstance(temperature, (int, float)) and not isinstance(temperature, bool):
        if selected_model.samplingSupported:
            normalized["temperature"] = max(0.0, min(float(temperature), 2.0))
        elif evidence is not None:
            evidence.temperature_omitted += 1
    if selected_model.reasoningEffort is not None:
        normalized["reasoning_effort"] = selected_model.reasoningEffort
        if evidence is not None:
            evidence.reasoning_effort = selected_model.reasoningEffort
    normalized["input_audio_noise_reduction"] = {
        "type": _speech_simple_option(
            session.get("input_audio_noise_reduction"),
            options=provider.capabilities.noiseSuppression.options,
            default=provider.sessionDefaults.noiseSuppression,
        )
    }
    echo_cancellation: dict[str, Any] = {
        "type": _speech_simple_option(
            session.get("input_audio_echo_cancellation"),
            options=provider.capabilities.echoCancellation.options,
            default=provider.sessionDefaults.echoCancellation,
        )
    }
    if echo_reference is not None:
        echo_cancellation.update(reference_source="client", channels=echo_reference.channels)
        normalized["parallel_tool_calls"] = False
    normalized["input_audio_echo_cancellation"] = echo_cancellation
    return json.dumps({"type": SESSION_UPDATE_TYPE, "session": normalized})


def reject_client_system_message(frame: str) -> str | None:
    """Reject system/developer items, including per-response out-of-band context."""
    try:
        payload = json.loads(frame)
    except (TypeError, ValueError):
        return frame
    if not isinstance(payload, dict):
        return frame
    items = []
    if payload.get("type") == "conversation.item.create":
        items = [payload.get("item")]
    elif payload.get("type") == RESPONSE_CREATE_TYPE:
        response = payload.get("response")
        if isinstance(response, dict) and isinstance(response.get("input"), list):
            items = response["input"]
    for item in items:
        if isinstance(item, dict) and item.get("role") in {"system", "developer"}:
            logger.info("voice-live rejected client system conversation item")
            return None
    return frame


def build_upstream_headers(
    auth_mode: GatewayAuthMode, api_key: str | None, correlation_id: str | None
) -> dict[str, str]:
    """Mirror :meth:`ModelGatewayClient._auth_headers` for the upstream WS: APIM
    subscription key for ``api_key`` mode, bearer for ``bearer`` mode. The browser
    never sees these — they are applied server-side on the pre-handshake request."""
    headers: dict[str, str] = {}
    if correlation_id:
        headers["x-correlation-id"] = correlation_id
    if auth_mode == GatewayAuthMode.api_key and api_key:
        headers["Ocp-Apim-Subscription-Key"] = api_key
    elif auth_mode == GatewayAuthMode.bearer and api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _session_usage() -> TokenUsage:
    """Realtime reports no token usage, so a session meters as one *unknown* call
    (counts toward rate limits, adds no tokens), like the REST voice endpoints."""
    return TokenUsage(known=False, complete=False, calls=1)


async def authenticate_subprotocol(
    provider, settings: Settings, auth: AuthSubprotocol
) -> AuthenticatedUser:
    """Validate the subprotocol credential via the wired auth provider.

    The dev marker is honored ONLY when dev auth is permitted, and carries the
    (spoofable) user id the same way the HTTP dev provider reads ``X-Dev-User``.
    The bearer marker is validated as a real token (entra JWT).
    """
    if auth.marker == DEV_SUBPROTOCOL:
        if not settings.dev_auth_permitted:
            raise AuthError("Dev subprotocol is not permitted in this environment.")
        dev_user = decode_dev_credential(auth.credential)
        creds = AuthCredentials(token=None, headers={"X-Dev-User": dev_user})
    else:
        creds = AuthCredentials(token=auth.credential, headers={})
    return await provider.authenticate(creds)


# --------------------------------------------------------------------------- #
# Upstream connector abstraction (so the relay pump is IO-agnostic and tests can
# inject a fake socket without any network).
# --------------------------------------------------------------------------- #


UpstreamMessageKind = Literal["text", "binary", "close", "error"]
_SAFE_TEXT_MAX_CHARS = 512
_SAFE_EVENT_NAME_MAX_CHARS = 128
_SAFE_TEXT_SCAN_CHARS = 4096
_REDACTED = "[REDACTED]"
_SENSITIVE_ASSIGNMENT_RE = re.compile(
    r"""(?ix)
    (
        ["']?
        (?:authorization|bearer|api(?:[-_]|\s)?key|access[-_]?token|id[-_]?token|
           ocp[-_]?apim[-_]?subscription[-_]?key|subscription(?:[-_]|\s)?key|
           credential|password|secret|sig|token|key)
        ["']?
        \s*[:=]\s*
        ["']?
    )
    ([^"'\s&,;]+)
    """
)
_AUTHORIZATION_RE = re.compile(
    r"(?i)(\bAuthorization\s*[:=]\s*)(?:Bearer\s+)?[^\s,;]+(?:\s+[^\s,;]+)?"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"(?![A-Za-z0-9_-])"
)
_SAFE_EVENT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")


def sanitize_realtime_metadata(value: object, *, max_chars: int = _SAFE_TEXT_MAX_CHARS) -> str:
    """Return bounded, control-free metadata with common credential forms redacted."""

    if not isinstance(value, str):
        return ""
    clean = "".join(
        char for char in value[:_SAFE_TEXT_SCAN_CHARS] if not unicodedata.category(char).startswith("C")
    )
    clean = _AUTHORIZATION_RE.sub(lambda match: f"{match.group(1)}{_REDACTED}", clean)
    clean = _BEARER_RE.sub(f"Bearer {_REDACTED}", clean)
    clean = _SENSITIVE_ASSIGNMENT_RE.sub(lambda match: f"{match.group(1)}{_REDACTED}", clean)
    clean = _JWT_RE.sub(_REDACTED, clean)
    return clean[: max(0, max_chars)]


def _safe_exception_parts(exc: object) -> tuple[str | None, str | None]:
    if isinstance(exc, BaseException):
        exception_class = _safe_exception_class(type(exc).__name__)
        try:
            message = sanitize_realtime_metadata(str(exc))
        except Exception:  # noqa: BLE001 - hostile exception __str__
            message = ""
        return exception_class, message or None
    if isinstance(exc, str):
        message = sanitize_realtime_metadata(exc)
        return "UpstreamWebSocketError", message or None
    return None, None


def _safe_source_event(value: object) -> str | None:
    candidate = sanitize_realtime_metadata(value, max_chars=_SAFE_EVENT_NAME_MAX_CHARS)
    return candidate if _SAFE_EVENT_NAME_RE.fullmatch(candidate) else None


def _safe_exception_class(value: object) -> str | None:
    candidate = sanitize_realtime_metadata(value, max_chars=_SAFE_EVENT_NAME_MAX_CHARS)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,127}", candidate):
        return None
    return candidate


def _safe_close_code(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 65_535:
        return value
    return None


@dataclass(frozen=True, slots=True)
class UpstreamMessage:
    kind: UpstreamMessageKind
    text: str | None = None
    data: bytes | None = None
    close_code: int | None = None
    close_reason: str | None = None
    exception_class: str | None = None
    exception_message: str | None = None
    source_event: str | None = None

    @property
    def code(self) -> int | None:
        return self.close_code

    @property
    def reason(self) -> str | None:
        return self.close_reason

    @property
    def source_ws_event(self) -> str | None:
        return self.source_event


class UpstreamConnection(Protocol):
    async def send_text(self, data: str) -> None: ...
    async def send_bytes(self, data: bytes) -> None: ...
    async def receive(self) -> UpstreamMessage: ...
    async def close(self) -> None: ...


class RealtimeConnector(Protocol):
    def connect(
        self, *, url: str, headers: dict[str, str], timeout: float
    ) -> AbstractAsyncContextManager[UpstreamConnection]: ...


class _AiohttpUpstream:
    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self._ws = ws

    async def send_text(self, data: str) -> None:
        await self._ws.send_str(data)

    async def send_bytes(self, data: bytes) -> None:
        await self._ws.send_bytes(data)

    async def receive(self) -> UpstreamMessage:
        msg = await self._ws.receive()
        source_event = _safe_source_event(getattr(msg.type, "name", None))
        if msg.type == aiohttp.WSMsgType.TEXT:
            text = msg.data if isinstance(msg.data, str) else ""
            return UpstreamMessage("text", text=text, source_event=source_event)
        if msg.type == aiohttp.WSMsgType.BINARY:
            data = msg.data if isinstance(msg.data, bytes) else bytes(msg.data)
            return UpstreamMessage("binary", data=data, source_event=source_event)
        if msg.type == aiohttp.WSMsgType.ERROR:
            error = msg.data if isinstance(msg.data, BaseException) else self._ws.exception()
            exception_class, exception_message = _safe_exception_parts(error or msg.data)
            return UpstreamMessage(
                "error",
                close_code=_safe_close_code(self._ws.close_code),
                exception_class=exception_class,
                exception_message=exception_message,
                source_event=source_event,
            )
        # Preserve close details for CLOSE/CLOSING/CLOSED instead of collapsing the
        # event into an untyped terminator.
        message_close_code = _safe_close_code(msg.data)
        close_code = (
            message_close_code
            if message_close_code is not None
            else _safe_close_code(self._ws.close_code)
        )
        close_reason = sanitize_realtime_metadata(msg.extra) or None
        return UpstreamMessage(
            "close",
            close_code=close_code,
            close_reason=close_reason,
            source_event=source_event,
        )

    async def close(self) -> None:
        await self._ws.close()


class AiohttpRealtimeConnector:
    """Production connector: opens the upstream realtime WS with aiohttp.

    A fresh ``ClientSession`` per connection is fine — realtime sessions are
    long-lived, so the per-session overhead is negligible, and it guarantees clean
    teardown. ``sock_read`` is left unbounded (an idle live session must not be
    dropped); only the connect/handshake is time-bounded.
    """

    def __init__(self, *, single_attempt: bool = False) -> None:
        self._single_attempt = single_attempt

    @asynccontextmanager
    async def connect(
        self, *, url: str, headers: dict[str, str], timeout: float
    ) -> AsyncIterator[UpstreamConnection]:
        client_timeout = aiohttp.ClientTimeout(total=None, sock_connect=timeout)
        attempted = False

        async def one_handshake(
            request: aiohttp.ClientRequest, handler: aiohttp.ClientHandlerType,
        ) -> aiohttp.ClientResponse:
            nonlocal attempted
            # aiohttp can transparently retry a disconnected GET.
            if attempted:
                raise aiohttp.ClientConnectionError("Apps Speech cannot retry its WebSocket handshake.")
            attempted = True
            response = await handler(request)
            if request.headers.get("x-gw-feature") == "avatar-live":
                observe_media_response("avatar-live", response.status, response.headers)
            if 300 <= response.status < 400:
                response.close()
                raise aiohttp.ClientConnectionError("Apps Speech cannot redirect its WebSocket handshake.")
            return response

        async with aiohttp.ClientSession(
            timeout=client_timeout, middlewares=(one_handshake,) if self._single_attempt else (),
        ) as session:
            async with AsyncExitStack() as stack:
                # Independent of the avatar session's overall deadline.
                with anyio.fail_after(timeout if self._single_attempt else None):
                    ws = await stack.enter_async_context(session.ws_connect(url, headers=headers))
                yield _AiohttpUpstream(ws)


# --------------------------------------------------------------------------- #
# Governed tool calling + agent persona inside a live session.
#
# When realtime tools are enabled the relay stops being a pure pump for exactly
# two narrow frame kinds and owns governed function calling, reusing the SAME
# tool registry + executor as chat (authorize -> validate -> run). It:
#   * rewrites the client's ``session.update`` to advertise the authorized tools
#     (flat realtime schema) + ``tool_choice: "auto"`` — scoped to the bound
#     agent's allowlist when one is selected — so the browser can never advertise
#     a tool the gateway didn't authorize, and
#   * on a ``response.function_call_arguments.done`` event, authorizes + executes
#     the call in-process and returns the result to the model via a
#     ``conversation.item.create`` (function_call_output) + ``response.create``.
# When the session is bound to an agent (``?agent=``) the same session.update
# rewrite also sets the server-authoritative persona ``instructions`` (so a voice
# turn carries the same persona as a chat @mention, and the browser can't spoof a
# different one). Every live session's instructions end with the server-owned
# voice delivery guidance (``voice_delivery``), so the relay always owns them.
# Every other frame (audio, transcripts, all other events) is forwarded
# verbatim; only session.update and response.create configuration is rewritten.
# --------------------------------------------------------------------------- #

SESSION_UPDATE_TYPE = "session.update"
RESPONSE_CREATE_TYPE = "response.create"
FUNCTION_CALL_DONE_TYPE = "response.function_call_arguments.done"
RESPONSE_CREATE_FRAME = '{"type":"response.create"}'
# Cheap pre-filters so the hot path only full-parses the two frame kinds the
# bridge owns; audio frames (``input_audio_buffer.append`` / ``response.audio.delta``)
# never contain these markers and are forwarded without a JSON parse.
_FUNCTION_CALL_HINT = '"response.function_call_arguments.done"'


@dataclass(frozen=True)
class RealtimeFunctionCall:
    call_id: str
    name: str
    arguments: str  # raw JSON string the model emitted


def flatten_realtime_tools(nested: Sequence[dict]) -> list[dict]:
    """Convert chat-completions ``{"type":"function","function":{...}}`` tool specs
    to the flat realtime shape ``{"type":"function","name",...}``.

    The realtime API declares tools flat (``name``/``description``/``parameters`` at
    the top level), unlike the nested chat-completions schema the executor emits.
    Entries without a usable function body are skipped.
    """
    out: list[dict] = []
    for entry in nested:
        fn = entry.get("function") if isinstance(entry, dict) else None
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        flat: dict[str, Any] = {"type": "function", "name": fn["name"]}
        if fn.get("description"):
            flat["description"] = fn["description"]
        if fn.get("parameters") is not None:
            flat["parameters"] = fn["parameters"]
        out.append(flat)
    return out


def inject_session_tools(
    frame: str,
    tools: Sequence[dict],
    tool_choice: str,
    *,
    instructions: str | None = None,
    instructions_authoritative: bool = False,
) -> str:
    """Own tool/persona fields in both session and per-response configuration.

    Empty authorized tools must also remove client/native MCP tools. Response
    overrides cannot escape the session policy, including encoded event names.
    Unaffected frames retain their original bytes.
    """
    try:
        payload = json.loads(frame)
    except (ValueError, TypeError):
        return frame
    if not isinstance(payload, dict) or payload.get("type") not in (
        SESSION_UPDATE_TYPE, RESPONSE_CREATE_TYPE,
    ):
        return frame
    is_session = payload["type"] == SESSION_UPDATE_TYPE
    field_name = "session" if is_session else "response"
    original = payload.get(field_name)
    config = dict(original) if isinstance(original, dict) else {}
    if is_session and tools:
        config["tools"] = list(tools)
        config["tool_choice"] = tool_choice
    elif "tools" in config or "tool_choice" in config:
        # Per-response calls inherit the relay-owned session tool contract.
        # With tools off, explicitly clear any client-advertised surface.
        if is_session:
            config["tools"] = []
            config["tool_choice"] = "none"
        else:
            config.pop("tools", None)
            config.pop("tool_choice", None)
    config.pop("prompt", None)
    if instructions is not None:
        config["instructions"] = instructions
    elif instructions_authoritative:
        config.pop("instructions", None)
    if config == original or (original is None and not config):
        return frame
    payload[field_name] = config
    return json.dumps(payload)


def parse_function_call_done(frame: str) -> RealtimeFunctionCall | None:
    """Extract ``(call_id, name, arguments)`` from a function-call-done event.

    Returns ``None`` for any other frame (forwarded verbatim) or a malformed event.
    ``response.function_call_arguments.done`` carries the COMPLETE arguments, so the
    relay never has to accumulate ``.delta`` fragments.
    """
    if _FUNCTION_CALL_HINT not in frame:
        return None
    try:
        payload = json.loads(frame)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or payload.get("type") != FUNCTION_CALL_DONE_TYPE:
        return None
    call_id = payload.get("call_id")
    name = payload.get("name")
    if not isinstance(call_id, str) or not call_id or not isinstance(name, str) or not name:
        return None
    arguments = payload.get("arguments")
    if not isinstance(arguments, str):
        arguments = "{}"
    return RealtimeFunctionCall(call_id=call_id, name=name, arguments=arguments)


def build_function_call_output(call_id: str, output: str) -> str:
    """The ``conversation.item.create`` frame returning a tool result to the model."""
    return json.dumps(
        {
            "type": "conversation.item.create",
            "item": {
                "type": "function_call_output",
                "call_id": call_id,
                "output": output,
            },
        }
    )


def _tool_output(result: Any) -> str:
    """Encode a tool result as the string the function_call_output ``output`` wants."""
    try:
        return json.dumps(result, default=str)
    except (TypeError, ValueError):
        return json.dumps({"result": str(result)})


def _tool_error(message: str) -> str:
    return json.dumps({"error": message})


@dataclass
class ToolBridge:
    """Governed tool calling + persona policy for the live relay.

    Holds the same registry/executor as chat plus the flat realtime tool schemas
    advertised to the model and, optionally, the server-authoritative ``instructions``
    for a bound agent persona. With no tools and no instructions it is a pure
    pass-through, so the relay keeps its byte-for-byte transparent-pump
    behavior. Tools drive in-process governed execution; ``instructions`` only
    rewrites the session.update (no execution), so a persona-only bridge has
    ``enabled is False`` yet still injects the persona.
    """

    registry: ToolRegistry
    executor: ToolExecutor
    ctx: ToolContext
    tools: list[dict]
    tool_choice: str = "auto"
    instructions: str | None = None
    instructions_authoritative: bool = False
    source_version: AssetVersionRef | None = None
    # Evidence about the bound instructions, never the text itself: where the
    # persona/session part came from (as chat receipts name it), its digest, and
    # the delivery guidance version the relay appended.
    instruction_source: str | None = None
    instruction_sha256: str | None = None
    delivery_guidance: str | None = None
    calls: list[ReceiptToolCall] = field(default_factory=list)
    call_count: int = 0

    @property
    def enabled(self) -> bool:
        return bool(self.tools)

    def rewrite_client_frame(self, frame: str) -> str:
        return inject_session_tools(
            frame,
            self.tools,
            self.tool_choice,
            instructions=self.instructions,
            instructions_authoritative=self.instructions_authoritative,
        )

    async def handle_upstream_frame(self, frame: str) -> list[str]:
        """Upstream frames to send back for a function call, or ``[]`` to forward only."""
        if not self.tools:
            return []
        call = parse_function_call_done(frame)
        if call is None:
            return []
        output = await self._run(call)
        return [build_function_call_output(call.call_id, output), RESPONSE_CREATE_FRAME]

    async def _run(self, call: RealtimeFunctionCall) -> str:
        if call.name not in {tool["name"] for tool in self.tools}:
            logger.info("voice-live rejected a tool outside the session contract")
            self._record_call(ReceiptToolCall(tool=call.name, outcome="denied", detail="not_offered"))
            return _tool_error("tool is not permitted in this live session")
        # Authorize through the SAME governance as chat. Built-ins are ``safe`` with
        # no scopes, but a denied/unknown tool must still fail closed to a structured
        # error the model can speak (never an unguarded execution).
        decision = self.registry.authorize(
            call.name,
            granted_scopes=self.ctx.granted_scopes,
            target_hosts=self.ctx.target_hosts,
            approved=call.name in self.ctx.approvals,
        )
        if not decision.allowed:
            reason = decision.reason.value if decision.reason else "denied"
            logger.info("voice-live tool '%s' denied (%s)", call.name, reason)
            self._record_call(ReceiptToolCall(tool=call.name, outcome="denied", detail=reason))
            return _tool_error(f"tool '{call.name}' is not permitted")
        try:
            args = json.loads(call.arguments) if call.arguments.strip() else {}
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
        except (ValueError, TypeError) as exc:
            self._record_call(ReceiptToolCall(tool=call.name, outcome="error", detail="validation_error"))
            return _tool_error(f"invalid arguments: {exc}")
        try:
            result = await self.executor.execute(call.name, args, self.ctx)
        except Exception as exc:  # noqa: BLE001 - any tool failure -> structured error
            self._record_call(ReceiptToolCall(
                tool=call.name, outcome="error", detail="execution_error", arguments=json_payload(args),
            ))
            exception_class, _ = _safe_exception_parts(exc)
            logger.info(
                "voice-live tool '%s' failed (%s)",
                call.name,
                exception_class or "Exception",
            )
            return _tool_error(str(exc))
        self._record_call(ReceiptToolCall(
            tool=call.name, outcome="result", arguments=json_payload(args),
            result=json_payload(result), approval="not_required", callId=call.call_id,
        ))
        return _tool_output(result)

    def _record_call(self, call: ReceiptToolCall) -> None:
        self.call_count += 1
        if len(self.calls) < 16:
            self.calls.append(call.model_copy(update={"tool": safe_tool_label(call.tool)}))


def build_tool_bridge(
    state,
    settings: Settings,
    correlation_id: str,
    *,
    tool_names: Sequence[str] | None = None,
    instructions: str | None = None,
    tools_requested: bool = True,
) -> ToolBridge:
    """Construct the relay's tool bridge from app state.

    Returns an inert bridge (empty tools + no instructions -> pass-through) when
    realtime tools are disabled OR no governed builtin is authorized, so the relay
    stays a pure pump unless tool calling is explicitly turned on alongside the
    realtime feature.

    ``tool_names`` scopes the advertised tools to a specific allowlist (an agent's
    tools); when ``None`` every registered builtin is offered (generic-assistant
    behavior). ``instructions`` binds a server-authoritative agent persona that the
    relay injects into the session.update regardless of the tools gate.

    ``tools_requested`` is the per-session client opt-in (the browser's "Allow tools
    in voice" toggle, carried as ``?tools=1``). Tools are advertised only when BOTH
    the server ``realtime_tools_enabled`` flag AND this opt-in are set, so the
    default is OFF even when an operator has enabled the feature. The persona
    ``instructions`` are independent of this gate (a persona-only session never
    advertises tools but still binds its instructions).
    """
    registry: ToolRegistry = state.tool_registry
    executor: ToolExecutor = state.tool_executor
    ctx = ToolContext(correlation_id=correlation_id)
    names = executor.names() if tool_names is None else list(tool_names)
    tools: list[dict] = []
    if settings.realtime_tools_enabled and tools_requested:
        # schema_for already drops any tool not authorized for this empty context
        # (and any name not in ``names``), so the model only ever sees tools it can
        # actually run AND that the bound agent is allowed to use.
        nested = executor.schema_for(names, registry=registry, ctx=ctx)
        tools = flatten_realtime_tools(nested)
    return ToolBridge(
        registry=registry,
        executor=executor,
        ctx=ctx,
        tools=tools,
        instructions=instructions,
    )


async def resolve_live_agent(state, user, agent_name: str) -> AgentSpec | None:
    """Resolve the live session's selected agent for this user, or ``None``.

    Composes the caller's user-defined agents on top of the curated catalog (same
    resolution chat uses), then looks the mention up case-insensitively. Returns
    ``None`` for an unknown/disabled agent or a store outage, so live voice fails
    OPEN to the generic assistant rather than breaking the session.
    """
    try:
        spec = await state.agent_service.resolve_for(
            user.internal_user_id, agent_name, state.agents, mode="voice",
        )
    except (PublicationError, PolicyError):
        raise
    except Exception:  # noqa: BLE001 - agent resolution must never break a live session
        logger.warning("voice-live agent resolution failed; using generic", exc_info=True)
        return None
    if spec is None or not spec.enabled:
        return None
    return spec


def _bind_voice_instructions(
    bridge: ToolBridge, base: str | None, *, source: str, avatar: bool,
) -> ToolBridge:
    """Make ``base`` plus the delivery guidance the session's only instructions."""
    bridge.instructions = compose_voice_instructions(base, avatar=avatar)
    bridge.instructions_authoritative = True
    bridge.instruction_source = source
    bridge.instruction_sha256 = text_payload(base).sha256
    bridge.delivery_guidance = VOICE_DELIVERY_GUIDANCE_VERSION
    return bridge


async def build_session_bridge(
    state,
    settings: Settings,
    correlation_id: str,
    *,
    user,
    agent_name: str | None,
    session=None,
    tools_requested: bool = True,
    avatar: bool = False,
) -> ToolBridge:
    """Build the relay bridge for a live session, agent-aware when ``agent_name`` is set.

    When the browser names an agent and it resolves for this user, the live session
    speaks as that agent: its ``systemPrompt`` becomes the server-authoritative
    session instructions and the advertised tools are scoped to the agent's own
    allowlist (so a voice turn has the SAME persona + tools as a chat @mention).
    Otherwise the session falls back to the generic assistant with every authorized
    builtin.

    Every path ends its instructions with the versioned voice delivery guidance
    (``avatar`` adds that the user sees an animated avatar), and the relay owns
    the instructions outright: a browser-supplied value is always replaced.

    Session-bound connections use the session's validated effective tool selection
    as the opt-in. The legacy query-bound agent path still honors ``tools_requested``.
    """
    if session is not None:
        policy = await resolve_conversation_policy(
            state, user.internal_user_id, session, mode="voice",
        )
        bridge = build_tool_bridge(
            state,
            settings,
            correlation_id,
            tool_names=policy.voice_tools,
            tools_requested=True,
        )
        bridge.source_version = policy.agent.sourceVersion if policy.agent is not None else None
        return _bind_voice_instructions(
            bridge, policy.instructions, source=policy.instruction_source, avatar=avatar,
        )
    if agent_name:
        spec = await resolve_live_agent(state, user, agent_name)
        if spec is not None:
            bridge = build_tool_bridge(
                state,
                settings,
                correlation_id,
                tool_names=spec.tools,
                tools_requested=tools_requested,
            )
            bridge.source_version = spec.sourceVersion
            return _bind_voice_instructions(
                bridge, spec.systemPrompt, source="agent", avatar=avatar,
            )
    bridge = build_tool_bridge(
        state, settings, correlation_id, tools_requested=tools_requested
    )
    return _bind_voice_instructions(bridge, None, source="default", avatar=avatar)


# --------------------------------------------------------------------------- #
# Bidirectional pump.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class ProtocolErrorMetadata:
    error_type: str | None = None
    code: str | None = None
    param: str | None = None
    event_id: str | None = None
    message: str | None = None

    @property
    def type(self) -> str | None:
        return self.error_type

    def as_log_dict(self) -> dict[str, str | None]:
        return {
            "type": self.error_type,
            "code": self.code,
            "param": self.param,
            "event_id": self.event_id,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class RelayFrameStats:
    text_frames: int = 0
    binary_frames: int = 0
    first_monotonic: float | None = None
    last_monotonic: float | None = None
    event_types: tuple[str, ...] = ()
    # Allowlisted conversation-flow events (realtime_flow), non-zero only.
    event_counts: tuple[tuple[str, int], ...] = ()

    def as_log_dict(self) -> dict[str, object]:
        return {
            "textFrames": self.text_frames,
            "binaryFrames": self.binary_frames,
            "firstMonotonic": self.first_monotonic,
            "lastMonotonic": self.last_monotonic,
            "eventTypes": list(self.event_types),
            "eventCounts": dict(self.event_counts),
        }


@dataclass(frozen=True, slots=True)
class RelayStats:
    client_to_upstream: RelayFrameStats = field(default_factory=RelayFrameStats)
    upstream_to_client: RelayFrameStats = field(default_factory=RelayFrameStats)
    # How each response.done ended (realtime_flow.RESPONSE_OUTCOMES), non-zero only.
    response_outcomes: tuple[tuple[str, int], ...] = ()
    # The first failed response's bounded error identifiers (realtime_flow).
    response_failure: tuple[tuple[str, str], ...] = ()

    def as_log_dict(self) -> dict[str, object]:
        return {
            "clientToUpstream": self.client_to_upstream.as_log_dict(),
            "upstreamToClient": self.upstream_to_client.as_log_dict(),
            "responseOutcomes": dict(self.response_outcomes),
            "responseFailure": dict(self.response_failure),
        }


@dataclass(frozen=True, slots=True)
class RelayMetadata:
    protocol_error: ProtocolErrorMetadata | None = None
    close_code: int | None = None
    close_reason: str | None = None
    exception_class: str | None = None
    exception_message: str | None = None
    source_event: str | None = None

    def as_log_dict(self) -> dict[str, object]:
        return {
            "protocolError": (
                self.protocol_error.as_log_dict() if self.protocol_error is not None else None
            ),
            "closeCode": self.close_code,
            "closeReason": self.close_reason,
            "exceptionClass": self.exception_class,
            "exceptionMessage": self.exception_message,
            "sourceEvent": self.source_event,
        }


@dataclass(frozen=True, slots=True)
class RelayOutcome:
    status: UsageStatus
    metadata: RelayMetadata = field(default_factory=RelayMetadata)
    stats: RelayStats = field(default_factory=RelayStats)

    @property
    def close_code(self) -> int | None:
        return self.metadata.close_code

    @property
    def close_reason(self) -> str | None:
        return self.metadata.close_reason

    @property
    def protocol_error(self) -> ProtocolErrorMetadata | None:
        return self.metadata.protocol_error

    @property
    def exception_class(self) -> str | None:
        return self.metadata.exception_class

    @property
    def exception_message(self) -> str | None:
        return self.metadata.exception_message

    @classmethod
    def from_exception(
        cls,
        exc: BaseException,
        *,
        status: UsageStatus = "error",
        source_event: str,
    ) -> "RelayOutcome":
        exception_class, exception_message = _safe_exception_parts(exc)
        return cls(
            status=status,
            metadata=RelayMetadata(
                exception_class=exception_class,
                exception_message=exception_message,
                source_event=_safe_source_event(source_event),
            ),
        )


@dataclass(slots=True)
class _MutableFrameStats:
    # The direction's allowlisted flow events; other event types are not counted.
    flow_events: Mapping[str, str] = field(default_factory=dict)
    text_frames: int = 0
    binary_frames: int = 0
    first_monotonic: float | None = None
    last_monotonic: float | None = None
    event_types: list[str] = field(default_factory=list)
    event_counts: dict[str, int] = field(default_factory=dict)

    def observe(self, *, text: bool, event_type: str | None = None) -> None:
        now = time.monotonic()
        if self.first_monotonic is None:
            self.first_monotonic = now
        self.last_monotonic = now
        if text:
            self.text_frames += 1
            if event_type is not None and len(self.event_types) < 32:
                self.event_types.append(event_type)
            if event_type is not None and event_type in self.flow_events:
                self.event_counts[event_type] = self.event_counts.get(event_type, 0) + 1
        else:
            self.binary_frames += 1

    def freeze(self) -> RelayFrameStats:
        return RelayFrameStats(
            text_frames=self.text_frames,
            binary_frames=self.binary_frames,
            first_monotonic=self.first_monotonic,
            last_monotonic=self.last_monotonic,
            event_types=tuple(self.event_types),
            event_counts=_flow.ordered_counts(self.event_counts, self.flow_events),
        )


@dataclass(frozen=True, slots=True)
class _RelayTermination:
    status: UsageStatus
    close_code: int | None = None
    close_reason: str | None = None
    exception_class: str | None = None
    exception_message: str | None = None
    source_event: str | None = None


@dataclass(slots=True)
class _RelayState:
    stopped: anyio.Event
    client_stats: _MutableFrameStats = field(
        default_factory=lambda: _MutableFrameStats(flow_events=_flow.CLIENT_FLOW_EVENTS)
    )
    upstream_stats: _MutableFrameStats = field(
        default_factory=lambda: _MutableFrameStats(flow_events=_flow.UPSTREAM_FLOW_EVENTS)
    )
    response_outcomes: dict[str, int] = field(default_factory=dict)
    # None until a response fails; then that first failure's identifiers only.
    response_failure: tuple[tuple[str, str], ...] | None = None
    protocol_error: ProtocolErrorMetadata | None = None
    termination: _RelayTermination | None = None

    def observe_response_done(self, frame: str) -> None:
        """Count how one ``response.done`` ended; keep why the first failure failed."""
        done = _flow.parse_response_done(frame)
        self.response_outcomes[done.outcome] = self.response_outcomes.get(done.outcome, 0) + 1
        if done.outcome == "failed" and self.response_failure is None:
            self.response_failure = done.failure

    def stop(self, termination: _RelayTermination) -> None:
        if self.termination is None:
            self.termination = termination
            self.stopped.set()

    def outcome(self) -> RelayOutcome:
        termination = self.termination or _RelayTermination(
            status="cancelled", source_event="local_stop"
        )
        status: UsageStatus = "error" if self.protocol_error is not None else termination.status
        return RelayOutcome(
            status=status,
            metadata=RelayMetadata(
                protocol_error=self.protocol_error,
                close_code=_safe_close_code(termination.close_code),
                close_reason=sanitize_realtime_metadata(termination.close_reason) or None,
                exception_class=(
                    _safe_exception_class(termination.exception_class)
                ),
                exception_message=(
                    sanitize_realtime_metadata(termination.exception_message) or None
                ),
                source_event=_safe_source_event(termination.source_event),
            ),
            stats=RelayStats(
                client_to_upstream=self.client_stats.freeze(),
                upstream_to_client=self.upstream_stats.freeze(),
                response_outcomes=_flow.ordered_counts(
                    self.response_outcomes, _flow.RESPONSE_OUTCOMES,
                ),
                response_failure=self.response_failure or (),
            ),
        )


def _validated_event_type(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > _SAFE_EVENT_NAME_MAX_CHARS:
        return None
    return value if _SAFE_EVENT_NAME_RE.fullmatch(value) else None


def _safe_protocol_field(value: object) -> str | None:
    sanitized = sanitize_realtime_metadata(value, max_chars=_SAFE_EVENT_NAME_MAX_CHARS)
    return sanitized or None


def inspect_realtime_text_frame(
    frame: str, *, include_protocol_error: bool
) -> tuple[str | None, ProtocolErrorMetadata | None]:
    """Extract only a validated event name and bounded protocol-error metadata."""

    try:
        payload = json.loads(frame)
    except (TypeError, ValueError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    event_type = _validated_event_type(payload.get("type"))
    if not include_protocol_error or event_type != "error":
        return event_type, None
    error = payload.get("error")
    error_fields = error if isinstance(error, dict) else {}
    protocol_event_id = error_fields.get("event_id")
    if not isinstance(protocol_event_id, str):
        protocol_event_id = payload.get("event_id")
    return event_type, ProtocolErrorMetadata(
        error_type=_safe_protocol_field(error_fields.get("type")),
        code=_safe_protocol_field(error_fields.get("code")),
        param=_safe_protocol_field(error_fields.get("param")),
        event_id=_safe_protocol_field(protocol_event_id),
        message=(
            sanitize_realtime_metadata(error_fields.get("message")) or None
        ),
    )


def _termination_from_exception(
    exc: BaseException, *, status: UsageStatus, source_event: str
) -> _RelayTermination:
    exception_class, exception_message = _safe_exception_parts(exc)
    return _RelayTermination(
        status=status,
        exception_class=exception_class,
        exception_message=exception_message,
        source_event=_safe_source_event(source_event),
    )


def _client_termination_from_exception(exc: BaseException) -> _RelayTermination:
    if isinstance(exc, WebSocketDisconnect):
        return _RelayTermination(
            status="cancelled",
            close_code=_safe_close_code(exc.code),
            close_reason=sanitize_realtime_metadata(exc.reason) or None,
            source_event="websocket.disconnect",
        )
    exception_class, exception_message = _safe_exception_parts(exc)
    return _RelayTermination(
        status="cancelled",
        exception_class=exception_class,
        exception_message=exception_message,
        source_event="client.disconnect",
    )


_voice_policy: ContextVar[Callable[[], Awaitable[None]] | None] = ContextVar(
    "voice_model_policy", default=None,
)

async def _check_voice_frame_policy(
    resolution: LiveVoiceProviderResolution,
    policy_service: PolicyService | None,
    *,
    avatar: bool,
) -> None:
    requests: list[PolicyRequest] = []
    if resolution.deployment is not None:
        requests.append(PolicyRequest(
            "model.invoke", model_id=resolution.model_id,
            deployment=resolution.deployment,
        ))
    elif resolution.apps_speech_url is not None:
        if avatar and (policy_service is None or not policy_service.enabled):
            raise PolicyError(PolicyDecision("unavailable", "policy_unavailable"))
        requests.append(PolicyRequest("speech.invoke", model_id=resolution.model_id))
    else:
        requests.append(PolicyRequest("tool.invoke", tool_name="unscoped_service"))
    if avatar:
        requests.append(PolicyRequest("avatar.use"))

    def validate(actor: EffectivePolicy) -> None:
        if resolution.deployment is not None or resolution.apps_speech_url is not None:
            return
        binding = current_binding()
        if binding is None:
            raise PolicyError(PolicyDecision("unavailable", "reauthentication_required"))
        profile = binding.restricted_profile or binding.service.restricted_profile(actor.owner_id)
        if profile is not None and profile != "realtime-setup-canary":
            raise PolicyError(PolicyDecision("deny", "canary_policy_incompatible"))
        if "models" in actor.domains or "zones" in actor.domains:
            raise PolicyError(PolicyDecision("unavailable", "policy_surface_unsupported"))

    await require_policies(requests, service=policy_service, validate=validate)


async def _send_upstream(
    upstream: UpstreamConnection,
    lock: anyio.Lock,
    *,
    text: str | None = None,
    data: bytes | None = None,
) -> None:
    """Serialize every write to the upstream socket.

    Both pumps may write upstream — the client pump forwards client frames, and the
    upstream pump injects tool results — and aiohttp's ws send is not safe under
    concurrency. The lock is uncontended (so free) when tools are disabled, since
    only the client pump writes then.
    """
    async with lock:
        event_type = None
        if text is not None:
            event_type, _ = inspect_realtime_text_frame(text, include_protocol_error=False)
        guard = _voice_policy.get()
        # Stopping output never needs a fresh grant: cancellation, truncation,
        # clearing input, and clearing the avatar's queued speech. The same set
        # never counts as avatar-session activity (realtime_avatar).
        if guard is not None and event_type not in OUTPUT_STOP_EVENT_TYPES:
            await guard()
        setup = current_realtime_setup()
        if setup is not None:
            await setup.before_send(text=text, data=data)
        if text is not None:
            await upstream.send_text(text)
        elif data is not None:
            await upstream.send_bytes(data)


class ClientFrameRefused(Exception):
    """A client frame the relay refuses outright: one bounded error, then close."""

    def __init__(self, frame: str, source_event: str) -> None:
        super().__init__(source_event)
        self.frame = frame
        self.source_event = source_event


async def _send_client(
    client_ws: WebSocket,
    lock: anyio.Lock,
    *,
    text: str | None = None,
    data: bytes | None = None,
) -> None:
    """Serialize every write to the browser socket.

    The upstream pump forwards provider frames, the client pump may answer a
    refused frame, and an avatar session's idle watchdog sends warnings;
    Starlette's send is not safe under concurrency. Uncontended otherwise.
    """
    async with lock:
        if text is not None:
            await client_ws.send_text(text)
        elif data is not None:
            await client_ws.send_bytes(data)


async def _pump_client_to_upstream(
    client_ws: WebSocket,
    upstream: UpstreamConnection,
    lock: anyio.Lock,
    rewrite_client_frame: Callable[[str], str | None],
    state: _RelayState,
    client_lock: anyio.Lock | None = None,
    avatar: LiveAvatarSession | None = None,
) -> None:
    client_lock = client_lock or anyio.Lock()
    try:
        while True:
            try:
                message = await client_ws.receive()
            except RuntimeError as exc:
                state.stop(_client_termination_from_exception(exc))
                return
            if message["type"] == "websocket.disconnect":
                state.stop(
                    _RelayTermination(
                        status="cancelled",
                        close_code=_safe_close_code(message.get("code")),
                        close_reason=sanitize_realtime_metadata(message.get("reason")) or None,
                        source_event="websocket.disconnect",
                    )
                )
                return
            text = message.get("text")
            if text is not None:
                setup = current_realtime_setup()
                if setup is not None:
                    setup.client_frame(text)
                event_type, _ = inspect_realtime_text_frame(
                    text, include_protocol_error=False
                )
                if event_type == _avatar.PLAYBACK_EVENT:
                    if avatar is not None:
                        avatar.observe_playback(text)
                    continue
                state.client_stats.observe(text=True, event_type=event_type)
                if avatar is not None and client_frame_is_activity(event_type):
                    avatar.touch()
                try:
                    rewritten = rewrite_client_frame(text)
                except ClientFrameRefused as refusal:
                    logger.info("voice-live refused a client frame (%s)", refusal.source_event)
                    try:
                        await _send_client(client_ws, client_lock, text=refusal.frame)
                    except (WebSocketDisconnect, RuntimeError):
                        pass
                    state.stop(_RelayTermination(status="error", source_event=refusal.source_event))
                    return
                if rewritten is not None:
                    await _send_upstream(upstream, lock, text=rewritten)
                continue
            data = message.get("bytes")
            if data is not None:
                state.client_stats.observe(text=False)
                await _send_upstream(upstream, lock, data=data)
                continue
            state.stop(_RelayTermination(status="cancelled", source_event="client_stop"))
            return
    except WebSocketDisconnect as exc:
        state.stop(_client_termination_from_exception(exc))
    except Exception as exc:  # noqa: BLE001 - converted to bounded relay metadata
        state.stop(
            _termination_from_exception(
                exc, status="error", source_event="client_to_upstream"
            )
        )


async def _pump_upstream_to_client(
    upstream: UpstreamConnection,
    client_ws: WebSocket,
    lock: anyio.Lock,
    bridge: ToolBridge,
    state: _RelayState,
    rewrite_upstream_frame: Callable[[str], str] | None,
    client_lock: anyio.Lock | None = None,
    avatar: LiveAvatarSession | None = None,
) -> None:
    client_lock = client_lock or anyio.Lock()
    # A close reason or error message is provider text too: in an avatar session
    # it could echo the provider avatar id, and it is logged at completion.
    scrub = avatar.scrub_optional if avatar is not None else (lambda value: value)
    try:
        while True:
            msg = await upstream.receive()
            if msg.kind == "close":
                state.stop(
                    _RelayTermination(
                        status=(
                            "complete"
                            if msg.close_code in (None, WS_NORMAL_CLOSURE)
                            else "error"
                        ),
                        close_code=msg.close_code,
                        close_reason=scrub(msg.close_reason),
                        source_event=msg.source_event or "upstream.close",
                    )
                )
                return
            if msg.kind == "error":
                state.stop(
                    _RelayTermination(
                        status="error",
                        close_code=msg.close_code,
                        close_reason=scrub(msg.close_reason),
                        exception_class=msg.exception_class,
                        exception_message=scrub(msg.exception_message),
                        source_event=msg.source_event or "upstream.error",
                    )
                )
                return
            if msg.kind == "text" and msg.text is not None:
                setup = current_realtime_setup()
                setup_complete = False
                if setup is not None:
                    setup_complete = await setup.server_frame(text=msg.text, data=None)
                video = False
                stop_event: str | None = None
                if avatar is not None:
                    # Avatar sessions: video is bounded and forwarded verbatim but
                    # never inspected; every other frame is read only after the
                    # provider avatar id is scrubbed from it.
                    decision = avatar.upstream(msg.text)
                    video, stop_event, outbound = decision.video, decision.stop, decision.forward
                    if decision.inspect is None:
                        state.upstream_stats.observe(text=True)
                    else:
                        event_type, protocol_error = inspect_realtime_text_frame(
                            decision.inspect, include_protocol_error=True
                        )
                        state.upstream_stats.observe(text=True, event_type=event_type)
                        if event_type == _flow.RESPONSE_DONE_TYPE:
                            state.observe_response_done(decision.inspect)
                        if protocol_error is not None and state.protocol_error is None:
                            state.protocol_error = protocol_error
                else:
                    event_type, protocol_error = inspect_realtime_text_frame(
                        msg.text, include_protocol_error=True
                    )
                    state.upstream_stats.observe(text=True, event_type=event_type)
                    if event_type == _flow.RESPONSE_DONE_TYPE:
                        state.observe_response_done(msg.text)
                    if protocol_error is not None and state.protocol_error is None:
                        state.protocol_error = protocol_error
                    outbound = (
                        rewrite_upstream_frame(msg.text) if rewrite_upstream_frame else msg.text
                    )
                if outbound is not None:
                    try:
                        await _send_client(client_ws, client_lock, text=outbound)
                    except (WebSocketDisconnect, RuntimeError) as exc:
                        state.stop(_client_termination_from_exception(exc))
                        return
                if stop_event is not None:
                    state.stop(_RelayTermination(status="error", source_event=stop_event))
                    return
                if setup_complete:
                    state.stop(_RelayTermination(status="complete", source_event="setup_complete"))
                    return
                # Governed tool calling: a function-call event is executed in-process
                # and its result returned upstream. No-op (and no JSON parse) for
                # every other frame, and entirely skipped when tools are disabled.
                if bridge.enabled and not video:
                    for frame in await bridge.handle_upstream_frame(msg.text):
                        await _send_upstream(upstream, lock, text=frame)
            elif msg.kind == "binary" and msg.data is not None:
                setup = current_realtime_setup()
                if setup is not None:
                    await setup.server_frame(text=None, data=msg.data)
                state.upstream_stats.observe(text=False)
                if avatar is not None:
                    # Voice Live sends JSON text only. A binary frame would bypass
                    # the frame bound and the provider-id scrub, so it ends the
                    # avatar session instead of reaching the browser.
                    avatar.end_reason = "stream_refused"
                    try:
                        await _send_client(
                            client_ws, client_lock, text=_avatar.stream_refused_error(),
                        )
                    except (WebSocketDisconnect, RuntimeError):
                        pass
                    state.stop(_RelayTermination(
                        status="error", source_event="avatar_upstream_binary_refused",
                    ))
                    return
                try:
                    await _send_client(client_ws, client_lock, data=msg.data)
                except (WebSocketDisconnect, RuntimeError) as exc:
                    state.stop(_client_termination_from_exception(exc))
                    return
            else:
                state.stop(_RelayTermination(status="error", source_event="upstream.invalid"))
                return
    except WebSocketDisconnect as exc:
        state.stop(_client_termination_from_exception(exc))
    except Exception as exc:  # noqa: BLE001 - converted to bounded relay metadata
        state.stop(
            _termination_from_exception(
                exc, status="error", source_event="upstream_to_client"
            )
        )


async def _avatar_idle_watchdog(
    client_ws: WebSocket,
    client_lock: anyio.Lock,
    avatar: LiveAvatarSession,
    state: _RelayState,
) -> None:
    """End an avatar session nobody is talking in; it streams (and bills) while idle.

    It also re-runs the session's per-send policy guard at a bounded interval,
    so a revoked grant ends the session even if the client sends nothing the
    guard checks.
    """
    try:
        while True:
            await anyio.sleep(_avatar.IDLE_TICK_SECONDS)
            action, remaining = avatar.idle_check()
            if action == "timeout":
                state.stop(
                    _RelayTermination(status="cancelled", source_event="avatar_idle_timeout")
                )
                return
            if action == "warn":
                await _send_client(
                    client_ws, client_lock, text=avatar.idle_warning_event(remaining),
                )
            guard = _voice_policy.get()
            if guard is None or not avatar.policy_recheck_due():
                continue
            try:
                await guard()
            except Exception as exc:  # noqa: BLE001 - any failure refuses, fail closed
                denied = isinstance(exc, PolicyError) and exc.decision.outcome != "unavailable"
                avatar.end_reason = "policy_revoked"
                await _send_client(
                    client_ws, client_lock,
                    text=_avatar.unavailable_error("policy_denied" if denied else "policy_unavailable"),
                )
                state.stop(
                    _RelayTermination(status="error", source_event="avatar_policy_revoked")
                )
                return
    except (WebSocketDisconnect, RuntimeError) as exc:
        state.stop(_client_termination_from_exception(exc))


async def relay(
    client_ws: WebSocket,
    upstream: UpstreamConnection,
    *,
    max_seconds: float,
    bridge: ToolBridge,
    rewrite_client_frame: Callable[[str], str | None] | None = None,
    rewrite_upstream_frame: Callable[[str], str] | None = None,
    avatar: LiveAvatarSession | None = None,
    state: _RelayState | None = None,
) -> RelayOutcome:
    """Pump frames both ways and return a content-free, typed terminal outcome."""

    send_lock = anyio.Lock()
    client_lock = anyio.Lock()
    if current_realtime_setup() is not None:
        max_seconds = min(max_seconds or SETUP_MAX_SECONDS, SETUP_MAX_SECONDS)
    if avatar is not None:
        # Avatar time bills while idle; the idle watchdog is independent.
        max_seconds = (
            min(max_seconds, avatar.max_seconds)
            if max_seconds and max_seconds > 0 else avatar.max_seconds
        )
    rewrite = rewrite_client_frame or bridge.rewrite_client_frame
    if state is None:
        state = _RelayState(stopped=anyio.Event())

    async def run() -> None:
        async with anyio.create_task_group() as tg:
            tg.start_soon(
                _pump_client_to_upstream,
                client_ws,
                upstream,
                send_lock,
                rewrite,
                state,
                client_lock,
                avatar,
            )
            tg.start_soon(
                _pump_upstream_to_client,
                upstream,
                client_ws,
                send_lock,
                bridge,
                state,
                rewrite_upstream_frame,
                client_lock,
                avatar,
            )
            if avatar is not None:
                tg.start_soon(_avatar_idle_watchdog, client_ws, client_lock, avatar, state)
            await state.stopped.wait()
            tg.cancel_scope.cancel()

    cancelled_exc_class = anyio.get_cancelled_exc_class()
    try:
        if max_seconds and max_seconds > 0:
            with anyio.move_on_after(max_seconds) as scope:
                await run()
            if scope.cancelled_caught:
                if avatar is not None and avatar.end_reason is None:
                    avatar.end_reason = "session_limit"
                state.stop(
                    _RelayTermination(
                        status="cancelled", source_event="max_duration_timeout"
                    )
                )
        else:
            await run()
    except cancelled_exc_class as exc:
        state.stop(
            _RelayTermination(status="cancelled", source_event="framework.cancelled")
        )
        try:
            setattr(exc, "_ai4ia_relay_outcome", state.outcome())
        except Exception:  # pragma: no cover - cancellation type may prohibit attributes
            pass
        raise
    return state.outcome()


# --------------------------------------------------------------------------- #
# Route.
# --------------------------------------------------------------------------- #


async def _deny(
    client_ws: WebSocket,
    code: int,
    *,
    security_reason: str | None = None,
    close_reason: str = "",
) -> None:
    if security_reason:
        emit_security_block("realtime_auth", security_reason, "voice_live")
    try:
        await client_ws.close(code=code, reason=close_reason)
    except (RuntimeError, WebSocketDisconnect):
        # Already closed/disconnected; nothing to do.
        pass


async def _refuse_avatar(client_ws: WebSocket, refusal: AvatarRefusal) -> None:
    """One bounded, id-free error event, then a policy close. No upstream exists yet."""
    emit_security_block("realtime_auth", refusal.security_reason, "voice_live")
    try:
        await client_ws.send_text(refusal.frame)
    except (RuntimeError, WebSocketDisconnect):
        pass
    await _deny(client_ws, WS_POLICY_VIOLATION)


def _outcome_with_exception(
    outcome: RelayOutcome | None,
    exc: BaseException,
    *,
    status: UsageStatus,
    source_event: str,
) -> RelayOutcome:
    exception_class, exception_message = _safe_exception_parts(exc)
    if outcome is None:
        return RelayOutcome.from_exception(
            exc, status=status, source_event=source_event
        )
    metadata = outcome.metadata
    resolved_status: UsageStatus = (
        "error" if metadata.protocol_error is not None else status
    )
    return RelayOutcome(
        status=resolved_status,
        metadata=RelayMetadata(
            protocol_error=metadata.protocol_error,
            close_code=metadata.close_code,
            close_reason=metadata.close_reason,
            exception_class=exception_class,
            exception_message=exception_message,
            source_event=_safe_source_event(source_event),
        ),
        stats=outcome.stats,
    )


def _cancelled_relay_outcome(outcome: RelayOutcome | None) -> RelayOutcome:
    metadata = outcome.metadata if outcome is not None else RelayMetadata()
    return RelayOutcome(
        status="error" if metadata.protocol_error is not None else "cancelled",
        metadata=RelayMetadata(
            protocol_error=metadata.protocol_error,
            close_code=metadata.close_code,
            close_reason=metadata.close_reason,
            exception_class=metadata.exception_class,
            exception_message=metadata.exception_message,
            source_event="framework.cancelled",
        ),
        stats=outcome.stats if outcome is not None else RelayStats(),
    )


async def _run_relay_with_finalization(
    *,
    run_relay: Callable[[], Awaitable[RelayOutcome]],
    finalize_relay: Callable[[RelayOutcome], Awaitable[None]],
) -> None:
    outcome: RelayOutcome | None = None
    cancelled_exc_class = anyio.get_cancelled_exc_class()
    try:
        try:
            outcome = await run_relay()
            # Deliver cancellation requested as the relay returned before entering
            # the shielded finalizer, so the recorded outcome remains truthful.
            await checkpoint_if_cancelled()
        except cancelled_exc_class as exc:
            partial_outcome = getattr(exc, "_ai4ia_relay_outcome", None)
            if isinstance(partial_outcome, RelayOutcome):
                outcome = partial_outcome
            outcome = _cancelled_relay_outcome(outcome)
            raise
        except Exception as exc:  # noqa: BLE001 - converted to bounded relay metadata
            outcome = _outcome_with_exception(
                outcome,
                exc,
                status="error",
                source_event="upstream.connect_or_relay",
            )
    finally:
        final_outcome = outcome or RelayOutcome(
            status="cancelled",
            metadata=RelayMetadata(source_event="local_stop"),
        )
        with anyio.CancelScope(shield=True):
            await finalize_relay(final_outcome)


def _emit_relay_completion(
    *,
    correlation_id: str,
    resolution: LiveVoiceProviderResolution,
    outcome: RelayOutcome,
    usage_error: tuple[str | None, str | None] | None,
    avatar: LiveAvatarSession | None = None,
    avatar_usage_error: tuple[str | None, str | None] | None = None,
    delivery_guidance: str | None = None,
) -> None:
    target = resolution.usage_target
    payload: dict[str, object] = {
        "event": "voice_live_completion",
        "correlationId": correlation_id,
        "provider": resolution.provider.id,
        "protocol": resolution.protocol,
        "usageTarget": {
            "provider": target.provider,
            "deployment": target.deployment,
            "target": target.target,
            "region": target.region,
            "dataZone": target.dataZone,
        },
        "model": resolution.model_id,
        "outcome": outcome.status,
        "deliveryGuidance": delivery_guidance,
        "metadata": outcome.metadata.as_log_dict(),
        "stats": outcome.stats.as_log_dict(),
    }
    if resolution.echo_reference is not None:
        payload["echoReference"] = ECHO_REFERENCE_CLIENT
    evidence = resolution.parameter_evidence
    reasoning_effort = evidence.reasoning_effort if evidence is not None else None
    temperature_omitted = evidence.temperature_omitted if evidence is not None else 0
    # The relay's own parameter choices, as in the custom event (flow v2).
    if reasoning_effort is not None:
        payload[_flow.REASONING_EFFORT_PROPERTY] = _flow.bounded_identifier(reasoning_effort)
    if temperature_omitted > 0:
        payload[_flow.TEMPERATURE_OMITTED_PROPERTY] = temperature_omitted
    if usage_error is not None:
        payload["usageError"] = {
            "exceptionClass": usage_error[0],
            "exceptionMessage": usage_error[1],
        }
    avatar_evidence = avatar.evidence() if avatar is not None else None
    if avatar_evidence is not None:
        # Counts, durations and an 8-character record prefix only: never a
        # frame, a provider avatar id or any media byte.
        payload["avatar"] = avatar_evidence
        if avatar_usage_error is not None:
            payload["avatarUsageError"] = {
                "exceptionClass": avatar_usage_error[0],
                "exceptionMessage": avatar_usage_error[1],
            }
    line = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    if avatar is not None:
        # Backstop for any provider-derived metadata field: the provider avatar
        # id never reaches the log, whichever field it arrived in.
        line = avatar.scrub(line)
    logger.info(line)
    timestamps = [
        value
        for value in (
            outcome.stats.client_to_upstream.first_monotonic,
            outcome.stats.client_to_upstream.last_monotonic,
            outcome.stats.upstream_to_client.first_monotonic,
            outcome.stats.upstream_to_client.last_monotonic,
        )
        if value is not None
    ]
    duration_ms = (
        int((max(timestamps) - min(timestamps)) * 1000)
        if len(timestamps) >= 2
        else None
    )
    attributes: dict[str, object] = {
        "correlationId": correlation_id,
        "provider": resolution.provider.id,
        "protocol": resolution.protocol,
        "model": resolution.model_id,
        "outcome": outcome.status,
        "sourceEvent": outcome.metadata.source_event,
        "closeCode": outcome.metadata.close_code,
        "clientTextFrames": outcome.stats.client_to_upstream.text_frames,
        "clientBinaryFrames": outcome.stats.client_to_upstream.binary_frames,
        "upstreamTextFrames": outcome.stats.upstream_to_client.text_frames,
        "upstreamBinaryFrames": outcome.stats.upstream_to_client.binary_frames,
        "durationMs": duration_ms,
        "deliveryGuidance": delivery_guidance,
        # Allowlisted flow counts and response outcomes as flat numbers; a key
        # absent from an event that carries flowVersion means zero. Version 2
        # adds the first failure's bounded error identifiers and the relay's
        # own parameter choices.
        **_flow.event_properties(
            outcome.stats.client_to_upstream.event_counts,
            outcome.stats.upstream_to_client.event_counts,
            outcome.stats.response_outcomes,
            failure=outcome.stats.response_failure,
            reasoning_effort=reasoning_effort,
            temperature_omitted=temperature_omitted,
        ),
    }
    if resolution.echo_reference is not None:
        attributes["echoReference"] = ECHO_REFERENCE_CLIENT
    if avatar is not None and avatar_evidence is not None:
        attributes.update({
            "avatarRef": avatar_evidence["recordRef"],
            "avatarConfirmed": avatar_evidence["confirmed"],
            "avatarBillableSeconds": avatar_evidence["billableSeconds"],
            "avatarVideoFrames": avatar_evidence["videoFrames"],
            "avatarEndReason": avatar_evidence["endReason"],
        })
        for key, value in avatar.client_playback.items():
            attributes[f"avatarClient{key[0].upper()}{key[1:]}"] = value
        attributes = {
            key: avatar.scrub(value) if isinstance(value, str) else value
            for key, value in attributes.items()
        }
    emit_custom_event("voice_live_completion", attributes)


# Close codes for relay-owned terminations; anything else follows its status.
_RELAY_CLOSE_CODES: dict[str, int] = {
    "client_avatar_event_refused": WS_POLICY_VIOLATION,
    "avatar_policy_revoked": WS_POLICY_VIOLATION,
    "avatar_frame_too_large": WS_MESSAGE_TOO_BIG,
}


def _relay_close_code(outcome: RelayOutcome) -> int:
    code = _RELAY_CLOSE_CODES.get(outcome.metadata.source_event or "")
    if code is not None:
        return code
    return WS_INTERNAL_ERROR if outcome.status == "error" else WS_NORMAL_CLOSURE


async def _finalize_relay(
    *,
    websocket: WebSocket,
    state,
    user: AuthenticatedUser,
    correlation_id: str,
    resolution: LiveVoiceProviderResolution,
    outcome: RelayOutcome,
    avatar: LiveAvatarSession | None = None,
    delivery_guidance: str | None = None,
) -> None:
    usage_error: tuple[str | None, str | None] | None = None
    cancelled_exc_class = anyio.get_cancelled_exc_class()
    try:
        await state.usage.record_completion(
            user_id=user.internal_user_id,
            session_id=LIVE_SESSION_ID,
            model_id=resolution.model_id,
            target=resolution.usage_target,
            usage=_session_usage(),
            status=outcome.status,
            correlation_id=correlation_id,
        )
    except cancelled_exc_class:
        raise
    except Exception as exc:  # noqa: BLE001 - metering is best effort by convention
        usage_error = _safe_exception_parts(exc)

    avatar_usage_error: tuple[str | None, str | None] | None = None
    if avatar is not None:
        avatar.finish()
        seconds = avatar.billable_seconds
        if seconds > 0:
            # The avatar meter is its own row, billed per second on top of the
            # voice session. Only a server-observed, confirmed avatar is metered.
            try:
                await state.usage.record_completion(
                    user_id=user.internal_user_id,
                    session_id=LIVE_SESSION_ID,
                    model_id=avatar.billing_model_id,
                    target=UsageTarget.managed_service(
                        provider=PHOTO_AVATAR_PROVIDER,
                        target=PHOTO_AVATAR_LIVE_TARGET,
                        region=avatar.home_region,
                    ),
                    usage=TokenUsage(known=False, complete=False, calls=1),
                    status=outcome.status,
                    provider_completed=True,
                    correlation_id=correlation_id,
                    billable_units=seconds,
                    billing_unit="second",
                    resource_ref=avatar.record_ref,
                )
            except cancelled_exc_class:
                raise
            except Exception as exc:  # noqa: BLE001 - metering is best effort by convention
                avatar_usage_error = _safe_exception_parts(exc)
        if avatar.verification_failed:
            try:
                await mark_live_avatar_verification_failed(
                    state, user, avatar.record_id, provider_code=_avatar.VERIFICATION_FAILED_CODE,
                )
            except cancelled_exc_class:
                raise
            except Exception as exc:  # noqa: BLE001 - the refusal already stood
                logger.warning(
                    "voice-live avatar re-verification mark failed (%s)", type(exc).__name__,
                )

    _emit_relay_completion(
        correlation_id=correlation_id,
        resolution=resolution,
        outcome=outcome,
        usage_error=usage_error,
        avatar=avatar,
        avatar_usage_error=avatar_usage_error,
        delivery_guidance=delivery_guidance,
    )
    ended = avatar.ended_event() if avatar is not None else None
    if ended is not None:
        try:
            await websocket.send_text(ended)
        except (RuntimeError, WebSocketDisconnect):
            pass
    await _deny(websocket, _relay_close_code(outcome))


def _delivery_guidance_notes(bridge: ToolBridge) -> list[str]:
    """The receipt marker for the delivery guidance the relay actually bound."""
    return [VOICE_DELIVERY_RECEIPT_NOTE] if bridge.delivery_guidance is not None else []


# Receipt notes the voice relay writes. build_receipt passes every note through
# the credential redactor, which masks any [A-Za-z0-9_-] run of 32 or more
# characters, so each note must stay shorter or it reads as ***REDACTED***.
VOICE_USAGE_RECEIPT_NOTE = "voice_usage_not_recorded"
VOICE_PARAMS_RECEIPT_NOTE = "voice_model_params_not_recorded"
AVATAR_MEDIA_RECEIPT_NOTE = "avatar_media_not_recorded"
VOICE_NOT_STARTED_RECEIPT_NOTE = "voice_not_started"
# A session whose microphone audio carried the client's own playback as the
# echo reference (configuration evidence, never audio).
ECHO_REFERENCE_RECEIPT_NOTE = "echo_reference_client"
VOICE_RELAY_RECEIPT_NOTES = (
    VOICE_USAGE_RECEIPT_NOTE,
    VOICE_PARAMS_RECEIPT_NOTE,
    AVATAR_MEDIA_RECEIPT_NOTE,
    VOICE_NOT_STARTED_RECEIPT_NOTE,
    VOICE_DELIVERY_RECEIPT_NOTE,
    ECHO_REFERENCE_RECEIPT_NOTE,
)


def _echo_reference_notes(resolution: LiveVoiceProviderResolution) -> list[str]:
    return [ECHO_REFERENCE_RECEIPT_NOTE] if resolution.echo_reference is not None else []


async def _record_avatar_receipt(
    *,
    state,
    user: AuthenticatedUser,
    session,
    correlation_id: str,
    resolution: LiveVoiceProviderResolution,
    bridge: ToolBridge,
    avatar: LiveAvatarSession,
    outcome: RelayOutcome,
) -> None:
    """Owner-visible execution evidence for a chat-bound live avatar session.

    Mirrors the published-voice receipt: runtime, offered and invoked tools,
    unknown voice usage, and the avatar's record prefix, confirmed seconds and
    per-second cost estimate. Never frames, provider ids or hidden reasoning;
    ``fromCommand`` keeps the marker out of every model history.
    """
    cost = avatar.cost()
    confirmed = avatar.confirmed_at is not None
    evidence = ReceiptAvatarEvidence(
        recordRef=avatar.record_ref,
        baseModel=avatar.base_model,
        confirmed=confirmed,
        billableSeconds=avatar.billable_seconds,
        videoFrames=avatar.video_frames,
        endReason=avatar.end_reason,
        cost=ReceiptAvatarCost(
            known=bool(cost is not None and cost.known),
            estCostMicroUsd=cost.micro_usd if cost is not None and cost.known else None,
            currency=cost.currency if cost is not None else avatar.pricing.currency,
            priceVersion=cost.version if cost is not None else avatar.pricing.version,
            billingModelId=avatar.billing_model_id,
        ) if confirmed else None,
    )
    receipt = build_receipt(
        runtime=ReceiptRuntime(
            modelId=resolution.model_id, api=resolution.protocol,
            region=resolution.usage_target.region, agent=session.agentName,
            instructionSource=bridge.instruction_source,
            instructionSha256=bridge.instruction_sha256,
        ),
        correlation_id=correlation_id,
        calls=bridge.calls,
        usage=_session_usage(),
        offered=[{"type": "function", "function": tool} for tool in bridge.tools],
        status=(
            "error" if outcome.status == "error"
            else "cancelled" if outcome.status == "cancelled" else "complete"
        ),
        partial=outcome.status != "complete",
        notes=[
            VOICE_USAGE_RECEIPT_NOTE, VOICE_PARAMS_RECEIPT_NOTE,
            AVATAR_MEDIA_RECEIPT_NOTE, *_delivery_guidance_notes(bridge),
            *_echo_reference_notes(resolution),
        ],
    )
    receipt.toolCallCount = bridge.call_count
    receipt.avatar = evidence
    try:
        await state.session_repo.add_message(user.internal_user_id, Message(
            sessionId=session.id, userId=user.internal_user_id, role=MessageRole.assistant,
            source=MessageSource.voice, fromCommand=True,
            content="Avatar voice session ended.", agent=session.agentName,
            status=MessageStatus.error if outcome.status == "error" else MessageStatus.complete,
            executionReceipt=with_trace_summary(enforce_receipt_budget(receipt)),
        ))
    except Exception as exc:  # noqa: BLE001 - evidence is best effort after the session
        logger.warning("voice-live avatar receipt write failed (%s)", type(exc).__name__)


async def _realtime_setup_for_actor(
    state, user: AuthenticatedUser, resolution: LiveVoiceProviderResolution,
    query, bridge: ToolBridge, url: str,
    rewrite: Callable[[str], str | None],
) -> RealtimeSetup | None:
    from ..policy.context import current_binding

    policy = getattr(state, "policy", None)
    if policy is None:
        return None
    binding = current_binding()
    profile = (
        binding.restricted_profile if binding is not None else None
    ) or policy.restricted_profile(user.internal_user_id, cached=True)
    if profile is None:
        return None
    if (
        profile != "realtime-setup-canary" or resolution.provider.id != AZURE_OPENAI_PROVIDER_ID
        or resolution.protocol != "ga" or resolution.deployment is None
        or any(name in query for name in ("agent", "session", "tools", _avatar.AVATAR_QUERY_PARAM))
        or bridge.enabled
    ):
        raise RealtimeSetupRejected()
    probe = getattr(state, "realtime_canary_policy_probe", None)
    if not callable(probe) or not callable(getattr(state, "realtime_canary_dispatch_guard", None)):
        raise RealtimeSetupRejected()
    expected = rewrite(SETUP_INPUT)
    if expected is None:
        raise RealtimeSetupRejected()

    async def current_authority() -> bool:
        settings = state.settings
        if not settings.realtime_enabled or settings.realtime_protocol.value != "ga":
            return False
        decision = await state.realtime_canary_policy_probe(
            user, resolution.model_id, resolution.deployment,
        )
        return decision.outcome == "allow"

    setup = RealtimeSetup(
        user.internal_user_id, resolution.deployment.deploymentName, url, expected, current_authority,
    )
    await setup.check_current()
    return setup


@router.websocket("/api/voice/live")
async def voice_live(websocket: WebSocket) -> None:
    clear_admission_owner()
    clear_policy_context()
    _voice_policy.set(None)
    state = websocket.app.state
    settings: Settings = state.settings

    # 1. Feature flag: inert by default. Refuse before doing anything else.
    requested = (websocket.query_params.get("provider") or settings.voice_default_provider_id).strip().lower()
    if not settings.realtime_enabled and not (
        requested == SPEECH_VOICE_LIVE_PROVIDER_ID
        and settings.speech_voice_live_enabled
        and settings.speech_transport == SpeechTransport.apps_gateway
    ):
        await _deny(
            websocket, WS_POLICY_VIOLATION, security_reason="feature_disabled"
        )
        return

    # 2. Origin allowlist (WS handshakes are not CORS-preflighted).
    if not origin_allowed(
        websocket.headers.get("origin"),
        settings.realtime_allowed_origin_list,
        reflect_when_unset=settings.env == Environment.local,
    ):
        await _deny(websocket, WS_POLICY_VIOLATION, security_reason="origin_rejected")
        return

    # 3. Auth: extract + validate the token from the subprotocol.
    auth = parse_auth_subprotocols(websocket.scope.get("subprotocols") or [])
    if auth is None:
        await _deny(websocket, WS_POLICY_VIOLATION, security_reason="auth_missing")
        return
    try:
        user = await authenticate_subprotocol(state.auth_provider, settings, auth)
    except AuthError:
        await _deny(websocket, WS_POLICY_VIOLATION, security_reason="auth_invalid")
        return

    admission = getattr(state, "hard_quota", None)
    if admission is not None:
        set_admission_owner(admission, user.internal_user_id)
    policy_service = getattr(state, "policy", None)
    if policy_service is not None:
        bind_authenticated(policy_service, user)

    session = None
    session_id = (websocket.query_params.get("session") or "").strip()
    if session_id:
        try:
            session = await state.session_repo.get_session(
                user.internal_user_id, session_id
            )
        except SessionNotFoundError:
            await _deny(
                websocket, WS_POLICY_VIOLATION, security_reason="session_unavailable"
            )
            return

    # 4. Resolve the provider + upstream target (browser never sees it).
    try:
        provider_resolution = _resolve_live_voice_provider(
            state,
            settings,
            websocket.query_params.get("provider"),
            model=websocket.query_params.get("model"),
            region=websocket.query_params.get("region"),
        )
    except RealtimeResolutionError as exc:
        await _deny(
            websocket, WS_POLICY_VIOLATION, security_reason="provider_unavailable",
            close_reason=str(exc),
        )
        return
    except LiveVoiceProviderError:
        await _deny(
            websocket, WS_POLICY_VIOLATION, security_reason="provider_unavailable"
        )
        return

    # Live photo avatar (Speech Voice Live only). The browser names one of its
    # own record ids; a wrong provider or a malformed id never reaches a store.
    avatar_param = websocket.query_params.get(_avatar.AVATAR_QUERY_PARAM)
    avatar_record_id: str | None = None
    if settings.apps_speech_avatar_only and len(websocket.query_params.getlist(_avatar.AVATAR_QUERY_PARAM)) != 1:
        await _deny(websocket, WS_POLICY_VIOLATION, security_reason="avatar_required")
        return
    if avatar_param is not None:
        if provider_resolution.provider.id != SPEECH_VOICE_LIVE_PROVIDER_ID:
            await _deny(
                websocket, WS_POLICY_VIOLATION, security_reason="avatar_provider_unsupported"
            )
            return
        if not valid_record_id(avatar_param):
            await _deny(websocket, WS_POLICY_VIOLATION, security_reason="avatar_invalid")
            return
        avatar_record_id = avatar_param

    # Live-Reference AEC (Speech Voice Live only). The browser asks; the catalog
    # decides. An invalid, repeated, wrong-provider or unoffered request is
    # refused, never quietly downgraded to the server reference.
    echo_values = websocket.query_params.getlist(ECHO_REFERENCE_QUERY_PARAM)
    if echo_values:
        if echo_values != [ECHO_REFERENCE_CLIENT]:
            await _deny(websocket, WS_POLICY_VIOLATION, security_reason="echo_reference_invalid")
            return
        if provider_resolution.provider.id != SPEECH_VOICE_LIVE_PROVIDER_ID:
            await _deny(
                websocket, WS_POLICY_VIOLATION,
                security_reason="echo_reference_provider_unsupported",
            )
            return
        try:
            provider_resolution = apply_echo_reference(provider_resolution)
        except LiveVoiceProviderError:
            await _deny(
                websocket, WS_POLICY_VIOLATION, security_reason="echo_reference_unavailable"
            )
            return

    # 5. Entitlement gate BEFORE opening the upstream socket.
    decision = await state.entitlements.check(user.internal_user_id)
    if not decision.allowed:
        await _deny(websocket, WS_POLICY_VIOLATION, security_reason="entitlement_denied")
        return

    # Handshake complete: echo the auth marker as the selected subprotocol.
    await websocket.accept(
        subprotocol=auth.marker,
        headers=[(b"x-ai4ia-realtime-protocol", provider_resolution.protocol.encode("ascii"))],
    )

    correlation_id = new_correlation_id()
    set_correlation_id(correlation_id)
    url = provider_resolution.apps_speech_url or build_upstream_url(
        provider_resolution.base_url,
        provider_resolution.api_version,
        provider_resolution.target_name,
        target_param=provider_resolution.target_param,
        features=provider_resolution.features,
    )
    headers = build_upstream_headers(
        provider_resolution.auth_mode,
        provider_resolution.api_key,
        correlation_id,
    )
    connector: RealtimeConnector = (
        state.speech_apps_connector if provider_resolution.apps_speech_url is not None else state.realtime_connector
    )
    # Resolve the avatar on every connection, before any admission or upstream:
    # ownership, readiness, re-verification, home and availability (avatar.use
    # enforced) come from layer 1's grant; the relay adds the target-region match
    # and refuses an unpriced meter under a cost cap. A refusal is one bounded
    # error and a policy close, never a silent audio-only fallback.
    avatar: LiveAvatarSession | None = None
    if avatar_record_id is not None:
        managed = provider_resolution.managed_model
        opened = await open_live_avatar(
            state, settings, user, avatar_record_id,
            session_region=managed.initialRegion if managed is not None else None,
        )
        if isinstance(opened, AvatarRefusal):
            await _refuse_avatar(websocket, opened)
            return
        avatar = opened
    # Agent-aware live voice: when the browser names an agent (?agent=), bind that
    # agent's persona + tool allowlist into the session (server-authoritative). The
    # ?tools= opt-in gates tool advertisement per session (default OFF). Every
    # session's instructions end with the server-owned voice delivery guidance.
    try:
        bridge = await build_session_bridge(
            state, settings, correlation_id, user=user,
            agent_name=None if session is not None else websocket.query_params.get("agent"),
            session=session,
            tools_requested=parse_tools_opt_in(websocket.query_params.get("tools")),
            avatar=avatar is not None,
        )
    except (PublicationError, PolicyError):
        await _deny(websocket, WS_POLICY_VIOLATION, security_reason="publication_unavailable")
        return
    publication = None
    if bridge.source_version is not None:
        if session is None or provider_resolution.deployment is None:
            await _deny(websocket, WS_POLICY_VIOLATION, security_reason="publication_scope_required")
            return
        try:
            publication = await prepare_execution(
                state, bridge.source_version, mode="voice", model_id=provider_resolution.model_id,
                deployment=provider_resolution.deployment, session=session,
            )
            bind_execution(publication)
            contracts = {}
            for offered in bridge.tools:
                name = offered["name"]
                definition, spec = bridge.executor.get(name), bridge.registry.get(name)
                if definition is None or spec is None:
                    raise PublicationError("publication_tool_unavailable")
                contracts[name] = tool_contract_hash(
                    spec, offered.get("parameters") or {}, description=offered.get("description"),
                    metadata=definition.consent_metadata,
                )
            await publication.observe(contracts, [tool["name"] for tool in bridge.tools])
        except (PublicationError, PolicyError):
            await _deny(websocket, WS_POLICY_VIOLATION, security_reason="publication_unavailable")
            return

    async def check_voice_policy() -> None:
        await _check_voice_frame_policy(
            provider_resolution, policy_service, avatar=avatar is not None,
        )

    _voice_policy.set(check_voice_policy)

    def rewrite_client_frame(frame: str) -> str | None:
        # WebRTC is never used: the relay refuses the handshake (and any other
        # client avatar control) on every provider instead of passing it through.
        if refused_client_event(frame):
            raise ClientFrameRefused(connect_refused_error(), "client_avatar_event_refused")
        provider_frame = provider_resolution.rewrite_client_frame(frame)
        if provider_frame is None:
            return None
        safe_frame = reject_client_system_message(provider_frame)
        if safe_frame is None:
            return None
        rewritten = bridge.rewrite_client_frame(safe_frame)
        # Last in the chain, so nothing after it can alter the server-owned block.
        return avatar.inject(rewritten) if avatar is not None else rewritten

    try:
        setup = await _realtime_setup_for_actor(
            state, user, provider_resolution, websocket.query_params,
            bridge, url, rewrite_client_frame,
        )
    except RealtimeSetupRejected:
        await _deny(websocket, WS_POLICY_VIOLATION, security_reason="canary_policy_denied")
        return
    open_payload = {"operation": "session_open", "endpoint": url}
    if provider_resolution.apps_speech_url is not None:
        open_payload["speechModel"] = provider_resolution.model_id
    if setup is not None:
        open_payload.update({"protocol": "ga", "provider": AZURE_OPENAI_PROVIDER_ID})
    connected = False
    # Socket cleanup can raise a fresh cancellation under the expired apps
    # deadline. Keep the counters outside that context, not on the exception.
    relay_state = _RelayState(stopped=anyio.Event())

    async def dispatch_relay() -> RelayOutcome:
        nonlocal connected
        if provider_resolution.apps_speech_url is not None:
            with anyio.fail_after(settings.realtime_timeout_seconds):
                headers["Authorization"] = f"Bearer {await state.speech_apps_token()}"
        async with AsyncExitStack() as stack:
            avatar_quota = None
            if avatar is not None:
                # Live avatar time is its own metered surface (avatar.use), admitted
                # before the unchanged voice-session admission and any connect.
                avatar_quota = await stack.enter_async_context(admitted_dispatch(
                    "avatar_live", avatar.admission_payload(), deployment=None,
                    required=settings.hard_quota_enabled,
                    policy_required=settings.group_policy_enabled,
                ))
            quota = await stack.enter_async_context(admitted_dispatch(
                "realtime", open_payload,
                deployment=(
                    provider_resolution.deployment.deploymentName
                    if provider_resolution.deployment is not None else None
                ),
                required=settings.hard_quota_enabled,
                policy_required=settings.group_policy_enabled,
            ))
            provider = (
                "azure.ai.openai" if provider_resolution.provider.id == AZURE_OPENAI_PROVIDER_ID
                else "azure.ai.speech"
            )
            telemetry = stack.enter_context(client_operation(
                f"realtime_inference {provider_resolution.model_id}", "model", url, {
                    "gen_ai.operation.name": "realtime_inference", "gen_ai.provider.name": provider,
                    "gen_ai.system": provider, "gen_ai.request.model": provider_resolution.model_id,
                },
                enabled=True,
            ))
            telemetry.attribute("gen_ai.request.stream", True)
            if telemetry.span is not None:
                telemetry.tool_kinds = ["function"] if bridge.tools else []
            try:
                outgoing = inject_trace_headers(headers, telemetry.span)
                if provider_resolution.apps_speech_url is not None and avatar is not None:
                    outgoing = {**outgoing, **media_headers(
                        settings, "avatar-live", user.internal_user_id, avatar.record_id,
                    )}
                async with connector.connect(
                    url=url, headers=outgoing,
                    timeout=settings.realtime_timeout_seconds,
                ) as upstream:
                    connected = True
                    if avatar is not None:
                        try:
                            await websocket.send_text(avatar.session_event())
                        except (WebSocketDisconnect, RuntimeError):
                            pass
                    outcome = await relay(
                        websocket, upstream, max_seconds=settings.realtime_max_session_seconds,
                        bridge=bridge, rewrite_client_frame=rewrite_client_frame,
                        rewrite_upstream_frame=provider_resolution.rewrite_upstream_frame,
                        avatar=avatar, state=relay_state,
                    )
                    if outcome.status == "complete":
                        quota.report()
                        if avatar_quota is not None:
                            avatar_quota.report()
                    telemetry.outcome = summary_outcome(outcome.status)
                    if outcome.status in {"error", "cancelled"}:
                        telemetry.error("execution" if outcome.status == "error" else "cancelled")
                    return outcome
            finally:
                if avatar is not None:
                    # The meter ends when the upstream socket is closed.
                    avatar.finish()

    async def run_relay() -> RelayOutcome:
        if avatar is not None and provider_resolution.apps_speech_url is not None:
            # Token, admission, handshake and all relay frames share one budget.
            # Retain partial frame evidence and leave final accounting shielded.
            with anyio.move_on_after(avatar.max_seconds):
                return await dispatch_relay()
            avatar.end_reason = "session_limit"
            outcome = _cancelled_relay_outcome(relay_state.outcome())
            return replace(outcome, metadata=replace(outcome.metadata, source_event="max_duration_timeout"))
        if setup is None:
            return await dispatch_relay()
        remaining = setup.deadline - setup.clock()
        if remaining <= 0:
            raise RealtimeSetupRejected()
        # The limit includes policy admission and connection establishment,
        # not a new full window after a slow handshake. Final accounting and
        # socket close remain outside this processing deadline.
        with anyio.fail_after(remaining):
            return await dispatch_relay()

    async def finalize_relay(outcome: RelayOutcome) -> None:
        await _finalize_relay(
            websocket=websocket,
            state=state,
            user=user,
            correlation_id=correlation_id,
            resolution=provider_resolution,
            outcome=outcome,
            avatar=avatar,
            delivery_guidance=bridge.delivery_guidance,
        )
        if avatar is not None and session is not None and publication is None and connected:
            await _record_avatar_receipt(
                state=state, user=user, session=session, correlation_id=correlation_id,
                resolution=provider_resolution, bridge=bridge, avatar=avatar, outcome=outcome,
            )
        if publication is not None and session is not None:
            runtime = ReceiptRuntime(
                modelId=provider_resolution.model_id, deployment=provider_resolution.target_name,
                api=provider_resolution.protocol, agent=session.agentName,
                instructionSource=bridge.instruction_source,
                instructionSha256=bridge.instruction_sha256,
                publication=publication_evidence(),
            )
            receipt = build_receipt(
                runtime=runtime, correlation_id=correlation_id,
                calls=bridge.calls, usage=_session_usage() if connected else TokenUsage.empty(),
                offered=[{"type": "function", "function": tool} for tool in bridge.tools],
                status="error" if outcome.status == "error" else "cancelled" if outcome.status == "cancelled" else "complete",
                partial=outcome.status != "complete",
                notes=[
                    VOICE_USAGE_RECEIPT_NOTE, VOICE_PARAMS_RECEIPT_NOTE,
                    *(
                        _delivery_guidance_notes(bridge) if connected
                        else [VOICE_NOT_STARTED_RECEIPT_NOTE]
                    ),
                ],
            )
            receipt.toolCallCount = bridge.call_count
            await state.session_repo.add_message(user.internal_user_id, Message(
                sessionId=session.id, userId=user.internal_user_id, role=MessageRole.assistant,
                source=MessageSource.voice, fromCommand=True,
                content="Published voice session ended.", agent=session.agentName,
                status=MessageStatus.error if outcome.status == "error" else MessageStatus.complete,
                executionReceipt=with_trace_summary(enforce_receipt_budget(receipt)),
            ))

    with realtime_setup_scope(setup):
        await _run_relay_with_finalization(
            run_relay=run_relay,
            finalize_relay=finalize_relay,
        )
