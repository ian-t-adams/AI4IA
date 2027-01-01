"""FastAPI application factory for the AI4IA backend."""
from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager

import httpx
from fastapi import Request, status
from fastapi.applications import FastAPI
from fastapi.telemetry import TelemetryConfig

from .auth.base import IdentityProviderUnavailableError
from .auth.factory import build_auth_provider
from .agents.agent_catalog import load_agent_catalog
from .agents.factory import build_user_agent_store
from .agents.mcp_client import HttpxMcpConnector
from .agents.mcp_secrets import build_mcp_secret_store
from .agents.mcp_servers import MAX_MCP_SERVERS_PER_USER
from .agents.mcp_service import McpServerService
from .agents.mcp_store import build_user_mcp_server_store
from .agents.official_mcp_service import OfficialMcpService
from .agents.service import AgentService
from .agents.summarization import build_summarization_service
from .agents.tool_exec import attachable_tool_names, build_tools
from .catalog import load_catalog
from .config import Environment, Settings, SpeechTransport, get_settings
from .chat_pilot import IsolatedChatPilot
from .sessions.composer import ComposerConflict
from .proof_host import RevisionHostGuard
from .official_mcp_catalog import load_official_mcp_catalog
from .errors import error_response, register_error_handlers
from .entitlements.factory import build_default_entitlement, build_entitlement_store
from .entitlements.service import EntitlementService
from .directory.factory import build_user_directory_repository
from .directory.service import UserDirectoryService
from .gateway.client import ModelGatewayClient
from .gateway.response_metadata import capture_gateway_response_metadata
from .hard_quota.dispatch import AdmissionController
from .hard_quota.factory import build_admission_binding
from .hard_quota.models import QuotaError
from .policy.models import PolicyError
from .policy.service import PolicyService
from .photo_avatars.factory import build_photo_avatar_service
from .photo_avatars.models import PhotoAvatarError
from .publishing.models import PublicationError
from .publishing.service import PublicationService
from .images.artifacts import ImageArtifactStore, build_image_blob_store
from .docprocessing.artifacts import (
    DocumentArtifactStore,
    build_document_artifact_blob_store,
)
from .documents.analyze_factory import build_inline_attachment_analysis
from .documents.ephemeral_store import (
    EphemeralAttachmentStore,
    build_inline_attachment_blob_store,
    inline_attachment_storage_id,
)
from .routers.realtime import AiohttpRealtimeConnector
from .voice_provider_catalog import load_voice_provider_catalog
from .library.factory import build_document_library
from .library.ingest_factory import build_document_ingestor, build_document_retrieval
from .library.compute_factory import build_document_compute
from .memory.factory import build_memory_service
from .logging_setup import (
    annotate_current_span,
    configure_logging,
    configure_telemetry,
    emit_custom_event,
    enable_gateway_tracing,
    get_correlation_id,
    new_correlation_id,
    set_correlation_id,
)
from .routers import agents as agents_router
from .routers import activity as activity_router
from .activity import CosmosActivityReader, LocalActivityReader
from .routers import attachments as attachments_router
from .routers import admin_usage as admin_usage_router
from .routers import catalog as catalog_router
from .routers import canary as canary_router
from .routers import chat as chat_router
from .routers import compare as compare_router
from .routers import client_events as client_events_router
from .routers import docprocessing as docprocessing_router
from .routers import documents as documents_router
from .routers import decisions as decisions_router
from .routers import entitlements as entitlements_router
from .routers import health as health_router
from .routers import images as images_router
from .routers import inspector as inspector_router
from .routers import library as library_router
from .routers import mcp_servers as mcp_servers_router
from .routers import memories as memories_router
from .routers import official_mcp_servers as official_mcp_servers_router
from .routers import photo_avatars as photo_avatars_router
from .routers import realtime as realtime_router
from .routers import sessions as sessions_router
from .routers import tools as tools_router
from .routers import usage as usage_router
from .routers import video_jobs as video_jobs_router
from .routers import voice as voice_router
from .sessions.factory import build_session_repository
from .sessions.repository import SessionNotFoundError
from .sessions.deletion_models import (
    ConversationBusyError,
    DeletionDisabledError,
    DeletionIntegrityError,
    DeletionMigrationRequiredError,
    DeletionUnavailableError,
    InitializationCursorError,
)
from .usage.aggregate import AdminUsageService
from .usage.factory import build_usage_repository
from .usage.pricing import load_pricing
from .usage.service import UsageService
from .metrics.service import ResourceMetricsService
from .metrics.operations import OperationsMetricsService
from .websearch.factory import build_web_search_service
from .websearch.health import WebSearchHealth
from .workflows.factory import build_workflow_store
from .workflows.service import WorkflowService
from .routers import workflows as workflows_router
from .routers import publications as publications_router
from .routers import policy as policy_router
from .routers import workflow_automation as workflow_automation_router
from .workflows.automation_common import AutomationError
from .workflows.automation_factory import build_workflow_automation, check_workflow_automation_ready
from .routers.health import SessionStoreReadiness
from .request_constraints import build_canary_dispatch_guard, build_evaluation_dispatch_guard
from .realtime_canary import realtime_canary_dispatch_guard

