# app/api — AI4IA Backend

FastAPI is the application's trust boundary: auth, user-scoped state, chat,
agents, tools, documents, memory, usage, and admin operations. Deployed model
calls use only the gateway-owned shared apps lane
(`AI4IA_APPS_GATEWAY_ENABLED=true`). The same route serves the official toolbox
and Content Understanding. Azure OpenAI Realtime, image edits and Code
Interpreter are not served. Speech Voice Live and photo avatars default off.
The signed avatar profiles select `AI4IA_SPEECH_TRANSPORT=apps_gateway`
and require exactly one authorized avatar per live session.

`AI4IA_MODEL_GATEWAY_URL` is only for local development with the apps lane off;
startup refuses flag-off without it, so the removed app-local proxy path cannot
be silently revived.

## Responsibilities

- Auth: dev mode for local work, Entra validation for deployed environments,
  canonical internal user ids, and admin gates.
- Chat: sessions/history, streaming persistence, model selection, per-model token
  caps, optional rolling summarization, standing and one-turn agent routing,
  conversation tool/document selections, inspector snapshots, and slash commands.
- Agents/tools: curated agents, user-defined agents, workflows, governed built-in
  tools, WebIQ search and user-registered MCP servers. The default-off
  `AI4IA_TOOL_AUTO_APPROVE_ENABLED` gate permits explicit session/run consent for
  enabled tools without bypassing execution authorization or losing activity and
  receipt evidence.
- Media: text chat can generate an image or draft a video. Only the video
  composer submits a member job, with a model, prompt and fresh Fal consent.
  Playback requires the owner and a verified private clip. Legacy video
  attachments cannot play.
- Memory: per-user automatic memory preference; catalog-driven planning and
  embeddings; automatic recall; owner-scoped create/edit/delete; concurrency-safe
  forget; and atomic document memory replacement.
- Documents: per-session attachments plus the feature-gated cross-session library,
  Content Understanding ingest, retrieval, annotations, sharing,
  media playback metadata and document processing. Library compute and
  `export_document` are unavailable on the apps route.
- Operations: usage ledger, entitlements, admin usage rollups, Azure Monitor
  resource panels, fixed bounded Log Analytics operations/security queries,
  structured metadata events, correlation ids, and Application Insights export
  when configured.

## Local dev

