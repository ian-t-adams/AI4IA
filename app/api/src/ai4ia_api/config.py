"""Typed application settings sourced from environment variables.

Fail-closed posture (per security review):
- The dev auth provider is only allowed when ``env == local`` or
  ``allow_dev_auth`` is explicitly true; otherwise startup fails.
- In ``prod`` the model gateway must require inbound auth (never ``none``).
- ``entra`` auth requires a tenant + audience; ``cosmos`` store requires an
  endpoint.
"""
from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from functools import lru_cache
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlparse
from uuid import UUID

from pydantic import AliasChoices, Field, PrivateAttr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .agents.approvals import ApprovalPolicy as ToolApprovalMode
from .official_mcp_catalog import load_official_mcp_catalog
from .realtime_protocol import RealtimeProtocol
from .voice_provider_catalog import (
    APPS_AVATAR_SPEECH_MODEL,
    EXPECTED_PROVIDER_IDS,
    SPEECH_APPS_REALTIME_API_VERSION,
    SPEECH_VOICE_LIVE_PROVIDER_ID,
    SpeechVoiceProvider,
    load_voice_provider_catalog,
)

if TYPE_CHECKING:
    from .catalog import ModelCatalog, ModelEntry
    from .http_retry import RetryPolicy
    from .thin_gateway_contract import ThinGatewayManifest
    from .video_jobs.qualification import PilotWindow

class Environment(str, Enum):
    local = "local"
    dev = "dev"
    prod = "prod"


class AuthProviderKind(str, Enum):
    dev = "dev"
    entra = "entra"


class GatewayProviderStyle(str, Enum):
    # Azure/Foundry-native: deployment in the path + api-version query param.
    azure_openai_native = "azure_openai_native"
    # OpenAI-compatible: `model` in the body, no deployment path segment.
    openai_compatible = "openai_compatible"


class GatewayAuthMode(str, Enum):
    none = "none"
    api_key = "api_key"
    bearer = "bearer"


class SpeechTransport(str, Enum):
    off = "off"
    legacy_gateway = "legacy_gateway"
    apps_gateway = "apps_gateway"


def speech_apps_realtime_base(value: str) -> str:
    """Canonical ``wss://host`` for the separately configured apps Voice Live origin.

    The origin is its own gateway setting: it is never derived from or
    compared to the apps REST base, and nothing falls back to that host.
    """
    match = re.fullmatch(r"wss://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.azure-api\.net)(?::443)?/?", value)
    if not match:
        raise RuntimeError(
            "AI4IA_SPEECH_APPS_REALTIME_ORIGIN requires the issued wss://<service>.azure-api.net origin."
        )
    return f"wss://{match[1]}"


_DIRECT_MODEL_GATEWAY_HOST_SUFFIXES = (
    "openai.azure.com",
    "services.ai.azure.com",
    "cognitiveservices.azure.com",
    "azure-api.net",
)
_DIRECT_FOUNDRY_HOST_SUFFIXES = _DIRECT_MODEL_GATEWAY_HOST_SUFFIXES[:3]
# Global default caps the request-count hard-admission scope cannot enforce.
_DEFAULT_TOKEN_USD_CAPS = (
    "default_tokens_per_day", "default_cost_per_day_micro_usd",
    "default_tokens_per_month", "default_cost_per_month_micro_usd",
)


def _csv_items(
    raw: str | None,
    *,
    normalize: Callable[[str], str] = str,
) -> list[str]:
    return [
        value
        for part in (raw or "").split(",")
        if (value := normalize(part.strip()))
    ]


# Shared-gateway surfaces beyond the default ordinary chat-router final dispatch.
SHARED_GATEWAY_SCOPES = frozenset({
    "tool_loop", "summarization", "memory_planner", "document_processing", "embeddings",
    "images", "document_ocr", "decision", "speech",
    "image_edits", "transcription",
})


def shared_gateway_route(entry: ModelEntry | None) -> tuple[str, str | None] | None:
    """The shared operation path and required opt-in scope for one catalog entry.

    ``None`` scope means the default ordinary chat-router dispatch. Provider
    routes exist only on the 2.2.0 lane contract and each needs its own scope.
    """
    if entry is None:
        return None
    if entry.category == "embedding":
        return "/embeddings", "embeddings"
    if entry.category == "image" and entry.api in {"chat", "bfl", "mai"}:
        return "/deployments/{deployment}/images/generations", "images"
    if entry.category == "document-ocr" and entry.api == "mistral_ocr":
        return "/deployments/{deployment}/document/ocr", "document_ocr"
    if entry.category == "decision" and entry.api == "decision":
        return "/deployments/{deployment}/systemone", "decision"
    if entry.category == "tts" and entry.api == "chat":
        return "/deployments/{deployment}/audio/speech", "speech"
    if entry.category == "transcription" and entry.api == "chat":
        return "/deployments/{deployment}/audio/transcriptions", "transcription"
    if not entry.conversational:
        return None
    path = {"chat": "/chat/completions", "responses": "/responses"}.get(entry.api)
    return (path, None) if path is not None else None


def shared_gateway_edit_route(entry: ModelEntry | None) -> tuple[str, str] | None:
    """The secondary multipart image-edit route of an editing-capable image row.

    It never replaces the row's generation route: an image deployment is listed
    once and the ``image_edits`` scope separately admits its edits operation.
    """
    if (
        entry is not None and entry.category == "image" and entry.api == "chat"
        and entry.imageEditing
    ):
        return "/deployments/{deployment}/images/edits", "image_edits"
    return None


class SessionStoreKind(str, Enum):
    memory = "memory"
    cosmos = "cosmos"