_CORRELATION_HEADER = "x-correlation-id"

logger = logging.getLogger(__name__)
# Store refusal reasons are source constants ("Message ownership mismatch",
# guard labels such as "access"); anything else is reported as "unlisted".
_STORE_REASON = re.compile(r"[A-Za-z][A-Za-z0-9_ /-]{0,79}")

# Cap the startup memory warmup so an unreachable database can't stall the app:
# warmup is purely diagnostic (the store self-heals by retrying lazily).
_MEMORY_WARMUP_TIMEOUT_S = 10.0

# FastAPI 0.142 instruments every app through the global OpenTelemetry
# providers by default: raw `url.path`/`url.query` span attributes, request
# metrics, exception messages in log records and OTLP export configured from
# environment variables. Request telemetry belongs to the gated, projected
# instrumentor in request_telemetry.instrument_app, so this second family stays
# off whether or not that gate is open. With all three signals off FastAPI adds
# no spans and never reads the OTLP environment; its operation-span and
# auto-configure opt-outs stay explicit so enabling a signal later cannot
# silently bring them along.
FASTAPI_NATIVE_TELEMETRY: TelemetryConfig = {
    "tracing": False,
    "metrics": False,
    "logs": False,
    "operation_spans": False,
    "auto_configure": False,
}