Run from `app/api`; use Python 3.12 to match CI and the container image.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
# First setup only; retain an existing local .env.
Copy-Item .env.example .env
python -m uvicorn ai4ia_api.main:app --port 8080 --reload
```

The web development proxy expects the API on port 8080. Local identity and
in-memory stores need no Azure setup; model calls still need a working gateway.

Run checks from this folder:

```powershell
ruff check .
pyright
pytest -q
```

The container image runs as non-root UID `10001`. Azure Container Apps is the
health authority: Bicep wires process-only `/health/live` liveness and cached
session-store `/health/ready` readiness probes. The image does not declare a
second Docker health policy that ACA ignores.

## Runtime image dependencies

The Docker build consumes the committed `uv.lock`, not the dependency ranges
alone. It checks freshness with `uv lock --check --offline` before frozen syncs;
a missing or stale lock fails the build with no automatic relock or pip fallback.
`--frozen` on its own would skip the freshness check.

Only runtime dependencies and the non-editable API package enter `/opt/venv`.
Dev and Foundry provisioning extras are not enabled; shared runtime dependencies
still remain. The final image copies that root-owned environment, not uv, build
caches, source inputs, or a workstation virtual environment, and runs as UID
`10001`. The build-only uv version must match `UV_VERSION` in `app-ci.yml`.

The official digest-pinned Python 3.12 Alpine base replaces Debian slim to avoid
unfixed HIGH/CRITICAL Debian findings. Pinned APK updates repair the base's
krb5 findings and retain the complete package inventory; `libstdc++` supplies
native wheel dependencies and `tzdata` preserves system TZif calendar rules.
`libcrypto3`/`libssl3` are pinned to the Alpine v3.24 fix for CVE-2026-124709
(HIGH, OpenSSL); the web image's runner stage ships the same pair and pins the
identical fixed versions. `busybox`/`busybox-binsh`/`ssl_client` are likewise
pinned to the Alpine v3.24 fix for CVE-2026-140044 (HIGH); the web image's
runner stage ships the same three packages and pins the identical fixed
versions.
The dependency-only sync refuses
source builds: every locked runtime dependency must have a supported wheel for
the target platform. No glibc shim or alternative package vendor is used.
The installed protobuf release supplies a supported pure-Python wheel on musl;
CI exercises serialization as well as native gRPC and cryptography imports.

PR image CI checks stdlib compression/SQLite/TLS, SDK imports, workflow calendars,
non-root ownership, the default command with a non-default port, loopback-only
health probes with networking disabled, and graceful SIGTERM. `exec` keeps
Uvicorn as PID 1 while retaining `/bin/sh` for Container Apps exec. Both final service
images are scanned for all HIGH/CRITICAL findings, including unfixed findings,
with no ignore file; their vulnerability JSON and complete SPDX SBOMs are retained
even when the scan fails. A base-only scan is not final-image acceptance.

When changing dependencies, refresh the lock deliberately from public PyPI and
commit it with `pyproject.toml`; see [the contributor guide](../../AGENTS.md#frozen-api-runtime-dependencies).
Do not repair a failing build by dropping the freshness guard. The image build
checks package import and re-discovers lazy imports from the installed package
without installing any test tools in the image.

## Configuration posture

Feature flags are fail-closed in `ai4ia_api.config.Settings.validate_runtime`.
Local can use in-memory stores and fake clients; deployed environments must wire
durable stores, credentials, Origin allowlists, and real auth for the features
they enable. The [architecture](../../docs/architecture.md) explains the
boundaries; the authoritative flag list is
[`../../docs/runbooks/feature-enablement.md`](../../docs/runbooks/feature-enablement.md).

## Session composer actions

`GET /api/images/options` advertises `directGeneration` separately from image
editing. `POST /api/images/session-generations` takes `sessionId`, `intentId`
(UUID), `prompt`, an exact eligible `model`, and optional `size` and `quality`.
It generates one image without a chat call or saved image-tool preferences.
The returned `messages` are the prompt and the assistant's attachment and
receipt. Both messages carry `intentId`; only the attachment proves success.
Later text chat replays text, not image bytes.

`GET /api/chat/compare/options` lists fixed conversational choices, each
choice's `minOutputTokens` and per-million-token USD rates when one rate
applies. Use the same caller's `GET /api/models` for eligible placements and
`maxOutputTokens`. Do not offer Compare against older servers that omit the
minimum: they can expand a reviewed limit. `POST /api/chat/compare` requires
`sessionId`, `intentId` (UUID), `content`, `checkpointMessageId` (last
replayable message ID or null), `reviewedSystemPrompt` (string or null), and
exactly two distinct `candidates`. Each supplies `model`, optional `region`,
`dataZone` and `params`, and a required `reviewed` object with `deploymentName`,
`modelVersion`, `residency`, `priceVersion`, `priceInputPer1M` and
`priceOutputPer1M`. Include null for unknown version or price fields.
Each explicit `params.max_tokens` is a whole-number cap on that candidate's
provider request, including reasoning tokens. Even 1024 is literal. The
[Azure Responses minimum](https://github.com/Azure-Samples/azure-openai-to-responses/blob/main/skills/azure-openai-to-responses/references/troubleshooting.md)
is 16, not the 16,384 floor used by ordinary Responses chat. The other
adapters accept positive integers starting at 1. A small cap can yield an
incomplete answer. If either limit is invalid, exceeds the model ceiling or
leaves too little room for the full prompt, the API returns 422 before claiming
the intent or submitting either request. Omit the field for application defaults.
Inspect `executionReceipt.runtime.modelCalls[].parameters` for the actual
`outputTokenField` and `maxOutputTokens`.

When deriving the checkpoint, retain timestamp precision through microseconds
and preserve transcript order for equal instants. Message IDs are not sequence
numbers. Re-review after `409 conversation_changed`. Neither candidate receives
the other's answer.
Both use the full replayable text and saved instructions or refuse; no standing
agent, tools, automatic memory, attachments, retrieval or summary generation.
Isolated chat pilots retain their route denials, including discovery.

The reply contains `comparisonId` (the intent UUID) and `messages` in prompt,
A, B order. Inspect each status independently. Only
`POST /api/chat/compare/{comparisonId}/select` with `sessionId` and `candidate`
(`A` or `B`) includes the prompt and that complete answer in future context.
Only the latest exchange is selectable; choosing it again is idempotent,
switching returns `409 already_selected`. Fetch the full transcript with
`GET /api/sessions/{sessionId}/messages?includeComparisons=true`; legacy clients
receive only the context-safe subset. Unselected rows also set `fromCommand`
for older API history readers.

Both actions claim one owner/session intent before dispatch. Reconcile lost
responses by reading the transcript, **never** by automatically resubmitting.
An exact duplicate returns stored rows or `409 intent_in_progress` /
`intent_outcome_unknown`; changed input returns `409 intent_mismatch`. Clearing
messages does not release claims. After composer writes, roll back the web
client only unless the fallback API also filters unselected comparisons for
legacy clients and validates `composer_intent_v1` during cleanup. An older API
can leave v1 deletion at `integrity_mismatch`. After confirming the cause and
restoring a compatible API, the owner must explicitly
[reconcile that conversation](../../docs/runbooks/conversation-deletion.md);
refreshing status alone does not resume cleanup. Never bypass integrity checks.

`executionReceipt.runtime.requestedModelVersion` is the catalog version, not
proof of the served version. Optional `timing` measures server intervals through
receipt construction, not browser paint or final message persistence. Intervals
can overlap. Missing timing, usage or pricing is unknown. Each candidate has its
own correlation, usage operation and receipt. One app submission is not proof
of one backend attempt: the gateway may retry independently. Where present,
`traceSummary.spans[].gateway.xGwAttempts` reports gateway attempts; estimates
cover reported usage, not the cost of all attempts.

## Current gaps

- Custom analyzer authoring is not surfaced.
