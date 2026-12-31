# Changelog

Notable changes to AI4IA, in [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
format.

The project has no tagged releases yet, so everything lives under **Unreleased**.
Merging, deploying, and tagging are three separate events; an entry here records a
repository change, not a claim that it is deployed.

## [Unreleased]

### Added

- **Per-turn execution receipts** — every persisted model turn now shows the
  effective redacted prompt/context, instruction and agent-configuration hashes,
  admitted/displaced memory and document source versions, tools offered versus
  invoked, bounded redacted arguments/results, approvals, safety coverage,
  resolved deployment metadata, and correlation id. Receipts explicitly exclude
  hidden chain-of-thought and retain digests/byte counts when payloads are capped.
- **Progressively disclosed Foundry skills** — the official Toolbox now
  discovers curated `skill://` MCP resources and offers a bounded `load_skill`
  function. Full instructions load only on selection, with source, content hash,
  version/default resolution, and truncation provenance retained for execution
  receipts. `evidence-review` is the first repository-owned skill, and the
  Foundry asset provisioner idempotently reconciles immutable skill versions
  before the toolbox.
- **Data residency control** (`AI4IA_DATA_RESIDENCY`) — a `global` / `zonal` /
  `us` / `eu` ladder enforced on `app.state.catalog`, the single point every route
  resolves a deployment through. Residency derives from the deployment **SKU**,
  not endpoint geography: a `GlobalStandard` deployment in Sweden Central is not
  EU-resident. Startup refuses rather than silently disabling an enabled feature
  whose model the policy excludes.
- **Content-safety annotations** — per-category verdicts returned by chat
  completions and the Responses API are normalized, persisted, and shown with
  severity ordinals. Multi-iteration agent turns retain each model-call
  assessment; missing coverage is explicit. The deployment policy also enables
  indirect-attack assessment without blocking. This does not yet provide
  artifact-level coverage for image, video, or Voice Live modalities.
- **Durable workflow execution** — `POST /api/workflows/{name}/run` accepts an
  opt-in `"durable": true` that runs the workflow on an Azure Durable Task
  Scheduler orchestration, so a run survives a deploy, scale-in, or crash.
- **Workflow runner UI** — running a workflow now shows its result, and each step
  declares the capabilities it may use.
- **Per-step tool grants for workflows** — a step receives only the tools it was
  granted, instead of inheriting the whole catalog.
- **Shared agent capabilities** and a `remember_memory` tool, both selectable from
  the agent builder.
- **Resource-provider preflight** in the deploy workflow, deriving required
  namespaces from `infra/**/*.bicep` and registering them at subscription scope.
- **`scripts/capture-data-recovery-state.ps1`** — records the Cosmos restore
  coordinates, blob manifest, and Key Vault secret names that stop being knowable
  once the resource group is deleted.

### Changed

- **Guides and runbooks describe the current apps-gateway lane.** They now cover
  apps routing precedence, Decision availability, soft cost limits, document
  status and retention, signed media profiles, workflow tool admission and
  deployment-profile defaults. Retired gateway and pilot procedures are archived
  separately.
- **Responses-API Code Interpreter now stays behind APIM.** `run_code` and
  `analyze_attachment` use a dedicated API-scoped subscription on the existing
  Basic v2 APIM. Policy fixes the model, requires `store=false` plus exactly one
  Code Interpreter tool, preserves multipart Files bodies, strips caller
  credentials, and authenticates to the primary Foundry account with managed
  identity. The FastAPI UAMI no longer receives account-wide OpenAI inference
  permission. **Superseded:** strict apps routing now disables Code Interpreter.
- **APIM child entity names derive from `${workload}`** rather than a literal
  `ai4ia-*` prefix. APIM children share one flat namespace per service, so
  hardcoded product and subscription names meant a second workload on the shared
  gateway would adopt and overwrite this app's credentials instead of failing.
  `workload` gained an `${AI4IA_WORKLOAD=ai4ia}` override, and the deploy workflow
  derives its resource group from the same token. The default resolves
  byte-identically to the previous names.
- **Theme-aware status and accent foregrounds.** A foreground colour is derived
  from the accent it sits on rather than fixed per theme, so a user-chosen accent
  stays legible. Status colours use tokens instead of literals.
- **Region and data-zone constraints no longer relax silently** when a requested
  model is unavailable in the selected scope.
- **The proxy flushes each SSE event** instead of buffering, so streamed tokens
  arrive as they are produced.

### Removed

- **The legacy Consumption-tier APIM** and every child resource — its
  model/realtime APIs, policies, policy fragments, subscriptions, diagnostics,
  Foundry role assignments, the unused `legacyConsumptionApimGatewayUrl` output,
  and the legacy realtime routing policy. It existed only as an HTTP/SSE rollback
  plane during the Basic v2 migration. `gateway.bicep` now attaches its children to
  the existing Basic v2 service, the only APIM in the environment. Realtime never
  had a Consumption rollback path, because Consumption does not support WebSockets.
- **PostgreSQL Flexible Server**, retired after the memory migration to Cosmos
  completed. Cosmos is the only memory backend and Azure AI Search the only
  document-chunk index. `scripts/tests/test_postgres_retired.py` fails if
  provisioning returns.
- **Dead symbols**, each confirmed by a repo-wide search returning only its own
  definition: `revokeDocumentShare` (`app/web/src/lib/api.ts`), `clear_quarantine`,
  `health_status` and `McpHealthStatus` (`agents/mcp_health.py`), `telemetry_enabled`
  (`logging_setup.py`), `ErrorResponse` (`errors.py`), `VoiceProviderSelectionMode`,
  the TypeScript `AzureOpenAIVoiceProvider` type, and the unused `environmentName`
  parameter in `web.bicep`. The server endpoint
  `DELETE /documents/{id}/shares/{email}` was deliberately kept: it is public,
  tested API surface, and removing it is a breaking change needing its own review.

### Fixed

- **Ordinary concurrency no longer fails chat and history with 503
  `deletion_unavailable`.** The conversation access barrier patched the session
  with an ETag precondition on every read, so two concurrent requests (another
  read, a sidebar refresh, a rename) could exhaust a reader's three attempts. The
  barrier and unversioned session patches now use a server-evaluated predicate on
  the active generation, and a bounded retry refuses a re-read from a different
  generation. Exhausted contention answers 503 `conversation_busy` with
  `Retry-After`, and an integrity mismatch answers 503 `conversation_integrity`.
  The delete row explains both and offers a retry only when busy.
- **A rejected Web IQ credential is held instead of resent on every call.** After
  a 401 or an unobtainable managed-identity token, each replica refuses Web IQ
  calls for five minutes, then sends one recheck; no other credential is tried.
  The model is told live web results are unavailable and must not be presented
  as found online. `/api/admin/metrics/web-search` and the admin panel report
  readiness, `credentialRejectedAt`, `recheckAfter`, `lastVerifiedAt` and a fixed
  operator action. A whitespace-only `AI4IA_WEBIQ_API_KEY` counts as no key.
- **Cost caps state what they count.** On the apps lane the app keeps no price
  for gateway-routed chat, so those turns are recorded cost-unknown and never
  count toward a cost cap; a cap refuses them only after priced turns reach it.
  Entitlement views carry `capCoverage`, and the admin dashboard labels cost caps
  "(priced turns)". No pricing logic was added; binding spend limits stay with
  the gateway.
- **API refusals use standard, specific errors.** Reindex embedding and index
  failures map to standard errors and record the written chunk count on a partial
  failure. Custom analyzer base IDs are validated against the gateway contract,
  and associating a library document enforces the per-session document cap.
  Recovered runs fail on a definite scheduler rejection, refused durable workflow
  runs say why, automation runs for callers without history return 404, and an
  unavailable identity-provider signing key answers 503.
- **The web app shows why an action failed.** Delete and chat-stream refusals
  show the API's reason, Compare recovers when its options fail to load, a failed
  reply copy is reported, the error page asks only for details it can show, and
  the Voice task says why it cannot start.
- **Sharing no longer revokes an ACL when a read fails.** A transient read error
  was treated as an empty grantee list.
- **Durable workflow runs no longer drop per-step fields** when rehydrating an
  orchestration.
- **Deploy-workflow exports no longer shadow parameter-file defaults.** Fourteen
  `AI4IA_*` exports set an empty value that silently overrode the checked-in
  default.
- **The portal no longer presents stale evidence as live health.** A failed status
  refresh stops publication rather than republishing an old snapshot.

### Security

- **Shared-document lookup failures no longer log the caller's email**, and
  **401 responses no longer include token-validator text.**
- **Every first-party capability is behind the tool-approval gate**
  (`agents/synthetic_governance.py`). Approval previously read risk off a
  `ToolSpec`, and only registry tools have one — but the capabilities that reach
  the network, spend money, execute code, or write durable state are dispatched
  before the registry path, so the gate could not see them. `browse_url`, an
  arbitrary-URL fetch whose destination a poisoned document can name, was the live
  consequence.

  Each capability now carries a real spec, so one definition of risk serves both
  dispatch routes. `browse_url`, `run_code`, and `analyze_attachment` are held on
  **every** turn, because the model chooses the destination, the program, or the
  content. Web search, image/video generation, `remember_memory`, and
  `export_document` are held only on a turn that carried untrusted content: their
  destination is fixed by server configuration and their effect is confined to the
  caller's own data. That relaxation is declared per tool
  (`ToolSpec.injection_only_risk`), is not operator-configurable, and never weakens
  a call below `tainted` strength. A synthetic capability with no classification is
  refused rather than run, so a new capability cannot acquire an execution route
  without also acquiring a risk.

- **The proxy-ingress credential is no longer emitted** in deployment output, and
  the key was rotated. [`docs/runbooks/key-rotation.md`](docs/runbooks/key-rotation.md)
  covers zero-downtime rotation using the proxy's dual-key accept.

- **Identity-only authentication on the Foundry accounts.** `disableLocalAuth` is
  true, so an account key cannot be used to reach a deployment directly and skip
  APIM's rate limiting, residency policy, usage metering, and priority routing.

- **Teardown requires a separate data-loss acknowledgement** before it will delete
  resources holding user data.