def _build_video_jobs(settings: Settings, gateway: ModelGatewayClient):
    """Build pilot and member video jobs. Off or chat-only uses memory and no transport."""
    from .library.blob_store import InMemoryBlobStore
    from .video_jobs.service import VideoJobsService
    from .video_jobs.store import VideoJobStore

    if settings.apps_video_jobs_mode == "off" or settings.chat_pilot_isolation_enabled:
        return VideoJobsService.build(settings, None, VideoJobStore(InMemoryBlobStore()))
    from .video_jobs.transport import HttpVideoJobsTransport

    base, token = gateway.apps_video_jobs_binding()
    return VideoJobsService.build(
        settings, HttpVideoJobsTransport(base, token),
        VideoJobStore(build_image_blob_store(settings), window=settings.video_qualification),
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    if settings.chat_pilot_isolation_enabled:
        settings.validate_runtime()
    configure_logging(settings.log_level)
    # Configure the shared exporter first; instrument the actual app instance
    # below, not the FastAPI class bound when this module was imported.
    configure_telemetry(settings.applicationinsights_connection_string)
    if not settings.chat_pilot_isolation_enabled:
        settings.validate_runtime()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        http = httpx.AsyncClient(
            timeout=settings.gateway_timeout_seconds,
            trust_env=not (settings.chat_pilot_isolation_enabled or settings.apps_gateway_enabled),
        )
        app.state.settings = settings
        app.state.auth_provider = build_auth_provider(settings)
        app.state.session_repo = build_session_repository(settings)
        app.state.canary_dispatch_guard = build_canary_dispatch_guard(app.state.session_repo)
        app.state.evaluation_dispatch_guard = build_evaluation_dispatch_guard(app.state.session_repo)
        app.state.realtime_canary_dispatch_guard = realtime_canary_dispatch_guard
        if settings.session_deletion_enabled:
            await app.state.session_repo.check_deletion_ready()
        app.state.session_readiness = SessionStoreReadiness(
            app.state.session_repo,
            private_cosmos_endpoint=(settings.cosmos_endpoint or "") if settings.private_cosmos_required else None,
        )
        # Per-user document library. Feature-flagged + default-OFF:
        # build_document_library returns None unless
        # settings.document_understanding_enabled, so the ``/api/library`` API
        # refuses (404) and nothing is constructed by default — zero regression.
        app.state.document_library = build_document_library(settings)
        gateway = ModelGatewayClient(settings, http_client=http)
        app.state.gateway = gateway
        app.state.realtime_connector = AiohttpRealtimeConnector()
        apps_speech_token = None
        if settings.speech_transport == SpeechTransport.apps_gateway and (
            settings.photo_avatars_enabled or settings.speech_voice_live_enabled
        ):
            apps_speech_token = gateway.apps_speech_token_provider()
        if settings.speech_transport == SpeechTransport.apps_gateway and settings.speech_voice_live_enabled:
            app.state.speech_apps_connector = AiohttpRealtimeConnector(single_attempt=True)
            app.state.speech_apps_token = apps_speech_token
        app.state.voice_provider_catalog = load_voice_provider_catalog()
        app.state.catalog = settings.gateway_consumer_catalog(load_catalog(
            settings.model_catalog_path,
            settings.data_residency,
            settings.claude_runtime_enabled,
        ))
        app.state.agents = load_agent_catalog(settings.agent_catalog_path)
        # Tool-safety registry (governs) + executor (runs). Separate objects,
        # seeded together so a tool's safety contract and handler never drift.
        registry, executor = build_tools()
        app.state.tool_registry = registry
        app.state.tool_executor = executor
        # User-defined agents. The service composes the curated catalog
        # with each user's saved personas (per-user, durable in Cosmos) and owns
        # CRUD + validation. Reads fail open to the curated catalog so a store
        # blip can never break chat. Tools a user may attach are an explicit
        # safe/no-scope/no-approval allowlist computed once from the seeded tools.
        app.state.agent_service = AgentService(
            build_user_agent_store(settings),
            catalog=app.state.catalog,
            attachable_tools=attachable_tool_names(registry, executor),
        )
        # User-defined workflows: saved, ordered pipelines of agent
        # steps. Own Cosmos container ("workflows", PK /userId) + own invocation
        # surface, so a workflow and an agent may share a name. Not on the chat hot
        # path, so reads do NOT fail open — a store error surfaces to the caller.
        # Steps may add tools on top of their agent's own, from the same
        # server-approved allowlist user agents draw on.
        app.state.workflow_service = WorkflowService(
            build_workflow_store(settings),
            attachable_tools=attachable_tool_names(registry, executor),
        )
        # User-registered MCP servers / BYO custom tools. Feature-
        # flagged + default-OFF: when settings.custom_tools_enabled is false the
        # service is None, so the ``/api/agents/mcp-servers`` API refuses (404) and
        # nothing is constructed — zero regression by default. When enabled, the
        # service owns the per-user registry (durable in Cosmos), the strict SSRF
        # egress guard on every endpoint, and tool discovery via the MCP client.
        if settings.custom_tools_enabled:
            connector = HttpxMcpConnector(
                timeout_s=settings.custom_tools_discovery_timeout_seconds,
                hard_quota_enabled=settings.hard_quota_enabled,
                group_policy_enabled=settings.group_policy_enabled,
            )
            max_servers = (
                settings.custom_tools_max_servers_per_user
                if settings.custom_tools_max_servers_per_user > 0
                else MAX_MCP_SERVERS_PER_USER
            )
            app.state.mcp_service = McpServerService(
                build_user_mcp_server_store(settings),
                connector=connector,
                secret_store=build_mcp_secret_store(settings),
                max_servers=max_servers,
            )
        else:
            app.state.mcp_service = None
        # The official plane has a separate connector from BYO MCP.
        if settings.official_mcp_enabled:
            toolbox_endpoint = settings.apps_toolbox_mcp_endpoint
            app.state.official_mcp_service = OfficialMcpService(
                load_official_mcp_catalog(settings.official_mcp_catalog_path),
                gateway_url=settings.official_mcp_gateway_url or "",
                subscription_key=settings.official_mcp_subscription_key or "",
                apps_toolbox_endpoint=toolbox_endpoint,
                connector=HttpxMcpConnector(
                    client=http if toolbox_endpoint else None,
                    apps_toolbox_endpoint=toolbox_endpoint,
                    managed_identity_token=gateway.apps_toolbox_token_provider() if toolbox_endpoint else None,
                    timeout_s=settings.official_mcp_discovery_timeout_seconds,
                    hard_quota_enabled=settings.hard_quota_enabled,
                    group_policy_enabled=settings.group_policy_enabled,
                ),
            )
        else:
            app.state.official_mcp_service = None
        # Per-user memory. Disabled by default -> NoopMemoryService, so
        # the chat path can call it unconditionally with no behavior change.
        app.state.memory = build_memory_service(
            settings, gateway=app.state.gateway, catalog=app.state.catalog
        )
        # Usage metering / cost ledger. Observational: records each
        # completed turn to a per-user ledger and emits structured cost telemetry.
        # Best-effort by construction (record_completion never raises), and shares
        # the session store's durability (Cosmos vs in-memory) via the factory.
        usage_repo = build_usage_repository(settings)
        # The gateway owns pricing and hard limits. Chat calls with an unknown
        # model price do not count toward soft dollar caps. Token limits are
        # separate and use reported usage.
        app.state.usage = UsageService(
            usage_repo,
            load_pricing().without_models(
                {
                    entry.id for entry in app.state.catalog.models
                    if any(option.sku == "gateway" for option in entry.options)
                }
            ),
            enabled=settings.usage_metering_enabled,
        )
        # Admin usage aggregation. Read-only org-level rollups over the same
        # ledger repo, behind require_admin. It shares the repo instance with the
        # metering service (which owns close()), so this service never closes it.
        app.state.admin_usage = AdminUsageService(usage_repo)
        app.state.activity = (
            CosmosActivityReader(settings.cosmos_endpoint, settings.cosmos_database, app.state.session_repo)
            if settings.activity_enabled and settings.session_store.value == "cosmos" and settings.cosmos_endpoint
            else LocalActivityReader(app.state.session_repo, app.state.document_library, usage_repo)
        )
        # Admin resource metrics. Best-effort Azure Monitor panels for
        # AI Search / Postgres / Cosmos / Container Apps. Degrades to "unavailable"
        # when resource ids / the SDK / Monitor data are absent, so it ships before
        # diagnostics/resource ids exist. The querier (and its credential) is built lazily on
        # first use and closed in finally.
        app.state.resource_metrics = ResourceMetricsService(settings)
        app.state.operations_metrics = OperationsMetricsService(settings)
        # Entitlement enforcement. Ships effectively unlimited: with
        # no per-user override and no global default cap, check() short-circuits
        # to allow with zero ledger IO. The store shares the session store's
        # durability; the usage service supplies rolling-window totals.
        app.state.entitlements = EntitlementService(
            build_entitlement_store(settings),
            app.state.usage,
            build_default_entitlement(settings),
            enabled=settings.entitlements_enabled,
            cache_ttl_seconds=settings.entitlement_cache_ttl_seconds,
        )
        from .video_jobs.profiles import video_catalog

        video_jobs = _build_video_jobs(settings, gateway)
        app.state.video_jobs = video_jobs
        app.state.policy = PolicyService(
            settings, catalog=app.state.catalog, entitlements=app.state.entitlements,
            video_catalog=video_catalog(app.state.catalog.residencyPolicy, video_jobs.issued),
            video_pilot=video_jobs.caller_may_submit,
            canary_guard_provider=lambda: getattr(app.state, "canary_dispatch_guard", None),
            evaluation_guard_provider=lambda: getattr(app.state, "evaluation_dispatch_guard", None),
            realtime_guard_provider=lambda: getattr(app.state, "realtime_canary_dispatch_guard", None),
        )
        video_jobs.policy = app.state.policy
        app.state.canary_policy_probe = app.state.policy.canary_probe
        app.state.evaluation_policy_probe = app.state.policy.evaluation_probe
        app.state.realtime_canary_policy_probe = app.state.policy.realtime_canary_probe
        app.state.publications = PublicationService(
            app.state, agents=app.state.agent_service.record_store,
            workflows=app.state.workflow_service.record_store,
        )
        app.state.agent_service.publications = app.state.publications
        app.state.workflow_service.publications = app.state.publications
        # No automatic seed, including locally. Outside the explicitly seeded local
        # fake the store exists only after the selected approved rollout validates;
        # a failed check refuses startup rather than falling back to soft admission.
        hard_quota_binding = await build_admission_binding(settings)
        app.state.hard_quota_binding = hard_quota_binding
        app.state.hard_quota = AdmissionController(
            entitlements=app.state.entitlements, catalog=app.state.catalog,
            pricing=app.state.usage.pricing, enabled=settings.hard_quota_enabled,
            store=hard_quota_binding.store if hard_quota_binding is not None else None,
            scope=hard_quota_binding.scope if hard_quota_binding is not None else None,
            policy=app.state.policy,
        )
        # Admin user directory. Captures the display name + email already on the
        # token into an admin-only Cosmos 'userDirectory' (keyed by the hashed
        # internal userId) so the admin panels can resolve that hash to a name.
        # PII lives only in the admin plane; capture is deduped + best-effort and
        # never blocks a request. Default-on; uses the in-memory repo when Cosmos
        # is not configured (dev). Closed in finally.
        app.state.user_directory = UserDirectoryService(
            build_user_directory_repository(settings),
            enabled=settings.user_directory_enabled and not settings.private_recovery_candidate,
        )
        # Document ingest pipeline. Built only when document
        # understanding is enabled (else None), so the upload endpoint refuses
        # and no blob/CU/pgvector IO is constructed by default — zero regression.
        # Owns its blob store + CU client + chunk store; closed in finally.
        app.state.document_ingestor = build_document_ingestor(
            settings,
            library=app.state.document_library,
            gateway=app.state.gateway,
            catalog=app.state.catalog,
            usage=app.state.usage,
            entitlements=app.state.entitlements,
        )
        # Recover only STALE ``analyzing`` rows left by a lost enrich task. A
        # fresh row may still belong to another healthy replica during rolling
        # deploy/scale-out, so the ingestor applies a conservative age lease and
        # preserves the user's raw upload. Best-effort, startup-only.
        if (
            app.state.document_ingestor is not None
            and not settings.private_recovery_candidate
            and not settings.chat_pilot_isolation_enabled
        ):
            try:
                await app.state.document_ingestor.recover_interrupted()
            except Exception:  # noqa: BLE001 - startup sweep must not block boot
                logger.warning("document recovery sweep failed", exc_info=True)
        # Document retrieval consumer. Reuses the ingestor's backing
        # IO so a document indexed by the producer is visible to chat retrieval.
        # None when document understanding is off (no library context, no
        # fetch_document tool) — zero regression by default.
        app.state.document_retrieval = build_document_retrieval(
            settings, ingestor=app.state.document_ingestor
        )
        # Document compute consumer: intent router + Code Interpreter
        # + "adjust & return" export. Layered on top of retrieval and reusing the
        # ingestor's IO. None when document compute is off (default), so the chat
        # hot path never classifies intent, advertises neither tool, and the
        # version-download endpoint refuses — zero regression by default. Owns the
        # Code Interpreter client; closed in finally.
        app.state.document_compute = build_document_compute(
            settings,
            ingestor=app.state.document_ingestor,
            retrieval=app.state.document_retrieval,
            entitlements=app.state.entitlements,
            metering=app.state.usage,
        )
        # Images and video jobs use separate stores backed by the same private
        # container. Signed avatar profiles require previews in a different
        # container on that account. Local tests can store images in memory.
        app.state.image_artifacts = ImageArtifactStore(build_image_blob_store(settings))
        # Custom photo avatars (default OFF). None while the flag is off, so every
        # route except /config answers 404 and no provider client, store or Blob
        # container is constructed.
        app.state.photo_avatars = build_photo_avatar_service(
            settings, entitlements=app.state.entitlements, usage=app.state.usage,
            policy=app.state.policy, apps_token_provider=apps_speech_token,
        )
        # Durable store for over-cap ``process_document`` results.
        # Same shared-instance rationale as images/video; reuses the document
        # library's blob account (document_blob_account_url) when configured, else
        # an in-memory store. The backing capability only runs when document
        # understanding is enabled, but the store is always built so the serve
        # endpoint can answer (404) regardless.
        app.state.document_artifacts = DocumentArtifactStore(
            build_document_artifact_blob_store(settings)
        )
        # Ephemeral retained-bytes store for inline composer attachments (default-OFF
        # inline code-interpreter feature). Always built so the cleanup paths
        # (document/session delete) can call it unconditionally; it reuses the
        # document blob account on a dedicated ephemeral container, else an
        # in-memory store. Retention into it only ever happens when the feature flag
        # is on (routers/documents.py), so when off NO bytes are ever written.
        app.state.inline_attachment_store = EphemeralAttachmentStore(
            build_inline_attachment_blob_store(settings),
            storage_id=inline_attachment_storage_id(settings),
            session_repo=app.state.session_repo,
        )
        # Inline-attachment analysis service (default-OFF). None when the flag is
        # off, so the chat hot path never advertises the analyze_attachment tool and
        # no Code Interpreter client is constructed — zero regression by default.
        # When on, reuses the ephemeral store + a Responses API CI client (owned;
        # closed in finally), the entitlement gate, and the usage meter.
        app.state.inline_attachment_analysis = build_inline_attachment_analysis(
            settings,
            store=app.state.inline_attachment_store,
            entitlements=app.state.entitlements,
            metering=app.state.usage,
        )
        # Web IQ search service (default-OFF). None when the flag is off, so the
        # chat hot path never advertises any web tool and no SDK client is
        # constructed — zero regression by default. When on, owns a lazily-built
        # WebIQAsyncClient (closed in finally), the entitlement gate, and the usage
        # meter.
        #
        # The health recorder is built UNCONDITIONALLY (even when the feature is
        # off) so the admin diagnostics endpoint always has something to report —
        # it makes otherwise-invisible auth/connection failures (e.g. an
        # un-entitled managed identity) visible to operators. It is process-local,
        # in-memory, and carries no user identity.
        app.state.web_search_health = WebSearchHealth()
        app.state.web_search = build_web_search_service(
            settings,
            entitlements=app.state.entitlements,
            metering=app.state.usage,
            health=app.state.web_search_health,
        )
        # Rolling summarization. Always built; ``enabled`` mirrors
        # the DEFAULT-OFF ``auto_summarization_enabled`` flag, so the chat router
        # can consult it unconditionally. When off, the automatic fold path is
        # never taken and the turn is byte-for-byte unchanged; the manual
        # ``/summarize`` command still works regardless.
        app.state.summarizer = build_summarization_service(settings)
        app.state.workflow_automation = build_workflow_automation(app.state)
        await check_workflow_automation_ready(app.state)
        # Durable workflow execution. Built ONLY when enabled, so a default
        # deployment constructs no gRPC channel and starts no worker thread.
        # A start failure must not take the app down: every other surface still
        # works, and the run endpoint refuses `durable: true` with a clear 422
        # rather than accepting work nothing will execute. The recorded reason
        # (disabled / isolated / start_failed; None once started) lets that 422
        # say why instead of always blaming the flag.
        app.state.durable_workflows = None
        if settings.private_recovery_candidate or settings.chat_pilot_isolation_enabled:
            app.state.durable_workflows_unavailable_reason = "isolated"
        elif not settings.durable_workflows_enabled:
            app.state.durable_workflows_unavailable_reason = "disabled"
        else:
            from .workflows.durable import DurableWorkflowService

            durable = DurableWorkflowService(
                endpoint=settings.durable_task_endpoint or "",
                task_hub=settings.durable_task_hub_name or "",
                app_state=app.state,
                timeout_seconds=settings.durable_workflow_timeout_seconds,
            )
            try:
                await durable.start()
                app.state.durable_workflows = durable
                app.state.durable_workflows_unavailable_reason = None
            except Exception:  # noqa: BLE001 - never fail startup over it
                app.state.durable_workflows_unavailable_reason = "start_failed"
                logger.exception(
                    "durable workflows failed to start; durable runs will be "
                    "refused until the next restart"
                )
        # Surface store init problems (auth/network/DDL) loudly at startup, but
        # never fail startup over them: the store retries lazily on first use.
        if not settings.chat_pilot_isolation_enabled:
            try:
                await asyncio.wait_for(
                    app.state.memory.warmup(), timeout=_MEMORY_WARMUP_TIMEOUT_S
                )
            except Exception:  # noqa: BLE001 - warmup is best-effort/diagnostic
                logger.warning("memory warmup failed; will initialize lazily", exc_info=True)
        try:
            yield
        finally:
            # Stop background consumers before their shared stores and gateway:
            # workflow activities and cancelled enrichment still persist receipts
            # and usage. Each cleanup remains independent and best-effort.
            for attribute, method, label in (
                ("durable_workflows", "stop", "durable workflows"),
                ("document_ingestor", "close", "document ingestor"),
                ("inline_attachment_analysis", "close", "inline attachment analysis"),
                ("document_compute", "close", "document compute"),
                ("web_search", "close", "web search service"),
                ("memory", "close", "memory"),
                ("entitlements", "close", "entitlement store"),
                ("user_directory", "close", "user directory"),
                ("agent_service", "close", "agent service"),
                ("workflow_service", "close", "workflow service"),
                ("mcp_service", "close", "mcp service"),
                ("official_mcp_service", "close", "official mcp service"),
                ("resource_metrics", "close", "resource metrics"),
                ("operations_metrics", "close", "operations metrics"),
                ("usage", "close", "usage service"),
                ("activity", "close", "activity reader"),
                ("hard_quota_binding", "close", "hard quota coordination"),
                ("session_repo", "close", "session repo"),
                ("document_library", "close", "document library"),
                ("gateway", "close", "model gateway"),
                ("image_artifacts", "close", "image artifact store"),
                ("video_jobs", "close", "video job store"),
                ("photo_avatars", "close", "photo avatar service"),
                ("document_artifacts", "close", "document artifact store"),
                ("inline_attachment_store", "close", "inline attachment store"),
            ):
                resource = getattr(app.state, attribute, None)
                close = getattr(resource, method, None)
                if close is None:
                    continue
                try:
                    await close()
                except Exception:  # noqa: BLE001 - a failed close must not skip siblings
                    logger.warning("%s %s failed", label, method, exc_info=True)
            try:
                await http.aclose()
            except Exception:  # noqa: BLE001
                logger.warning("shared httpx client close failed", exc_info=True)

    openapi_enabled = (
        settings.openapi_enabled
        if settings.openapi_enabled is not None
        else settings.env is not Environment.prod
    )
    app = FastAPI(
        title="AI4IA API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if openapi_enabled else None,
        redoc_url="/redoc" if openapi_enabled else None,
        openapi_url="/openapi.json" if openapi_enabled else None,
        telemetry=FASTAPI_NATIVE_TELEMETRY,
    )
    register_error_handlers(app)

    @app.exception_handler(ComposerConflict)
    async def _composer_conflict(_request: Request, exc: ComposerConflict):
        return error_response(status_code=409, code=exc.code, detail=exc.code)

    if settings.private_recovery_candidate:
        from .private_recovery import PrivateRecoveryCandidate

        app.add_middleware(PrivateRecoveryCandidate)
    if settings.chat_pilot_isolation_enabled:
        app.add_middleware(IsolatedChatPilot)
    # Revision and label hosts reach a staged 0% proof revision past the traffic
    # weights; only health and the owner's proof routes are served there.
    app.add_middleware(RevisionHostGuard)
    @app.exception_handler(PublicationError)
    async def _publication_refused(_request: Request, exc: PublicationError):
        return error_response(status_code=exc.code, detail=exc.reason, code=exc.reason)

    @app.exception_handler(AutomationError)
    async def _automation_refused(_request: Request, exc: AutomationError):
        return error_response(status_code=exc.status, detail=exc.detail, code=exc.code)

    @app.exception_handler(PhotoAvatarError)
    async def _photo_avatar_refused(_request: Request, exc: PhotoAvatarError):
        return error_response(
            status_code=exc.status, detail=exc.detail, code=exc.code,
            headers=(
                {"Retry-After": str(exc.retry_after)} if exc.retry_after is not None else None
            ),
            **({"reason": exc.reason} if exc.reason is not None else {}),
        )

    @app.exception_handler(PolicyError)
    async def _policy_refused(_request: Request, exc: PolicyError):
        return error_response(
            status_code=exc.status_code, detail=str(exc), code=exc.decision.reason,
            headers=(
                {"Retry-After": str(exc.decision.retry_after_seconds)}
                if exc.decision.retry_after_seconds is not None else None
            ),
        )

    @app.exception_handler(QuotaError)
    async def _quota_refused(_request: Request, exc: QuotaError):
        return error_response(
            status_code=exc.code, detail=str(exc), code="hard_quota_refused",
            headers={"Retry-After": "60"} if exc.code == 429 else None,
        )

    @app.middleware("http")
    async def correlation_middleware(request: Request, call_next):
        incoming = request.headers.get(_CORRELATION_HEADER) or new_correlation_id()
        set_correlation_id(incoming)
        # Tag the active App Insights request span so traces line up with the
        # correlation id used in stdout/Log Analytics. No-op when telemetry off.
        annotate_current_span(incoming)
        if settings.apps_gateway_enabled:
            with capture_gateway_response_metadata() as metadata:
                response = await call_next(request)
                response.headers.update(metadata.response_headers())
        else:
            response = await call_next(request)
        response.headers[_CORRELATION_HEADER] = get_correlation_id()
        return response

    @app.exception_handler(SessionNotFoundError)
    async def _session_not_found(_request: Request, _exc: SessionNotFoundError):
        return error_response(
            status_code=status.HTTP_404_NOT_FOUND, detail="Session not found"
        )

    def _conversation_store_refused(request: Request, category: str, reason: str) -> None:
        # Fixed vocabulary only: the route template (never ids), a category and
        # a source-constant reason. No exception text from Azure or user data.
        route = getattr(request.scope.get("route"), "path", None) or "unmatched"
        reason = reason if _STORE_REASON.fullmatch(reason) else "unlisted"
        logger.warning(
            "Conversation store refused request -> 503 (category=%s reason=%s route=%s %s)",
            category, reason, request.method, route,
        )
        emit_custom_event("conversation_store_refusal", {
            "category": category, "reason": reason, "route": route, "method": request.method,
        })

    @app.exception_handler(ConversationBusyError)
    async def _conversation_busy(request: Request, exc: ConversationBusyError):
        _conversation_store_refused(request, "busy", exc.guard)
        return error_response(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "This conversation is busy with another change. Wait a moment, then "
                "refresh it before trying again."
            ),
            code="conversation_busy",
            headers={"Retry-After": "1"},
        )

    @app.exception_handler(DeletionIntegrityError)
    async def _conversation_integrity(request: Request, exc: Exception):
        _conversation_store_refused(request, "integrity", str(exc))
        return error_response(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "This conversation's stored records failed a consistency check, so it "
                "was not used or changed by this request."
            ),
            code="conversation_integrity",
        )

    @app.exception_handler(DeletionUnavailableError)
    async def _deletion_unavailable(request: Request, exc: Exception):
        _conversation_store_refused(request, "unavailable", str(exc))
        return error_response(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Conversation deletion state is unavailable; retry without assuming cleanup.",
            code="deletion_unavailable",
        )

    @app.exception_handler(DeletionMigrationRequiredError)
    async def _deletion_migration_required(_request: Request, _exc: Exception):
        return error_response(
            status_code=status.HTTP_409_CONFLICT,
            detail="This conversation requires an approved deletion migration; no cleanup was started.",
            code="migration_required",
        )

    @app.exception_handler(DeletionDisabledError)
    async def _deletion_disabled(_request: Request, _exc: Exception):
        return error_response(
            status_code=status.HTTP_409_CONFLICT,
            detail="Resumable deletion is disabled. Retained deletion safeguards remain active.",
            code="deletion_disabled",
        )

    @app.exception_handler(InitializationCursorError)
    async def _initialization_cursor_invalid(_request: Request, _exc: Exception):
        return error_response(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid incomplete-creation page cursor; refresh the list.",
            code="initialization_cursor_invalid",
        )

    @app.exception_handler(IdentityProviderUnavailableError)
    async def _identity_provider_unavailable(_request: Request, exc: Exception):
        # The token was never judged, so this is an outage (503), not a 401.
        cause = exc.__cause__ or exc
        logger.warning("Identity provider keys unavailable -> 503 (%s)", type(cause).__name__)
        return error_response(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The identity provider is temporarily unavailable. Retry shortly.",
            code="identity_provider_unavailable",
            headers={"Retry-After": "30"},
        )

    # Map unhandled Azure data-plane failures (Cosmos/Blob connectivity, throttling,
    # 5xx, or managed-identity token-acquisition errors) to 503 instead of a raw 500.
    # Repos translate expected not-found codes before they reach here, so anything that
    # bubbles is a genuine availability problem. With this, a managed-store outage (e.g.
    # the Cosmos public-network drift from a tenant policy remediation) degrades
    # gracefully: the static model catalog + chat stay usable and the web client
    # (Promise.allSettled) shows a scoped "temporarily unavailable" notice rather than
    # blanking the whole app. Imported defensively so the app still builds where the
    # Azure SDKs are absent (the repos themselves import azure lazily for the same reason).
    try:
        from azure.core.exceptions import AzureError, HttpResponseError
    except Exception:  # noqa: BLE001 - azure-core is a hard dep in the deployed image
        AzureError = HttpResponseError = None

    if AzureError is not None:

        # Data-plane 4xx codes that signal an operational/availability problem rather
        # than a malformed-request (code) bug, so they degrade to 503 rather than 500:
        #   401 token/identity not yet propagated, 403 firewall/network/RBAC drift
        #   (e.g. the documented Cosmos publicNetworkAccess flip to Disabled by a tenant
        #   policy remediation), 408 request timeout, 429 throttling.
        _TRANSIENT_DATA_PLANE_CODES = frozenset({401, 403, 408, 429})

        @app.exception_handler(AzureError)
        async def _azure_unavailable(_request: Request, exc: Exception):
            # Preserve 500 semantics for an unexpected non-transient 4xx (a client/code
            # bug); treat connectivity, auth, firewall, throttling and 5xx as transient.
            status_code = getattr(exc, "status_code", None)
            if (
                HttpResponseError is not None
                and isinstance(exc, HttpResponseError)
                and isinstance(status_code, int)
                and 400 <= status_code < 500
                and status_code not in _TRANSIENT_DATA_PLANE_CODES
            ):
                logger.exception("Unexpected Azure client error")
                return error_response(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Internal server error",
                )
            logger.warning("Azure data-plane unavailable -> 503 (%s)", type(exc).__name__)
            return error_response(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Service temporarily unavailable",
            )

    app.include_router(health_router.router)
    app.include_router(catalog_router.router)
    app.include_router(canary_router.router)
    app.include_router(agents_router.router)
    app.include_router(attachments_router.router)
    app.include_router(mcp_servers_router.router)
    app.include_router(memories_router.router)
    app.include_router(official_mcp_servers_router.router)
    app.include_router(workflows_router.router)
    app.include_router(workflow_automation_router.router)
    app.include_router(sessions_router.router)
    app.include_router(tools_router.router)
    app.include_router(chat_router.router)
    app.include_router(compare_router.router)
    app.include_router(client_events_router.router)
    app.include_router(documents_router.router)
    app.include_router(decisions_router.router)
    app.include_router(images_router.router)
    app.include_router(video_jobs_router.router)
    app.include_router(inspector_router.router)
    app.include_router(photo_avatars_router.router)
    app.include_router(docprocessing_router.router)
    app.include_router(library_router.router)
    app.include_router(voice_router.router)
    app.include_router(realtime_router.router)
    app.include_router(usage_router.router)
    app.include_router(activity_router.router)
    app.include_router(entitlements_router.self_router)
    app.include_router(entitlements_router.admin_router)
    app.include_router(publications_router.router)
    app.include_router(policy_router.router)
    app.include_router(admin_usage_router.whoami_router)
    app.include_router(admin_usage_router.router)
    from .request_telemetry import instrument_app

    if settings.gateway_tracing_enabled and settings.applicationinsights_connection_string:
        from .gateway_tracing import TraceSummaryMiddleware

        enable_gateway_tracing()
        app.add_middleware(TraceSummaryMiddleware)
    instrument_app(app, settings.applicationinsights_connection_string)
    return app


app = create_app()