class MemoryStoreKind(str, Enum):
    # Per-user semantic memory is off entirely.
    disabled = "disabled"
    # In-process cosine store: good for local/dev/tests; not durable across
    # restarts or replicas.
    in_memory = "in_memory"
    # Canonical per-user text + vectors in the existing Cosmos DB account.
    cosmos = "cosmos"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AI4IA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    env: Environment = Environment.local
    private_recovery_candidate: bool = False
    private_cosmos_required: bool = False
    # Default-off source guard for a dev-only shared-gateway chat pilot. This
    # requires process-local state and rejects inherited effectful features.
    chat_pilot_isolation_enabled: bool = False
    chat_pilot_allowed_oid: str | None = None
    chat_pilot_allowed_azp: str | None = None
    # Entra object ID of the one owner admitted on revision-specific and label
    # ingress hosts (``<app>--<suffix>.`` / ``<app>---<label>.``), which reach a
    # staged 0%-traffic proof revision directly. Unset or malformed admits nobody
    # there; the app's main FQDN is unaffected. See ``proof_host``.
    proof_owner_oid: str | None = None

    # --- Auth ---
    auth_provider: AuthProviderKind = AuthProviderKind.dev
    allow_dev_auth: bool = False
    dev_user_sub: str = "dev-user"
    dev_user_name: str = "Dev User"
    dev_user_email: str = "dev@example.com"

    entra_tenant_id: str | None = None
    entra_audience: str | None = None
    # Comma-separated list of tenant IDs allowed when multi-tenant.
    entra_allowed_tenants: str | None = None

    # --- Model gateway ---
    model_gateway_url: str = "http://localhost:9099"
    model_gateway_auth_mode: GatewayAuthMode = GatewayAuthMode.none
    model_gateway_api_key: str | None = None
    model_gateway_api_key_header: str = "Ocp-Apim-Subscription-Key"
    # Server/IaC-owned comma-separated proxy ingress hostnames. Production accepts
    # the model gateway only when its normalized host exactly matches this set.
    model_gateway_allowed_hosts: str | None = None
    gateway_provider_style: GatewayProviderStyle = GatewayProviderStyle.azure_openai_native
    gateway_api_version: str = "2025-04-01-preview"
    gateway_timeout_seconds: float = 120.0
    # Versioned, default-OFF stateless HTTP/SSE transport. The private manifest is
    # required and validated before the selector can be enabled; capture remains
    # unavailable in contract v2.
    shared_gateway_enabled: bool = False
    shared_gateway_consumer_mode: Literal["legacy", "thin"] = "legacy"
    shared_gateway_strict: bool = False
    apps_gateway_enabled: bool = False
    apps_gateway_config_path: str | None = None
    # Unset follows issuance of a transcription operation in the apps manifest.
    apps_gateway_transcription_enabled: bool | None = None
    # Unset follows issuance of an OCR operation in the apps manifest.
    apps_gateway_document_ocr_large_body_enabled: bool | None = None
    # Unset follows issuance of a qualified Messages grant in the apps manifest.
    apps_gateway_claude_messages_enabled: bool | None = None
    apps_gateway_claude_unqualified_placements_enabled: bool = False
    apps_gateway_claude_max_tokens: int = Field(default=1024, ge=1, le=2**31 - 1)
    shared_gateway_claude_messages_enabled: bool = False
    shared_gateway_video_jobs_enabled: bool = False
    apps_media_attribution_features: str = ""
    _media_attribution_features: frozenset[str] = PrivateAttr(default=frozenset())
    # Default-off apps-lane text-to-video pilot, separate from the retired legacy
    # video generation and from the provider-free proof CLI. ``read_only`` serves
    # only the owner's existing jobs; ``paid`` also admits submissions, but only
    # for verified pilot principals, issued profiles and an explicit per-model
    # allowance (empty = zero; three in total). Ordinary playback also requires
    # a separate per-model permit.
    apps_video_jobs_mode: Literal["off", "read_only", "paid"] = "off"
    apps_video_jobs_pilot_principals: str | None = Field(default=None, repr=False)
    apps_video_jobs_paid_models: str | None = None
    # Default-off ordinary access for verified home-tenant members instead of
    # enrolled pilots: no principal list, invite code, admin prerequisite or
    # release ledger. It still needs group policy, entitlements, metering and all
    # three video attribution labels; the gateway enforces rate, the app no budget.
    apps_video_member_access: bool = False
    # Unset = no qualification. Names the one release whose operator-written,
    # per-model private gates may each admit one attempt (video_jobs/qualification).
    apps_video_qualification_release: str | None = None
    apps_video_qualification_window: str | None = Field(default=None, repr=False)
    _video_qualification: PilotWindow | None = PrivateAttr(default=None)
    shared_gateway_activation_manifest: str | None = None
    # Explicit comma-separated opt-in of exact catalog deployment names for
    # non-pilot shared routing. Unlisted deployments, and stateful Responses,
    # deliberately stay on the legacy proxy. Must be empty when the selector is off.
    shared_gateway_deployments: str | None = None
    # Reduction-preserving surface opt-in. Empty keeps shared routing limited to
    # the ordinary chat router's final stateless dispatch; each named scope
    # (SHARED_GATEWAY_SCOPES) additionally admits that surface's listed deployments.
    shared_gateway_scopes: str | None = None
    api_identity_client_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("AZURE_CLIENT_ID"),
    )
    # Staging is not capability issuance or runtime selection.
    gateway_attempts_v1_staged: bool = False
    # Image generation has its own api-version + timeout: image models
    # (gpt-image-2 etc.) can take much longer than a chat turn and may track a
    # different supported api-version than chat. 2024-10-21 (GA) is verified
    # against the deployed gpt-image-2 deployment.
    gateway_image_api_version: str = "2024-10-21"
    gateway_image_timeout_seconds: float = 180.0
    # Image edits (``images/edits``, multipart) are documented only on the dated
    # 2025-04-01-preview inference version; GA 2024-10-21 has no edits
    # operation. Kept separate so the verified generation version is unchanged.
    gateway_image_edit_api_version: str = "2025-04-01-preview"
    # Voice — speech-to-text (whisper) and text-to-speech
    # (gpt-4o-mini-tts; tts-hd is retired) ride the same gateway/auth path as chat. They
    # track their own api-version and a generous timeout (audio synthesis /
    # transcription can exceed a chat turn). gpt-4o-mini-tts speech is only
    # served on a 2025 api-version (2024-10-21 GA returns 404 for it), and that
    # api-version also serves whisper transcription, so both share one version.
    gateway_audio_api_version: str = "2025-03-01-preview"
    gateway_audio_timeout_seconds: float = 120.0
    # --- Outbound transient-retry (bespoke httpx clients) ---
    # Conservative retry for IDEMPOTENT outbound reads (GET) on our own httpx
    # clients only — e.g. the Content Understanding result poll.
    # Retries only transient failures
    # (connection/timeout errors, HTTP 429/502/503/504), honoring Retry-After,
    # with capped exponential backoff + jitter. The two hard caps below bound the
    # blast radius so a dead dependency fails fast; writes are never retried.
    # Azure SDK call sites (cosmos/search/blob/keyvault) are excluded — those
    # SDKs retry internally. See ai4ia_api.http_retry.
    outbound_retry_max_attempts: int = 3
    outbound_retry_deadline_seconds: float = 20.0
    # --- Voice Live: real-time speech-to-speech relay ---
    # Feature-flagged and default-OFF: with realtime_enabled=False the
    # ``/api/voice/live`` WebSocket refuses (closes immediately), so the app's
    # default behavior is byte-for-byte unchanged. When enabled, the browser
    # connects to the API's external ingress (the Next.js HTTP proxy can't proxy
    # WebSockets) and the relay opens the upstream realtime socket through APIM,
    # bypassing the HTTP/SSE-only SimpleL7Proxy. The browser never sees the
    # deployment or gateway credential. Governance (auth + entitlement gate +
    # metering + Origin/auth validation) is enforced in the relay.
    realtime_enabled: bool = False
    # Azure OpenAI realtime preview api-version. The preview surface is reached at
    # ``{base}/realtime?api-version=<v>&deployment=<dep>`` (the GA surface uses
    # ``/v1/realtime?model=`` instead); 2025-04-01-preview is verified against the
    # deployed gpt-realtime (version 2025-08-28) on Microsoft Learn.
    realtime_api_version: str = "2025-04-01-preview"
    # Upstream APIM base for the realtime WebSocket. Deployed IaC sets this
    # separately from the SimpleL7Proxy model gateway URL. Local-only setups may
    # omit it and use the model-gateway fallback. http(s) is converted to ws(s).
    realtime_base_url: str | None = None
    # Scoped APIM realtime subscription. It must never reuse the proxy ingress key.
    realtime_gateway_api_key: str | None = None
    # Staging provisions a separate, scoped APIM WebSocket API; it does NOT
    # select GA. Selection is server-only and stays preview until approved.
    realtime_ga_enabled: bool = False
    realtime_protocol: RealtimeProtocol = RealtimeProtocol.preview
    realtime_ga_base_url: str = ""
    realtime_ga_gateway_api_key: str = ""
    # Upstream connect/handshake timeout (seconds).
    realtime_timeout_seconds: float = 30.0
    # Optional hard clamp on a single live session's total duration (seconds);
    # 0 disables the clamp. Defense against an abandoned/runaway socket holding a
    # metered session open indefinitely.
    realtime_max_session_seconds: float = 0.0
    # Comma-separated browser Origin allowlist for the relay handshake. WS
    # handshakes are not CORS-preflighted, so the relay validates Origin itself.
    # Empty reflects (allows any) ONLY in the local env; in any deployed env an
    # empty allowlist rejects every Origin (fail-closed).
    realtime_allowed_origins: str | None = None
    # Voice provider rollout. The browser may only select an allowlisted provider;
    # the API validates the allowlist and default provider at startup.
    speech_transport: SpeechTransport = SpeechTransport.off
    speech_apps_model: str = ""
    speech_apps_realtime_origin: str = ""
    speech_voice_live_enabled: bool = False
    voice_provider_allowlist: str = "azure_openai"
    voice_default_provider: str = "azure_openai"
    speech_voice_live_base_url: str = ""
    speech_voice_live_gateway_api_key: str = ""
    # Server-side governed tool calling inside a live session. Default OFF and, like
    # every realtime knob, inert unless ``realtime_enabled`` is also true — so the
    # app's default behavior stays byte-for-byte unchanged. When BOTH are on, the
    # relay injects the safe built-in tools (calculator, get_current_time) into the
    # client's ``session.update`` and executes the model's function calls in-process
    # through the same governed registry/executor as chat (authorize -> validate ->
    # run), so the browser never gains a new capability surface. Disabling this
    # leaves the relay a transparent pump.
    realtime_tools_enabled: bool = False
    # Override the chat-completions path template (placeholders: {deployment}).
    # When unset, a sensible default is derived from the provider style.
    gateway_chat_path: str | None = None
    # Request token usage in streamed responses via stream_options.include_usage.
    # Defensive: if a deployment rejects it (HTTP 400), the client retries the
    # stream once without it, so this can stay on safely.
    gateway_stream_include_usage: bool = True
    # Token-stream the agent/tool loop (audit finding P1-16). ON by default,
    # because OFF is the defect: with it off, a turn that calls a tool runs every
    # model round trip to completion before emitting anything, so the user sees a
    # blank bubble for the whole turn and a tool-using turn feels like a hang.
    #
    # It is a kill switch rather than a feature gate, which is why it defaults ON
    # rather than following the usual default-off convention: the flag exists so
    # a streaming regression in the one path every chat request takes can be
    # rolled back by an env var instead of a deploy. It is read ONLY here and in
    # the API's chat router — never in the web app — so turning it off genuinely
    # restores the previous wire bytes rather than only hiding something in the
    # UI. Off, the runtime takes the original non-streaming ``gateway.complete``
    # path and the router emits the single terminal content delta.
    gateway_stream_tool_loop: bool = True

    # --- Usage metering: observational cost/traffic ledger ---
    # When true, each completed chat turn is metered and written to a per-user
    # ledger. Best-effort: a ledger write failure never breaks a chat response.
    usage_metering_enabled: bool = True
    activity_enabled: bool = False

    # --- Entitlement enforcement ---
    # The mechanism is present but ships effectively UNLIMITED: with no per-user
    # override and no global default_* cap below, every user is unlimited. An
    # admin sets a per-user limit to govern a specific user. Set false to bypass
    # numeric soft checks; an explicit disabled user remains blocked.
    entitlements_enabled: bool = True
    group_policy_enabled: bool = False
    group_policy_json: str | None = None
    asset_publishing_enabled: bool = False
    # Default-off application admission. Outside the explicitly seeded local fake
    # it requires the operator-authored ``hard_quota_rollout_v1`` record selected
    # by ``hard_quota_rollout_id``; startup validates it and nothing creates it.
    hard_quota_enabled: bool = False
    hard_quota_rollout_id: str = ""
    # TTL for the in-process effective-entitlement cache (keeps the unlimited hot
    # path off Cosmos; an admin change propagates within this window).
    entitlement_cache_ttl_seconds: int = 30
    # Admin gate for the entitlement-management API. Identity-based admins
    # (subjects/emails/roles) are only trusted under non-spoofable auth (entra,
    # or local dev). Under dev auth in a DEPLOYED env the X-Dev-User header is
    # spoofable, so admin then additionally requires a matching X-Admin-Secret;
    # with no secret configured, admin is fail-closed there.
    admin_subjects: str | None = None
    admin_emails: str | None = None
    admin_api_secret: str | None = None
    # Emit the SimpleL7Proxy priority band header (x-S7PPriority) on outbound
    # gateway calls, derived server-side from the authenticated principal. Must
    # stay in lockstep with the proxy's own `proxyPrioritiesEnabled`: the header
    # only means anything once the proxy has reserved workers per band, and the
    # proxy's reservations only bite once something sets the header. Default OFF
    # so neither side changes behaviour until both are turned on together.
    proxy_priorities_enabled: bool = False
    # Optional GLOBAL default limits applied to users without an override. All
    # unset == fully unlimited (the shipped posture). micro-USD to match the ledger.
    default_requests_per_minute: int | None = None
    default_tokens_per_day: int | None = None
    default_cost_per_day_micro_usd: int | None = None
    default_tokens_per_month: int | None = None
    default_cost_per_month_micro_usd: int | None = None

    # --- Admin user directory (PII: name/email, admin plane only) ---
    # When true, the display name + email already on the Entra/dev token are
    # captured (going forward, deduped) into an admin-only Cosmos ``userDirectory``
    # keyed by the hashed internal userId, and the admin panels resolve that hash
    # back to a name. Gates BOTH capture and enrichment. Best-effort throughout: a
    # directory failure never breaks a chat turn or an admin read. The hashed
    # userId is irreversible, so names only ever populate for users who sign in
    # after this ships (no historical backfill).
    user_directory_enabled: bool = True

    # --- Sessions store ---
    session_store: SessionStoreKind = SessionStoreKind.memory
    cosmos_endpoint: str | None = None
    cosmos_database: str = "ai4ia"
    session_deletion_enabled: bool = False
    session_deletion_rollout_id: str = ""

    # --- Document & multimodal understanding: per-user library ---
    # Feature-flagged and default-OFF. With document_understanding_enabled=False
    # the per-user document library is never constructed and the ``/api/library``
    # API refuses (404), so the app's default behavior is unchanged. The library
    # includes manifest/analyzer storage, Content Understanding ingest, chunking,
    # retrieval, compute/export, annotations, sharing, media timelines, and
    # memory save/forget. The existing per-session upload path
    # (``/api/sessions/{id}/documents``) is independent and always available.
    document_understanding_enabled: bool = False
    # Max bytes accepted for a single library upload (bound resource use). Reused
    # by the 11B ingest path; declared here so the cap is one source of truth.
    document_max_upload_bytes: int = 50_000_000
    # Max documents retained per user in the library (0 = unlimited).
    document_max_per_user: int = 200

    # --- Custom tools / bring-your-own MCP servers ---
    # Feature-flagged and default-OFF. With custom_tools_enabled=False the
    # per-user MCP-server registry is never constructed and the
    # ``/api/agents/mcp-servers`` API refuses (404), so the app's default
    # behavior is byte-for-byte unchanged. When enabled, a user can register
    # remote MCP (Streamable HTTP) servers; we connect behind a strict SSRF
    # egress guard, cache the tools they advertise, and project each onto the
    # existing tool-governance seam (external risk, host-scoped egress, approval
    # required unless the server is marked trusted). Authenticated server secrets
    # are stored in Key Vault outside local. Caps are generous defaults the owner
    # can tighten via the override below.
    custom_tools_enabled: bool = False
    # Per-user MCP-server cap (0 = use the module default). The owner wanted the
    # ability to cap, not tight limits, so this defaults to the generous module
    # constant unless overridden.
    custom_tools_max_servers_per_user: int = 0
    # Discovery connect/handshake timeout (seconds) for the MCP client.
    custom_tools_discovery_timeout_seconds: float = 15.0
    # Azure Key Vault URI backing durable MCP connection secrets. When
    # set, authenticated servers' credentials are stored here (only an opaque
    # reference is kept on the Cosmos record) and resolved at connect/execute
    # time; when empty the service falls back to a process-local store (local/dev
    # only — see ``validate_runtime``).
    custom_tools_secret_vault_uri: str | None = None

    # --- Per-invocation tool approval (indirect prompt-injection defense) ---
    # Governs whether an external/destructive tool call needs a FRESH human
    # approval bound to its exact arguments, in addition to the tool's standing
    # posture. Default ``always``, i.e. ON: standing trust (a ``trusted`` MCP
    # server, or a per-tool ``requireApproval: never`` override) decides what the
    # model is offered, never what actually leaves the network. Unlike most flags
    # here this is default-ON because it is a security control, not a feature —
    # a default-off mitigation does not mitigate anything.
    #   ``always``  - every external/destructive call is gated (default).
    #   ``tainted`` - gated only when the turn carried untrusted content
    #                 (documents, recalled memory, library excerpts, or an
    #                 earlier tool result in the same turn). Keeps a trusted
    #                 server frictionless on turns with no injection surface.
    #   ``off``     - restores the pre-P1-13 behavior exactly. Deliberate,
    #                 visible opt-out; not a supported posture for a deployment
    #                 that lets users register their own MCP servers.
    # See docs/runbooks/feature-enablement.md and agents/approvals.py.
    tool_approval_mode: ToolApprovalMode = ToolApprovalMode.always
    # Operator availability, not consent: each user must opt in to a bounded,
    # revocable session or workflow-run tool-contract snapshot.
    tool_auto_approve_enabled: bool = False

    # --- Official MCP plane (curated servers behind the shared active APIM) ---
    # Distinct from BYO custom tools above. These are admin-curated MCP servers
    # reached **through the shared active APIM front door** (service owned by
    # ``apimcore.bicep``; MCP children by ``mcpgateway.bicep``) and gated on an APIM subscription key,
    # so MCP egress is governed by APIM auth rather than called directly. The
    # catalog is packaged (``official_mcp_catalog.json``, projected from
    # ``infra/mcp-servers.json``). This repo's packaged catalog contains the
    # activated ``ai4ia-toolbox`` entry, while the code flag still defaults OFF so
    # no official server is wired unless enabled. Startup requires a manifest
    # route on the apps lane, or both legacy APIM settings off it.
    official_mcp_enabled: bool = False
    # Base URL of the MCP APIM gateway, e.g. ``https://apim-mcp-….azure-api.net``.
    # The per-server endpoint is composed as ``<url>/<catalog path>`` at call time.
    official_mcp_gateway_url: str | None = None
    # Legacy lane only: app-global APIM subscription key.
    official_mcp_subscription_key: str | None = None
    _apps_toolbox_mcp_endpoint: str | None = PrivateAttr(default=None)
    _apps_speech_base: str | None = PrivateAttr(default=None)
    _apps_content_understanding: bool = PrivateAttr(default=False)
    # Optional explicit path to the packaged catalog (tests/overrides). When unset
    # the loader uses the packaged copy, then the infra dev fallback.
    official_mcp_catalog_path: str | None = None
    # Connect/handshake timeout (seconds) for official-server discovery + calls.
    official_mcp_discovery_timeout_seconds: float = 15.0

    # --- Azure AI Search (indexing/retrieval) ---
    # Endpoint of the provisioned search service, e.g.
    # ``https://<svc>.search.windows.net``. Reached via the api managed identity
    # (RBAC: Search Index Data Contributor + Service Contributor) — no admin keys.
    # Required for enabled document libraries outside local. An omitted endpoint
    # selects ephemeral chunks only in local mode, never in deployed dev/prod.
    search_endpoint: str | None = None
    # Name of the document-chunk index. Created lazily (idempotently) on first use
    # when ``search_endpoint`` is set. A single shared index, scoped per-user by a
    # filterable ``user_id`` field, mirroring the pgvector ``doc_chunks`` table.
    search_index_name: str = "ai4ia-doc-chunks"
    # Tenancy model for the chunk index. ON: each user gets their own index,
    # named ``<search_index_name>-u<hash>``. OFF: one shared index filtered by
    # ``user_id``.
    #
    # Per-user indexes give physical isolation, but the tier's index limit then
    # becomes a hard ceiling on *users* -- 15 on basic, 50 on standard (S1), 200
    # on S2/S3 -- and the user past that ceiling cannot upload at all. The
    # per-user ``user_id`` filter is retained either way, so isolation never
    # depends on index routing alone.
    search_index_per_user: bool = True
    # When a query carries text (RAG retrieval always does), the Azure AI Search
    # backend issues a *hybrid* query (vector + BM25 keyword) and, when this flag is
    # on, applies the L2 *semantic* reranker for materially better top-k ordering.
    # If the semantic tier is unavailable (quota/SKU), the store degrades gracefully
    # to plain hybrid — never breaking retrieval. Only affects the AI Search backend;
    # in-memory ignores it. Default ON (search.bicep provisions the
    # standard semantic plan); set ``AI4IA_SEARCH_SEMANTIC_RANKING=false`` to force hybrid.
    search_semantic_ranking: bool = True

    # --- Content Understanding ingest ---
    # CU is its own async REST surface (PUT analyzer / POST :analyzeBinary / GET
    # poll), NOT an OpenAI deployment. Reached at
    # ``{cu_base_url}/contentunderstanding/...``. Default empty/OFF; only used when
    # document_understanding_enabled AND a base url is configured (enforced by
    # validate_runtime outside local). On the apps gateway lane this value, the
    # key and the auth mode are replaced by the issued apps route and lane token. api-version is verified GA on Microsoft
    # Learn. The production default remains GA; selected analyzer descriptors may
    # opt into the separately gated 2026-06-01-preview API.
    cu_base_url: str | None = None
    cu_api_version: str = "2025-11-01"
    cu_preview_enabled: bool = False
    # Existing, operator-provisioned remote analyzer whose config.workflow
    # resolves to agentic.2026-06-01-preview. Empty keeps agentic absent.
    cu_agentic_analyzer_id: str = ""
    cu_completion_model: str = "gpt-5.2"
    cu_completion_deployment: str = ""
    cu_embedding_model: str = "text-embedding-3-large"
    cu_embedding_deployment: str = ""
    # bearer == AAD managed identity token (Cognitive Services scope) when no
    # static key is set, mirroring the gateway's bearer mode; api_key sends the
    # CU resource key in the ``Ocp-Apim-Subscription-Key`` header.
    cu_auth_mode: GatewayAuthMode = GatewayAuthMode.bearer
    cu_api_key: str | None = None
    cu_timeout_seconds: float = 30.0
    # Poll the analyze operation this often, up to this ceiling, before giving up
    # (the manifest then degrades to ``failed`` with the quick-text fallback kept).
    cu_poll_interval_seconds: float = 2.0
    cu_max_poll_seconds: float = 300.0
    # Concrete prebuilt CU analyzer ids per modality. The "*Search" prebuilts are
    # RAG-optimized (Markdown + grounded fields). Overridable per deployment.
    cu_document_analyzer: str = "prebuilt-documentSearch"
    cu_image_analyzer: str = "prebuilt-imageSearch"
    cu_audio_analyzer: str = "prebuilt-audioSearch"
    cu_video_analyzer: str = "prebuilt-videoSearch"

    # --- Document blob storage ---
    # Blob account endpoint, e.g. ``https://<acct>.blob.core.windows.net``. Raw
    # uploads + parsed artifacts live here under ``{userId}/{documentId}/...`` and
    # are reached ONLY via the api managed identity (AAD) — the browser never gets
    # a blob URL. Required (with cu_base_url) when the feature is enabled outside
    # local; in local/dev an in-memory blob store is used when this is unset.
    document_blob_account_url: str | None = None
    document_blob_container: str = "documents"
    # Number of retrieval chunks to embed/index per document is bounded by the
    # chunker; these shape the markdown chunker (chars per chunk + overlap).
    document_chunk_chars: int = 1200
    document_chunk_overlap: int = 150
    # Safety ceiling on indexed chunks per document (0 = unlimited): bounds a
    # pathological multi-MB parse from embedding/inserting an unbounded number of
    # vectors in a single enrich. document_embed_batch caps how many chunks are
    # embedded + inserted per round-trip.
    document_max_chunks: int = 5000
    document_embed_batch: int = 128

    # --- Media generation and retained artifacts ---
    image_generation_enabled: bool = False
    # Image editing reads and writes generated-image artifacts, so it requires
    # image generation (and therefore its durable storage outside local).
    image_editing_enabled: bool = False

    # --- Generated-image blob storage ---
    # Durable home for images produced by the ``generate_image`` agent tool. Each
    # artifact lives under ``{userId}/generated/{id}.png`` and is reached ONLY via
    # the api managed identity (AAD) — the browser fetches it through an
    # authenticated serve endpoint, never a public blob URL. Unset locally/in
    # tests, where a process-local in-memory store is used instead. Independent of
    # the document library: image generation ships live, so its storage is not
    # gated on the document-understanding flag.
    image_blob_account_url: str | None = None
    image_blob_container: str = "images"

    # --- Legacy video blob storage (read-only) ---
    # --- Custom photo avatars (Phase 1, default OFF) ---
    # Create, status, preview, list, delete and report for avatars generated
    # from a text description. The home account, api-version, attribute enums
    # and the Limited Access feature name come from the ``photoAvatars`` block
    # of the voice catalog (docs/photo-avatars.md). While off, every route
    # except ``GET /api/photo-avatars/config`` answers 404 and nothing is built.
    photo_avatars_enabled: bool = False
    apps_avatar_text_create_enabled: bool = False
    apps_avatar_delete_enabled: bool = False
    apps_speech_avatar_only: bool = False
    apps_avatar_live_max_seconds: int = 600
    # Durable preview images under ``{userId}/avatars/{recordId}.png``, reached
    # only through the authenticated preview route. Required outside local.
    photo_avatar_blob_account_url: str | None = None
    photo_avatar_blob_container: str = "avatars"
    # Strict per-user limits, enforced by the owner-partition ledger (1-50 each).
    # Current records of any status count toward the first; every dispatched
    # create in the rolling 24 hours counts toward the second.
    photo_avatar_max_per_user: int = 5
    photo_avatar_max_creations_per_day: int = 5
    # Phase 2 live sessions: an owned avatar on the Speech Voice Live relay, its
    # video streamed over the same governed WebSocket. Avatar time is billed per
    # second while connected, idle included, so every avatar session is capped
    # (together with realtime_max_session_seconds) and ends after this much
    # time without conversational activity (mic audio and idle video never count).
    photo_avatar_live_max_minutes_per_session: int = 10
    photo_avatar_live_idle_timeout_seconds: int = 120

    # --- Retrieval consumer: how the ready library surfaces in chat.
    # Tier 1 (always-injected summary cards) + Tier 2 (top-k RAG chunks) are bounded
    # so the library context can never crowd out the conversation. Tier 3 is the
    # fetch_document tool, whose single read is capped by document_fetch_max_chars.
    # All retrieval is gated by document_understanding_enabled and only ever
    # surfaces `ready` documents (a failed/analyzing doc can never contribute).
    document_retrieval_top_k: int = 6
    document_context_max_docs: int = 20
    document_context_max_chars: int = 8000
    document_fetch_max_chars: int = 12000

    # --- Compute over the library: intent router + code_interpreter
    # + "adjust & return" export. Layered ON TOP of document_understanding: a
    # second default-OFF flag so the highest-regression-risk surface (the chat hot
    # path) is inert unless explicitly enabled. When off, the intent router never
    # runs, neither synthetic tool is advertised, and chat is byte-for-byte
    # unchanged. Requires document_understanding_enabled (enforced in
    # validate_runtime), since compute reads the same ready library.
    document_compute_enabled: bool = False
    # Code Interpreter rides the Azure OpenAI **Responses API** built-in
    # ``code_interpreter`` tool (a sandboxed Azure-managed Python container), NOT
    # an APIM/chat-completions deployment. Verified on Microsoft Learn: ``POST
    # {code_interpreter_base_url}/openai/v1/responses`` with
    # ``tools:[{type:"code_interpreter",container:{type:"auto"}}]``. The v1 GA
    # surface omits ``api-version``; set ``preview`` to opt into latest preview
    # features. Base url is the bare resource endpoint, e.g.
    # ``https://<resource>.openai.azure.com`` (``/openai/v1`` is appended by the
    # client). Required (with the model) when compute is enabled outside local.
    code_interpreter_base_url: str | None = None
    # Deployment/model name that serves the Responses API CI tool (e.g. gpt-4.1).
    code_interpreter_model: str | None = None
    code_interpreter_api_version: str = ""
    # bearer == AAD managed-identity token (Azure OpenAI v1 scope) when no static
    # key is set; api_key sends the resource key in the ``api-key`` header.
    code_interpreter_auth_mode: GatewayAuthMode = GatewayAuthMode.bearer
    code_interpreter_api_key: str | None = None
    # AAD scope for a managed-identity token against the v1 Responses endpoint.
    # Verified on Microsoft Learn (Entra samples for /openai/v1): ai.azure.com.
    code_interpreter_aad_scope: str = "https://ai.azure.com/.default"
    code_interpreter_timeout_seconds: float = 120.0
    # Max chars of parsed document text handed to CI as fenced input per run, and
    # max chars of a single "adjust & return" exported artifact. Both bound how
    # much untrusted content moves through the compute path.
    code_interpreter_max_input_chars: int = 60000
    document_export_max_chars: int = 200000
    # Raw-file compute: when ON, ``run_code`` uploads the document's ORIGINAL bytes
    # (the uploaded PDF/xlsx/csv/…) to the Responses Files API and attaches them to
    # the code-interpreter container (``container.file_ids``), so the sandbox reads
    # the real file rather than its CU-parsed text. Only the Azure-OpenAI
    # CI-supported file types are eligible; anything else (or an oversize/missing
    # original, or any upload failure) transparently falls back to the parsed-text
    # path — so this never breaks an existing run. Default OFF (parsed-text only).
    code_interpreter_raw_files_enabled: bool = False
    # Hard cap on the original-file size handed to the interpreter (bytes). A larger
    # original falls back to the parsed-text path rather than uploading. 25 MiB.
    code_interpreter_max_raw_file_bytes: int = 26_214_400

    # --- Inline-attachment code interpreter (default-OFF). Lets the chat agent
    # crack/analyze an INLINE composer attachment (routers/documents.py)
    # with the SAME Code Interpreter sandbox the library ``run_code`` tool uses,
    # reading the REAL uploaded file (PDF layout / xlsx cells / image) rather than
    # the cheap local text extract. Augments — does NOT replace — the instant
    # text-extract path: the local extract still feeds chat context every turn; this
    # only adds an agent-callable ``analyze_attachment`` tool for heavy/binary files
    # or compute-needing tasks. Default OFF: when off, NO original bytes are
    # retained, NO ephemeral store is touched, and the tool is never advertised, so
    # the inline-document path is byte-for-byte unchanged. Reuses the existing
    # code_interpreter_* settings + the raw-file size cap above (no second CI config
    # surface). Requires code_interpreter_base_url + code_interpreter_model when
    # enabled outside local (enforced in validate_runtime), since every analysis is
    # a Responses-API CI call.
    inline_document_compute_enabled: bool = False
    # Dedicated blob container for the EPHEMERAL retained originals. Reuses the
    # document blob account/managed-identity wiring (document_blob_account_url); a
    # separate container keeps the short-lived inline bytes clearly apart from the
    # durable library corpus and lets infra attach a lifecycle/TTL expiry rule to it
    # without touching library data. Unset locally/in tests -> an in-memory store.
    inline_attachment_blob_container: str = "ephemeral-attachments"

    # --- Document processing tool: the agent-callable
    # ``process_document`` tool. Rides the same document_understanding flag and
    # ready library as compute/retrieval (no new flag, no new infra): the tool is
    # only injected when the retrieval consumer is constructed. These bound how
    # much parsed text is fed to the single analysis call, how large a result may
    # be, and the inline-vs-artifact split (results at or under the inline cap are
    # returned inline; larger ones persist to a per-user artifact and return a
    # reference). The inline cap stays well under the runtime's ~8 KB tool-result
    # limit so a returned-inline result can never overflow the tool channel.
    document_processing_max_input_chars: int = 60000
    document_processing_max_output_chars: int = 100000
    document_processing_inline_max_chars: int = 6000

    # --- Web IQ search (default-OFF). Exposes Microsoft Web IQ (web / news /
    # videos / images / browse) as synthetic tools to ANY tool-enabled agent + the
    # main chat, via the official ``webiq`` SDK (lazy-imported; see
    # ai4ia_api.websearch). Default OFF: when off the factory returns None, NO SDK
    # client is constructed, and NO web tool is ever advertised, so the chat hot
    # path is byte-for-byte unchanged. When enabled outside local, an
    # ``webiq_api_key`` OR ``webiq_use_entra`` (EntraID DefaultAzureCredential) is
    # required (enforced fail-closed in validate_runtime), since every search is a
    # billed Web IQ network call. ``webiq_base_url`` overrides the API endpoint.
    # The two caps bound the synthetic tools' fan-out (results per search) and the
    # content length for every WebIQ surface, including browse and structured
    # answers. Independent hard ceilings bound aggregate per-call/turn output.
    web_search_enabled: bool = False
    webiq_api_key: str | None = None
    webiq_base_url: str | None = None
    webiq_use_entra: bool = False
    web_search_max_results: int = 5
    web_search_max_content_chars: int = 6000

    # --- Durable workflow execution (Azure Durable Task Scheduler) ---
    # Default OFF. When off, ``POST /api/workflows/{name}/run`` behaves exactly as
    # before (the whole multi-step pipeline runs synchronously inside the HTTP
    # request) and NO Durable Task client, worker, or gRPC channel is constructed.
    #
    # When ON, a caller may additionally opt a single run into durable execution
    # with ``"durable": true``; the endpoint then returns 202 + a run id and the
    # orchestration survives replica loss. The opt-in is per-REQUEST rather than a
    # behaviour switch on the flag, deliberately: flipping an operator flag must
    # never change the response shape an existing client already depends on.
    #
    # Durable Task Scheduler is compute-decoupled (it is NOT Azure Functions), so
    # the worker runs inside this same Container App and needs no new compute.
    # Model calls issued from a durable run still go proxy -> APIM -> Foundry like
    # every other turn; durability changes where the loop runs, not its egress.
    durable_workflows_enabled: bool = False
    # gRPC endpoint of the scheduler, e.g.
    # ``https://<name>.<region>.durabletask.io``. Managed identity is the only
    # supported credential — there is no key/connection-string mode here.
    durable_task_endpoint: str | None = None
    durable_task_hub_name: str | None = None
    # Upper bound on how long a durable run may take before the status endpoint
    # reports it failed. Bounds the orchestration, not a single model call.
    durable_workflow_timeout_seconds: int = 1800
    workflow_approvals_enabled: bool = False
    workflow_scheduling_enabled: bool = False

    # --- Rolling summarization: sustainable long conversations ---
    # Default OFF. When off, the chat path sends today's full history byte-for-byte
    # and never injects a summary block — the manual ``/summarize`` command still
    # works and persists a running summary, but it does not alter what subsequent
    # turns send while this flag is off. When ON, once the assembled transcript
    # would exceed the model-derived threshold, the oldest turns are folded into
    # the session's running summary (kept incrementally) and only the newest
    # ``summarization_recent_turns`` turns are sent verbatim alongside the summary;
    # the FULL transcript is always retained in storage + the UI scrollback.
    auto_summarization_enabled: bool = False
    # How many of the most-recent turns (user/assistant messages) to always keep
    # verbatim, never folded into the summary.
    summarization_recent_turns: int = 6
    # Fraction of the model's context window (token budget, ~4 chars/token) the
    # live transcript may occupy before older turns are folded. The remainder is
    # headroom for the system prompt, memory/doc/library blocks, the summary
    # itself, and the reserved max-output.
    summarization_threshold_ratio: float = 0.5
    # Threshold (in characters) used when the active model declares no context
    # window, so the auto path still has a bound to trigger on.
    summarization_fallback_threshold_chars: int = 48_000
    # Cap on the tokens spent generating the summary itself (keeps the digest
    # compact and the fold cheap).
    summarization_max_output_tokens: int = 1024

    # --- Memory: per-user semantic recall ---
    # Single source of truth: the store kind both selects the backend AND gates
    # the feature (``disabled`` == off). No separate enable flag, so the two can
    # never disagree.
    memory_store: MemoryStoreKind = MemoryStoreKind.disabled
    # Catalog model id used to embed memories + queries (resolved to a deployment
    # through the same model gateway). Its native dimension must match
    # ``memory_embedding_dimensions`` and the immutable vector policy on the
    # Cosmos ``memories`` container.
    memory_embedding_model: str = "text-embedding-3-large"
    memory_embedding_dimensions: int = 3072
    # Retrieval shaping.
    memory_top_k: int = 5
    memory_min_score: float = 0.25
    # Injection caps (defense against memory-poisoning / context bloat): how many
    # recalled snippets to inject, max chars per snippet, and max total chars.
    memory_max_injected: int = 5
    memory_max_chars_per_item: int = 500
    memory_max_total_chars: int = 2000
    # Don't store trivially short user utterances ("ok", "thanks").
    memory_min_chars_to_store: int = 12
    # Save-to-memory: an explicit "remember this document" action
    # promotes a library document's gist into durable memory. Bound how many
    # memory records one save creates (the summary plus leading excerpts) and how
    # large each excerpt is, so a big document can neither flood recall nor blow
    # the injection budget. ``max_items`` includes the summary card.
    memory_document_max_items: int = 6
    memory_document_chunk_chars: int = 600
    # Catalog model used by the Cosmos memory planner to extract and consolidate
    # durable facts. It should be a non-reasoning model with strict JSON support.
    memory_extraction_model: str = "gpt-5.4-mini"

    # --- Observability ---
    log_level: str = "INFO"
    # None means environment-aware: enabled in local/dev and disabled in prod.
    # Operators may explicitly opt production back in with
    # AI4IA_OPENAPI_ENABLED=true.
    openapi_enabled: bool | None = None
    gateway_tracing_enabled: bool = False
    applicationinsights_connection_string: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "AI4IA_APPLICATIONINSIGHTS_CONNECTION_STRING",
            "APPLICATIONINSIGHTS_CONNECTION_STRING",
        ),
    )

    # --- Admin resource metrics: Azure Monitor platform metrics ---
    # The admin dashboard's resource panels (AI Search query volume/latency,
    # Cosmos RU, Container Apps replicas/restarts)
    # are read from Azure Monitor via the api managed identity (RBAC: Monitoring
    # Reader on the containing app resource group). Each value is a full ARM id, e.g.
    # ``/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Search/searchServices/<name>``.
    # ALL optional and default OFF: a panel whose id is unset (or whose query fails,
    # or where the metrics client is unavailable) reports ``unavailable`` rather
    # than erroring, so the dashboard ships before diagnostics/resource ids exist.
    resource_metrics_enabled: bool = True
    metrics_search_resource_id: str | None = None
    metrics_cosmos_resource_id: str | None = None
    metrics_container_app_resource_id: str | None = None
    # Legacy regional metrics endpoints retained for env compatibility only.
    # Single-resource reads always use management.azure.com, regardless of region.
    metrics_endpoint: str | None = None
    metrics_search_endpoint: str | None = None
    # Existing Log Analytics workspace identifiers for bounded admin KQL.
    # The customer/workspace GUID is used by LogsQueryClient; the ARM id is used
    # only to build an Azure Portal diagnostics link.
    log_analytics_workspace_id: str | None = None
    log_analytics_workspace_resource_id: str | None = None

    # Optional path override for the bundled model catalog (tests/dev).
    model_catalog_path: str | None = None
    # Anthropic Marketplace entitlement gate. Default OFF: the packaged catalog
    # may contain Claude, but the server removes it before any route, agent, or UI
    # can select it. IaC uses the same switch to omit the paid deployment.
    claude_enabled: bool = False
    # Staging/selection, not proof of target identity or entitlement. The operator
    # preflight reads both tenants; APIM enforces the fixed binding on every call.
    claude_external_enabled: bool = False
    # The API knows the mode, never the upstream gateway URL or subscription key.
    claude_gateway_enabled: bool = False

    # Data-residency policy for model routing: "global" | "zonal" | "us" | "eu".
    #
    # "global" (default) preserves existing behaviour: any deployment may serve.
    # "zonal" requires processing to stay inside SOME data zone without caring
    # which -- useful because DataZoneStandard availability is uneven between
    # regions, so it keeps model choice wide while still excluding "may process
    # anywhere". "us"/"eu" restrict to that specific zone, which per
    # DeploymentOption.residency excludes every GlobalStandard deployment
    # regardless of where its endpoint sits.
    #
    # Enforced in the catalog (one choke point, app.state.catalog) rather than
    # per call site, so no route can bypass it. Startup validation refuses an
    # unusable combination instead of letting the app come up with an empty
    # model picker.
    data_residency: str = "global"

    # Optional path override for the bundled agent catalog (tests/dev).
    agent_catalog_path: str | None = None

    def outbound_retry_policy(self) -> "RetryPolicy":
        """Build the transient-retry policy for our bespoke outbound httpx reads.

        Imported lazily so importing config never pulls in ``http_retry``/httpx
        at module load. The two configurable hard caps (``max_attempts``,
        ``deadline_seconds``) are clamped to safe floors; the backoff/jitter and
        Retry-After cap keep their conservative module defaults.
        """
        from .http_retry import RetryPolicy

        return RetryPolicy(
            max_attempts=max(1, self.outbound_retry_max_attempts),
            deadline_seconds=max(0.0, self.outbound_retry_deadline_seconds),
        )

    @property
    def allowed_tenants(self) -> list[str]:
        return _csv_items(self.entra_allowed_tenants or self.entra_tenant_id)

    @property
    def claude_runtime_enabled(self) -> bool:
        if self.apps_gateway_enabled:
            return self.apps_gateway_claude_messages_enabled is True
        return self.claude_enabled and (self.claude_external_enabled != self.claude_gateway_enabled)

    @property
    def shared_gateway_deployment_set(self) -> frozenset[str]:
        return frozenset(_csv_items(self.shared_gateway_deployments))

    @property
    def shared_gateway_scope_set(self) -> frozenset[str]:
        return frozenset(_csv_items(self.shared_gateway_scopes))

    @property
    def model_gateway_allowed_host_set(self) -> set[str]:
        return set(
            _csv_items(
                self.model_gateway_allowed_hosts,
                normalize=lambda host: host.lower().rstrip("."),
            )
        )

    @property
    def auth_provider_is_spoofable(self) -> bool:
        """True when the wired identity is client-controlled and untrustworthy.

        The dev provider derives identity from the ``X-Dev-User`` header. Locally
        that is fine (the operator is the only caller); in a *deployed*
        environment it means any client can name itself. Anything that grants
        elevated standing on identity alone — admin authorization, proxy priority
        promotion — must fail closed here rather than trust the claim.
        """
        return self.auth_provider == AuthProviderKind.dev and self.env != Environment.local

    @property
    def admin_subject_set(self) -> set[str]:
        return set(_csv_items(self.admin_subjects))

    @property
    def admin_email_set(self) -> set[str]:
        return set(_csv_items(self.admin_emails, normalize=str.lower))

    @property
    def dev_auth_permitted(self) -> bool:
        return self.env == Environment.local or self.allow_dev_auth

    @property
    def realtime_effective_base_url(self) -> str:
        """Upstream base for the realtime WS (falls back to the model gateway)."""
        return self.realtime_base_url or self.model_gateway_url

    @property
    def realtime_allowed_origin_list(self) -> list[str]:
        return _csv_items(self.realtime_allowed_origins)

    @property
    def voice_provider_allowlist_list(self) -> list[str]:
        return list(
            dict.fromkeys(
                _csv_items(self.voice_provider_allowlist, normalize=str.lower)
            )
        )

    @property
    def voice_default_provider_id(self) -> str:
        return (self.voice_default_provider or "").strip().lower()

    def cu_analyzer_for_modality(self, modality: str) -> str:
        """Concrete prebuilt CU analyzer id for a modality (the ingest default)."""
        return {
            "document": self.cu_document_analyzer,
            "text": self.cu_document_analyzer,
            "image": self.cu_image_analyzer,
            "audio": self.cu_audio_analyzer,
            "video": self.cu_video_analyzer,
        }.get(modality, self.cu_document_analyzer)

    def _validate_data_residency(self) -> None:
        """Reject a residency policy that is malformed, leaves no chat models, or
        would silently disable a feature that is switched on.

        Deliberately fails startup rather than degrading: a sovereignty control
        that silently produces an empty model picker looks like an outage, and a
        control that silently does nothing is worse than not having one.

        The capability-model check matters as much as the chat one: an enabled
        feature must not silently lose its model under a residency policy.
        Nonlocal document libraries additionally validate embedding resolution
        in ``validate_document_search`` even under the global policy.
        """
        from .catalog import RESIDENCY_POLICIES, load_catalog

        policy = (self.data_residency or "").strip().lower()
        if policy not in RESIDENCY_POLICIES:
            raise RuntimeError(
                f"AI4IA_DATA_RESIDENCY={self.data_residency!r} is not a valid policy. "
                f"Use one of: {', '.join(sorted(RESIDENCY_POLICIES))}."
            )
        catalog = load_catalog(self.model_catalog_path, policy, self.claude_runtime_enabled)
        if policy != "global" and not catalog.conversational_models():
            offered = sorted(
                {
                    option.residency
                    for entry in catalog.models
                    if entry.conversational
                    for option in entry.options
                }
            )
            raise RuntimeError(
                f"AI4IA_DATA_RESIDENCY={policy!r} leaves no conversational model "
                "reachable. Only deployments whose processing is bounded to that "
                "zone qualify, and a GlobalStandard deployment never is "
                f"(available chat residencies: {', '.join(offered) or 'none'}). "
                "Add a regional or DataZoneStandard chat deployment for that zone "
                "in infra/models.json, or set the policy back to 'global'."
            )

        # (model id, env var, what breaks) for each ENABLED feature. Only
        # features that are actually on are checked, so a zone policy is not
        # blocked by a model belonging to something switched off.
        required: list[tuple[str, str, str]] = []
        if self.memory_store != MemoryStoreKind.disabled:
            required.append(
                (self.memory_embedding_model, "AI4IA_MEMORY_EMBEDDING_MODEL", "memory recall")
            )
            required.append(
                (
                    self.memory_extraction_model,
                    "AI4IA_MEMORY_EXTRACTION_MODEL",
                    "memory extraction",
                )
            )
        if self.document_understanding_enabled:
            required.append(
                (
                    self.cu_completion_model,
                    "AI4IA_CU_COMPLETION_MODEL",
                    "Content Understanding completion",
                )
            )
            required.append(
                (
                    self.cu_embedding_model,
                    "AI4IA_CU_EMBEDDING_MODEL",
                    "Content Understanding embeddings",
                )
            )
            # The library reuses the memory embedding model for its chunk index.
            required.append(
                (
                    self.memory_embedding_model,
                    "AI4IA_MEMORY_EMBEDDING_MODEL",
                    "document retrieval (library RAG)",
                )
            )

        disabled = {entry.id for entry in catalog.models if not entry.runtimeEnabled}
        disabled_required = [
            f"{feature} needs {model_id!r} ({env_var})"
            for model_id, env_var, feature in required if model_id in disabled
        ]
        if disabled_required:
            raise RuntimeError(
                "Enabled features require runtime-disabled catalog models: "
                + "; ".join(disabled_required)
                + ". Re-enable the reviewed model or disable the dependent feature."
            )
        if (
            self.realtime_enabled and "azure_openai" in self.voice_provider_allowlist_list
            and not any(
                entry.category == "realtime"
                and entry.supports_realtime_protocol(self.realtime_protocol)
                and catalog.available(entry)
                for entry in catalog.models
            )
        ):
            raise RuntimeError(
                "Voice Live requires a runtime-enabled realtime model compatible with "
                "the server-selected protocol and data-residency policy."
            )
        if policy == "global":
            return

        unreachable = [
            (model_id, env_var, feature)
            for model_id, env_var, feature in required
            if catalog.resolve_deployment(model_id) is None
        ]
        if unreachable:
            detail = "; ".join(
                f"{feature} needs {model_id!r} ({env_var})"
                for model_id, env_var, feature in unreachable
            )
            raise RuntimeError(
                f"AI4IA_DATA_RESIDENCY={policy!r} leaves an enabled feature without a "
                f"compliant model: {detail}. These features fail OPEN at runtime (they "
                "log a warning and switch themselves off), so this would look like the "
                "feature silently not working. Add a DataZoneStandard deployment for "
                "that model in infra/models.json, disable the feature, or set the "
                "policy back to 'global'."
            )

    def _validate_library_sharing_is_tenant_walled(self) -> None:
        """Refuse to start when `public` documents would cross a tenant boundary.

        `library/access.py` grants `Visibility.public` to *any authenticated
        caller* without comparing tenant identity. That is safe only because the
        app authenticates against one tenant, which makes "public" mean
        "tenant-public". The assumption is written in that module's docstring and
        is not enforced anywhere.

        `entra_allowed_tenants` accepts a comma-separated list. Adding a second
        tenant is a one-variable change that silently converts every existing
        `public` document into cross-tenant-readable, retroactively, with no
        migration and no signal — the documents were shared under the old
        meaning. That is audit finding P1-10, and the reason it is latent rather
        than fixed is that nobody has a second tenant yet.

        So this fails closed at startup rather than waiting to be discovered as a
        disclosure. Multi-tenant is a supported destination; it just needs owner
        tenant persisted and compared first, or the visibility renamed to
        `application_public` so the name stops implying a wall that is not there.
        """
        if self.auth_provider != AuthProviderKind.entra:
            return
        tenants = self.allowed_tenants
        if len(tenants) <= 1:
            return
        raise RuntimeError(
            "AI4IA_ENTRA_ALLOWED_TENANTS names "
            f"{len(tenants)} tenants, but document library sharing is not "
            "tenant-aware: a 'public' document is readable by every "
            "authenticated caller regardless of tenant, so every existing "
            "'public' document would become cross-tenant readable the moment "
            "this starts. Persist and compare the owner's tenant (see "
            "library/access.py) before enabling multi-tenant auth, or run with a "
            "single tenant."
        )

    @field_validator("webiq_api_key", mode="before")
    @classmethod
    def blank_webiq_key_is_unset(cls, value: object) -> object:
        # A whitespace-only secret is no credential: report it as unconfigured
        # (and fail validate_runtime) rather than as an API key Web IQ rejects.
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def select_apps_gateway(self) -> Settings:
        """One process setting selects the strict apps lane; off preserves legacy."""
        if not self.apps_gateway_enabled:
            if self.apps_gateway_transcription_enabled:
                raise RuntimeError(
                    "AI4IA_APPS_GATEWAY_TRANSCRIPTION_ENABLED requires AI4IA_APPS_GATEWAY_ENABLED=true."
                )
            return self
        path = (
            Path(self.apps_gateway_config_path) if self.apps_gateway_config_path
            else Path(__file__).with_name("data") / "apps_gateway.json"
        )
        self.shared_gateway_activation_manifest = path.read_text(encoding="utf-8")
        self.shared_gateway_enabled = True
        self.shared_gateway_consumer_mode = "thin"
        self.shared_gateway_strict = True
        self.shared_gateway_deployments = None
        self.shared_gateway_scopes = None
        self.shared_gateway_claude_messages_enabled = False
        self.shared_gateway_video_jobs_enabled = False
        for name in (
            "realtime_enabled", "realtime_ga_enabled",
            "claude_enabled", "claude_external_enabled", "claude_gateway_enabled",
            "document_compute_enabled", "inline_document_compute_enabled",
            "image_editing_enabled",
        ):
            setattr(self, name, False)
        self.realtime_protocol = RealtimeProtocol.preview
        # Retained legacy selectors must not enable Speech or refuse apps startup.
        if self.speech_transport != SpeechTransport.apps_gateway:
            self.speech_voice_live_enabled = False
            self.photo_avatars_enabled = False
        if not self.speech_voice_live_enabled:
            self.voice_provider_allowlist = "azure_openai"
            self.voice_default_provider = "azure_openai"
        manifest = self.validate_shared_gateway()
        self._apps_speech_base = manifest.base_url if manifest and (
            self.speech_transport == SpeechTransport.apps_gateway
        ) else None
        self.official_mcp_gateway_url = None
        self.official_mcp_subscription_key = None
        self._apps_toolbox_mcp_endpoint = (
            manifest.base_url + manifest.foundry_toolbox_mcp_path
            if manifest and manifest.foundry_toolbox_mcp_path else None
        )
        # Content Understanding rides the issued apps base. The retained direct
        # AI4IA_CU_BASE_URL and any CU key are ignored, never a fallback.
        self._apps_content_understanding = bool(manifest and manifest.content_understanding_path)
        self.cu_base_url = manifest.base_url if self._apps_content_understanding and manifest else None
        self.cu_api_key = None
        self.cu_auth_mode = GatewayAuthMode.bearer
        if self.apps_gateway_transcription_enabled is None:
            from .thin_gateway_contract import TRANSCRIPTION_OPERATION_PATH

            self.apps_gateway_transcription_enabled = bool(
                manifest and manifest.model_operations and any(
                    TRANSCRIPTION_OPERATION_PATH in operations
                    for operations in manifest.model_operations.values()
                )
            )
        if self.apps_gateway_document_ocr_large_body_enabled is None:
            self.apps_gateway_document_ocr_large_body_enabled = bool(
                manifest and manifest.model_operations and any(
                    "/deployments/{deployment}/document/ocr" in operations
                    for operations in manifest.model_operations.values()
                )
            )
        if self.apps_gateway_claude_messages_enabled is None:
            self.apps_gateway_claude_messages_enabled = bool(
                manifest and any(binding.qualified for binding in manifest.claude_messages)
            )
        if self.apps_gateway_claude_unqualified_placements_enabled and not self.apps_gateway_claude_messages_enabled:
            raise RuntimeError("Unqualified Claude placements require Apps Claude Messages.")
        return self

    @property
    def apps_toolbox_mcp_endpoint(self) -> str | None:
        return self._apps_toolbox_mcp_endpoint if self.apps_gateway_enabled else None

    @property
    def apps_speech_base(self) -> str | None:
        return self._apps_speech_base if self.apps_gateway_enabled else None

    @property
    def apps_avatars_enabled(self) -> bool:
        return self.photo_avatars_enabled and self.speech_transport == SpeechTransport.apps_gateway

    @property
    def apps_content_understanding_enabled(self) -> bool:
        """Content Understanding goes only through the issued apps gateway route."""
        return self.apps_gateway_enabled and self._apps_content_understanding

    @property
    def document_upload_limit_bytes(self) -> int:
        """Library (Content Understanding entry) upload cap; GR-6 lowers it for the gateway route.

        Every library upload not sent to Mistral (already capped at 30 MB) is
        analyzed by Content Understanding, so the gateway limit is the library limit.
        Generic attachment capabilities and other upload paths keep
        ``document_max_upload_bytes`` unchanged.
        """
        if self.apps_content_understanding_enabled:
            from .content_understanding.models import CU_GATEWAY_MAX_UPLOAD_BYTES

            return min(self.document_max_upload_bytes, CU_GATEWAY_MAX_UPLOAD_BYTES)
        return self.document_max_upload_bytes

    def validate_shared_gateway(self) -> ThinGatewayManifest | None:
        """Validate the resolved, versioned shared gateway contract before selection."""
        if (
            self.apps_gateway_claude_messages_enabled or self.apps_gateway_claude_unqualified_placements_enabled
        ) and not (
            self.apps_gateway_enabled and self.shared_gateway_strict
        ):
            raise RuntimeError("Apps Claude Messages requires the strict apps gateway lane.")
        if self.shared_gateway_strict:
            if not self.shared_gateway_enabled or self.shared_gateway_consumer_mode != "thin":
                raise RuntimeError(
                    "AI4IA_SHARED_GATEWAY_STRICT requires AI4IA_SHARED_GATEWAY_ENABLED=true "
                    "and AI4IA_SHARED_GATEWAY_CONSUMER_MODE=thin."
                )
            unsupported = (
                "realtime_enabled", "realtime_ga_enabled",
                "claude_enabled", "claude_external_enabled", "claude_gateway_enabled",
                "document_compute_enabled", "inline_document_compute_enabled",
            )
            if self.speech_transport != SpeechTransport.apps_gateway:
                unsupported += ("speech_voice_live_enabled", "photo_avatars_enabled")
            if any(getattr(self, name) for name in unsupported):
                raise RuntimeError(
                    "AI4IA_SHARED_GATEWAY_STRICT disables legacy model routes; set "
                    + ", ".join(f"AI4IA_{name.upper()}=false" for name in unsupported)
                    + ". Retained legacy URLs and credentials are ignored."
                )
        if self.shared_gateway_consumer_mode == "thin":
            from .thin_gateway_contract import load_thin_gateway_manifest

            if (
                not self.shared_gateway_enabled or self.chat_pilot_isolation_enabled
                or self.env == Environment.local or self.auth_provider != AuthProviderKind.entra
                or self.shared_gateway_deployment_set or self.shared_gateway_scope_set
                or self.shared_gateway_claude_messages_enabled or self.shared_gateway_video_jobs_enabled
            ):
                raise RuntimeError(
                    "Thin gateway requires shared routing, non-local Entra auth, no pilot "
                    "and no legacy shared-gateway deployment/scope/capability selectors."
                )
            try:
                manifest = load_thin_gateway_manifest(
                    self.shared_gateway_activation_manifest,
                    api_identity_client_id=self.api_identity_client_id,
                    allow_transcription=self.apps_gateway_enabled,
                )
                if self.apps_gateway_enabled and manifest.model_operations is None:
                    raise ValueError("Apps gateway requires an explicit per-model operation allowlist.")
                if manifest.claude_messages and not self.apps_gateway_enabled:
                    raise ValueError("Claude Messages grants are only supported on the apps gateway.")
                if manifest.foundry_toolbox_mcp_path and not self.apps_gateway_enabled:
                    raise ValueError("Foundry toolbox MCP grants require the apps gateway.")
                if self.apps_gateway_claude_messages_enabled and not manifest.claude_messages:
                    raise ValueError("Apps Claude Messages requires explicit model and placement grants.")
            except ValueError as exc:
                raise RuntimeError(str(exc)) from exc
            return manifest
        requested = {
            "claudeMessages": self.shared_gateway_claude_messages_enabled,
            "videoJobs": self.shared_gateway_video_jobs_enabled,
        }
        opted_in = self.shared_gateway_deployment_set
        if opted_in and (not self.shared_gateway_enabled or self.chat_pilot_isolation_enabled):
            raise RuntimeError(
                "AI4IA_SHARED_GATEWAY_DEPLOYMENTS requires AI4IA_SHARED_GATEWAY_ENABLED=true "
                "outside the isolated chat pilot."
            )
        scopes = self.shared_gateway_scope_set
        unknown_scopes = sorted(scopes - SHARED_GATEWAY_SCOPES)
        if unknown_scopes:
            raise RuntimeError(
                f"AI4IA_SHARED_GATEWAY_SCOPES contains unknown scope {unknown_scopes[0]!r}."
            )
        if scopes and (not self.shared_gateway_enabled or self.chat_pilot_isolation_enabled):
            raise RuntimeError(
                "AI4IA_SHARED_GATEWAY_SCOPES requires AI4IA_SHARED_GATEWAY_ENABLED=true "
                "outside the isolated chat pilot."
            )
        if not self.shared_gateway_enabled and not any(requested.values()):
            return None
        if self.env == Environment.local or self.auth_provider != AuthProviderKind.entra:
            raise RuntimeError(
                "Shared gateway routing requires a non-local Entra-authenticated API."
            )
        from .shared_gateway_contract import load_shared_gateway_manifest

        try:
            manifest = load_shared_gateway_manifest(
                self.shared_gateway_activation_manifest,
                api_identity_client_id=self.api_identity_client_id,
                pilot_mode=self.chat_pilot_isolation_enabled,
            )
            if manifest.status != "resolved":
                raise ValueError("Shared gateway routing requires a resolved manifest.")
            for name, enabled in requested.items():
                if enabled and (
                    name not in manifest.capabilities
                    or not manifest.capabilities[name].enabled
                ):
                    raise ValueError(f"Shared gateway {name} capability is unavailable.")
            if self.shared_gateway_enabled and not self.chat_pilot_isolation_enabled:
                self._validate_shared_gateway_deployments(manifest)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        return None

    def _validate_shared_gateway_deployments(self, manifest) -> None:
        """Enabled non-pilot mode needs an explicit opt-in list whose every entry
        resolves to exactly one manifest model key."""
        opted_in = self.shared_gateway_deployment_set
        if not opted_in:
            raise ValueError(
                "AI4IA_SHARED_GATEWAY_ENABLED requires an explicit "
                "AI4IA_SHARED_GATEWAY_DEPLOYMENTS opt-in list."
            )
        unresolved = manifest.unresolved_opt_ins(opted_in)
        if unresolved:
            raise ValueError(
                f"Shared gateway opt-in deployment {unresolved[0]!r} is not in the manifest."
            )

    def validate_shared_gateway_catalog(self) -> None:
        """Startup check: every opted-in deployment is a catalog chat/Responses/embedding
        deployment whose exact SKU and operation resolve in the manifest."""
        if self.shared_gateway_consumer_mode == "thin":
            from .catalog import load_catalog

            self.gateway_consumer_catalog(load_catalog(
                self.model_catalog_path, self.data_residency, self.claude_runtime_enabled,
            ))
            return
        if not self.shared_gateway_enabled or self.chat_pilot_isolation_enabled:
            return
        from .catalog import load_catalog
        from .shared_gateway_contract import PROVIDER_PATHS, load_shared_gateway_manifest

        manifest = load_shared_gateway_manifest(
            self.shared_gateway_activation_manifest,
            api_identity_client_id=self.api_identity_client_id,
        )
        catalog = load_catalog(
            self.model_catalog_path, self.data_residency, self.claude_runtime_enabled
        )
        for deployment in sorted(self.shared_gateway_deployment_set):
            entry = catalog.for_deployment(deployment)
            options = [
                option for option in (catalog.eligible_options(entry) if entry else [])
                if option.deploymentName == deployment
            ]
            route = shared_gateway_route(entry)
            model_key = (
                manifest.resolve_shared_model_key(deployment, options[0].sku, route[0])
                if route is not None and len(options) == 1 else None
            )
            if (
                entry is None
                or route is None
                or model_key is None
                or route[0] in PROVIDER_PATHS
                and manifest.model_kinds.get(model_key) != "deployment-name"
            ):
                raise RuntimeError(
                    f"Shared gateway opt-in deployment {deployment!r} does not resolve to "
                    "an eligible catalog chat/Responses, embeddings or provider deployment "
                    "and operation in the manifest."
                )
            scope = route[1]
            if scope is not None and scope not in self.shared_gateway_scope_set:
                raise RuntimeError(
                    f"Shared gateway deployment {deployment!r} requires "
                    f"AI4IA_SHARED_GATEWAY_SCOPES to include {scope!r}."
                )
            edit_route = shared_gateway_edit_route(entry)
            if (
                edit_route is not None
                and edit_route[1] in self.shared_gateway_scope_set
                and manifest.resolve_shared_model_key(
                    deployment, options[0].sku, edit_route[0],
                ) != model_key
            ):
                raise RuntimeError(
                    f"Shared gateway deployment {deployment!r} requires the manifest "
                    "to declare its image-edit operation for the same model key."
                )

    def gateway_consumer_catalog(self, catalog: ModelCatalog) -> ModelCatalog:
        if self.shared_gateway_consumer_mode != "thin":
            return catalog
        manifest = self.validate_shared_gateway()
        if manifest is None:
            raise RuntimeError("Thin gateway configuration is unavailable.")
        projected = catalog.with_gateway_models(
            manifest.models, strict=self.shared_gateway_strict, pending=manifest.admin_pending,
        )
        if manifest.model_operations is not None:
            from .thin_gateway_contract import thin_gateway_operation

            for entry in projected.models:
                if entry.id in manifest.models:
                    path = thin_gateway_operation(entry)
                    if path not in manifest.model_operations[entry.id]:
                        raise RuntimeError("Apps gateway does not enable the catalog model's operation.")
        if self.apps_gateway_enabled:
            if not self.apps_gateway_transcription_enabled:
                projected = projected.model_copy(update={
                    "models": [entry for entry in projected.models if entry.category != "transcription"],
                })
            if self.apps_gateway_claude_messages_enabled:
                projected = projected.model_copy(update={
                    "models": [
                        *projected.models,
                        *manifest.claude_models(
                            catalog, allow_unqualified=self.apps_gateway_claude_unqualified_placements_enabled,
                            max_tokens=self.apps_gateway_claude_max_tokens,
                        ),
                    ],
                })
            projected = self._annotate_apps_gateway_catalog(catalog, projected, manifest)
        return projected

    @staticmethod
    def _annotate_apps_gateway_catalog(
        catalog: ModelCatalog, projected: ModelCatalog, manifest: ThinGatewayManifest,
    ) -> ModelCatalog:
        """Keep only the explicit gateway/app/release intersection callable.

        A mapped model whose issued name the gateway consumer catalog lists but
        does not enable for the app's operation, or that is under a release
        hold, is removed from the callable projection (fail closed per model).
        Every other model is retained as a non-callable discovery annotation.
        """
        from .gateway_discovery import build_discovery, load_gateway_consumer_catalog

        snapshot = load_gateway_consumer_catalog()
        listed = {model["name"] for model in snapshot["models"]}
        preliminary = build_discovery(catalog, projected, manifest, snapshot)
        refused = {
            item.id for item in preliminary
            if not item.callable and item.id in manifest.models
            and manifest.models[item.id] in listed
        }
        # A transcription manifest entry is not sufficient without the owner
        # snapshot's matching name and operation grant.
        callable_ids = {item.id for item in preliminary if item.callable}
        refused.update(
            entry.id for entry in projected.models
            if entry.category == "transcription" and entry.id not in callable_ids
        )
        if refused:
            projected = projected.model_copy(update={
                "models": [entry for entry in projected.models if entry.id not in refused],
            })
        return projected.model_copy(update={
            "gatewayDiscovery": build_discovery(catalog, projected, manifest, snapshot),
        })

    def _validate_model_gateway_posture(self) -> None:
        """Require the deployed HTTP/SSE path to terminate at SimpleL7Proxy."""
        if self.shared_gateway_strict:
            self.validate_shared_gateway()
            return
        if self.env == Environment.local:
            return

        parsed = urlparse(self.model_gateway_url)
        host = (parsed.hostname or "").lower().rstrip(".")
        allowed_hosts = self.model_gateway_allowed_host_set
        direct_host = any(
            host == suffix or host.endswith(f".{suffix}")
            for suffix in _DIRECT_MODEL_GATEWAY_HOST_SUFFIXES
        )
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path.rstrip("/") != "/openai"
            or parsed.params
            or parsed.query
            or parsed.fragment
            or direct_host
            or not allowed_hosts
            or host not in allowed_hosts
        ):
            raise RuntimeError(
                "AI4IA_MODEL_GATEWAY_URL must be the server-owned SimpleL7Proxy "
                "HTTPS /openai ingress named by AI4IA_MODEL_GATEWAY_ALLOWED_HOSTS "
                "outside local; unowned, direct Foundry, Azure OpenAI, and APIM "
                "model endpoints are not permitted."
            )
        if (
            self.model_gateway_auth_mode != GatewayAuthMode.api_key
            or not self.model_gateway_api_key
            or self.model_gateway_api_key_header.strip().lower() != "s7p-key"
        ):
            raise RuntimeError(
                "A deployed model gateway must use the server-owned "
                "SimpleL7Proxy ingress credential "
                "(AI4IA_MODEL_GATEWAY_AUTH_MODE=api_key and "
                "AI4IA_MODEL_GATEWAY_API_KEY_HEADER=S7P-KEY)."
            )

    def validate_document_search(self, catalog: ModelCatalog | None = None) -> None:
        """Validate durable retrieval configuration, without probing service health."""
        if not self.document_understanding_enabled or self.env == Environment.local:
            return
        endpoint = (self.search_endpoint or "").strip()
        if not endpoint:
            raise RuntimeError(
                "Document understanding requires AI4IA_SEARCH_ENDPOINT outside local. "
                "Enable/provision Azure AI Search with approval, or disable the library "
                "with AI4IA_DOCUMENT_UNDERSTANDING_ENABLED=false."
            )
        try:
            parsed = urlparse(endpoint)
            valid_endpoint = (
                parsed.scheme == "https"
                and bool(parsed.hostname)
                and not any(character.isspace() for character in parsed.netloc)
                and not parsed.username
                and not parsed.password
                and not parsed.query
                and not parsed.fragment
                and parsed.path in ("", "/")
                and (parsed.port is None or 0 < parsed.port <= 65535)
            )
        except ValueError:
            valid_endpoint = False
        if not valid_endpoint:
            raise RuntimeError(
                "AI4IA_SEARCH_ENDPOINT must be an HTTPS service endpoint with no "
                "embedded credentials, path, query or fragment."
            )

        if catalog is None:
            from .catalog import load_catalog

            catalog = load_catalog(
                self.model_catalog_path, self.data_residency, self.claude_runtime_enabled
            )
        entry = catalog.get(self.memory_embedding_model)
        deployment = catalog.resolve_deployment(self.memory_embedding_model)
        if (
            entry is None
            or entry.category != "embedding"
            or deployment is None
            or not deployment.deploymentName.strip()
        ):
            raise RuntimeError(
                "Document understanding requires AI4IA_MEMORY_EMBEDDING_MODEL to "
                "resolve to an embedding deployment in the active model catalog "
                "under the configured data-residency policy outside local, or disable "
                "the library with AI4IA_DOCUMENT_UNDERSTANDING_ENABLED=false."
            )

    def validate_realtime_ga(self) -> None:
        """Validate the staged GA route at startup and before selecting it."""
        if self.realtime_protocol == RealtimeProtocol.ga and not self.realtime_ga_enabled:
            raise RuntimeError(
                "AI4IA_REALTIME_PROTOCOL=ga requires AI4IA_REALTIME_GA_ENABLED=true."
            )
        if not self.realtime_ga_enabled:
            return
        if not self.realtime_enabled:
            raise RuntimeError("GA realtime requires AI4IA_REALTIME_ENABLED=true.")
        if not self.realtime_ga_base_url or not self.realtime_ga_gateway_api_key:
            raise RuntimeError(
                "GA realtime requires AI4IA_REALTIME_GA_BASE_URL and "
                "AI4IA_REALTIME_GA_GATEWAY_API_KEY."
            )
        ga_url = urlparse(self.realtime_ga_base_url)
        legacy_url = urlparse(self.realtime_base_url or "")
        host = (ga_url.hostname or "").lower().rstrip(".")
        if (
            ga_url.scheme not in {"https", "wss"}
            or not host
            or ga_url.username is not None
            or ga_url.password is not None
            or ga_url.path.rstrip("/") != "/openai/v1"
            or ga_url.params
            or ga_url.query
            or ga_url.fragment
            or ga_url.netloc.lower() != legacy_url.netloc.lower()
            or any(
                host == suffix or host.endswith(f".{suffix}")
                for suffix in _DIRECT_FOUNDRY_HOST_SUFFIXES
            )
        ):
            raise RuntimeError(
                "GA realtime requires the same shared active APIM host as "
                "AI4IA_REALTIME_BASE_URL, at HTTPS/WSS /openai/v1 without "
                "credentials, query or fragment; direct Foundry is not permitted."
            )
        for name, key in (
            ("MODEL_GATEWAY_API_KEY", self.model_gateway_api_key),
            ("REALTIME_GATEWAY_API_KEY", self.realtime_gateway_api_key),
            ("SPEECH_VOICE_LIVE_GATEWAY_API_KEY", self.speech_voice_live_gateway_api_key),
            ("OFFICIAL_MCP_SUBSCRIPTION_KEY", self.official_mcp_subscription_key),
            ("CODE_INTERPRETER_API_KEY", self.code_interpreter_api_key),
        ):
            if key and key == self.realtime_ga_gateway_api_key:
                raise RuntimeError(
                    "GA realtime requires a distinct API-scoped gateway key; "
                    f"do not reuse AI4IA_{name}."
                )

    def validate_gateway_attempts_v1(self) -> None:
        if not self.gateway_attempts_v1_staged:
            return
        url = urlparse(self.model_gateway_url)
        if (
            url.scheme != "https" or not url.hostname or url.username or url.password
            or url.query or url.fragment or url.path.rstrip("/") != "/openai"
            or self.model_gateway_auth_mode != GatewayAuthMode.api_key
            or not self.model_gateway_api_key
            or self.model_gateway_api_key_header.lower() != "s7p-key"
            or self.gateway_provider_style != GatewayProviderStyle.azure_openai_native
            or self.gateway_chat_path
        ):
            raise RuntimeError(
                "AI4IA_GATEWAY_ATTEMPTS_V1_STAGED requires the governed HTTPS /openai "
                "proxy ingress, S7P-KEY authentication and native unmodified routes. "
                "Staging does not supply a verified runtime capability."
            )

    def validate_speech_transport(self) -> None:
        if (self.apps_avatar_text_create_enabled or self.apps_avatar_delete_enabled) and not self.apps_avatars_enabled:
            raise RuntimeError("Apps avatar writes require the enabled apps avatar transport.")
        if self.apps_speech_avatar_only and not (self.apps_avatars_enabled and self.speech_voice_live_enabled):
            raise RuntimeError("Apps avatar-only Speech requires apps avatars and Speech Voice Live.")
        if self.speech_transport == SpeechTransport.apps_gateway:
            if not self.apps_speech_base:
                raise RuntimeError(
                    "AI4IA_SPEECH_TRANSPORT=apps_gateway requires the existing apps gateway lane."
                )
            if self.speech_voice_live_enabled:
                speech_apps_realtime_base(self.speech_apps_realtime_origin)
                speech = load_voice_provider_catalog().get(SPEECH_VOICE_LIVE_PROVIDER_ID)
                model = speech.get_managed_model(self.speech_apps_model) if isinstance(speech, SpeechVoiceProvider) else None
                if model is None or model.apiVersion != SPEECH_APPS_REALTIME_API_VERSION:
                    raise RuntimeError(
                        "Apps Speech Voice Live requires AI4IA_SPEECH_APPS_MODEL to name a catalog model "
                        "offered at the pinned apps Voice Live API version."
                    )
                if self.apps_avatars_enabled and model.id != APPS_AVATAR_SPEECH_MODEL:
                    raise RuntimeError(
                        f"Apps avatar Voice Live requires AI4IA_SPEECH_APPS_MODEL={APPS_AVATAR_SPEECH_MODEL}."
                    )
        elif self.speech_transport == SpeechTransport.off and (
            self.speech_voice_live_enabled or self.photo_avatars_enabled
        ):
            raise RuntimeError("Photo avatars and Speech Voice Live require an enabled AI4IA_SPEECH_TRANSPORT.")

    def validate_photo_avatars(self) -> None:
        """Fail closed on an enabled photo avatar feature without its prerequisites.

        The Limited Access approval and the RAI re-approval are enablement
        prerequisites held outside the repository; at runtime the capability
        probe refuses creation until the account reports the feature.
        """
        if not self.photo_avatars_enabled:
            return
        if self.apps_avatars_enabled:
            if not 1 <= self.apps_avatar_live_max_seconds <= 3600:
                raise RuntimeError("Apps avatar live sessions require a 1-3600 second wall-clock limit.")
            if not self.group_policy_enabled or self.auth_provider != AuthProviderKind.entra:
                raise RuntimeError("Apps avatars require Entra and explicit group policy.")
        for name, value in (
            ("AI4IA_PHOTO_AVATAR_MAX_PER_USER", self.photo_avatar_max_per_user),
            ("AI4IA_PHOTO_AVATAR_MAX_CREATIONS_PER_DAY", self.photo_avatar_max_creations_per_day),
        ):
            if not 1 <= value <= 50:
                raise RuntimeError(f"{name} must be between 1 and 50.")
        for name, value, low, high in (
            (
                "AI4IA_PHOTO_AVATAR_LIVE_MAX_MINUTES_PER_SESSION",
                self.photo_avatar_live_max_minutes_per_session, 1, 60,
            ),
            (
                "AI4IA_PHOTO_AVATAR_LIVE_IDLE_TIMEOUT_SECONDS",
                self.photo_avatar_live_idle_timeout_seconds, 30, 900,
            ),
        ):
            if not low <= value <= high:
                raise RuntimeError(f"{name} must be between {low} and {high}.")
        from .photo_avatars.catalog import load_photo_avatar_catalog

        try:
            catalog = load_photo_avatar_catalog()
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                "AI4IA_PHOTO_AVATARS_ENABLED requires the packaged photoAvatars catalog block."
            ) from exc
        policy = (self.data_residency or "").strip().lower()
        if not catalog.satisfies_residency(policy):
            raise RuntimeError(
                f"AI4IA_PHOTO_AVATARS_ENABLED processes avatars in {catalog.homeRegion} "
                f"({catalog.homeDataZone}), which AI4IA_DATA_RESIDENCY={policy} does not allow. "
                "Disable photo avatars or approve a home account in the required zone."
            )
        if self.env == Environment.local:
            return
        blob = urlparse((self.photo_avatar_blob_account_url or "").strip())
        if blob.scheme != "https" or not blob.hostname or blob.username or blob.password:
            raise RuntimeError(
                "AI4IA_PHOTO_AVATARS_ENABLED requires an HTTPS AI4IA_PHOTO_AVATAR_BLOB_ACCOUNT_URL "
                "outside local so previews stay durable."
            )
        if self.session_store != SessionStoreKind.cosmos or not self.cosmos_endpoint:
            raise RuntimeError("AI4IA_PHOTO_AVATARS_ENABLED requires the Cosmos store outside local.")
        if self.auth_provider != AuthProviderKind.entra:
            raise RuntimeError("AI4IA_PHOTO_AVATARS_ENABLED requires Entra authentication outside local.")
        if not self.usage_metering_enabled:
            raise RuntimeError(
                "AI4IA_PHOTO_AVATARS_ENABLED requires usage metering so every creation is recorded."
            )

    def validate_chat_pilot_isolation(self) -> None:
        """Require a process-local, chat-only configuration for the pilot."""
        if not self.chat_pilot_isolation_enabled:
            return

        violations: list[str] = []
        if self.env != Environment.dev:
            violations.append("AI4IA_ENV=dev")
        if self.auth_provider != AuthProviderKind.entra:
            violations.append("AI4IA_AUTH_PROVIDER=entra")
        for name, value in (
            ("AI4IA_ENTRA_TENANT_ID", self.entra_tenant_id),
            ("AI4IA_CHAT_PILOT_ALLOWED_OID", self.chat_pilot_allowed_oid),
            ("AI4IA_CHAT_PILOT_ALLOWED_AZP", self.chat_pilot_allowed_azp),
        ):
            try:
                UUID(value or "")
            except ValueError:
                violations.append(f"{name} must be an explicitly configured GUID")
        pilot_audience = (self.entra_audience or "").removeprefix("api://")
        try:
            audience_id = UUID(pilot_audience)
        except ValueError:
            audience_id = None
            violations.append(
                "AI4IA_ENTRA_AUDIENCE must resolve to the API client-ID GUID"
            )
        try:
            oid = UUID(self.chat_pilot_allowed_oid or "")
            azp = UUID(self.chat_pilot_allowed_azp or "")
        except ValueError:
            oid = azp = None
        if oid is not None and (oid == azp or oid == audience_id):
            violations.append(
                "AI4IA_CHAT_PILOT_ALLOWED_OID must differ from the API and web client IDs"
            )
        if self.session_store != SessionStoreKind.memory or self.cosmos_endpoint:
            violations.append("process-local session and application stores")
        if self.memory_store != MemoryStoreKind.disabled:
            violations.append("AI4IA_MEMORY_STORE=disabled")
        if not self.shared_gateway_enabled:
            violations.append("AI4IA_SHARED_GATEWAY_ENABLED=true")
        if self.model_gateway_auth_mode != GatewayAuthMode.none:
            violations.append("AI4IA_MODEL_GATEWAY_AUTH_MODE=none")
        if self.model_gateway_api_key:
            violations.append("AI4IA_MODEL_GATEWAY_API_KEY unset")
        proxy_vars = (
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
            "http_proxy", "https_proxy", "all_proxy",
        )
        if any(os.environ.get(name) for name in proxy_vars):
            violations.append("no HTTP(S)_PROXY or ALL_PROXY environment variables")
        worker_override = os.environ.get("WEB_CONCURRENCY")
        if worker_override not in (None, "", "1"):
            violations.append("WEB_CONCURRENCY unset or set to 1")

        disabled_features = (
            "allow_dev_auth",
            "private_recovery_candidate",
            "private_cosmos_required",
            "session_deletion_enabled",
            "document_understanding_enabled",
            "document_compute_enabled",
            "inline_document_compute_enabled",
            "image_generation_enabled",
            "image_editing_enabled",
            "photo_avatars_enabled",
            "realtime_enabled",
            "speech_voice_live_enabled",
            "realtime_tools_enabled",
            "custom_tools_enabled",
            "official_mcp_enabled",
            "web_search_enabled",
            "durable_workflows_enabled",
            "workflow_approvals_enabled",
            "workflow_scheduling_enabled",
            "auto_summarization_enabled",
            "tool_auto_approve_enabled",
            "user_directory_enabled",
            "resource_metrics_enabled",
            "entitlements_enabled",
            "hard_quota_enabled",
            "group_policy_enabled",
            "asset_publishing_enabled",
            "apps_gateway_claude_messages_enabled",
            "apps_gateway_claude_unqualified_placements_enabled",
            "shared_gateway_claude_messages_enabled",
            "shared_gateway_video_jobs_enabled",
            "gateway_attempts_v1_staged",
            "claude_enabled",
            "claude_external_enabled",
            "claude_gateway_enabled",
        )
        violations.extend(
            f"AI4IA_{name.upper()}=false"
            for name in disabled_features
            if getattr(self, name)
        )
        if self.apps_video_jobs_mode != "off":
            violations.append("AI4IA_APPS_VIDEO_JOBS_MODE=off")
        if self.group_policy_json and self.group_policy_json.strip():
            violations.append("no inherited group-policy configuration")

        external_data_and_telemetry = (
            "cosmos_endpoint",
            "search_endpoint",
            "document_blob_account_url",
            "image_blob_account_url",
            "photo_avatar_blob_account_url",
            "cu_base_url",
            "code_interpreter_base_url",
            "webiq_base_url",
            "durable_task_endpoint",
            "official_mcp_gateway_url",
            "custom_tools_secret_vault_uri",
            "realtime_base_url",
            "realtime_ga_base_url",
            "speech_voice_live_base_url",
            "applicationinsights_connection_string",
            "metrics_endpoint",
            "metrics_search_endpoint",
            "metrics_search_resource_id",
            "metrics_cosmos_resource_id",
            "metrics_container_app_resource_id",
            "log_analytics_workspace_id",
            "log_analytics_workspace_resource_id",
        )
        violations.extend(
            f"unset {name}"
            for name in external_data_and_telemetry
            if (value := getattr(self, name)) is not None
            and (not isinstance(value, str) or value.strip())
        )
        if violations:
            raise RuntimeError(
                "AI4IA_CHAT_PILOT_ISOLATION_ENABLED requires "
                + ", ".join(violations)
                + ". No pilot side effects were started."
            )

    @property
    def media_attribution_features(self) -> frozenset[str]:
        return self._media_attribution_features

    @property
    def video_qualification(self) -> PilotWindow | None:
        return self._video_qualification

    def validate_apps_video_jobs(self) -> None:
        """The text-to-video pilot needs the strict apps lane and durable private storage."""
        from .video_jobs.allowance import parse_paid_models
        from .video_jobs.qualification import PILOT_ORDER, PilotWindow, SubjectRule, principal_digest, valid_release
        from .video_jobs.service import parse_pilot_principals

        try:
            paid = parse_paid_models(self.apps_video_jobs_paid_models)
        except ValueError as exc:
            raise RuntimeError(f"AI4IA_APPS_VIDEO_JOBS_PAID_MODELS is invalid: {exc}") from exc
        try:
            pilots = parse_pilot_principals(self.apps_video_jobs_pilot_principals)
        except ValueError as exc:
            raise RuntimeError(f"AI4IA_APPS_VIDEO_JOBS_PILOT_PRINCIPALS is invalid: {exc}") from exc
        if self.apps_video_qualification_release is not None and (
            not valid_release(self.apps_video_qualification_release)
            or self.apps_video_jobs_mode != "paid" or not self.group_policy_enabled
            or self.auth_provider != AuthProviderKind.entra or len(pilots) != 1 or not paid
        ):
            raise RuntimeError(
                "Video qualification requires a release label, paid mode, paid models, one Entra pilot and group policy."
            )
        if self.apps_video_qualification_window is not None and self.apps_video_qualification_release is None:
            raise RuntimeError("Video qualification window requires an approved release.")
        from .video_jobs.contract import MEMBER_FEATURES

        if self.apps_video_member_access and (
            self.apps_video_jobs_mode != "paid" or pilots or not paid
            or self.apps_video_qualification_release is not None or self.apps_video_qualification_window is not None
            or self.auth_provider != AuthProviderKind.entra or self.auth_provider_is_spoofable
            or not self.entra_tenant_id or self.entra_tenant_id not in self.allowed_tenants
            or not self.group_policy_enabled or not self.entitlements_enabled or not self.usage_metering_enabled
            or self.apps_gateway_config_path or not MEMBER_FEATURES <= self.media_attribution_features
        ):
            raise RuntimeError(
                "Video member access requires paid mode with paid models and no pilot principals or qualification, "
                "Entra with the home tenant, group policy, entitlements, metering and the three video attribution "
                "features."
            )
        if self.apps_video_jobs_mode == "off":
            return
        if not (self.apps_gateway_enabled and self.shared_gateway_strict):
            raise RuntimeError("AI4IA_APPS_VIDEO_JOBS_MODE requires the strict apps gateway lane.")
        if self.hard_quota_enabled:
            raise RuntimeError(
                "AI4IA_APPS_VIDEO_JOBS_MODE cannot run under hard quota: the asynchronous video meter is unbounded."
            )
        if not (self.image_blob_account_url or "").strip() and self.env != Environment.local:
            raise RuntimeError("AI4IA_APPS_VIDEO_JOBS_MODE requires durable private Blob storage.")
        from .video_jobs.issuance import load_issued_profiles, load_video_prices

        try:
            issued = load_issued_profiles()
            load_video_prices()
        except (OSError, ValueError) as exc:
            raise RuntimeError("The packaged video grant or pinned price data is invalid.") from exc
        if self.apps_video_member_access and not paid <= {item.id for item in issued}:
            raise RuntimeError("Video member access is limited to issued profiles.")
        if self.apps_video_qualification_window is not None:
            try:
                window = PilotWindow.parse(self.apps_video_qualification_window)
            except (ValueError, RecursionError):
                raise RuntimeError("Invalid video qualification window or claim mapping.") from None
            tenant, subject = next(iter(pilots))
            if (
                window.release != self.apps_video_qualification_release
                or window.principal != principal_digest(window.release, tenant, subject)
                or (isinstance(window.video_grant, SubjectRule) and (
                    tenant != self.entra_tenant_id or not window.video_grant.matches(window.release, tenant, subject)
                ))
                or self.apps_video_jobs_pilot_principals != f"{tenant}/{subject}"
                or tenant not in self.allowed_tenants or subject not in self.admin_subject_set
                or not self.usage_metering_enabled or not self.entitlements_enabled
                or {item.id for item in issued} != set(PILOT_ORDER)
                or paid != set(window.video_grant.allow)
                or (self.apps_speech_avatar_only and paid != {PILOT_ORDER[0]})
                or self.apps_gateway_config_path or self.data_residency != "global"
            ):
                raise RuntimeError("Video qualification requires the exact approved admin, model scope and accounting.")
            self._video_qualification = window

    def validate_runtime(self) -> None:
        """Enforce fail-closed invariants. Call at startup."""
        from .gateway.media_attribution import selected_features

        self._media_attribution_features = selected_features(self)
        if self.activity_enabled and self.session_store == SessionStoreKind.cosmos and not self.cosmos_endpoint:
            raise RuntimeError("AI4IA_ACTIVITY_ENABLED requires AI4IA_COSMOS_ENDPOINT for the Cosmos store.")
        self.validate_chat_pilot_isolation()
        self.validate_shared_gateway()
        self.validate_apps_video_jobs()
        self.validate_speech_transport()
        if self.claude_external_enabled and self.claude_gateway_enabled:
            raise RuntimeError("Claude gateway-key and federated authentication modes are mutually exclusive.")
        if self.claude_enabled and not (self.claude_external_enabled or self.claude_gateway_enabled):
            raise RuntimeError(
                "AI4IA_CLAUDE_ENABLED requires AI4IA_CLAUDE_EXTERNAL_ENABLED or "
                "AI4IA_CLAUDE_GATEWAY_ENABLED with its separately configured gateway credential."
            )
        self._validate_data_residency()
        if self.group_policy_enabled or self.asset_publishing_enabled or self.group_policy_json:
            from .policy.models import parse_policy_config

            try:
                policy = parse_policy_config(self.group_policy_json or "")
                if self.apps_avatars_enabled:
                    policy.require_avatar_mapping(create=self.apps_avatar_text_create_enabled)
            except ValueError:
                if not self.apps_avatars_enabled:
                    raise
                raise RuntimeError(
                    "Apps avatars require an exact default-deny role, group or admins mapping."
                ) from None
            if policy.uses_admin_subjects and (
                self.auth_provider != AuthProviderKind.entra or self.auth_provider_is_spoofable
                or not self.entra_tenant_id or not self.admin_subject_set
            ):
                raise RuntimeError(
                    "The avatars admins selector requires Entra, AI4IA_ENTRA_TENANT_ID and AI4IA_ADMIN_SUBJECTS."
                )
            if self.group_policy_enabled and self.env != Environment.local:
                if self.auth_provider != AuthProviderKind.entra:
                    raise RuntimeError("AI4IA_GROUP_POLICY_ENABLED requires Entra outside local.")
            if self.asset_publishing_enabled:
                if not self.group_policy_enabled or self.auth_provider != AuthProviderKind.entra:
                    raise RuntimeError("AI4IA_ASSET_PUBLISHING_ENABLED requires group policy and Entra.")
                if self.env != Environment.local and self.session_store != SessionStoreKind.cosmos:
                    raise RuntimeError("AI4IA_ASSET_PUBLISHING_ENABLED requires Cosmos outside local.")
            has_actor_spend = any(
                marker is not None and marker.restrictions is not None
                for marker in (policy.canaryActor, policy.evaluationActor, policy.realtimeCanaryActor)
            )
            if self.group_policy_enabled and (policy.spend is not None or has_actor_spend) and (
                not self.entitlements_enabled or not self.usage_metering_enabled
            ):
                raise RuntimeError("Group spend policy requires soft entitlements and metering.")
        if self.auth_provider == AuthProviderKind.dev and not self.dev_auth_permitted:
            raise RuntimeError(
                "Dev auth is disabled outside local. Set AI4IA_AUTH_PROVIDER=entra "
                "or AI4IA_ALLOW_DEV_AUTH=true (local/test only)."
            )
        if self.auth_provider == AuthProviderKind.entra:
            if not self.entra_tenant_id or not self.entra_audience:
                raise RuntimeError(
                    "Entra auth requires AI4IA_ENTRA_TENANT_ID and AI4IA_ENTRA_AUDIENCE."
                )
        if self.tool_auto_approve_enabled and self.env != Environment.local:
            if self.auth_provider != AuthProviderKind.entra:
                raise RuntimeError(
                    "AI4IA_TOOL_AUTO_APPROVE_ENABLED requires Entra authentication outside local."
                )
            if self.session_store != SessionStoreKind.cosmos:
                raise RuntimeError(
                    "AI4IA_TOOL_AUTO_APPROVE_ENABLED requires durable Cosmos session state outside local."
                )
        self._validate_library_sharing_is_tenant_walled()
        pilot_shared_only = self.chat_pilot_isolation_enabled
        if (
            self.env != Environment.local
            and not self.apps_gateway_enabled
            and not pilot_shared_only
            and not self.shared_gateway_strict
            and "model_gateway_url" not in self.model_fields_set
        ):
            # The app-local SimpleL7Proxy/APIM /openai path is retired; flag-off is
            # not a rollback and must never fall back to a default gateway URL.
            raise RuntimeError(
                "AI4IA_APPS_GATEWAY_ENABLED=false requires an explicitly configured legacy "
                "AI4IA_MODEL_GATEWAY_URL; the app-local model proxy is retired, so keep "
                "the apps gateway enabled."
            )
        if (
            self.env != Environment.local
            and self.model_gateway_auth_mode == GatewayAuthMode.none
            and not pilot_shared_only
            and not self.shared_gateway_strict
        ):
            raise RuntimeError(
                "Model gateway auth must not be 'none' outside local. Configure "
                "AI4IA_MODEL_GATEWAY_AUTH_MODE=api_key|bearer."
            )
        self.validate_shared_gateway()
        self.validate_shared_gateway_catalog()
        if not pilot_shared_only:
            self._validate_model_gateway_posture()
        self.validate_gateway_attempts_v1()
        if (
            self.model_gateway_auth_mode == GatewayAuthMode.api_key
            and not self.model_gateway_api_key
            and not self.shared_gateway_strict
        ):
            raise RuntimeError("AI4IA_MODEL_GATEWAY_API_KEY is required for api_key auth mode.")
        if self.session_store == SessionStoreKind.cosmos and not self.cosmos_endpoint:
            raise RuntimeError("AI4IA_COSMOS_ENDPOINT is required for the cosmos session store.")
        if self.session_deletion_enabled and self.env != Environment.local:
            if self.session_store != SessionStoreKind.cosmos or self.auth_provider != AuthProviderKind.entra:
                raise RuntimeError(
                    "AI4IA_SESSION_DELETION_ENABLED requires Cosmos and Entra outside local."
                )
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", self.session_deletion_rollout_id):
                raise RuntimeError(
                    "AI4IA_SESSION_DELETION_ROLLOUT_ID must identify an approved "
                    "new-session cutover; runtime also checks its durable evidence and layout."
                )
        if self.memory_store == MemoryStoreKind.cosmos and not self.cosmos_endpoint:
            raise RuntimeError("AI4IA_COSMOS_ENDPOINT is required for the cosmos memory store.")
        if (
            self.env != Environment.local
            and self.image_generation_enabled
            and not (self.image_blob_account_url or "").strip()
        ):
            raise RuntimeError(
                "AI4IA_IMAGE_GENERATION_ENABLED requires "
                "AI4IA_IMAGE_BLOB_ACCOUNT_URL outside local "
                "so generated artifacts remain durable."
            )
        if self.image_editing_enabled and not self.image_generation_enabled:
            # Edits read generated/library sources and store their output as
            # image artifacts, whose durable storage is emitted with generation.
            raise RuntimeError(
                "AI4IA_IMAGE_EDITING_ENABLED requires AI4IA_IMAGE_GENERATION_ENABLED "
                "so edited images use the durable image artifact store."
            )
        self.validate_photo_avatars()
        if self.entitlements_enabled and not self.usage_metering_enabled:
            # Budgets/rate limits accrue from the usage ledger; with metering off
            # every positive limit silently never trips (only disabled and
            # 0-hard-blocks would work). Refuse the half-broken combo so an
            # admin-set limit can never quietly fail to enforce.
            raise RuntimeError(
                "Entitlement enforcement requires usage metering. Set "
                "AI4IA_USAGE_METERING_ENABLED=true, or disable enforcement with "
                "AI4IA_ENTITLEMENTS_ENABLED=false."
            )
        if self.hard_quota_enabled:
            if not self.usage_metering_enabled:
                raise RuntimeError("Hard quota admission requires usage metering.")
            local_fake = (
                self.env == Environment.local and self.session_store == SessionStoreKind.memory
            )
            if not local_fake:
                if self.session_store != SessionStoreKind.cosmos:
                    raise RuntimeError(
                        "AI4IA_HARD_QUOTA_ENABLED requires the Cosmos store; only explicitly "
                        "seeded local test coordination may use memory."
                    )
                if self.env != Environment.local and self.auth_provider != AuthProviderKind.entra:
                    raise RuntimeError("AI4IA_HARD_QUOTA_ENABLED requires Entra outside local.")
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", self.hard_quota_rollout_id):
                    raise RuntimeError(
                        "AI4IA_HARD_QUOTA_ROLLOUT_ID must identify an approved request-count "
                        "rollout record; runtime also checks its evidence and storage layout."
                    )
                if any(getattr(self, name) is not None for name in _DEFAULT_TOKEN_USD_CAPS):
                    # Every owner without an override inherits these defaults, and the
                    # request-count scope refuses all dispatch under a token/USD cap.
                    raise RuntimeError(
                        "AI4IA_HARD_QUOTA_ENABLED admits request counts only; unset "
                        "AI4IA_DEFAULT_TOKENS_PER_DAY, AI4IA_DEFAULT_COST_PER_DAY_MICRO_USD, "
                        "AI4IA_DEFAULT_TOKENS_PER_MONTH and AI4IA_DEFAULT_COST_PER_MONTH_MICRO_USD "
                        "or every owner without an override is refused."
                    )
        if self.realtime_enabled:
            if not self.realtime_base_url or not self.realtime_gateway_api_key:
                raise RuntimeError(
                    "Voice Live requires AI4IA_REALTIME_BASE_URL and "
                    "AI4IA_REALTIME_GATEWAY_API_KEY."
                )
            if self.realtime_gateway_api_key == self.model_gateway_api_key:
                raise RuntimeError(
                    "Voice Live requires a distinct realtime gateway key; do not reuse "
                    "AI4IA_MODEL_GATEWAY_API_KEY."
                )
            realtime_url = urlparse(self.realtime_base_url)
            if (
                realtime_url.scheme not in {"https", "wss"}
                or not realtime_url.netloc
                or realtime_url.path.rstrip("/") != "/openai"
            ):
                raise RuntimeError(
                    "Voice Live requires a WebSocket-capable shared active APIM /openai "
                    "gateway URL (https:// or wss://)."
                )
        self.validate_realtime_ga()
        voice_catalog = load_voice_provider_catalog()
        if tuple(voice_catalog.providerIds) != EXPECTED_PROVIDER_IDS:
            raise RuntimeError(
                "Voice provider catalog must contain azure_openai and speech_voice_live."
            )
        allowlist = self.voice_provider_allowlist_list
        if not allowlist:
            raise RuntimeError(
                "AI4IA_VOICE_PROVIDER_ALLOWLIST must include at least azure_openai."
            )
        unknown_providers = [provider_id for provider_id in allowlist if not voice_catalog.get(provider_id)]
        if unknown_providers:
            raise RuntimeError(
                "AI4IA_VOICE_PROVIDER_ALLOWLIST contains unknown provider id(s): "
                f"{', '.join(unknown_providers)}."
            )
        if self.voice_default_provider_id not in allowlist:
            raise RuntimeError(
                "AI4IA_VOICE_DEFAULT_PROVIDER must be a member of AI4IA_VOICE_PROVIDER_ALLOWLIST."
            )
        if SPEECH_VOICE_LIVE_PROVIDER_ID in allowlist and not self.speech_voice_live_enabled:
            raise RuntimeError(
                "speech_voice_live requires AI4IA_SPEECH_VOICE_LIVE_ENABLED=true."
            )
        if (
            self.speech_voice_live_enabled and not self.realtime_enabled
            and self.speech_transport != SpeechTransport.apps_gateway
        ):
            raise RuntimeError(
                "Speech Voice Live requires AI4IA_REALTIME_ENABLED=true."
            )
        if self.speech_voice_live_enabled and SPEECH_VOICE_LIVE_PROVIDER_ID not in allowlist:
            raise RuntimeError(
                "Speech Voice Live requires AI4IA_VOICE_PROVIDER_ALLOWLIST to include "
                "speech_voice_live."
            )
        if self.speech_voice_live_enabled and self.speech_transport == SpeechTransport.apps_gateway:
            if not self.realtime_enabled and "azure_openai" in allowlist:
                raise RuntimeError(
                    "Apps Speech Voice Live requires a Speech-only voice provider allowlist."
                )
        if self.speech_voice_live_enabled and self.speech_transport == SpeechTransport.legacy_gateway:
            if not self.speech_voice_live_base_url or not self.speech_voice_live_gateway_api_key:
                raise RuntimeError(
                    "Speech Voice Live requires AI4IA_SPEECH_VOICE_LIVE_BASE_URL and "
                    "AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY."
                )
            speech_url = urlparse(self.speech_voice_live_base_url)
            host = (speech_url.hostname or "").lower()
            direct_foundry_host = any(
                host == domain or host.endswith(f".{domain}")
                for domain in (
                    "services.ai.azure.com",
                    "cognitiveservices.azure.com",
                )
            )
            if (
                speech_url.scheme not in {"https", "wss"}
                or not speech_url.netloc
                or speech_url.path.rstrip("/") != "/speech/voice-live"
                or direct_foundry_host
            ):
                raise RuntimeError(
                    "Speech Voice Live requires an APIM-style HTTPS/WSS base URL at "
                    "/speech/voice-live."
                )
        if self.speech_transport == SpeechTransport.legacy_gateway and self.speech_voice_live_gateway_api_key:
            if self.speech_voice_live_gateway_api_key == self.realtime_gateway_api_key:
                raise RuntimeError(
                    "Speech Voice Live requires a distinct gateway key; do not reuse "
                    "AI4IA_REALTIME_GATEWAY_API_KEY."
                )
            if self.speech_voice_live_gateway_api_key == self.model_gateway_api_key:
                raise RuntimeError(
                    "Speech Voice Live requires a distinct gateway key; do not reuse "
                    "AI4IA_MODEL_GATEWAY_API_KEY."
                )
        if (self.realtime_enabled or self.speech_voice_live_enabled) and self.env != Environment.local and (
            not self.realtime_allowed_origin_list
        ):
            # An empty Origin allowlist reflects (allows any) only in local. In a
            # deployed env that means the relay would reject every browser, so a
            # realtime-enabled deploy with no allowlist is a misconfiguration —
            # fail closed at startup rather than ship a feature that 1008s every
            # client.
            raise RuntimeError(
                "Voice Live requires an Origin allowlist outside local. Set "
                "AI4IA_REALTIME_ALLOWED_ORIGINS to the web origin(s), or disable "
                "the enabled live voice features."
            )
        if (
            self.document_understanding_enabled
            and self.env != Environment.local
            and self.session_store != SessionStoreKind.cosmos
        ):
            # The per-user document library is durable cross-session storage; in a
            # deployed env the in-memory store would silently lose every manifest
            # on restart/scale. Require the Cosmos store so the feature is durable,
            # or keep it disabled. Local/dev may use the in-memory store freely.
            raise RuntimeError(
                "Document understanding requires the cosmos session store outside "
                "local (set AI4IA_SESSION_STORE=cosmos), or disable it with "
                "AI4IA_DOCUMENT_UNDERSTANDING_ENABLED=false."
            )
        if (
            self.document_understanding_enabled
            and self.apps_gateway_enabled
            and not self.apps_content_understanding_enabled
        ):
            # The retained direct AI4IA_CU_BASE_URL is never a fallback on the apps lane.
            raise RuntimeError(
                "Document understanding on the apps gateway requires the manifest's "
                "Content Understanding path; the direct AI4IA_CU_BASE_URL is ignored. "
                "Disable it with AI4IA_DOCUMENT_UNDERSTANDING_ENABLED=false."
            )
        if (
            self.document_understanding_enabled
            and self.env != Environment.local
            and (not self.cu_base_url or not self.document_blob_account_url)
        ):
            # The 11B ingest path needs both the Content Understanding endpoint
            # (the parse front door) and the blob account (raw + parsed artifacts).
            # A deployed enable without them would accept uploads it can't store or
            # crack, so fail closed rather than ship a half-wired feature. Local/dev
            # may run with an in-memory blob store and CU disabled.
            raise RuntimeError(
                "Document understanding requires AI4IA_CU_BASE_URL and "
                "AI4IA_DOCUMENT_BLOB_ACCOUNT_URL outside local, or disable it with "
                "AI4IA_DOCUMENT_UNDERSTANDING_ENABLED=false."
            )
        if (
            self.document_understanding_enabled
            and self.cu_base_url
            and self.env != Environment.local
        ):
            # CU receives raw document bytes plus a Cognitive Services access
            # token, so where that URL points is a confidentiality boundary, not
            # just a connectivity setting. The check above only proved the value
            # is non-empty: a typo'd or injected host would happily receive both.
            # Validated syntactically (like the realtime/Voice Live URLs) rather
            # than by resolving DNS, so startup keeps no network dependency and
            # private-endpoint deployments still work.
            cu_url = urlparse(self.cu_base_url)
            if (
                cu_url.scheme != "https"
                or not cu_url.hostname
                or cu_url.username
                or cu_url.password
                or cu_url.query
                or cu_url.fragment
            ):
                raise RuntimeError(
                    "AI4IA_CU_BASE_URL must be an https:// endpoint with no "
                    "embedded credentials, query or fragment."
                )
        self.validate_document_search()
        if (
            self.document_understanding_enabled
            and self.cu_base_url
            and self.cu_auth_mode == GatewayAuthMode.api_key
            and not self.cu_api_key
        ):
            # api_key mode with no key would silently send no auth header and only
            # fail at the first CU call (every upload degrades to ``failed``). Fail
            # loud at startup instead. Runs in any env once CU is configured.
            raise RuntimeError(
                "AI4IA_CU_API_KEY is required when AI4IA_CU_AUTH_MODE=api_key. "
                "Set the key, switch to bearer (managed identity), or disable the "
                "feature with AI4IA_DOCUMENT_UNDERSTANDING_ENABLED=false."
            )
        if self.document_understanding_enabled:
            from .content_understanding.models import CU_GA_API_VERSION

            if self.cu_api_version != CU_GA_API_VERSION:
                raise RuntimeError(
                    "AI4IA_CU_API_VERSION must remain 2025-11-01. Preview "
                    "analyzers select their API version explicitly."
                )
        if self.cu_preview_enabled and not self.document_understanding_enabled:
            raise RuntimeError(
                "AI4IA_CU_PREVIEW_ENABLED=true requires "
                "AI4IA_DOCUMENT_UNDERSTANDING_ENABLED=true."
            )
        if self.cu_agentic_analyzer_id and not self.cu_preview_enabled:
            raise RuntimeError(
                "AI4IA_CU_AGENTIC_ANALYZER_ID requires "
                "AI4IA_CU_PREVIEW_ENABLED=true."
            )
        if self.cu_agentic_analyzer_id and (
            len(self.cu_agentic_analyzer_id) > 64
            or any(
                not (character.isalnum() or character in "._-")
                for character in self.cu_agentic_analyzer_id
            )
        ):
            raise RuntimeError(
                "AI4IA_CU_AGENTIC_ANALYZER_ID must be a valid Content "
                "Understanding analyzer id."
            )
        if self.document_compute_enabled and not self.document_understanding_enabled:
            # Compute reads the same per-user *ready* library (CI input, export
            # source) the retrieval consumer surfaces. Enabling it without the
            # storage/ingest spine would advertise a router + tools over a library
            # that is never constructed — fail closed rather than ship a feature
            # wired to nothing.
            raise RuntimeError(
                "Document compute requires document understanding. Set "
                "AI4IA_DOCUMENT_UNDERSTANDING_ENABLED=true, or disable compute with "
                "AI4IA_DOCUMENT_COMPUTE_ENABLED=false."
            )
        if (
            self.document_compute_enabled
            and self.env != Environment.local
            and (not self.code_interpreter_base_url or not self.code_interpreter_model)
        ):
            # The Code Interpreter path needs the Responses API endpoint + a model
            # deployment to run code against. A deployed enable without them would
            # advertise a run_code tool whose every call fails — fail closed.
            # Local/dev may enable compute with an injected/fake CI client.
            raise RuntimeError(
                "Document compute requires AI4IA_CODE_INTERPRETER_BASE_URL and "
                "AI4IA_CODE_INTERPRETER_MODEL outside local, or disable it with "
                "AI4IA_DOCUMENT_COMPUTE_ENABLED=false."
            )
        if (
            (
                self.document_compute_enabled
                or self.inline_document_compute_enabled
            )
            and self.code_interpreter_base_url
            and self.code_interpreter_auth_mode == GatewayAuthMode.api_key
            and not self.code_interpreter_api_key
        ):
            # api_key mode with no key would send no auth header and 401 on the
            # first CI call (every run_code degrades to an error). Fail loud at
            # startup instead, mirroring the CU api_key check.
            raise RuntimeError(
                "AI4IA_CODE_INTERPRETER_API_KEY is required when "
                "AI4IA_CODE_INTERPRETER_AUTH_MODE=api_key. Set the key, switch to "
                "bearer (managed identity), or disable both document compute "
                "features."
            )
        if (
            (self.document_compute_enabled or self.inline_document_compute_enabled)
            and self.env != Environment.local
        ):
            code_interpreter_url = urlparse(self.code_interpreter_base_url or "")
            code_interpreter_host = (
                code_interpreter_url.hostname or ""
            ).lower().rstrip(".")
            direct_foundry_host = any(
                code_interpreter_host == suffix
                or code_interpreter_host.endswith(f".{suffix}")
                for suffix in _DIRECT_FOUNDRY_HOST_SUFFIXES
            )
            if (
                code_interpreter_url.scheme != "https"
                or not code_interpreter_url.netloc
                or code_interpreter_url.username is not None
                or code_interpreter_url.password is not None
                or code_interpreter_url.path.rstrip("/") != "/code-interpreter"
                or code_interpreter_url.params
                or code_interpreter_url.query
                or code_interpreter_url.fragment
                or direct_foundry_host
                or self.code_interpreter_auth_mode != GatewayAuthMode.api_key
                or not self.code_interpreter_api_key
            ):
                raise RuntimeError(
                    "Deployed Code Interpreter must use the dedicated HTTPS APIM "
                    "/code-interpreter endpoint with "
                    "AI4IA_CODE_INTERPRETER_AUTH_MODE=api_key; direct Foundry "
                    "Responses/Files access is not permitted."
                )
            reused_key_names = [
                name
                for name, key in (
                    ("AI4IA_MODEL_GATEWAY_API_KEY", self.model_gateway_api_key),
                    (
                        "AI4IA_REALTIME_GATEWAY_API_KEY",
                        self.realtime_gateway_api_key,
                    ),
                    (
                        "AI4IA_REALTIME_GA_GATEWAY_API_KEY",
                        self.realtime_ga_gateway_api_key,
                    ),
                    (
                        "AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY",
                        self.speech_voice_live_gateway_api_key,
                    ),
                    (
                        "AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY",
                        self.official_mcp_subscription_key,
                    ),
                )
                if key and key == self.code_interpreter_api_key
            ]
            if reused_key_names:
                raise RuntimeError(
                    "Code Interpreter requires a distinct API-scoped APIM key; "
                    "do not reuse " + ", ".join(reused_key_names) + "."
                )
        if (
            self.inline_document_compute_enabled
            and self.env != Environment.local
            and (not self.code_interpreter_base_url or not self.code_interpreter_model)
        ):
            # The inline-attachment analyzer rides the SAME Responses API Code
            # Interpreter endpoint + model deployment as library compute. A deployed
            # enable without them would advertise an analyze_attachment tool whose
            # every call fails — fail closed. Local/dev may enable it with an
            # injected/fake CI client. (Unlike library compute this does NOT require
            # document_understanding: the inline path is independent of the library.)
            raise RuntimeError(
                "Inline document compute requires AI4IA_CODE_INTERPRETER_BASE_URL "
                "and AI4IA_CODE_INTERPRETER_MODEL outside local, or disable it with "
                "AI4IA_INLINE_DOCUMENT_COMPUTE_ENABLED=false."
            )
        if (
            self.inline_document_compute_enabled
            and self.env != Environment.local
            and (
                self.session_store != SessionStoreKind.cosmos
                or not self.document_blob_account_url
            )
        ):
            raise RuntimeError(
                "Inline document compute requires AI4IA_SESSION_STORE=cosmos and "
                "AI4IA_DOCUMENT_BLOB_ACCOUNT_URL outside local so retained originals "
                "and their references survive replica changes."
            )
        if (
            self.web_search_enabled
            and self.env != Environment.local
            and not (self.webiq_api_key or self.webiq_use_entra)
        ):
            # Every Web IQ search is a billed network call that needs auth: an API
            # key OR an EntraID DefaultAzureCredential. A deployed enable without
            # either would advertise web tools whose every call 401s — fail closed.
            # Local/dev may enable with an injected/fake client and no real auth.
            raise RuntimeError(
                "Web search requires AI4IA_WEBIQ_API_KEY or "
                "AI4IA_WEBIQ_USE_ENTRA=true outside local, or disable it with "
                "AI4IA_WEB_SEARCH_ENABLED=false."
            )
        if (
            self.durable_workflows_enabled
            and self.env != Environment.local
            and not (self.durable_task_endpoint and self.durable_task_hub_name)
        ):
            # The worker resolves work over gRPC against a specific scheduler and
            # task hub; neither has a meaningful default. A deployed enable without
            # them would accept ``durable: true``, hand back a run id, and then
            # never start a worker to execute it — the caller polls a run that can
            # never progress. Fail closed rather than issue receipts for work
            # nothing will do. Local may enable against the emulator.
            raise RuntimeError(
                "Durable workflows require AI4IA_DURABLE_TASK_ENDPOINT and "
                "AI4IA_DURABLE_TASK_HUB_NAME outside local, or disable them with "
                "AI4IA_DURABLE_WORKFLOWS_ENABLED=false."
            )
        if self.workflow_scheduling_enabled and not self.workflow_approvals_enabled:
            raise RuntimeError("Workflow scheduling requires resumable workflow approvals.")
        if self.workflow_approvals_enabled:
            if not self.durable_workflows_enabled or not self.session_deletion_enabled:
                raise RuntimeError(
                    "Resumable workflows require the existing durable host and protocol-v1 session deletion readiness."
                )
            if not self.usage_metering_enabled or not 1 <= self.durable_workflow_timeout_seconds <= 86400:
                raise RuntimeError("Resumable workflows require durable usage and a finite positive runtime.")
            if self.env != Environment.local and (
                self.auth_provider != AuthProviderKind.entra or self.session_store != SessionStoreKind.cosmos
            ):
                raise RuntimeError("Resumable workflows require Entra and Cosmos outside local.")
        if (
            self.durable_workflows_enabled
            and self.env != Environment.local
            and self.session_store != SessionStoreKind.cosmos
        ):
            # A durable run outlives the request that started it, so its result is
            # persisted by whichever replica finishes it — not the one the caller
            # talked to. With the in-memory session store those replicas share
            # nothing: the run would complete and write its assistant message
            # somewhere the caller can never read it. Durability without shared
            # storage is theatre.
            raise RuntimeError(
                "Durable workflows require the Cosmos session store outside local "
                "(AI4IA_SESSION_STORE=cosmos), or disable them with "
                "AI4IA_DURABLE_WORKFLOWS_ENABLED=false."
            )
        if (
            self.custom_tools_enabled
            and self.env != Environment.local
            and self.session_store != SessionStoreKind.cosmos
        ):
            # The per-user MCP-server registry is durable cross-session storage; in
            # a deployed env the in-memory store would silently lose every
            # registered server on restart/scale. Require the Cosmos store so the
            # registry is durable, or keep the feature disabled. Local/dev may use
            # the in-memory store freely.
            raise RuntimeError(
                "Custom tools (BYO MCP) require the cosmos session store outside "
                "local (set AI4IA_SESSION_STORE=cosmos), or disable it with "
                "AI4IA_CUSTOM_TOOLS_ENABLED=false."
            )
        if (
            self.custom_tools_enabled
            and self.env != Environment.local
            and not self.custom_tools_secret_vault_uri
        ):
            # Authenticated MCP servers persist their connection secret to Key
            # Vault; the process-local fallback store would lose every credential
            # on restart/scale, breaking per-turn execution of authed servers.
            # Require a vault outside local, or keep the feature disabled.
            raise RuntimeError(
                "Custom tools (BYO MCP) require a Key Vault for durable secrets "
                "outside local (set AI4IA_CUSTOM_TOOLS_SECRET_VAULT_URI), or "
                "disable it with AI4IA_CUSTOM_TOOLS_ENABLED=false."
            )
        if (
            self.custom_tools_enabled
            and self.auth_provider == AuthProviderKind.dev
            and self.env != Environment.local
        ):
            # Per-user custom tools (BYO MCP) scope the registry and connection
            # secrets to the signed-in tenant user. Spoofable dev auth (even with
            # allow_dev_auth) would let any caller assume any identity in a
            # deployed env, breaking that isolation. Require real Entra auth, or
            # keep the feature disabled.
            raise RuntimeError(
                "Custom tools require real authentication in a deployed "
                "environment: set AI4IA_AUTH_PROVIDER=entra, or disable them with "
                "AI4IA_CUSTOM_TOOLS_ENABLED=false."
            )
        if self.official_mcp_enabled and self.apps_gateway_enabled and not self.apps_toolbox_mcp_endpoint:
            raise RuntimeError("Official MCP requires a Foundry toolbox MCP path in the apps gateway manifest.")
        if self.official_mcp_enabled and not self.apps_gateway_enabled and not (
            self.official_mcp_gateway_url and self.official_mcp_gateway_url.strip()
        ):
            # Fail closed: an enabled official MCP plane with no gateway URL cannot
            # reach any server. Treat it as a misconfiguration rather than silently
            # doing nothing, so a broken deploy is loud at startup.
            raise RuntimeError(
                "Official MCP is enabled but AI4IA_OFFICIAL_MCP_GATEWAY_URL is not "
                "set. Provide the MCP APIM gateway URL, or disable it with "
                "AI4IA_OFFICIAL_MCP_ENABLED=false."
            )
        if self.official_mcp_enabled and not self.apps_gateway_enabled and not (
            self.official_mcp_subscription_key
            and self.official_mcp_subscription_key.strip()
        ):
            # The MCP APIM front door rejects calls without a subscription key, so
            # an enabled plane without one would 401 every call. Require it.
            raise RuntimeError(
                "Official MCP is enabled but AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY is "
                "not set. Provide the MCP APIM subscription key, or disable it with "
                "AI4IA_OFFICIAL_MCP_ENABLED=false."
            )
        if self.official_mcp_enabled:
            official_catalog = load_official_mcp_catalog(self.official_mcp_catalog_path)
            if self.apps_gateway_enabled:
                official_catalog.require_apps_toolbox()
            elif not official_catalog.servers:
                raise RuntimeError(
                    "Official MCP is enabled but the official MCP catalog has no "
                    "servers. Regenerate it with `python scripts/gen-mcp-catalog.py` "
                    "from infra/mcp-servers.json, or disable it with "
                    "AI4IA_OFFICIAL_MCP_ENABLED=false."
                )


@lru_cache
def get_settings() -> Settings:
    return Settings()
