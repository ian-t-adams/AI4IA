#!/usr/bin/env python3
"""Generate the shared-proxy model coverage inventory.

Writes ``docs/shared-proxy-coverage.json`` from the authoritative generated
runtime catalog (``app/api/src/ai4ia_api/data/model_catalog.json``) plus the
reviewed route classification below. Every catalog model and deployment appears
exactly once. Callsites are anchored by an exact source substring; the recorded
line number is informational and refreshed on regeneration.

This is an inventory, not authority: it never enables a model, route or
deployment, and every claim carries one evidence label (source, offline,
deployed, live). ``--check`` fails when the committed file differs from a fresh
generation, ignoring only callsite line numbers.

Usage:
    python scripts/gen-shared-proxy-coverage.py
    python scripts/gen-shared-proxy-coverage.py --check
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "app/api/src/ai4ia_api/data/model_catalog.json"
OUTPUT = ROOT / "docs/shared-proxy-coverage.json"
API = "app/api/src/ai4ia_api/"

MAIN_COMMIT = "5bb9a313adf1011a30d714e81de8addef1d76e07"
C3_COMMIT = "d6f03ff265deed38af6fe48b8b1b13422737f3c4"
C3_REVISION = "--c3-d6f03ff-82642864"

STATUSES = (
    "compatible-existing-proxy",
    "app-gap",
    "qualification-required",
    "proxy-feature-request",
    "held",
    "no-app-caller",
    "out-of-scope-non-model",
)
STATUS_MEANINGS = {
    "compatible-existing-proxy": "stateless chat/Responses the shared contract and existing proxy already carry",
    "app-gap": "AI4IA source change needed to select shared (fixable offline in AI4IA)",
    "qualification-required": "existing proxy carries the HTTP operation; needs a c2 contract/APIM "
                              "operation mapping plus offline and live evidence; not a proxy-source claim",
    "proxy-feature-request": "needs new SimpleL7Proxy source",
    "held": "runtime or policy hold (retired or held alias)",
    "no-app-caller": "provisioned, but no application consumer exists to move",
    "out-of-scope-non-model": "non-model control/data plane",
}
PR716_HEAD = "ee43543e009cbf56be4ffc060856a023ea043646"
# #716 head previously inspected; its delta to PR716_HEAD touches only the C3 cutover
# script, its test and runbook, so no pendingScope mapping changed.
PR716_PREVIOUS_HEAD = "07056807ab2b4d139fd82c13883b525f07f028d3"
PR716 = "source: #716 (unmerged); offline: #716 tests; deployed/live: none"
# Callsites #716 would make shared-eligible through shared_gateway_options_for, each only
# when its AI4IA_SHARED_GATEWAY_SCOPES entry is listed (empty by default).
PR716_SCOPES = {
    "chat-fallback": "tool_loop",
    "agent-loop": "tool_loop",
    "agent-stream": "tool_loop",
    "summarization": "summarization",
    "memory-planner": "memory_planner",
    "document-processing": "document_processing",
    "embedder": "embeddings",
}
PR716_SITES = set(PR716_SCOPES)
# #718 is stacked on #716's branch and, at PR718_HEAD, contains #716 at PR716_HEAD; its own delta adds
# default-off provider-native shared routes on the 2.2.0 lane contract only.
PR718_HEAD = "43db3ecefa5900ba6e36113577023814c293b064"
# Earlier inspected #718 head; its delta to PR718_HEAD changes error handling and OCR
# accounting only, not a scope name or scope-to-callsite mapping.
PR718_PREVIOUS_HEAD = "5e62dfddb25eda890d73305be7e8455e8aea8501"
PR718 = "source: #718 (unmerged); offline: targeted #718 review; deployed/live: none"
# Callsites #718 would make shared-eligible, each only with its listed scope(s) and a
# listed deployment whose manifest declares the provider operation (deployment-name key).
PR718_SCOPES = {
    "image-generate": "images",
    "ocr": "document_ocr",
    "decision": "decision",
    "tts": "speech",
    "chat-final": "mai_chat (non-streaming MAI only)",
    "chat-shared-select": "mai_chat (non-streaming MAI only)",
    "chat-fallback": "tool_loop + mai_chat (non-streaming MAI only)",
    "agent-loop": "tool_loop + mai_chat (non-streaming MAI only)",
}
PR718_SITES = set(PR718_SCOPES)
# Per (category, api): the provider-native operation #718 would carry over the shared
# lane, its scope, and what it leaves on the legacy path. Status is unchanged: pending.
PR718_OPERATIONS: dict[tuple[str, str], tuple[str, str, str]] = {
    ("image", "chat"): (
        "POST /deployments/{deployment}/images/generations", "images",
        "images/edits (multipart) stays legacy-only in #718 (#719 adds it)",
    ),
    ("image", "mai"): ("POST /deployments/{deployment}/images/generations", "images", ""),
    ("image", "bfl"): ("POST /deployments/{deployment}/images/generations", "images", ""),
    ("document-ocr", "mistral_ocr"): ("POST /deployments/{deployment}/document/ocr", "document_ocr", ""),
    ("decision", "decision"): ("POST /deployments/{deployment}/systemone", "decision", ""),
    ("tts", "chat"): (
        "POST /deployments/{deployment}/audio/speech", "speech",
        "binary audio passed through byte-for-byte",
    ),
    ("reasoning", "mai"): (
        "POST /deployments/{deployment}/chat/completions", "mai_chat",
        "non-streaming only; streaming MAI (including tool-loop streams) stays legacy",
    ),
}
# #719 is stacked on #718's branch and, at PR719_HEAD, contains #718 at PR718_HEAD; its own
# delta adds default-off multipart shared routes on the same 2.2.0 lane contract.
PR719_HEAD = "04f7254c76b319e1909ba0267624d0a71bc2fe26"
PR719 = "source: #719 (unmerged); offline: targeted #719 review; deployed/live: none"
PR719_SCOPES = {"image-edit": "image_edits", "stt": "transcription"}
PR719_SITES = set(PR719_SCOPES)
# Image edits apply only to Azure OpenAI image rows that declare imageEditing; the
# generation route stays #718's. Multipart bodies are forwarded unparsed.
PR719_OPERATIONS: dict[tuple[str, str], tuple[str, str, str]] = {
    ("image", "chat"): (
        "POST /deployments/{deployment}/images/edits", "image_edits",
        "multipart forwarded unparsed; only rows with imageEditing; generation stays #718's 'images' scope",
    ),
    ("transcription", "chat"): (
        "POST /deployments/{deployment}/audio/transcriptions", "transcription",
        "multipart forwarded unparsed",
    ),
}
EVIDENCE_LABELS = ("source", "offline", "deployed", "live")

ROUTES = {
    "legacy-proxy": (
        "Factory base URL (model_gateway_url): legacy SimpleL7Proxy "
        "ca-proxy-slurmfactory -> AI4IA APIM -> Foundry"
    ),
    "dedicated-c3-proxy": (
        "C3 shared-gateway selector: dedicated ca-ai4ia-prod-s7p "
        "/ai4ia-prod/v1 -> APIM /ai4ia-prod -> Foundry"
    ),
    "relay-apim-websocket": "FastAPI WebSocket relay -> AI4IA APIM -> Foundry/Speech",
    "apim-code-interpreter": "FastAPI -> Code Interpreter APIM API -> Foundry",
    "legacy-proxy-external-claude": (
        "legacy SimpleL7Proxy -> AI4IA APIM -> external Claude target (FDPO tenant)"
    ),
    "direct-control-plane": "Direct non-model control/data plane (no proxy)",
    "remote-mcp": "Configured remote MCP endpoint (downstream egress unknown)",
    "none": "No application callsite",
}
SHARED = "shared /ai4ia-prod/v1 on ca-pegw-eus2-s7p"

# Callsites: id -> (path under app/api/src/ai4ia_api, exact anchor substring, description)
CALLSITES: dict[str, tuple[str, str, str]] = {
    "chat-final": (
        "routers/chat.py", "result = await model_evidence.observe(gateway.complete(",
        "Ordinary chat final dispatch (shared-eligible for chat/responses)",
    ),
    "chat-shared-select": (
        "routers/chat.py", '"shared_gateway_eligible": api in {"chat", "responses"},',
        "Ordinary chat shared-gateway eligibility",
    ),
    "chat-fallback": (
        "routers/chat.py", "res = await fallback_evidence.observe(gateway.complete(",
        "Plain-continuation fallback (legacy only)",
    ),
    "agent-loop": (
        "agents/runtime.py", "result = await evidence.observe(gateway.complete(**complete_kwargs))",
        "Agent/tool loop non-streaming call (also durable workflows)",
    ),
    "agent-stream": (
        "agents/streaming.py", "async for chunk in gateway.stream(**stream_kwargs):",
        "Agent/tool loop streaming call",
    ),
    "workflow-runner": (
        "workflows/runner.py", "run = await run_with_publication(publication, run_agent_turn(",
        "Durable/automation workflow step (runs the agent loop)",
    ),
    "summarization": (
        "agents/summarization.py", "result = await gateway.complete(",
        "Conversation summarization helper",
    ),
    "summarize-command": (
        "agents/command_service.py", "result = await summarizer.summarize_now(",
        "/summarize command entry point",
    ),
    "memory-planner": (
        "memory/planner.py", "result = await self._gateway.complete(",
        "Automatic memory planner",
    ),
    "document-processing": (
        "docprocessing/service.py", "result = await self._gateway.complete(",
        "Document processing completion",
    ),
    "embedder": (
        "memory/embedder.py", "return await self._gateway.embed(",
        "GatewayEmbedder (memory and library)",
    ),
    "memory-embedder": (
        "memory/factory.py", "embedder = GatewayEmbedder(gateway, deployment.deploymentName)",
        "Automatic memory embeddings",
    ),
    "library-embedder": (
        "library/ingest_factory.py", "embedder = GatewayEmbedder(gateway, deployment.deploymentName)",
        "Document library ingestion embeddings",
    ),
    "library-embed-call": (
        "library/ingest.py", "vectors = await self._embedder.embed(",
        "Library chunk embedding (background enrichment)",
    ),
    "image-generate": (
        "images/service.py", "result = await self._gateway.generate_image(",
        "Image generation",
    ),
    "image-edit": (
        "images/editing.py", "result = await self._gateway.edit_image(",
        "Image editing (multipart, forwarded unparsed)",
    ),
    "ocr": (
        "library/mistral_document.py", "raw = await self._gateway.analyze_document(",
        "Mistral document OCR",
    ),
    "tts": ("routers/voice.py", "audio = await gateway.synthesize_speech(", "REST text-to-speech"),
    "stt": ("routers/voice.py", "result = await gateway.transcribe(", "REST transcription (multipart)"),
    "decision": (
        "routers/decisions.py", "request.app.state.gateway.decide(",
        "Decision playground native systemone POST",
    ),
    "claude-adapter": (
        "gateway/client.py",
        'if api == "chat" and is_anthropic_messages_deployment(deployment)',
        "Anthropic Messages adapter selection (chat/agent callers)",
    ),
    "realtime-ws": (
        "routers/realtime.py", "async with session.ws_connect(url, headers=headers) as ws:",
        "Realtime / Voice Live WebSocket relay",
    ),
    "photo-avatar": (
        "photo_avatars/provider.py", "base = httpx.URL(settings.model_gateway_url)",
        "Photo avatar create/preview (proxy -> photo-avatar APIM API)",
    ),
    "content-understanding": (
        "content_understanding/client.py", "response = await client.post(url, headers=headers, content=data)",
        "Content Understanding (direct control/data plane)",
    ),
    "code-interpreter": (
        "code_interpreter/client.py", "response = await client.post(url, **kwargs)",
        "Code Interpreter Files + stateful sandbox (APIM exception)",
    ),
    "mcp-handler": (
        "agents/mcp_execution.py", "async def handler(args: dict, ctx: ToolContext) -> dict:",
        "Remote MCP tool execution",
    ),
}

CHAT_SITES = [
    "chat-final", "chat-shared-select", "chat-fallback", "agent-loop", "agent-stream",
    "workflow-runner", "summarization", "summarize-command", "memory-planner",
    "document-processing",
]

TOOL_LOOP_NOTE = (
    "on main, agent/tool loops, durable workflows, the plain-continuation fallback, "
    "summarization, the memory planner and document processing always use the legacy "
    "proxy; only the chat router final dispatch may select shared"
)
PR716_NOTE = (
    "#716 would let tool loops, the post-tool fallback, summarization, the memory planner "
    "and document processing select shared for listed deployments via "
    "shared_gateway_options_for, each only when its API-only AI4IA_SHARED_GATEWAY_SCOPES "
    "entry is set (empty by default; startup refuses unknown scopes or scopes with the "
    "selector off). " + PR716
)
OPTION_C_BLOCKER = (
    "c2 APIM mapping for this deployment (an existing native mapping may suffice; a new "
    "Option C plain/-dz deployment only where c2 confirms no mapping exists, as a separately "
    "evidenced decision)"
)

# Classification by (category, api). Values: operation, protocol, sites, current route,
# candidate route, status, evidence notes, blocker.
Rule = dict[str, Any]


def _rule(**kwargs: Any) -> Rule:
    return kwargs


CHAT_COMPAT = _rule(
    operation="chat/completions",
    protocol="HTTPS JSON + SSE",
    sites=CHAT_SITES,
    current="legacy-proxy",
    candidate=SHARED,
    status="compatible-existing-proxy",
    evidence=[
        ("source", "api=chat is shared-eligible in the chat router and the shared contract path allowlist"),
        ("source", TOOL_LOOP_NOTE),
        ("offline", "chat-router shared routing covered by test_shared_gateway_staging"),
        ("source", PR716_NOTE),
    ],
    blocker=OPTION_C_BLOCKER + "; per-route widening review; tool loops/background helpers "
            "stay legacy on main (see #716)",
)
RESPONSES_COMPAT = dict(
    CHAT_COMPAT,
    operation="responses (store=false, stateless)",
    evidence=[
        ("source", "api=responses is shared-eligible only with store=false and no stateful fields"),
        ("source", TOOL_LOOP_NOTE),
        ("offline", "chat-router shared routing covered by test_shared_gateway_staging"),
        ("source", PR716_NOTE),
    ],
)


def _gap(operation: str, protocol: str, sites: list[str], why: str, *, current: str = "legacy-proxy") -> Rule:
    return _rule(
        operation=operation,
        protocol=protocol,
        sites=sites,
        current=current,
        candidate=SHARED,
        status="app-gap",
        evidence=[
            ("source", why),
            ("source", "the shared contract allows only /chat/completions and /responses "
                       "(shared_gateway_contract.py _PATHS); the gateway client forwards this "
                       "operation only through the legacy factory base URL"),
        ],
        blocker="needs an owner-manifest contract path addition and APIM operation from c2, "
                "then an AI4IA adapter change; the existing proxy already carries this HTTP "
                "operation on the legacy path",
    )


def _qualify(operation: str, protocol: str, sites: list[str], why: str, extra: str = "") -> Rule:
    evidence = [
        ("source", why),
        ("source", "the existing proxy already carries this HTTP operation on the legacy path; "
                   "the shared contract allows only /chat/completions and /responses "
                   "(shared_gateway_contract.py _PATHS)"),
    ]
    if extra:
        evidence.append(("offline", extra))
    return _rule(
        operation=operation,
        protocol=protocol,
        sites=sites,
        current="legacy-proxy",
        candidate=SHARED,
        status="qualification-required",
        evidence=evidence,
        blocker="qualification: c2 contract path + APIM operation mapping plus offline and live "
                "evidence, then an AI4IA adapter change; no proxy-source claim",
    )


MULTIPART_NOTE = (
    "coordinator-reported local frozen-worker check: multipart bodies are preserved, but the "
    "worker adds '; charset=utf-8' when Content-Type is absent; provider tolerance is unverified "
    "(not live qualification)"
)

RULES: dict[tuple[str, str], Rule] = {
    ("chat", "chat"): CHAT_COMPAT,
    ("chat", "responses"): RESPONSES_COMPAT,
    ("chat-fast", "chat"): CHAT_COMPAT,
    ("reasoning", "chat"): CHAT_COMPAT,
    ("reasoning", "responses"): RESPONSES_COMPAT,
    ("reasoning-oss", "chat"): CHAT_COMPAT,
    ("router", "chat"): CHAT_COMPAT,
    ("research", "chat"): dict(
        CHAT_COMPAT,
        blocker="long-running research latency through the shared proxy is unverified; "
                "single westus deployment; " + OPTION_C_BLOCKER,
    ),
    ("reasoning", "mai"): _gap(
        "MAI chat (provider path /mai/v1)", "HTTPS JSON + SSE", CHAT_SITES,
        "api=mai is not chat/responses, so shared_gateway_eligible is false",
    ),
    ("reasoning", "anthropic"): _rule(
        operation="Anthropic Messages",
        protocol="HTTPS JSON + SSE (Messages adapter)",
        sites=["claude-adapter", *CHAT_SITES],
        current="legacy-proxy-external-claude",
        candidate=SHARED,
        status="app-gap",
        evidence=[
            ("source", "default-off AI4IA_CLAUDE_ENABLED; deploymentTarget external-claude"),
            ("source", "Anthropic deployments are not shared-eligible; the shared contract has no Messages path"),
        ],
        blocker="needs c2 contract/APIM Messages route to the external target and a reviewed "
                "cross-tenant auth design; no FDPO change is authorized here",
    ),
    ("image", "chat"): _qualify(
        "images/generations + images/edits", "HTTPS JSON; multipart edits",
        ["image-generate", "image-edit"], "image operations are legacy-only gateway methods",
        MULTIPART_NOTE,
    ),
    ("image", "mai"): _qualify(
        "MAI images/generations", "HTTPS JSON", ["image-generate"],
        "MAI image provider route is legacy-only",
    ),
    ("image", "bfl"): _qualify(
        "BFL image generation", "HTTPS JSON", ["image-generate"],
        "BFL provider route is legacy-only",
    ),
    ("document-ocr", "mistral_ocr"): _qualify(
        "Mistral OCR", "HTTPS JSON", ["ocr"], "analyze_document is a legacy-only gateway method",
    ),
    ("embedding", "chat"): dict(
        _gap(
            "embeddings", "HTTPS JSON",
            ["embedder", "memory-embedder", "library-embedder", "library-embed-call"],
            "embed is a legacy-only gateway method on main (memory and library background ingestion)",
        ),
        evidence=[
            ("source", "embed is a legacy-only gateway method on main (memory and library "
                       "background ingestion)"),
            ("source", "#716 routes embeddings shared only for listed deployments with the "
                       "'embeddings' scope set and /embeddings on the owner manifest and model "
                       "key; otherwise legacy. " + PR716),
        ],
    ),
    ("transcription", "chat"): _qualify(
        "audio/transcriptions", "HTTPS multipart", ["stt"],
        "transcribe is a legacy-only gateway method", MULTIPART_NOTE,
    ),
    ("tts", "chat"): _qualify(
        "audio/speech", "HTTPS JSON -> binary audio", ["tts"],
        "synthesize_speech is a legacy-only gateway method",
    ),
    ("decision", "decision"): _qualify(
        "Decision POST /deployments/{d}/systemone (no api-version)",
        "HTTPS JSON, one non-SSE POST <=64 KiB, single attempt", ["decision"],
        "decide is a legacy-only gateway method; one backend attempt, no proxy requeue; needs a "
        "c2 contract/APIM operation mapping for systemone",
        "coordinator-reported local frozen-worker transport check passed; not live qualification",
    ),
    ("realtime", "chat"): _rule(
        operation="realtime / Voice Live",
        protocol="WebSocket",
        sites=["realtime-ws"],
        current="relay-apim-websocket",
        candidate="exception: stays on FastAPI relay -> APIM",
        status="proxy-feature-request",
        evidence=[
            ("source", "SimpleL7Proxy has no WebSocket support (AGENTS.md rule 1 exception)"),
        ],
        blocker="feature request FR-1 (WebSocket relay)",
    ),
    ("audio", "chat"): _rule(
        operation="chat/completions audio modality",
        protocol="HTTPS JSON",
        sites=[],
        current="none",
        candidate="none until a consumer exists",
        status="no-app-caller",
        evidence=[
            ("source", "category audio is outside CONVERSATIONAL_CATEGORIES and excluded from "
                       "the REST voice endpoints (routers/voice.py); no application callsite"),
        ],
        blocker="provisioned only; no consumer to move",
    ),
}

HELD_REASONS = {
    "gpt-realtime-2": "runtimeEnabled=false: subscription inference deprecation 2026-10-31; "
                      "refused explicitly, never aliased (AGENTS.md staged GA realtime)",
}
GA_ONLY_NOTE = "requiredRealtimeProtocol=ga: unlisted and refused while AI4IA_REALTIME_PROTOCOL=preview"

HELD_ALIASES = [
    {
        "alias": "gpt-realtime-2",
        "reason": HELD_REASONS["gpt-realtime-2"],
        "evidence": "source",
    },
    {
        "alias": "sora (video generation)",
        "reason": "video generation and clip playback are retired; stored video attachments "
                  "render inert and no route exists (AGENTS.md runtime media gates)",
        "evidence": "source",
    },
    {
        "alias": "wave 2 / GPT-6.2 families",
        "reason": "held model families; not in the catalog and not enabled by this inventory",
        "evidence": "source",
    },
]

TRANSPORTS = [
    {
        "transport": "Realtime / Voice Live WebSocket (preview and staged GA)",
        "route": "relay-apim-websocket",
        "status": "proxy-feature-request",
        "note": "FR-1; the shared proxy cannot upgrade WebSockets",
        "sites": ["realtime-ws"],
    },
    {
        "transport": "Speech Voice Live managed models (incl. photo-avatar live video)",
        "route": "relay-apim-websocket",
        "status": "proxy-feature-request",
        "note": "FR-1; avatar video rides the same WebSocket; Speech managed models are not catalog deployments",
        "sites": ["realtime-ws"],
    },
    {
        "transport": "Photo avatar create/preview REST",
        "route": "legacy-proxy",
        "status": "qualification-required",
        "note": "proxy -> exact photo-avatar APIM API; needs a c2 contract path, APIM operation and evidence",
        "sites": ["photo-avatar"],
    },
    {
        "transport": "Code Interpreter Files + stateful sandbox",
        "route": "apim-code-interpreter",
        "status": "qualification-required",
        "note": "AGENTS.md rule 1 APIM exception; stateful Files/sandbox calls are outside the "
                "stateless shared contract; open question OQ-1",
        "sites": ["code-interpreter"],
    },
]

NON_MODEL_SERVICES = [
    {"service": "Content Understanding", "route": "direct-control-plane", "sites": ["content-understanding"],
     "note": "analysis control plane; its internal model use is provider-managed"},
    {"service": "Azure AI Search", "route": "direct-control-plane", "sites": [],
     "note": "document/library retrieval index"},
    {"service": "Cosmos DB", "route": "direct-control-plane", "sites": [], "note": "canonical store"},
    {"service": "Blob Storage", "route": "direct-control-plane", "sites": [], "note": "artifacts and uploads"},
    {"service": "Key Vault", "route": "direct-control-plane", "sites": [], "note": "secrets"},
    {"service": "Azure Monitor / App Insights", "route": "direct-control-plane", "sites": [], "note": "telemetry"},
    {"service": "WebIQ grounding", "route": "direct-control-plane", "sites": [], "note": "web search tools"},
    {"service": "Remote MCP servers (official and BYO)", "route": "remote-mcp", "sites": ["mcp-handler"],
     "note": "downstream egress, including any model use, is unknown and not claimed"},
]

FEATURE_REQUESTS = [
    {
        "id": "FR-1",
        "capability": "WebSocket upgrade and bidirectional relay",
        "protocol": "WebSocket (Realtime preview/GA, Voice Live, avatar video)",
        "why": "SimpleL7Proxy has no WebSocket support; AGENTS.md rule 1 keeps these on the FastAPI relay -> APIM",
        "models": [],  # filled from catalog realtime rows
    },
]

OPEN_QUESTIONS = [
    {
        "id": "OQ-1",
        "question": "Stateful Responses (previous_response_id/background/conversation) and Code "
                    "Interpreter files through the shared path",
        "context": "the shared contract forbids stateful fields because a retry or failover could "
                   "reach a different backend; whether existing proxy/APIM affinity suffices is "
                   "unqualified, so this is not a proxy feature request",
    },
    {
        "id": "OQ-2",
        "question": "Per-request backend route identity evidence",
        "context": "x-S7P-ID is correlation only; C4-style promotion stays refused until a reviewed "
                   "evidence design proves per-request backend identity (AGENTS.md C4); the "
                   "mechanism (proxy, APIM or app) is undecided",
    },
]

GAPS_REPORTED_ONLY = [
    "Strict dollar budgets: hard admission is request-count scoped; finite USD caps are refused",
    "Companion UI: retained unhosted source snapshot; no hosted route",
    "Human/dev-tool identity on the shared proxy: callerClientId is the API managed identity only",
    "DocEx coverage: separate application, not inventoried in this repository",
    "Anthropic count_tokens: no application caller; optional dev-tool gap only",
]


def option_c_name(deployment_name: str, token: str, sku: str) -> str | None:
    base = deployment_name.split(f"-{token}-")[0].lower().replace(".", "-")
    if sku == "GlobalStandard":
        return base
    if sku == "DataZoneStandard":
        return f"{base}-dz"
    return None


def account_name(token: str, region: str, target: str | None) -> str:
    if target == "external-claude":
        return "mf-claude-<env>-<uniqueSuffix> (external target, infra/claude-target.bicep)"
    return f"mf-{token}-<env>-{region}-<uniqueSuffix>"


def _site(site_id: str) -> dict[str, Any]:
    rel, anchor, description = CALLSITES[site_id]
    path = ROOT / "app/api/src/ai4ia_api" / rel
    lines = path.read_text(encoding="utf-8").splitlines()
    hits = [i + 1 for i, line in enumerate(lines) if anchor in line]
    if not hits:
        raise SystemExit(f"callsite anchor not found: {site_id} in {rel}")
    site = {"id": site_id, "path": API + rel, "line": hits[0], "anchor": anchor, "description": description}
    if site_id in PR716_SITES:
        site["pendingChange"] = PR716
        site["pendingScope"] = PR716_SCOPES[site_id]
    if site_id in PR718_SITES:
        site["pendingChange718"] = PR718
        site["pendingScope718"] = PR718_SCOPES[site_id]
    if site_id in PR719_SITES:
        site["pendingChange719"] = PR719
        site["pendingScope719"] = PR719_SCOPES[site_id]
    return site


def build() -> dict[str, Any]:
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    token = catalog["subscriptionToken"]
    models: list[dict[str, Any]] = []
    used_sites: set[str] = set()
    realtime_ids: list[str] = []
    for model in catalog["models"]:
        key = (model["category"], model["api"])
        if key not in RULES:
            raise SystemExit(f"unclassified catalog model {model['id']} {key}")
        rule = RULES[key]
        status = rule["status"]
        evidence = [{"label": label, "note": note} for label, note in rule["evidence"]]
        blocker = rule["blocker"]
        if model.get("runtimeEnabled") is False:
            status = "held"
            blocker = HELD_REASONS.get(model["id"], "runtimeEnabled=false")
            evidence.append({"label": "source", "note": "runtimeEnabled=false in infra/models.json"})
        if model.get("requiredRealtimeProtocol"):
            evidence.append({"label": "source", "note": GA_ONLY_NOTE})
        if model["category"] == "realtime":
            realtime_ids.append(model["id"])
        pending718 = PR718_OPERATIONS.get(key)
        if pending718 is not None:
            operation718, scope718, limit718 = pending718
            note = (
                f"#718 would route {operation718} over the 2.2.0 shared lane only with the "
                f"'{scope718}' scope, a listed deployment and a manifest deployment-name key; "
                "default off, no fallback or retry once selected"
            )
            if limit718:
                note += f"; {limit718}"
            evidence.append({"label": "source", "note": note + ". " + PR718})
        pending719 = PR719_OPERATIONS.get(key)
        if pending719 is not None and key == ("image", "chat") and not model.get("imageEditing"):
            pending719 = None
        if pending719 is not None:
            operation719, scope719, limit719 = pending719
            evidence.append({
                "label": "source",
                "note": f"#719 would route {operation719} over the 2.2.0 shared lane only with the "
                        f"'{scope719}' scope, a listed deployment and a manifest operation for the same "
                        f"model key; default off, no fallback or retry once selected; {limit719}. {PR719}",
            })
        if model["id"] == "gpt-5.4-mini":
            evidence.append({
                "label": "deployed",
                "note": f"C3 revision {C3_REVISION} routes the four gpt-5.4-mini chat routes to the "
                        "dedicated proxy (coordinator read-only readiness note, 2026-11-30)",
            })
            current = "dedicated-c3-proxy"
        else:
            current = rule["current"]
        deployments = [
            {
                "deploymentName": option["deploymentName"],
                "account": account_name(token, option["region"], model.get("deploymentTarget")),
                "region": option["region"],
                "dataZone": option.get("dataZone"),
                "sku": option["sku"],
                "modelVersion": option.get("modelVersion"),
                "optionCName": option_c_name(option["deploymentName"], token, option["sku"]),
            }
            for option in model["options"]
        ]
        used_sites.update(rule["sites"])
        models.append({
            "id": model["id"],
            "displayName": model["displayName"],
            "category": model["category"],
            "api": model["api"],
            "runtimeEnabled": model.get("runtimeEnabled", True) is not False,
            "requiredRealtimeProtocol": model.get("requiredRealtimeProtocol"),
            "deploymentTarget": model.get("deploymentTarget") or "source-regional",
            "deployments": deployments,
            "operation": rule["operation"],
            "protocol": rule["protocol"],
            "callsites": list(rule["sites"]),
            "currentRoute": current,
            "candidateRoute": "none (held)" if status == "held" else rule["candidate"],
            "status": status,
            "evidence": evidence,
            "blocker": blocker,
        })
        if pending718 is not None:
            models[-1]["pendingOperation718"] = pending718[0]
            models[-1]["pendingScope718"] = pending718[1]
            models[-1]["pendingChange718"] = PR718
        if pending719 is not None:
            models[-1]["pendingOperation719"] = pending719[0]
            models[-1]["pendingScope719"] = pending719[1]
            models[-1]["pendingChange719"] = PR719
    for entry in (*TRANSPORTS, *NON_MODEL_SERVICES):
        used_sites.update(entry["sites"])
    feature_requests = json.loads(json.dumps(FEATURE_REQUESTS))
    feature_requests[0]["models"] = realtime_ids + ["Speech Voice Live managed models"]
    counts = {status: 0 for status in STATUSES}
    for model in models:
        counts[model["status"]] += 1
    counts["out-of-scope-non-model"] = len(NON_MODEL_SERVICES)
    return {
        "schemaVersion": 1,
        "generatedBy": "scripts/gen-shared-proxy-coverage.py",
        "sources": {
            "main": {"commit": MAIN_COMMIT, "catalog": "app/api/src/ai4ia_api/data/model_catalog.json"},
            "c3": {
                "revision": C3_REVISION,
                "commit": C3_COMMIT,
                "catalogIdenticalToMain": True,
                "note": "source: C3's catalog at its commit has the same models and deployment names as main",
            },
            "pr716": {
                "sourceInspectedHead": PR716_HEAD,
                "evidence": {
                    "authorSourceInspection": "pendingScope mappings read from #716 source at this head",
                    "independentReview": "targeted offline assessments, not full PR approval: the pre-dispatch "
                                         f"fallback fix at {PR716_PREVIOUS_HEAD[:8]}, and the C3/C4 scope-preview "
                                         "finding confirmed addressed at this head",
                    "resolvedBlockers": ["C3/C4 scope preview: addressed at this head (targeted independent review)"],
                    "fullReview": "not completed",
                    "deployed": "none",
                    "liveQualification": "none",
                },
                "previousInspectedHead": PR716_PREVIOUS_HEAD,
                "note": "not a completed review of #716; this inventory is not rebased onto it",
            },
            "pr718": {
                "sourceInspectedHead": PR718_HEAD,
                "contains": f"#716 at {PR716_HEAD} (ancestor of this head)",
                "evidence": {
                    "authorSourceInspection": "pendingScope718/pendingOperation718 read from #718 source at this head",
                    "independentReview": "targeted offline review found the previously reported blockers "
                                         "addressed; not full PR approval",
                    "deployed": "none",
                    "live": "none",
                    "providerQualification": "none",
                },
                "previousInspectedHead": PR718_PREVIOUS_HEAD,
                "note": "unmerged and not deployed; statuses and counts below describe main and C3, "
                        "not #718; this inventory is not rebased onto it",
            },
            "pr719": {
                "sourceInspectedHead": PR719_HEAD,
                "contains": f"#718 at {PR718_HEAD} (ancestor of this head)",
                "evidence": {
                    "authorSourceInspection": "pendingScope719/pendingOperation719 read from #719 source at this head",
                    "independentReview": "targeted offline review found the previously reported blockers "
                                         "addressed; not full PR approval",
                    "deployed": "none",
                    "live": "none",
                    "providerQualification": "none",
                },
                "note": "unmerged and not deployed; stacked on #718's branch, not this inventory's; "
                        "statuses and counts below describe main and C3, not #719",
            },
            "lineNumbers": "informational, refreshed on regeneration; anchors are authoritative",
        },
        "evidenceLabels": list(EVIDENCE_LABELS),
        "statuses": list(STATUSES),
        "statusMeanings": STATUS_MEANINGS,
        "routes": ROUTES,
        "candidateSharedRoute": SHARED,
        "counts": counts,
        "models": models,
        "heldAliases": HELD_ALIASES,
        "transports": TRANSPORTS,
        "nonModelServices": NON_MODEL_SERVICES,
        "featureRequests": feature_requests,
        "openQuestions": OPEN_QUESTIONS,
        "gapsReportedOnly": GAPS_REPORTED_ONLY,
        "callsites": [_site(site_id) for site_id in CALLSITES if site_id in used_sites],
    }


def render(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def strip_lines(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: strip_lines(v) for k, v in data.items() if k != "line"}
    if isinstance(data, list):
        return [strip_lines(v) for v in data]
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if the committed file is stale")
    args = parser.parse_args(argv)
    data = build()
    if args.check:
        if not OUTPUT.exists():
            print(f"{OUTPUT.relative_to(ROOT)} is missing; run the generator", file=sys.stderr)
            return 1
        committed = json.loads(OUTPUT.read_text(encoding="utf-8"))
        if strip_lines(committed) != strip_lines(data):
            print(f"{OUTPUT.relative_to(ROOT)} is stale; run the generator", file=sys.stderr)
            return 1
        print("shared-proxy coverage is current")
        return 0
    OUTPUT.write_text(render(data), encoding="utf-8", newline="\n")
    print(f"wrote {OUTPUT.relative_to(ROOT)}: {data['counts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
