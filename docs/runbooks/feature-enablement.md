# Runbook: Feature Enablement

Most advanced AI4IA surfaces are implemented but gated. Defaults in code/Bicep
are safe; the checked-in showcase profile in `infra/main.parameters.json`
enables many of them through overridable `${AI4IA_*=true}` bindings. The live
posture is controlled by azd/repository values and Container App env. Startup validation in
`app/api/src/ai4ia_api/config.py` fails closed for half-wired deployed features.
Use the consolidated parameter/env map in
[`../configuration-reference.md`](../configuration-reference.md) before changing
feature posture.

> **Policy approval and implementation evidence are different.** The
> [Responsible AI decision record](../rai-decision-record.md) records the
> 2026-09-03 owner direction for the named providers/modalities: show assessments
> without adding application-level blocking. Assessment coverage, disclosure,
> aggregate monitoring, and escalation remain incomplete. A new provider or
> modality outside that decision still requires review; an enabled gate is not
> evidence that all safety signals are captured.

## Unmerged-branch canary image producer

`.github/workflows/canary-image.yml` is a manual-only, build-only API producer,
not an activation or deployment path. After its source PR is reviewed and merged,
a separately authorized operator may dispatch the workflow **on main**, supplying
`source_ref=refs/heads/<reviewed-branch>` in this repository and its exact lowercase
40-hex `expected_sha`. Forks, arbitrary repository URLs, short SHAs and mismatches
refuse before build. The checked-out HEAD and named branch must both resolve to
that SHA, with a clean worktree. A branch moving during checkout refuses rather
than silently building a different commit.

The 20-minute build job has only `contents: read`, builds one `linux/amd64` API
image once from the existing Dockerfile/context, checks its runtime import with
network disabled, requires the existing HIGH/CRITICAL scan and a nonempty SPDX
inventory, and seals the image archive for a separate publisher. The publisher
never checks out or executes branch source, never runs the image, and verifies
the same-run archive hash, image ID, source/run/attempt labels before login.
There are no environment or secret build arguments.

Authentication reuses the existing deployment identity and its already-required
main-ref federation, also used by the Pages status build:
`repo:ian-t-adams/AI4IA:ref:refs/heads/main`. The publisher has only
`id-token: write`, no GitHub environment and no checkout permission. This is
workflow separation, **not registry-only Azure RBAC isolation**: the existing
identity retains its current grants. Repository-scoped `AZURE_CLIENT_ID`,
`AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_ENV_NAME` and optional
`AI4IA_WORKLOAD` select the same registry discovery pattern as the private
producers. Missing configuration, federation, inventory access or registry
permission fails closed; do not add a credential, role, environment or trust
subject to make a run succeed. Source review is not live authentication proof.

Only `ai4ia/canary/api:sha-<source-sha>-run-<run-id>-attempt-<attempt>` is written.
Run serialization and unique run/attempt tags prevent this workflow from racing
itself; existing tags refuse before push, and inventory failures are not absence.
There is no push retry or tag overwrite path. An independent registry writer is
outside that serialization boundary; the current broad identity is not a
registry-enforced create-only fence. Never write `latest` or production tags.
The registry-readback digest must match the push result. Job outputs, summary
and the seven-day `canary-image-<run-id>-<attempt>` JSON artifact bind the immutable
`<registry>/ai4ia/canary/api@sha256:<digest>` to source SHA, run and attempt.
The same-run build artifact retains the archive, scan and SPDX for seven days.
OCI labels are evidence, not signed production attestations; the receipt
explicitly declares `productionProof: false`. Production consumers and their
exact-main provenance rules are unchanged.

This workflow has no push, PR, schedule or workflow-run trigger, no downstream
deployment call, no `azd`, infrastructure/revision/traffic operations or model
calls, and no production environment. Dispatch from any workflow ref other than
main skips both jobs. Existing `foundry-assets` workflow-run chaining listens
only to `deploy`, not this producer. Building/publishing an image does not
authorize C3 qualification, a runtime canary, a flag change or any rollout.
Do not merge application source merely to obtain a canary image.

**Source PR trigger review:** adding this workflow plus its governance tests
and this runbook runs `app-ci`, `infra-validate`, `docker-build`, `quality`,
`security-scan` and `codeql` on PR open. Merging this exact file set to main runs
`quality`, `security-scan`, `codeql`, `infra-validate` (its `docs/**` filter) and
`pages` (also `docs/**`). Pages performs its existing authenticated read-only
Azure status refresh and publishes the portal under `github-pages`; that is a
real publication, not a no-op. `deploy` does not match these paths, so no
application provision/deploy or deploy-completion Foundry handoff is initiated;
`app-ci` and `docker-build` push filters do not match either. The producer
itself remains unexecuted until a separately approved main dispatch.

## Decision playground

The top-level **Decisions** workspace in the sidebar is admitted by the
runtime-enabled `decision` catalog category, eligible residency options and
authenticated model policy, not a browser flag. Sidebar visibility reads the
authenticated `/api/decisions/options` endpoint, as does the playground; failed
availability reads show a retry state, not confirmed absence or a grant. Only
successful nonempty options advertise the destination. The `#/decisions`
link still opens the playground's availability and reload states. The desired
inventory no longer includes Microsoft-Decision-1 version `1` or
`o3-deep-research`: the gateway owner removed their deployments on December 6,
2026. Decision is unavailable with the current catalog; successful options reads
return an empty model list and saved Decision-1 selections are refused, not aliased.
The external deployment declaration retains Microsoft-Decision-1.1 version `1`
at `decision-1-1-slurmfactory-eastus2-dz` in the eastus2 app account.
That fleet-owned inventory exception is not an AI4IA catalog binding or permission
to create capacity. A separately reviewed binding is required before Decision
can become available again. No deployment, quota, identity or credential change
is part of this source cleanup.

The retained adapter's catalog-owned `deploymentNameBase` changes only the deployment
resource-name token, not the canonical model name, version or logical API id.
Azure rejected the original `Microsoft-Decision-1-...` resource name with
`ContainsReservedWord` during the October 23 rollout. Never silently strip
publisher names or rename existing deployments: the explicit alias flows through
Bicep, generation, runtime fallback, preflight and capacity/retirement identity
matching. The native request's `model` is the resolved deployment name.

Scoped CLI observations on 2026-10-23 at 21:51-21:52 UTC found the exact
Microsoft/AIServices v1 eastus2 offering (`decision=true`, `chatCompletion=false`,
US DataZoneStandard), quota `0/60 Count` labeled Requests Per Minute, and
`availableCapacity=60` with terminal pagination on API `2024-10-01`.
The separate Azure MCP quota reader returned 403. No authentication change was
needed for the existing CLI reader. Minimum/step metadata was absent. These historical
observations reserved nothing and proved no inference access; the former
five-unit Decision-1 allocation is no longer desired inventory after the
December 6, 2026 removal.

Native calls use the existing API -> SimpleL7Proxy -> APIM path. The proxy-facing
deployment-scoped `systemone` operation is an exact POST allowlist; APIM rewrites
to the selected services endpoint's `/providers/microsoft/v1/systemone`, binds
the selected deployment in `model`, drops caller query parameters and uses the
existing `https://cognitiveservices.azure.com/` managed-identity audience.
There is no direct-provider exception, new API key or Copilot credential reuse.
Decision calls do not select the separate attempts-v1 transport or establish a
verified hard-dollar bound. Application/APIM retries and proxy requeue hints
are suppressed for this operation; accepted work is never replayed by the client.
The proxy also refuses Decision persistence/requeue and makes at most one backend
attempt, without redirect or automatic failover after that attempt. It may skip
an open host before sending; if every matching host is open, it returns 503
promptly rather than scheduling a delayed first send after the caller leaves.
Terminal errors expose a fixed safe body, with only validated 0-86400-second
`Retry-After` guidance on 429 (a bounded HTTP date is normalized to seconds).
An explicit later Run is a new request, not an automatic retry. Cancellation
does not undo work already accepted by a backend, which may still be billed.

The wire contract is the
[official Foundry Decision documentation](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-microsoft-decision).
Native `noul`, score distributions and `input_tokens`/`output_tokens` also follow
the [official Azure SDK runner and validators](https://github.com/Azure/azure-sdk-for-python/blob/762d184ec36fe4c1082a2c2939382e70dd942b59/sdk/evaluation/azure-ai-evaluation/azure/ai/evaluation/_evaluators/_common/_model_runners.py).
The adapter keeps rounded probabilities unchanged and checks their total with
the SDK's precision-aware tolerance. It never creates a rationale or substitutes
another model. Only numeric usage metadata enters the existing owner ledger.

Price is deliberately unknown. The October 2026 public Retail meter for
`MicrosoftDecision1 1M Tokens`, SKU `Pi 1 glbl`, does not establish the price or
billing semantics of DataZoneStandard. Do not apply a guessed multiplier or treat
unknown as free. Hard token/USD admission refuses this unbounded surface.

Before an approved rollout, freshly validate this exact offering/version/SKU,
raw quota and capacity in the explicit subscription; the default 500-unit
allocation is not the chosen one. Preserve all existing model rows and all
retirement decisions. Merge/provision and paid acceptance require the separate
release gate. Proposed acceptance after approval: one synthetic text request
containing all three question types through the authenticated app, then one
parsed-JSON request, with at most two total paid calls and no retry. Check native
answers, reported model and usage, unknown cost, US processing and the owner
usage row; stop on refusal or unknown outcome. These checks do not authorize
additional calls. Runtime rollback sets this catalog row's `runtimeEnabled` to
false and regenerates catalog/policies; it does not delete the deployment or
release quota.

## Flag inventory


| Feature | API flag / setting | Web flag | IaC parameter | Deployed prerequisites |
|---|---|---|---|---|
| Cross-tenant Claude | `AI4IA_CLAUDE_ENABLED` + `AI4IA_CLAUDE_EXTERNAL_ENABLED` | safe server catalog only | `claudeEnabled`, `claudeExternalEnabled`, `claudeBindingJsonBase64` | Defaults off/unconfigured. Separate target account/models, explicit legal/network decision, source UAMI + multitenant app/FIC, target SP + exact-account AIServices inference role, distinct target reader and fresh both-tenant readbacks. Not Private Link or live approval. |
| Claude via an existing upstream APIM | `AI4IA_CLAUDE_ENABLED` + `AI4IA_CLAUDE_GATEWAY_ENABLED` | safe server catalog only | `claudeEnabled`, `claudeGatewayEnabled`, `claudeGatewayUrl`, secure `claudeGatewayApiKey` | Default off. Dedicated AI4IA API-scoped upstream key; existing source proxy/APIM preserved. No personal token, new Foundry model or cross-tenant enterprise-app registration. Mutually exclusive with direct federation. See [upstream gateway setup](#existing-upstream-claude-apim). |
| Atomic request-count admission | `AI4IA_HARD_QUOTA_ENABLED` | none | `hardQuotaEnabled`, `hardQuotaRolloutId` (`AI4IA_HARD_QUOTA_ROLLOUT_ID`) | Default `false`; outside the local test fake needs Entra, Cosmos and the approved rollout record selected by `AI4IA_HARD_QUOTA_ROLLOUT_ID` (startup validates evidence shape and layout). Request-count only; owners need an operator bootstrap; drain before activation. See the note below |
| Versioned one-attempt gateway staging | `AI4IA_GATEWAY_ATTEMPTS_V1_STAGED` | none | `gatewayAttemptsV1Staged` | Default `false`; stages only the isolated API/operations/policy/scoped proxy key on the existing APIM. Governed HTTPS native proxy ingress and S7P-KEY auth required; no shipping runtime verifier or cap activation. See [construction prerequisites](../hard-quota-admission.md#versioned-route-staging-and-construction-contract) |
| Voice Live | `AI4IA_REALTIME_ENABLED` | `VOICE_LIVE_ENABLED` + `API_PUBLIC_URL` | `voiceLiveEnabled` | Browser Origin allowlist outside local |
| Voice Live tools | `AI4IA_REALTIME_TOOLS_ENABLED` | advertised by web env | `voiceLiveToolsEnabled` | Voice Live enabled |
| Staged GA Realtime | `AI4IA_REALTIME_GA_ENABLED` + `AI4IA_REALTIME_PROTOCOL` | read-only `openaiRealtimeProtocol` from API config | `realtimeGaEnabled` + `realtimeProtocol` | Defaults `false` + `preview`; Voice Live, distinct GA APIM URL/key; approved canary before selection/cutover |
| Speech Voice Live (2nd voice provider) | `AI4IA_SPEECH_VOICE_LIVE_ENABLED` | advertised by web env | `speechVoiceLiveEnabled` | Voice Live enabled; `speech_voice_live` in `AI4IA_VOICE_PROVIDER_ALLOWLIST`; distinct `AI4IA_SPEECH_VOICE_LIVE_BASE_URL` + `AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY`; repeat the standing APIM and authenticated-canary checks after changes |
| Document library + multimodal understanding | `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED` | `DOCUMENT_LIBRARY_ENABLED` | `documentUnderstandingEnabled` | Cosmos session store, Blob, CU, Search endpoint and catalog-resolved embedding deployment outside local; preprovision requires `searchEnabled=true` |
| CU synchronous/preview analyzers | `AI4IA_CU_PREVIEW_ENABLED` | analyzer selector | `cuPreviewEnabled` | Document understanding plus successful postprovision GETs for Read, Layout, and the five tax analyzers on `2026-06-01-preview`. Automatic stays GA. |
| CU Agentic document reasoning | `AI4IA_CU_AGENTIC_ANALYZER_ID` | analyzer selector only when valid | `cuAgenticAnalyzerId` | Preview enabled; existing analyzer resolves to `agentic.*`; effective primary GPT-5.2 deployment capacity ≥400K TPM. The 50K baseline is insufficient; capacity alone does not configure an analyzer. |
| Library compute / export | `AI4IA_DOCUMENT_COMPUTE_ENABLED` | none | `documentComputeEnabled` | Document understanding, dedicated Code Interpreter APIM URL/key + model outside local |
| Inline attachment Code Interpreter | `AI4IA_INLINE_DOCUMENT_COMPUTE_ENABLED` | none | `inlineDocumentComputeEnabled` | Dedicated Code Interpreter APIM URL/key + model outside local |
| Azure AI Search chunk store | `AI4IA_SEARCH_ENDPOINT` set | none | `searchEnabled` + `searchLocation` | Search service + API identity RBAC |
| Memory / semantic recall | `AI4IA_MEMORY_STORE=cosmos` | inspector create/edit/delete controls | `memoryStore` | Cosmos endpoint/database, vector capability/container, and catalog-resolved embedding/extraction models |
| Rolling conversation summarization | `AI4IA_AUTO_SUMMARIZATION_ENABLED` | none | `autoSummarizationEnabled` | None beyond the active chat model — once the transcript exceeds the model-derived threshold, older turns fold into a running summary while the full transcript stays in storage/scrollback. Off leaves the manual `/summarize` command working but never auto-injects a summary |
| Image generation | `AI4IA_IMAGE_GENERATION_ENABLED` | server-advertised imagery controls | `imageGenerationEnabled` | Image-capable deployment and durable media Blob storage outside local; storage presence alone does not enable generation |
| Image editing | `AI4IA_IMAGE_EDITING_ENABLED` | server-advertised `editingEnabled` from `/api/images/options` | `imageEditingEnabled` | Default `false`. Requires image generation (startup and preprovision refuse otherwise) and its durable storage. Advertisement and execution check both flags, the store and a runtime-enabled `imageEditing` catalog model together. See [Image editing](#image-editing) |
| Custom photo avatars | `AI4IA_PHOTO_AVATARS_ENABLED` (+ per-user and live-session limits) | availability from `GET /api/photo-avatars/config` | `photoAvatarsEnabled`, `photoAvatarMaxPerUser`, `photoAvatarMaxCreationsPerDay`, `photoAvatarLiveMaxMinutesPerSession`, `photoAvatarLiveIdleTimeoutSeconds` | Default `false`. Entra, Cosmos, durable Blob and metering outside local. Creation also needs the home account to report the Limited Access capability at runtime. Live avatar sessions also need Speech Voice Live. The approval, the RAI re-approval and the live checks come first: see [below](#custom-photo-avatars) |
| Custom MCP tools | `AI4IA_CUSTOM_TOOLS_ENABLED` | `CUSTOM_TOOLS_ENABLED` | `customToolsEnabled` | Cosmos, Key Vault URI, Entra auth outside local |
| Official MCP plane | `AI4IA_OFFICIAL_MCP_ENABLED` | none | `enableOfficialMcp` | MCP-only product/subscription on the shared active Basic v2 APIM + ≥1 server in `infra/mcp-servers.json`; gateway URL + key auto-wired |
| Foundry toolbox (bridge) | consumed via the official MCP plane (no dedicated flag) | none | `enableFoundryToolbox` (+ `enableOfficialMcp`) | Provisioned toolbox in the default Foundry project + a `foundry-toolbox` entry in `infra/mcp-servers.json`; grants APIM MI the project "Foundry User" role. See [`../foundry-toolbox.md`](../foundry-toolbox.md) |
| Private tool catalog (API Center) | admin/IaC only (no app-runtime env) | none | `enablePrivateToolCatalog` | Requires `enableOfficialMcp`; IaC registers each official MCP server with an APIM-fronted deployment. Preview. See [`../foundry-toolbox.md`](../foundry-toolbox.md) |
| Web IQ search tools | `AI4IA_WEB_SEARCH_ENABLED` | none | `webSearchEnabled` | Web IQ API key or Entra managed identity outside local |
| Session/run tool auto-approval | `AI4IA_TOOL_AUTO_APPROVE_ENABLED` | availability read from API | `toolAutoApproveEnabled` | Default `false`; explicit user consent plus Entra auth and Cosmos outside local. No new Azure resources. |
| Group policy | `AI4IA_GROUP_POLICY_ENABLED`, `AI4IA_GROUP_POLICY_JSON` | current capabilities from API | `groupPolicyEnabled`, `groupPolicyJsonBase64` | Default off/unconfigured; bounded operator mapping, validated Entra claims, explicit restrictive defaults. No Graph permissions or membership queries. |
| Reviewed agent/workflow publishing | `AI4IA_ASSET_PUBLISHING_ENABLED` | availability from API | `assetPublishingEnabled` | Default off; group policy, Entra, one tenant, durable Cosmos outside local, explicit owner submission and independent review. |
| Resumable exact-call workflow approvals | `AI4IA_WORKFLOW_APPROVALS_ENABLED` | owner inbox and resumable run controls; availability from API | `workflowApprovalsEnabled` | Default `false`; existing DTS host, metering, finite runtime and approved v1 conversation readiness. Entra + Cosmos outside local. No standing grant or existing-session enrollment. |
| Safe-only workflow scheduling | `AI4IA_WORKFLOW_SCHEDULING_ENABLED` | existing workflow builder; availability from API | `workflowSchedulingEnabled` | Default `false`; requires resumable approvals. Finite once/daily/weekly schedules, current owner/policy checks and explicit no-hard-dollar-cap mode. No new resource or Graph authority. See [workflow automation](../workflow-automation.md). |
| Resumable conversation deletion | `AI4IA_SESSION_DELETION_ENABLED` | owner deletion status / explicit resume | `sessionDeletionEnabled`, `sessionDeletionRolloutId` | Default `false`; new conversations only, approved rollout record selected by `AI4IA_SESSION_DELETION_ROLLOUT_ID`, Entra + single-write-region Cosmos + no-TTL layout. No background cleanup or automatic existing-record enrollment. |
| Admin resource panels | `AI4IA_RESOURCE_METRICS_ENABLED` + resource ids | admin dashboard | resource-id env from modules | Monitoring Reader and ARM resource ids |
| Proxy priority reservations | `AI4IA_PROXY_PRIORITIES_ENABLED` | none | `proxyPrioritiesEnabled`, `proxyPriorityWorkers` | Valid `priority:count` reservations; per-replica fairness only. The API and proxy read the **same** switch — see the note below the table |
| Raw-file compute (code interpreter) | `AI4IA_CODE_INTERPRETER_RAW_FILES_ENABLED` | none | `codeInterpreterRawFilesEnabled` | Requires document understanding + document compute + a code-interpreter base URL; `api.bicep` emits the env var only when all three hold. Uploads a document's **original bytes** to the sandbox instead of Content Understanding's parsed text, falling back transparently on unsupported/oversize/failed uploads. Had **no Bicep parameter at all** until now, so it was implemented but unreachable from a normal `azd` deploy |
| Azure Monitor alerting baseline | n/a (infra only) | none | `enableAlerts`, `alertEmail` | Action group + api-5xx / Cosmos-429 metric alerts. An action group with **no** receiver is legal ARM and notifies nobody — see the note below |
| Key Vault purge protection | n/a (infra only) | none | `keyVaultPurgeProtection` (`AI4IA_KEYVAULT_PURGE_PROTECTION`) | None — but enabling it is **irreversible**, and it reserves the vault name for the soft-delete retention window, which blocks teardown-and-redeploy of the same environment name. Default `false` for that reason; see the note below |
| Durable workflow execution | `AI4IA_DURABLE_WORKFLOWS_ENABLED` | none | `enableDurableWorkflows`, `durableTaskSkuName`, `durableWorkflowTimeoutSeconds` (`AI4IA_ENABLE_DURABLE_WORKFLOWS`, `AI4IA_DURABLE_TASK_SKU`, `AI4IA_DURABLE_WORKFLOW_TIMEOUT_SECONDS`) | **Provisions a paid Azure resource** (Durable Task Scheduler + task hub); the azd token allows a per-environment opt-out. Also requires `AI4IA_SESSION_STORE=cosmos`, a region that offers `Microsoft.DurableTask`, and that provider registered. See the note below |
| Streamed tool loop | `AI4IA_GATEWAY_STREAM_TOOL_LOOP` | none (read server-side only) | none — API-only setting | None. **Default `true`, i.e. ON**, because OFF is the defect it fixes: a turn that calls a tool would again run every model round trip to completion before emitting anything. It is a kill switch, not a feature gate — it exists so a streaming regression in the one path every chat request takes can be rolled back by an env var instead of a deploy. Off restores the previous wire bytes exactly: the runtime takes the non-streaming `gateway.complete` path and the router emits a single terminal content delta |
| Per-invocation tool approval | `AI4IA_TOOL_APPROVAL_MODE` (`always` \| `tainted` \| `off`) | none (prompt renders from the stream) | none — API-only setting | None. **Default `always`, i.e. ON**; this is the one row in this table that is a security control rather than a feature, so its safe default is *enabled*. See the note below |

**Atomic application admission is not a routine enablement switch.** The source
implements bounded owner-scoped reservations and an existing-usage-partition
Cosmos CAS adapter without a create/upsert path. No state is initialized merely
because an owner authenticates; new sign-ups are refused until an operator
bootstraps them. Activation is gated on an operator-authored
`hard_quota_rollout_v1` record whose evidence the owner has approved. That covers
a rehearsed drain of every non-enforcing replica, the create-only operator
bootstrap of the cohort (including the deploy-canary identity), and the recovery
and retention review. The scope is request-count only. Token/dollar caps refuse
because final usage does not prove all proxy/APIM retry attempts; global default
token/USD caps refuse startup. Group-policy `spend` and execution-actor
`restrictions.spend` limits stay **soft** policy restrictions: they are not
hard-enforced and must not be presented as hard caps. Hard durable workers refuse
rather than replay ambiguously, and restricted model/setup actor probes are unavailable. A
rollback to a non-enforcing revision ends the rollout. The local fake is not a
distributed quota. See [the activation contract](../hard-quota-admission.md#request-count-activation-contract).

Numeric soft enforcement remains unchanged. The deliberate exception is that
`AI4IA_ENTITLEMENTS_ENABLED=false` no longer enables an explicitly disabled user:
the known-disabled guard is authoritative in both modes. Existing soft usage
summaries are not the hard admission balance.

**Per-invocation tool approval** is the inverse of every
other row here: leaving it alone is the secure choice, and changing it is what
needs justifying. Gated external/destructive tool calls are held until the user
approves *that call with those exact arguments*, unless an explicit, valid
session/run consent covers the enabled tool. That covers every MCP tool on
both the BYO and official planes, **and** the first-party synthetic capabilities
(`browse_url`, WebIQ searches/suggestions, `run_code`, image generation,
`remember_memory`, `export_document`). Marking a server `trusted` or a tool
`requireApproval: never` still decides whether the model is offered the tool; it
no longer decides what leaves the network, because standing trust is precisely
the authority an indirect prompt injection borrows when a document, a memory, a
web result or a previous tool response chooses an outbound call's arguments.

* `always` (default) — gate every external/destructive call.
* `tainted` — gate only when the turn carried untrusted content (session
  documents, recalled memory, library excerpts, or an earlier tool result in the
  same turn). Keeps a trusted server frictionless on turns with no injection
  surface, at the cost of trusting the turn-level taint bit to be complete.
* `off` — restore the pre-approval-control behavior exactly. Not a supported posture for a
  deployment where users register their own MCP servers.

**What a user actually sees under the default.** Three capabilities prompt on
every use: `browse_url`, `run_code`, and `analyze_attachment`. The model chooses
the destination or program for the first two; the third sends attachment bytes
to the external Responses sandbox. Everything else first-party whose destination is fixed by server
configuration — WebIQ searches/suggestions, image generation, `remember_memory`,
`export_document` — prompts *only* on a turn that carried untrusted content, so an
ordinary "search the web for X" or "remember that I prefer Y" is not interrupted.
That relaxation is declared per tool (`ToolSpec.injection_only_risk`), not
operator-configurable, and never weakens a call below `tainted` strength.

**Workflow runs require explicit authority, too.** Direct and durable runs no
longer silently opt out through `ApprovalPolicy.off`. A gated call without
run consent fails visibly; the operator can enable the default-off
`AI4IA_TOOL_AUTO_APPROVE_ENABLED` gate so the owner can opt one run in.
The chat `/run_workflow` bridge remains safe-only and never inherits an
unattended run's consent.

**Session/run auto-approval is not an environment-wide bypass.** Setting
`AI4IA_TOOL_AUTO_APPROVE_ENABLED=true` as an azd/repository variable permits the
UI/API opt-in; it does not consent on behalf of any user. Bicep emits the gate to
the API, which validates Entra auth and Cosmos outside local. No resource or RBAC
change is needed. Consent is server-owned, limited to the currently enabled tool
contracts, expiring and revocable. New tools or changed contracts require renewed
consent. Every dispatch still checks ownership, scopes, destinations and budgets,
and keeps activity/receipts with approval provenance. Turning the operator gate
off prevents subsequent auto-approved dispatch, including previously scheduled
runs; it cannot undo an already-running external request.

**Upgrade note:** workflows that previously relied on the blanket unattended
exemption must now explicitly opt in for gated calls. Review the workflow and its
enabled tools before doing so: hostile retrieved content can influence later
calls when per-call prompts are skipped.

The API contracts are owner-scoped:

- `POST /api/sessions/{id}/tool-consent` with `{"enabled": true}` grants consent
  for an existing session; `false` revokes it. It returns the updated session with
  a server-owned `toolConsent` summary (id, scope, grant/expiry timestamps and tool
  count). Generic session PATCH cannot write consent. The lifetime is at most
  eight hours.
- `POST /api/workflows/{name}/run` accepts `autoApproveTools: true` for one run.
  It is not a saved workflow default. Opted-in direct runs and all durable runs
  require an `idempotencyKey`, which gives the caller a run handle before the
  synchronous response is returned. The consent choice is bound to that
  invocation; reusing a direct-run key returns `409` without reexecuting it.
  Durable scheduling retries preserve the original fingerprint.
- `POST /api/workflows/runs/{runId}/cancel` with `{"sessionId": "..."}` revokes
  remaining run authority and requests a stop. It does not undo in-flight
  provider calls; completed and partial receipts remain in the run's messages.
  Poll the status with `?sessionId=...` to include persisted cancellation state.
  A direct run can also be cancelled before its response using
  `POST /api/workflows/{name}/cancel` with `sessionId` and the original
  `idempotencyKey`. A `404` before the run has persisted its claim is not a
  cancellation acknowledgement.

Availability comes from the existing Inspector/tool-catalog and workflow-list
responses as `toolAutoApproveAvailable`. Do not infer it from a frontend env
variable. Receipts distinguish `session`, `run`, `invocation`, `not_required`, and
`operator` approval provenance; `autoApprovedToolCalls` is not the number of
per-call user clicks. Workflows preserve each bounded step receipt separately
from the bounded aggregate (`workflowStepReceipts` on the assistant message).

Approvals are short-lived (10 minutes), single-use, and bound to user, session,
tool and argument digest. "Single-use" is enforced in two independent places,
because they close different holes: the durable record is burned with a
conditional (ETag) write, so two concurrent requests presenting the same grant
cannot both redeem it; and the redeemed authorization is spent the moment it
dispatches one call, so one approval cannot cover a model that emits the same
call repeatedly in a single turn. The one-time grant is delivered once on the
chat SSE stream and is never persisted. After reload, explicit **Review pending
call** rotates the challenge for the same saved operation without extending its
deadline. **Approve and continue** resumes the server-owned invocation, not a
model-generated retry turn. **Deny** records cancellation and clears its
executable payload. Existing pre-checkpoint approvals return an explicit
re-request response before any grant is consumed or model is called.

Interactive continuation is independent of the workflow/scheduling flags and
does not enroll legacy conversations into deletion v1. Private execution state,
its size limits and its lazy retention/cleanup boundary are described in
[the architecture](../architecture.md#per-invocation-tool-approval). Approval
expiry is not a promise of immediate physical payload erasure.

The approval card never silently shortens itself: per-value length shrinks before
any key is dropped, masked values are labelled as hidden-but-sent rather than
shown as content, and anything that still could not be displayed is counted and
surfaced as a warning on the card. Otherwise a model-chosen argument set could
push the destination of an exfiltration out of view while it still went on the
wire.

### Last observed deployment posture

The following is a **2026-09-06 read-only configuration observation**, separate
from template defaults. Repository overrides, running Container App settings,
ARM resources, and scoped gateway/RBAC metadata were compared. It is not a fresh
end-to-end exercise of every modality, toolbox operation, or WebIQ entitlement.

| Control group | Checked-in profile default | Last observed live posture |
| --- | --- | --- |
| Image/video, document understanding/compute, raw/inline compute, Search, Voice Live + tools, custom tools, Web IQ, summarization, official MCP, Foundry toolbox, private tool catalog | `true`, each through its own `AI4IA_*` binding | Enabled |
| Durable workflows | `${AI4IA_ENABLE_DURABLE_WORKFLOWS=true}` | Enabled |
| Session/run tool auto-approval | `${AI4IA_TOOL_AUTO_APPROVE_ENABLED=false}` | Availability gate enabled; users must still explicitly consent per session/run |
| Proxy priority reservations | `${AI4IA_PROXY_PRIORITIES_ENABLED=false}` | Enabled with `1:2` workers |
| Azure Monitor alerts | `${AI4IA_ENABLE_ALERTS=false}` | Enabled with a recipient |
| Speech Voice Live | `${AI4IA_SPEECH_VOICE_LIVE_ENABLED=false}` | Enabled; allowlist includes `speech_voice_live`, while Azure OpenAI remains the default |
| Proxy profiles, Event Hub telemetry, proxy durable async | `false` | Disabled |

The same observation found 115 model deployments across 48 enabled catalog
entries in exact name/version/SKU/region/capacity parity with the `maximum`
profile; Claude remained off. This is temporal evidence, not a portable quota
allocation. The primary GPT-5.2 Global Standard deployment was 500K TPM, but no
Agentic analyzer id was configured.

Run authenticated direct-FastAPI protocol canaries for both voice providers
after any change. Read the
deployed Container App env when you need the current answer; do not infer it from
the profile default.

## Cross-tenant Claude source contract

**Direct-federation mode, source-only and default-off.** The alternative
[existing upstream APIM mode](#existing-upstream-claude-apim) uses a separate
explicit credential contract, never an error-triggered fallback.
This contract does not approve provider terms,
directory objects/consent, roles, capacity provisioning, network changes or live
traffic. An unresolved requirement for private networking blocks activation.
The supported source network mode is explicitly **`public-keyless`**, not Private
Link. The existing Basic v2 APIM does not provide outbound VNet integration;
private endpoints, reachable DNS and an appropriate gateway/network design need
separate approval. Do not choose public HTTPS merely to pass this gate.

`infra/models.json` is the only model/version/region/SKU/capacity inventory.
Its `deploymentTarget: external-claude` rows describe one isolated eastus2
account: Opus 5 version 2 at DataZoneStandard 40, Sonnet 5 version 2 at
GlobalStandard 80 and DataZoneStandard 80, and Opus 5.5 version 2 at
GlobalStandard 40 and DataZoneStandard 40 under the adaptive text-only profile
(see the [platform evaluation](../foundry-platform-evaluation.md#claude-opus-55)).
That account was provisioned on 2026-09-25 through `infra/claude-target.bicep`,
and those original five catalog deployments are unchanged. The October 23
addition adopts four existing successful version-2 targets: Sonnet 5.5
GlobalStandard 80/DataZoneStandard 80 and Haiku 5.5
GlobalStandard 80/DataZoneStandard 27. These are nine reviewed targets, not an
assertion that the upstream account contains no other deployments. Opus 5
has no GlobalStandard row because a separately owned deployment in the same
subscription holds that entire quota counter. These are raw model-specific
standard-capacity units, not fixed PTUs, TPM conversions, a dollar reservation
or current headroom. They must be checked again before provisioning. Do not add
Swedish replicas or duplicate versions to multiply them.
Main-stack Bicep always excludes these rows from source accounts. Existing source
allocations, TTS/realtime, memory and document residency floors are unchanged.

The model path remains **API -> existing SimpleL7Proxy -> existing shared APIM
-> exact target Foundry account**. Source system-MI authentication remains
unchanged for ordinary models. The Claude branch obtains a **user-assigned**
managed identity assertion for `api://AzureADTokenExchange`, exchanges it at the
fixed target-tenant OAuth endpoint for `https://ai.azure.com/.default`, and sends
only the target token to the bound `/anthropic/v1/messages` endpoint. Client,
tenant, destination and auth mode are never selected from request headers.
OAuth exchanges have a 10-second timeout, require a bounded Bearer response with
a positive bounded lifetime, and fail with content-free errors. Every Claude
request exchanges against its exact configured tenant/application/audience;
target tokens are **request-local, not cached**. APIM's built-in MI cache retains
only the source UAMI assertion by client/resource. The existing throttle path
already owns the inbound custom-cache lookup; adding a second lookup violates
the [documented policy limit](https://learn.microsoft.com/en-us/azure/api-management/cache-lookup-value-policy).
No target token survives a tenant/client/endpoint configuration change.
This deliberately adds one authentication round trip and a token-endpoint
availability dependency per Claude request. Allocated model capacity is not
evidence of achieved end-to-end throughput or latency.
Source assertions and OAuth responses are not logged, returned or saved in
application receipts. Claude still cannot obtain attempts-v1 or finite/hard-dollar
admission through a generic chat path.

### Separate approved operator units

The following are distinct approvals and execution steps, not actions performed
by the normal application runtime or by this source change:

1. Confirm network intent and the actual legal entity, country and industry for
   **this target subscription**. Existing application settings are not permission
   to reuse an attestation. Version 2 still requires Anthropic Marketplace terms
   through `modelProviderData`; identity-only authentication does not remove them.
2. In the **source tenant**, approve a dedicated UAMI (`infra/claude-identity.bicep`,
   `createIdentity=false` by default) and a dedicated multitenant application in
   that same tenant. Create its single FIC with issuer
   `https://login.microsoftonline.com/<source-tenant>/v2.0`, subject equal to the
   UAMI **principal/object ID**, and audience `api://AzureADTokenExchange`.
   No password/certificate credential or system-MI substitution is accepted.
   Graph creation/consent is an operator step, never a deployment script fallback.
3. Provision that application's service principal in the target tenant after
   the required consent is approved. A target-tenant member without a directory
   role cannot create a service principal for an application registered in
   another tenant. A user-consent policy limited to verified publishers
   (`microsoft-user-default-low`) also keeps an unverified external application
   off the consent path. So an Application Administrator or Cloud Application
   Administrator must run `az ad sp create --id <application-client-id>` or grant
   admin consent. Subscription Owner is not a directory role and does not help.
   Separately approve a **distinct target-reader identity** whose GitHub OIDC
   trust matches the subject `deploy.yml` presents. The job runs under the
   `production` environment, so with the default subject template the subject is
   `repo:<owner>/<repo>:environment:production`. A `ref:refs/heads/main` subject
   alone fails the reader login. The reader must not be the runtime application,
   UAMI or existing source deployment identity. The readers need the exact app,
   FIC and SP metadata reads plus scoped ARM reads used below. A workload identity
   gets those Graph reads only through an admin-consented application permission,
   which is another target-tenant administrator action. Missing Graph access is an
   explicit blocker; do not automatically add broad directory permissions to work
   around it.
4. Prepare an empty dedicated target resource group and the planned binding.
   Run the target preflight below under its isolated reader profile. It reads
   exact version/SKU offerings, their **offered `usageName`** counter, raw remaining
   quota and modelCapacities for the single requested region; it does not normalize
   version-1 counters or sum replicas. Missing/contradictory dates or retirement
   within seven days refuse new provisioning. This read is not a reservation.
5. After separate capacity/terms approval, use `infra/claude-target.bicep` with
   `provisionClaude=true`, explicit `networkMode=public-keyless` and confirmed legal
   parameters. It creates only the dedicated identity-only account and catalog
   deployments; no full application stack, project, key or learning-account
   mutation. The account name is Bicep-derived. Observe its actual outputs/IDs.
6. After separate access approval, `infra/claude-access.bicep`
   (`grantInferenceAccess=false` by default) creates a custom inference role
   with **only** `Microsoft.CognitiveServices/accounts/AIServices/*` data
   actions and an exact-account assignment to the **target SP principal ID**.
   It has no key/secret/control-plane actions. In a 2026-09-25 live check on
   the dedicated account, a principal that never held a broader role got HTTP
   401 with the documented MaaS-only role (`accounts/MaaS/*`) and with
   `AIServices/endpoints/invoke/action` alone; `AIServices/*` authorized Claude
   Messages within about five minutes. Built-in Foundry User and Cognitive
   Services User (`Microsoft.CognitiveServices/*`) are broader and are not
   inference-only substitutes. A separately approved governed canary is still
   required.

### Exact binding and continuously fresh readback

`AI4IA_CLAUDE_BINDING_JSON` contains exactly these noncredential strings. Keep
real values in operator configuration, never source or a public report. Set the
repository variable (or `azd env set` value) to the raw JSON object. Do not
escape or encode it, and never set `AI4IA_CLAUDE_BINDING_JSON_B64`: `deploy.yml`
and the azd preprovision hook derive that transport, because azd cannot
substitute raw JSON into `main.parameters.json`
([JSON-valued variables](../configuration-reference.md#json-valued-variables)).
The workflow's `fromJSON(...)` target-reader login and `check-claude-binding.py`
keep reading the raw value.

| Binding fields | Required observation |
| --- | --- |
| `sourceTenantId`, `sourceSubscriptionId`, `environment`, `workload` | Exact current source deployment context; no subscription switching |
| `sourceApimResourceId`, `sourceApimPrincipalId` | Existing shared APIM and its unchanged system principal |
| `sourceIdentityResourceId`, `sourceIdentityClientId`, `sourceIdentityPrincipalId` | Dedicated source UAMI; distinguish resource, client and principal IDs |
| `applicationObjectId`, `applicationClientId`, `federatedCredentialName` | Same-source-tenant multitenant app and exact sole UAMI FIC, without secrets |
| `targetTenantId`, `targetSubscriptionId`, `targetResourceGroup`, `targetAccountName` | Dedicated observed target account, never a regional source account or a learning resource |
| `targetPrincipalId`, `targetInferenceRoleDefinitionId` | Target SP bound to the source app; exact custom role definition and account assignment |
| `targetReaderClientId` | Distinct approved read-only identity, not a runtime/deploy credential |
| `networkMode` | Explicit `public-keyless`; absent, private or unknown modes refuse |

The planned binding can identify intended resources for the **pre-creation**
capacity check; it is not evidence they exist. Activation requires actual
observations of every identity/resource/model and policy, not the planned values.
Use an authenticated source CLI profile and an independently authenticated target
reader directory named by `AI4IA_CLAUDE_TARGET_AZURE_CONFIG_DIR`. The helper never
logs in, selects an account, copies a credential cache, follows continuation URLs,
replays a failed read, creates grants, or accepts a saved JSON proof.

```powershell
# Offline configuration shape/scope only; not activation proof.
python scripts/check-claude-binding.py --check
# Before the separately approved target provision (dedicated account group empty).
python scripts/check-claude-binding.py --target-preflight
# After target account/models, app/FIC/SP and role setup; before source provision.
python scripts/check-claude-binding.py
# After source staging or activation; verify real attached identity and APIM routes.
python scripts/check-claude-binding.py --routed
```

The bounded reader allows at most 40 calls, 180 seconds, 1 MiB per response and
8 MiB total. Each process has at most 20 seconds; every CLI request carries the
explicit subscription and fixed profile directory. It verifies exact model,
version, SKU, integer capacity, `Succeeded`, `NoAutoUpgrade`, local-auth disabled,
dedicated ownership, SP/app/FIC and custom-role permissions. The routed check
also reads every referenced current policy fragment, fixed named values and the
non-traceable API-only proxy subscription between stable policy reads. Unknown,
partial, warnings and mismatches are failures; a correct-looking Boolean or
manifest never substitutes for these reads.

APIM's `format=rawxml` readback can change indentation and terminal newlines.
The ARM transport must explicitly send `Accept: application/json` even with that
query: Azure CLI can otherwise export BOM-prefixed raw policy text instead of
the JSON `PolicyContract`. Keep strict JSON parsing and the raw XML value inside
its envelope; do not strip arbitrary prefixes or accept an untyped fallback.
Omit no-op, comment-only `otherwise` branches from authored policy: APIM drops
their comments and reindents the remaining empty text. Do not relax comparisons
of executable expressions or payload values to accommodate that dead branch.
Policy-content comparison therefore ignores only XML comments and whitespace
between elements. Ordered elements, every parsed attribute (including C#
expressions and string literals), and all meaningful body/value text remain
exact. Whitespace inside expressions or payloads is never collapsed. Malformed,
oversized, deeply nested XML, DTDs/entities and processing instructions refuse.
The before/after observations must still be unchanged; semantic comparison does
not excuse a policy update during collection.

Stage source infrastructure with `AI4IA_CLAUDE_EXTERNAL_ENABLED=true` while
`AI4IA_CLAUDE_ENABLED=false`. Main Bicep attaches the preapproved UAMI **alongside**
the system identity, and APIM continues to refuse Claude. `check-model-availability.py`
verifies the external target separately before evaluating source-subscription
models. `postprovision.ps1` requires the routed readback. The deployment workflow
uses an opt-in, isolated target-reader OIDC login with its existing job-scoped
OIDC permission; it performs fresh identity/target reads and repeats route
verification before image rollout, including `provision=false`. Activated CI must
have usable Graph metadata and ARM read authority in both tenants; a successful
operator check from yesterday cannot satisfy it.

Only after target-specific approvals and staged readbacks may the parent/operator
approve setting `AI4IA_CLAUDE_ENABLED=true`, source reconciliation and a bounded
application-path canary. **No live activation or canary is part of this source
contract's completion evidence.** To change a live binding, first disable using
the **old** binding and verify APIM's actual disabled fragment, then change the
binding while disabled. The preflight refuses a changed binding under a live or
unknown auth policy. Roll back advertisement/dispatch, not identity grants or
target data; removing resources/grants requires separate approval.

Single-subscription retirement and capacity reports retain external rows as
unknown and never borrow source inventory/metrics/quota. Production-capacity
selection with enabled external rows refuses unsupported scope. The maximum
planner cannot apply an externally enabled catalog; its source-only plan labels
external coverage unknown. Reader setup cannot claim foreign coverage from a
source-only identity.

### Existing upstream Claude APIM

This alternative uses an already running Claude Messages APIM gateway instead
of the cross-tenant app/FIC/token exchange. The path remains
**FastAPI -> SimpleL7Proxy -> source APIM -> upstream APIM -> Foundry**.
Foundry remains keyless; the upstream APIM owns its managed-identity permission.
The API catalog and native HTTP/SSE adapter share one runtime gate: Claude
admission must be enabled with exactly one authentication mode. A successful
catalog read alone is not proof that a model request works.
The source APIM leaves encoded responses on SimpleL7Proxy's byte-preserving
processor; `application/json` alone does not make gzip bytes UTF-8 text. The API
owns decompression and native usage parsing. A successful Messages response is
terminal even without length/transfer headers, never a reason to replay accepted
work. Ordinary failure handling and the default-absent attempt contract are unchanged.
Do not reuse a personal Azure login, the Desktop subscription key, or a
master/all-API key. Request a separate AI4IA subscription scoped only to the
upstream Claude API. This is an explicitly approved credential operation, not
something the application or this Bicep creates automatically.

The server-owned endpoint must be an HTTPS `*.azure-api.net/claude` base without
credentials or query. The source APIM accepts only catalog-selected
deployment/chat-completions requests from its existing API-scoped proxy
subscription, rewrites to `/claude/v1/messages`, replaces incoming credentials
with its own `x-api-key`, and preserves streamed Messages and tool payloads.
It never exposes upstream `count_tokens` or arbitrary operations. Invalid
configuration refuses without falling back to federation, another model,
system identity, or a direct provider call. Ordinary model routes are unchanged.

To configure the separately approved connection:

1. Store its dedicated key as deployment secret `AI4IA_CLAUDE_GATEWAY_API_KEY`.
   Bicep accepts a secure parameter and stores an APIM secret named value;
   neither FastAPI nor the browser receives the key or upstream endpoint.
   The named value remains present with an inert `disabled` value when the mode
   is off, so common policy references still validate without a credential.
2. Set `AI4IA_CLAUDE_GATEWAY_URL` to the exact upstream base. Keep
   `AI4IA_CLAUDE_EXTERNAL_ENABLED=false` and `AI4IA_CLAUDE_ENABLED=false`, then
   set `AI4IA_CLAUDE_GATEWAY_ENABLED=true`.
3. Run the approved normal deployment. Preflight requires the old Claude route
   disabled before changing its endpoint. Postprovision reads the actual source
   wrapper/fragments, named values and protected secret metadata through bounded
   ARM GETs; it does not retrieve the key. The same route check runs before image
   rollout even when provisioning is skipped.
4. After staging succeeds, approve `AI4IA_CLAUDE_ENABLED=true` and redeploy.
   Verify the advertised catalog and a bounded app-path Messages request.
   Metadata readback is not live inference proof.

Both modes cannot be enabled together. Turning off `AI4IA_CLAUDE_ENABLED` hides
the models and installs the disabled auth fragment while retaining data and the
upstream gateway. Disable and read back the old route before switching
authentication mode or upstream host. Rotation of a dedicated key does not
require deleting models, accounts, the Desktop key or user data.

This mode exposes only the app's reviewed profiles: Opus 5, Sonnet 5, Haiku 5.5,
and adaptive text-only Opus 5.5/Sonnet 5.5. It does not automatically advertise
every deployment on the upstream account. The October 23 Sonnet/Haiku 5.5
adoption reuses the existing gateway and its credentials; it does not allocate
target models or authorize a new federation or access grant.

### Supported application profile and pricing evidence

All five models have documented 1M context and 128K synchronous output. This
application supports exactly two explicit profiles, both with text input and
native `output_config.effort` low/medium/high:

- **Thinking-disabled text/tools** (Opus 5, Sonnet 5, Haiku 5.5): `thinking` is sent
  disabled and the governed function-tool loop is available. An omitted effort
  sends `high` for the original profiles and `medium` for Haiku 5.5.
- **Adaptive text-only** (Opus 5.5, Sonnet 5.5): `thinking` is omitted, which the provider
  treats as adaptive, and the catalog sets `toolCalling: false`.
  - Before dispatch the adapter refuses any tools, any `tool_choice` other than
    absent, `auto` or `none`, and tool calls or results in history.
  - An omitted effort sends `medium` for Opus 5.5 and `high` for Sonnet 5.5.
  - Thinking and redacted-thinking blocks are dropped on both transports and
    never reach SSE events, history, receipts or logs.

For every Claude profile, a `max_tokens` stop, including a thinking-only
adaptive reply, is an incomplete outcome on both transports: fallback text, an
incomplete partial receipt and no automatic memory write. Automatic
summarization folds only a complete reply with text, and a tool call cut off by
the limit is never executed.

Neither profile advertises native vision, xhigh/max or signed-thinking
continuation. Signed continuation is the recorded tool-capable stage of the
[adaptive-thinking profile design](../foundry-platform-evaluation.md#adaptive-thinking-profile-design).
It cannot safely round-trip through the current unified durable history, which
is why the adaptive profile is text-only. Missing/contradictory profile
metadata refuses; no provider-default adaptive fallback is used for a
thinking-disabled row. Historical 4.8 adapter fixtures and prices remain,
without rewriting saved selections or old receipts.

Safe catalog metadata, HTTP parameter validation, adapted payloads, tool
continuations and effective receipt parameters agree on each profile. Publication
and consent bind the full model metadata through their existing environment
digests; ordinary models omit the new default fields to preserve legacy digests.

A model with `toolCalling: false` never receives a tool server-side:

- chat refuses a tool-using or linked agent, including capability slash
  commands such as `/research`, with 422;
- workflow runs and automation refuse the model;
- the injected `load_skill` tool is withheld;
- a published chat source settles its reviewed profile before the user message
  is saved. If contracts can't be offered without tools and no declared
  narrowing applies, it refuses with a stable 422
  `publication_model_tools_unsupported` rather than narrowing silently. A
  declared `request_tools_disabled` narrowing still runs and is recorded.

**Claude Opus 5.5 (evaluated 2026-09-24, live check 2026-09-25).** It is GA in
Foundry, but thinking cannot be disabled: `thinking: {"type": "disabled"}`
returns HTTP 400 at effort `low` and `high`, and so does forced `tool_choice`
(`any` or a named tool). With `thinking` omitted it returns HTTP 200. Do not rely
on the Learn thinking-table footnote that still marks `disabled` as allowed for
this model. Its thinking blocks must round-trip unmodified and are bound to the
conversation prefix, which the text-only profile avoids by never continuing a
tool loop.

USD/MTok directional rates:

| Model | Global Standard (input / output) | US DataZoneStandard (input / output) |
| --- | --- | --- |
| Opus 5 | **5 / 25** | **5.5 / 27.5** |
| Sonnet 5 | **2 / 10** | **2.2 / 11** |
| Opus 5.5 | **4 / 20** | **4.4 / 22** |
| Sonnet 5.5 | **2 / 10** | **2.2 / 11** |
| Haiku 5.5, prompt up to 100,000 tokens | **0.10 / 0.50** | **0.11 / 0.55** |
| Haiku 5.5, prompt above 100,000 tokens | **0.50 / 2.50** | **0.55 / 2.75** |

Exact catalog deployment/SKU, not region alone, selects the rate. Cache reads use
the documented 0.1x input rate, except Opus 5.5 and Sonnet 5.5 at 0.05x
(Sonnet 5.5: 0.10, or 0.11 for US DataZoneStandard). Haiku's threshold includes
uncached, cache-read and cache-write input tokens. The selected tier applies to
the whole call's input and output, not only the tokens above the threshold.
Both tiers are frozen before dispatch; context-free scalar lookups and
aggregated calls without individual tier evidence remain unknown. Cache writes
without evidenced duration remain cost-unknown.
Adaptive thinking tokens bill as output tokens and arrive in `output_tokens`.
The adapter does not request caching. Missing deployment, usage or a lost cache
breakdown is unknown, never free. Cache breakdown is in-process only; no Cosmos
schema or historical repricing is introduced. Shared receipt pricing snapshots
the applicable rates/version before the provider await; monetary/replay activation
gates remain unchanged. These are estimates, not Azure bill guarantees.

Official evidence checked **2026-09-20** (Opus 5.5 and pricing rechecked
**2026-09-25**):
[Opus 5](https://platform.claude.com/docs/en/models/opus-5/overview),
[Sonnet 5](https://platform.claude.com/docs/en/models/sonnet-5/overview),
[What's new in Opus 5.5](https://platform.claude.com/docs/en/models/opus-5-5/whats-new-opus-5-5),
[effort](https://platform.claude.com/docs/en/build-with-claude/effort),
[Opus migration/tool-history requirements](https://platform.claude.com/docs/en/models/opus-5/migration-guide),
[Foundry deployment/version hosting](https://platform.claude.com/docs/en/build-with-claude/claude-in-microsoft-foundry),
[pricing and US DataZone multiplier](https://platform.claude.com/docs/en/about-claude/pricing),
[UAMI/application federation](https://learn.microsoft.com/en-us/entra/workload-id/workload-identity-federation-config-app-trust-managed-identity),
[APIM managed-identity policy](https://learn.microsoft.com/en-us/azure/api-management/authentication-managed-identity-policy),
[Entra keyless inference roles](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/configure-entra-id)
(its MaaS-only custom role did not authorize Claude Messages live; see step 6),
[APIM networking tiers](https://learn.microsoft.com/en-us/azure/api-management/virtual-network-concepts).
ARM target observations, not public lifecycle prose, remain authoritative for
provisioning admission. Offline .NET expression controls are not an Azure policy
compiler, live authorization proof or private-network test.

### October 23 selected direct options and release gate

Source adoption is not deployed availability. The new Claude targets were read
as `Succeeded` at **2026-10-23 20:51 UTC**; no target allocation changes are
proposed. The exact [Sonnet 5.5 contract](https://platform.claude.com/docs/en/models/sonnet-5-5/whats-new-sonnet-5-5)
rejects `thinking: disabled` and forced tool choice. Even `between_tools` requires
replaying signed thinking blocks. AI4IA therefore uses its existing adaptive
**text-only** profile, not a copied Sonnet 5 tool profile.
[Haiku 5.5](https://platform.claude.com/docs/en/models/haiku-5-5/whats-new-haiku-5-5)
explicitly supports disabled thinking through `high` effort; its supported
text/tool profile does not enable adaptive continuation. Catalog-owned
`defaultReasoningEffort` preserves the two new native defaults without changing
the original Claude profiles.

**DeepSeek V4 Flash** adds exactly one source deployment, version `2026-04-23`,
East US 2 GlobalStandard, portable capacity **10 raw units**. The exact
subscription offering at 20:51 UTC was GenerallyAvailable, with inference
retirement `2028-02-20T00:00:00Z`. Its Global counter was **0/250 Count**,
labelled Requests Per Minute; the offering reports 1 and 1,000 per 60 seconds.
The exact model/version/SKU capacity read at **21:07 UTC** also reported 250
available in East US 2; this is an observation, not reserved capacity.
The SKU default of 5,000 is not adopted. Minimum, step and allowed-values
metadata were absent, so ten is a conservative proposal within observed quota,
not proven ARM acceptance or an SLA. Recheck the normal preflight on release;
do not sum mirrored regions or increase quota to hide a refusal.

The [Azure capability reference](https://learn.microsoft.com/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure#deepseek-models-sold-by-azure)
records 1M input context and 384K output. The app uses Chat Completions
`max_tokens`, a 2,048-token application default and text input. The deployed
10-unit allocation was read back on October 23 with limits of 10 requests and
10,000 tokens per 60 seconds. The smaller default leaves room for short prompts;
it is not a guarantee against throttling under concurrency or long input.
Both omitted limits and the browser's existing 1,024-token starter sentinel use
this catalog default; explicit non-sentinel limits retain the existing ceiling
clamp. The 384K model ceiling and allocation stay unchanged. Sampling and
effort controls are not advertised: the bounded initial profile uses the native
reasoning default without assuming that the provider's newer public API effort
aliases apply to this Azure version. Although the provider supports tools,
[reasoning-mode tool continuation](https://api-docs.deepseek.com/guides/thinking_mode)
requires complete `reasoning_content` replay. AI4IA does not retain that text,
so this profile is **text-only**, with tools and tool history refused before
dispatch. Native reasoning text is removed from both JSON and raw SSE deltas;
visible answers, reported model identity and numerical usage remain intact.
Azure's model card recommends production safety evaluation for this model;
the existing Content Safety path is unchanged.

The East US 2 Global Standard retail rates are **0.19 input / 0.51 output /
0.028 cache-read USD per million tokens**, from the exact `1K` meters multiplied
by 1,000, observed October 23. Missing native cache evidence stays cost-unknown,
not an assumption that all input is uncached. No Data Zone or other-region price
is inferred. The fixed Astra/Sol/Luna router and every existing model,
allocation and retirement-sensitive row remain unchanged.

Release stays serialized after the preceding releases and requires the owner's
explicit merge/deploy and paid-acceptance clearance. Proposed acceptance, only
after that clearance: fresh catalog/route and exact deployment readback, then
at most **eight app requests / ten logical model calls**, with at most **2,048 output
tokens per call** and short synthetic inputs. Cover JSON and SSE for all three
options, plus one Haiku calculator loop on each transport. Tools and automatic
memory stay off except that exact local calculator; no external tools, long
100K-token paid pricing probe, retry loop, or unrelated canary sweep. Offline
fixtures cover Haiku's boundary/cache/US Data Zone cases. Confirm visible text,
native usage/model reports, effective settings, no private reasoning and
correct known/unknown cost evidence. Delete only the newly created test
conversations through their owner API and verify cleanup; never enroll existing
records, change retirements or clean up shared resources.
Existing transport retries are distinct from logical calls; this envelope is
not an invoice cap or proof of one physical attempt. Stop on a failed
acceptance case rather than adding a retry/probe loop.

## Enablement notes

### Thin gateway consumer

**Apps-lane cutover (as built, December 7):** production serves through the
gateway-owned `s7p-apps` `/ai4ia/v1` route. The revision
`ca-api-private-slurmfactory--gwon-a0034ff-47739120631` (label `apps-on`) has
served 100% since 03:07 UTC on December 7. Before that, a tested demote to C3
and a re-promote ran (deploy runs 47739668413, 47739773635 and 47739935559),
and the gateway confirmed the per-operation request IDs in APIM.
`AI4IA_APPS_GATEWAY_ENABLED` is true in both the repository variable and the IaC
default. C3 and the `apps-off` revision stay active only as the rollback target
(`operation=apps-demote`). The procedure below is the historical activation
record. The candidate `/ai4ia-prod/v1` route described later is superseded.

The packaged secretless `apps_gateway.json` retains the gateway-issued allowlist
received at 22:04:58Z, projected onto existing AI4IA catalog IDs and their
protocols. It is staged, not live qualification. The API caller is the existing
`id-api-slurmfactory` UAMI; its ACA environment uses subnet `10.241.0.0/26`
without a NAT gateway. That configuration matches gateway ingress admission;
an app-origin accepted call is still required to prove reachability.

Deploy signed API code with `AI4IA_APPS_GATEWAY_ENABLED=false`, retaining the
exact healthy serving revision and its 100% traffic assignment. Only after the
gateway owner's **ai4ia policy live** signal, create an app revision with the
single flag `true`, check live/ready health, and perform one minimal app-origin
call per core operation (chat, Responses, embeddings and OpenAI images), with
no retry. MAI images are an optional additional qualification, not a blocker
for the core cutover. Record only HTTP status, UTC time,
latency, `x-gw-request-id`, `apim-request-id`, `x-gw-partition` and
`x-gw-model`; never record prompts, output or credentials. Classify errors only
by HTTP status and the presence of `apim-request-id`: S7P admission denials
are plain-text 401/403 without APIM/gateway headers; APIM policy JSON codes are
informational, never classification authority. Before committing
the cutover, exercise rollback to the captured OFF revision and then restore
the verified ON revision. Before legacy retirement, setting the flag to
`false` on a fresh process also restores the untouched original selector,
manifest, URL and credential references. Do not delete either rollback
revision or the app-local proxy until this acceptance is complete.

For completed nonstreaming HTTP requests, the API forwards only the four
bounded native gateway headers above. `x-ai4ia-gateway-status` is the actual
upstream HTTP status, distinct from the application status (a library upload
may return 201 after a gateway 200). Require
`x-ai4ia-gateway-call-count: 1` and
`x-ai4ia-gateway-evidence: complete` for a single-call evidence row.
Missing/unsafe headers remain unavailable; multiple dispatches never select an
earlier call's IDs, including when a later dispatch times out. These headers
are transport evidence, not provider model identity, pricing or authorization,
and do not enter telemetry. A streaming HTTP response cannot expose evidence
that arrives after its headers were sent. Use `stream: false`,
`allowTools: false` and `allowAutomaticMemory: false` for fresh-session chat
probes; do not reindex existing owner documents for an embeddings probe.
Normal owner-scoped persistence remains unchanged; the qualification report
contains metadata only.

All app model clients share strict dispatch: chat, Responses, agents/tool
loops, workflow/summarization/memory planning, embeddings/library retrieval and
images. Browser SSE is a nonstreaming-model facade, not gateway SSE proof.
Image edits, FLUX, Claude, realtime/Voice Live, audio/TTS/transcription,
Mistral document OCR, Cohere embeddings, MAI Thinking and Code Interpreter
remain unavailable while selected. Required follow-up operations must be
qualified by the gateway owner, not restored through an app escape path.
The toolbox MCP uses its existing APIM data/tool path, not model inference.
CU, Search, Blob, Cosmos, identity and telemetry control/data planes remain
separate. Retirement of old AI4IA catalog fragments and source wiring is
app-source cleanup only; the gateway owner deletes live APIM/Foundry objects.

Source only, default off. This is the existing shared transport's thin consumer
mode, not a second gateway or authorization system. No model is marked migrated
until an operator supplies and qualifies its exact issued binding. Configuration
shape and exceptions are in the [configuration reference](../configuration-reference.md#thin-gateway-consumer-as-built-default-on).

1. Retain the current dedicated configuration and immutable serving-image
   evidence. Obtain the gateway owner's exact HTTPS base, audience/scope,
   app-caller managed identity and canonical model map. The December 4
   non-secret binding preparation identifies caller
   `39f0bdd7-4df0-4862-858c-fd96208d87cc` and audience
   `api://1fbab12a-6526-44b5-ac43-b8dd54a25256`; the scope is that audience plus
   `/.default`. This is not the proxy identity, a grant, endpoint qualification
   or activation. The issued staging base is
   `https://ca-pegw-eus2-s7p-candidate.thankfulbay-dd5d4573.eastus2.azurecontainerapps.io/ai4ia-prod/v1`:
   caller reachability and /26 ingress are unqualified; c2 owns the
   ingress/identity switch. The complete manifest remains in the GitHub secret,
   not source. Do not copy model bindings from the discovery catalog.
2. With separate release/canary approval, supply the existing private manifest
   setting, clear legacy `AI4IA_SHARED_GATEWAY_DEPLOYMENTS` and
   `AI4IA_SHARED_GATEWAY_SCOPES`, set
   `AI4IA_SHARED_GATEWAY_CONSUMER_MODE=thin` and
   `AI4IA_SHARED_GATEWAY_ENABLED=true`. Keep unsupported capability flags false.
   The existing private API phase/Entra preprovision gates remain. Confirm
   startup validates identity and mappings, then verify only the approved
   operations/models with bounded operator acceptance. Never retry an unknown
   accepted outcome or treat a green source test as live evidence.
3. Explicit dedicated rollback sets
   `AI4IA_SHARED_GATEWAY_CONSUMER_MODE=legacy` and
   `AI4IA_SHARED_GATEWAY_ENABLED=false`, clears deployment/scope opt-ins, and
   retains/restores the original proxy URL, S7P credential and model catalog.
   Old thin JSON may remain inert while off. Returning to versioned shared
   legacy behavior instead requires its original resolved v2 manifest and
   exact opt-ins; thin JSON cannot enable legacy shared routing.

**Release gate:** this change touches `app/**`, `infra/**` and
`.github/workflows/deploy.yml`. Merging to `main` matches `deploy.yml`'s push
filters, can reconcile infrastructure and builds/deploys a new API revision
under its existing admission gates. Documentation changes also match
`pages.yml`'s main-push filter. A local commit is neither deployment approval
nor a live flag switch. Preserve the existing release freeze/private-migration
rules; no C3 identity/routing changes are part of this mode.

**Transitional local dependency characterization**
(paths are relative to the repository; function names identify the seams):

| Dependency | Selected thin behavior |
| --- | --- |
| `app/api/src/ai4ia_api/catalog.py` (`with_gateway_models`, `eligible_options`, `resolve_deployment`) | Retains app capability/runtime/actor and residency admission metadata; substitutes only one logical issued target before resolution, never selects a provider deployment/SKU. Other rows stay unchanged. |
| `app/api/src/ai4ia_api/routers/chat.py` (model selection, `_effective_params`, prompt budget) | App model selection, generation/context limits and owner/tool controls remain. The plain streaming/nonstreaming callers no longer read/pass a SKU for thin routing. |
| `app/api/src/ai4ia_api/gateway/client.py` (`_request_catalog`, request builders, `_post`, `_stream_request`) | Catalog profiles still shape parameters and tool capability; existing admission, evidence and telemetry still wrap dispatch. Thin names do not invoke either shared model-key resolver. |
| `app/api/src/ai4ia_api/main.py` (usage service construction), `app/api/src/ai4ia_api/usage/pricing.py` (`without_models`) | Removes current provider rates only for selected logical models; gateway tariff stays unknown. Unmapped rates and all calculators remain. |
| `app/api/src/ai4ia_api/usage/service.py`, `app/api/src/ai4ia_api/model_evidence.py` | Persists app token/evidence records and frozen unknown estimates, not gateway bills. Existing historical estimates are not rewritten. |
| `app/api/src/ai4ia_api/entitlements/service.py` (`check`, `_check_budgets`) | Disabled-user, rolling request/token and soft monetary checks remain; unknown selected costs cannot prove monetary compliance. Existing soft availability semantics are unchanged. |
| `app/api/src/ai4ia_api/hard_quota/dispatch.py`, `app/api/src/ai4ia_api/hard_quota/coverage.py` | All hard admission/reservations remain, with the logical catalog/unknown prices and no new gateway attempt proof. Unsupported/unpriced bounds still refuse; no hard balance or authority is created. |
| `app/api/src/ai4ia_api/policy/context.py`, `app/api/src/ai4ia_api/publishing/execution.py`, `app/api/src/ai4ia_api/workflows/` | Execution-time policy, reviewed source binding, tool approvals and finite-run monetary checks remain; changed physical/publication assumptions may refuse and need independent review, never silent narrowing. |
| `app/api/src/ai4ia_api/memory/factory.py`, `app/api/src/ai4ia_api/library/ingest_factory.py` | Optional embedding/extraction selection uses the projected app catalog. Mapping embeddings does not change dimensions, stored vectors or embedding-space identity. |

Realtime, Voice Live/avatar, Code Interpreter and `gpt-audio` remain explicit
app-managed exceptions; image/audio/OCR/Decision/Claude and Foundry
management/agent APIs keep their current contracts. Thin mode adds no remote
resource, billing integration or gateway management client.

#### Unmerged-branch canary image preparation (design only)

Qualification needs an image containing the reviewed thin-consumer commit;
the existing C3 image contains the previous client and cannot prove this path.
Do not merge `app/**` merely to obtain an image. No build, image push, workflow
dispatch, credential change or revision mutation is authorized here.

Existing workflow analysis:

| Existing path | Why it cannot stage an unmerged-branch canary today |
| --- | --- |
| `.github/workflows/docker-build.yml:24-39` | PR and filtered main-push triggers only, no manual dispatch. Jobs use `contents: read`; `push: false` / `load: true` produce local content-addressed IDs, not an ACR digest or deployable image artifact. The retained metadata explicitly says unsigned/no registry digest. |
| `.github/workflows/app-ci.yml` | PR validation/test workflow, not an image publisher. No reusable registry-only branch producer. |
| `.github/workflows/deploy.yml:167-170`, `:189-205` | All producer modes require main; private image/pair additionally require manual dispatch, exact main SHA, private phase and `provision=false`. Their existing registry-only flow does not accept an unmerged source ref. Do not relax those checks. |

Minimal safe preparation is a local, **unexecuted** OCI build recipe from a
clean exact reviewed commit, using the existing API Dockerfile/build context
and pinned bases/lockfile. In a separately approved isolated build environment,
bound it to one `linux/amd64` API image, at most 20 minutes, with no Azure
credentials and no environment/secret build arguments:

```powershell
# Design only: replace both placeholders after review; do not run as activation.
$expected = '<reviewed-40-character-thin-consumer-commit>'
$out = '<private-existing-absolute-directory-outside-repository>'
if ((git rev-parse HEAD).Trim() -ne $expected -or (git status --porcelain)) {
    throw 'Build requires the exact clean reviewed source.'
}
docker buildx build --platform linux/amd64 --file app\api\Dockerfile `
    --output "type=oci,dest=$out\api-canary.oci.tar" `
    --metadata-file "$out\api-canary.metadata.json" app\api
if ($LASTEXITCODE -ne 0) { throw 'Canary image build failed.' }
$metadata = Get-Content "$out\api-canary.metadata.json" -Raw | ConvertFrom-Json
if ($metadata.'containerimage.digest' -notmatch '^sha256:[0-9a-f]{64}$') {
    throw 'Missing immutable OCI digest.'
}
Get-FileHash "$out\api-canary.oci.tar" -Algorithm SHA256
```

Retain the source commit, OCI digest, archive hash, platform, Dockerfile/base
and lockfile hashes, runtime-import check, HIGH/CRITICAL scan and nonempty SPDX
inventory. A local OCI digest is not a registry reference or signed production
proof. Never replace a later registry digest with a local image ID or rebuild
the image while promoting it.

**Remaining staging gate:** there is no existing approved producer that can
publish this unmerged source under the shipping exact-main provenance policy.
A separately reviewed manual-only branch-image producer is needed before
runtime qualification: accept a named ref plus exact expected SHA, verify that
pair before build, build exactly one API image once in 20 minutes, and publish
only to an explicitly approved isolated canary ACR repository. It must output
`<registry>/<canary-repository>@sha256:<registry-readback-digest>` with retained
scan/SPDX/source evidence, run no `azd`, ARM apply, revision, ingress, traffic
or flag operations, and have no push/PR/schedule trigger. Scope permissions to
checkout read plus separately approved registry authentication; do not borrow
the production deploy identity or widen main-ref OIDC trust. Such branch
evidence must not masquerade as the existing production main-run attestations.
No new workflow, grants or trigger changes are implemented by this design.

### Shared gateway canary

The default-off source adapter covers opted-in chat/Responses callers, including
tool loops and background services, and explicitly manifest-bound nonstreaming
JSON embeddings. Existing manifests do not enable embeddings. See the coverage
and exact operation/SKU rules below the
[selector contract](../configuration-reference.md#shared-gateway-canary-default-off).
This is not activation: c2 APIM mappings, a resolved manifest, an attested release
and operator approval are required separately. No images, audio, OCR, Decision,
Claude, video, multipart, realtime or avatar shared routes are supplied.

The [shared-gateway configuration reference](../configuration-reference.md#shared-gateway-canary-default-off)
documents the default-OFF stateless selector, manifest requirements, exclusions,
retry/timeout/cancellation contract and rollback. Do not set
`AI4IA_SHARED_GATEWAY_ENABLED=true` until the gateway owner has supplied the
resolved v2 manifest, synthetic authentication/routing/SSE proof is complete,
and the canary environment and deployment plan have separate operator approval.
The preprovision validator rejects an enabled flag without a resolved manifest
(schema-only fixtures load but cannot enable routing), requires
`apiNetworkPhase=private`, and outside the pilot requires a non-empty
`AI4IA_SHARED_GATEWAY_DEPLOYMENTS` whose every name resolves in the manifest;
a list with the flag off is rejected. API startup rechecks the contract, the
opt-in list against the model catalog, and the caller managed-identity client
ID against the API's existing `AZURE_CLIENT_ID`. The opt-in list alone moves only
the ordinary chat router's stateless final dispatch; tool loops, summarization,
memory planning, document processing, embeddings and the provider-native
image, OCR, Decision, MAI chat, speech, image-edit and transcription routes additionally need their named scope in the API-only `AI4IA_SHARED_GATEWAY_SCOPES`, which is not wired
through Bicep or `deploy.yml` and needs its own reviewed release and canary (see
the configuration reference). The C3/C4 cutover builder refuses that env unless it is absent or the
exact literal empty value, including secret-backed and case-variant names.

The resolved manifest's `gateway.baseUrl` must be the reachable dedicated
bearer-validating SimpleL7Proxy endpoint. It must not point directly to APIM or
AI4IA's existing key-only proxy. Gateway PR #2 source includes a hub-hosted
proxy option configured to validate the caller MI token/audience and allowlist
the caller client ID, then use a separate proxy UAMI for APIM. AI4IA does not
duplicate that proxy. This source
configuration is not proof that the mutable image configured for deployment
contains or loads the same behavior: `UserConfigRequired=false` means
readiness alone does not prove that the caller allowlist loaded. Verify the
exact image provenance and effective loaded auth configuration before treating
caller validation or allowlisting as established. Do not infer the upstream
image's behavior from AI4IA's vendored fork. The current v2 global APIM policy
accepts only the shared proxy UAMI. The gateway owner is working on an
app-facing v2 protocol backed by the existing Catalog 3 partition policy; its
exact compatible source and runtime
behavior remain pending. Proxy deployment, exact caller allowlist and APIM
access, and cross-VNet routing/DNS remain separate dependencies; do not fill
them with guessed values or retrofit the existing key-only proxy as a fallback.

The current `deploy.yml` is production-scoped and is not an approved canary
executor. It reads `AI4IA_SHARED_GATEWAY_ENABLED`,
`AI4IA_SHARED_GATEWAY_DEPLOYMENTS`, `AI4IA_API_ACTIVE_REVISIONS_MODE` and
`AI4IA_API_TRAFFIC_REVISION_NAME` from
GitHub Actions repository variables and the activation manifest from a GitHub
Actions secret; leave all five unset in production so the parameter defaults
remain false, empty, `Single` and empty. Validation refuses `Multiple` unless
`AI4IA_API_TRAFFIC_REVISION_NAME` has a revision-name-shaped value; validation
does not check the actual serving revision. The template emits the supplied
name at 100% (never `latestRevision`). A provision can change a traffic split
or send traffic to a stale pin; it may also create a revision and change other
settings. Any production staged cutover (Multiple
revision mode, a labelled 0% revision, then traffic shifts) requires a
separately approved plan with the deploy workflow frozen for its duration,
because a provision or deploy creates a new revision from the template. Do not configure production values or use this workflow for a
canary. The reviewed plan must name the operator and rollback owner. Execution
remains held for coordinator review of the exact candidate and sequencing and
completion of the independent safety gates; this text is not execution approval.
The isolated-`azd` example is only for a separately approved isolated test
environment; it does not authorize use of either existing API app. Do not use
whole-estate `azd provision` for that pilot. Any pilot must use a separately
provisioned and reviewed API target; neither existing legacy nor web-serving
private API app may be selected or modified. Keep both untouched. A distinct,
separately authorized serving-app change would require capturing its exact
known-good serving revision, template, image and replica settings; it is not
part of this pilot. For an isolated environment, the designated operator would
set `AI4IA_SHARED_GATEWAY_ENABLED=true` and the private
`AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST`, then run the approved operator
provision. The preprovision hook derives the bounded secret transport and the
validator rejects an incomplete/unresolved manifest before provisioning.
Verify only through the separately approved synthetic canary. No production
values are documented or inferred here. Normal, separately authorized non-pilot
rollback follows its own reviewed configuration and revision procedure; it does
not apply to this isolated pilot. Turning `AI4IA_SHARED_GATEWAY_ENABLED` off by
itself is not a pilot rollback: `AI4IA_CHAT_PILOT_ISOLATION_ENABLED=true`
requires the shared-gateway selector, so selector-off fails startup validation.
Do not disable the isolation guard or route to a legacy service as a workaround.
Under the reviewed pilot plan, isolate ingress and stop/remove the pilot, or
restore a previously verified isolated revision after checking its actual ready
serving revision. Revision copy does not revert identity attachments, secrets,
APIM policy/access, or network changes; handle those separately under their
reviewed rollback plans. Follow [automatic and manual rollback](deployment.md#automatic-and-manual-rollback).
There is no silent fallback or hot in-process emergency bypass when the flag
is on. Do not dispatch the production workflow, change settings, or send
traffic without that approval.

#### Production C1/C2 request preparation (offline only)

`scripts/prepare-gateway-cutover.py` constructs, but never submits, a single
Container Apps JSON Merge PATCH per step using API `2025-01-01`.
This is not a deployment executor. The production workflow must remain frozen
during a separately authorized cutover. No merge, cloud write, registry upload
or runtime request is authorized by this section.

The constructor requires matching app and healthy active R0 revision snapshots,
with R0 both latest and latest-ready and identical writable templates. C1
requires `Single`; C2 requires `Multiple` with an explicit named R0 traffic rule.
Ambiguous traffic, labels and stale/template-drifted snapshots are refused.

After authorization, obtain fresh ARM GET snapshots at the same API version.
Use the actual resource ID returned by discovery, not an invented identity:
all snapshots, manifests and generated payloads belong in a restricted,
ephemeral directory outside the repository. They may contain sensitive literal
environment values; do not print, log, commit, or include them in chat.

```powershell
# Read-only capture only; $privateDir must be restricted, ephemeral, and outside
# the checkout. $resourceId and $r0 must come from reviewed discovery.
$url = "https://management.azure.com${resourceId}?api-version=2025-01-01"
az rest --method get --url $url --subscription $sub --output json |
  Set-Content -Encoding utf8 "$privateDir\app-before.json"
az rest --method get --url "https://management.azure.com${resourceId}/revisions/${r0}?api-version=2025-01-01" --subscription $sub --output json |
  Set-Content -Encoding utf8 "$privateDir\r0-before.json"

# These Python commands perform no network access.
python scripts\prepare-gateway-cutover.py --stage C1 --app "$privateDir\app-before.json" --revision "$privateDir\r0-before.json" --resource-id $resourceId --output "$privateDir\c1.patch.json"
```

C1 contains `location` and only this properties fragment; it omits `template`,
images, identities and secrets:

```json
{
  "configuration": {
    "activeRevisionsMode": "Multiple",
    "ingress": {"traffic": [{"revisionName": "<R0>", "weight": 100}]}
  }
}
```

The paired-web C2 constructor is an offline stage, not a promotion writer. It
requires a healthy latest/ready web R0 in `Multiple` mode with its named traffic
rule at 100%, fresh revision-reader rows, a unique suffix, and an immutable
`web-<environment>` digest in R0's exact ACR repository. Take the image from the
independently verified `private-pair` producer receipt; this constructor checks
image syntax/repository identity but does not verify the receipt or provenance.
For example:

```powershell
python scripts\prepare-gateway-cutover.py --stage C2 --service web --app "$privateDir\web-before.json" --revision "$privateDir\web-r0-before.json" --resource-id $webResourceId --suffix web01 --web-image $acceptedWebImage --existing-revisions "$privateDir\web-revisions.json" --output "$privateDir\web-c2.patch.json"
```

`web-revisions.json` must contain the reader rows plus their observation time;
the helper validates the shape, name collisions, and age, but cannot prove
pagination completeness or provenance. The generated body pins the named web
R0 at 100%, preserves configuration and exact writable template intent, and
changes only the web image and new revision suffix. There is no web C2 apply or
promotion consumer.

C3 constructs the literal-manifest R2 offline only for the separately classified
manifest digest documented in the deployment runbook; schema validation alone is
not classification. Its baseline is C2's R1-OFF output (gateway selector absent
or literal `false`, no deployment list or manifest reference). It sets the
selector to `true` and appends the reviewed `--deployments` list (bound to
`--deployments-sha256`) and the manifest literal, preserves every other field and
secret reference, omits `configuration.secrets`, and must pass the API's own
shared-gateway startup and catalog validators. Run it from the same source commit
as the R1-OFF image because the packaged catalog is not hash-pinned.

There is **no C1/C2/C3 apply consumer**. Do not submit generated payloads with
ad hoc `az rest` commands or any other writer. A future apply path must bind
fresh source and manifest hash, re-collect the complete revision inventory,
re-read the exact app/revision state immediately before one write, use
restricted ephemeral handling while preserving exact template semantics, and
retain only an explicit redacted receipt plus verified serving readback.
Metadata-only proof is insufficient. The current CLI rejects snapshot, manifest
and output paths inside the repository, but it does not establish filesystem
ACLs or secure deletion; operators must supply a restricted ephemeral directory
and remove it safely. Do not substitute `az containerapp update --yaml` or
`az containerapp secret set`, both of which retrieve existing secret values.

Offline tests prove C1/C2/C3 request content and RFC 7396 merge semantics, and
verify that C3 refuses non-R1-OFF baselines, unreviewed deployment bytes and
catalog/manifest mismatches. They
**do not prove Azure's internal atomic transition or runtime zero-traffic
behavior**. C1/C2 remain execution-gated on review of the actual payload,
service behavior and Ian's authorization. Verify post-C3 R1 latest/ready,
R0 healthy/active and still 100%, R1 absent from traffic, no latest rule, exact
same image and intended template diff before labeling or testing. A later
traffic correction is not proof of initial zero traffic. Gateway actual-value,
network/auth, token-limit and separately counted runtime checks remain gates.

Reference: [Container Apps Update, API 2025-01-01](https://learn.microsoft.com/rest/api/resource-manager/containerapps/container-apps/update?view=rest-resource-manager-containerapps-2025-01-01).

#### Candidate isolated chat-API pilot shape (not approved)

The pilot must not replace or receive traffic from the serving single revision.
The `AI4IA_PRIVATE_RECOVERY_CANDIDATE` posture is not a chat pilot: its
middleware rejects `POST /api/chat`. A copied API Bicep deployment is not
isolated by default either; it exposes ingress and starts at one replica. Use a
separately reviewed, chat-capable API Container App with no web/domain binding
or production traffic weight, and restrict ingress to an explicitly approved
synthetic caller. Do not use the private recovery candidate as a shortcut or
change the active or legacy API's serving revision.

This shape is only a deployment proposal. Before any write, review and bind
these effects to exact resources and a rollback owner:

The API source now has a default-OFF `AI4IA_CHAT_PILOT_ISOLATION_ENABLED`
candidate guard. It is not wired by normal Bicep and is not sufficient to make a
clone safe: when enabled, it rejects startup unless the app is dev/Entra-backed,
uses process-local sessions and disabled semantic memory, has no external data
store or telemetry endpoints, and has the existing resolved shared-gateway
contract. It also requires legacy model-gateway authentication to be disabled
(`AI4IA_MODEL_GATEWAY_AUTH_MODE=none`, no API key) and skips the legacy
`/openai` posture check only in this mode. Eligible chat is sent only through the
resolved shared-gateway manifest; dispatch guards refuse rather than fall back.
Ordinary mode keeps the SimpleL7Proxy `/openai` validation unchanged. It also
disables document recovery, durable workers, and other
non-chat capabilities; only health, model catalog, session create/list/read/messages,
and plain tool-free `POST /api/chat` are exposed. These controls are source
guards, not ingress/egress firewalls, separate identity/RBAC, or a proof that
the mutable image contains the code. A normal Bicep clone still targets Cosmos
and shares the API identity's existing permissions. Do not select either
existing API app as a pilot target. The source startup guard rejects
`WEB_CONCURRENCY` unless it is `1`, but it cannot prove the ACA replica ceiling,
prevent an explicit command-line worker override, or exclude another serving
revision. Process-local sessions are lost on restart; any restart or revision
switch requires an independently reviewed drain/session-loss plan. The current
templates do not define or verify the dedicated internal environment, ingress
and DNS, or private egress boundary; `external=false` alone does not establish
private cross-environment access.

The pilot Entra gate requires operator-supplied `AI4IA_CHAT_PILOT_ALLOWED_OID`
and `AI4IA_CHAT_PILOT_ALLOWED_AZP` GUIDs; there is no OID default or identity
inference. Use a separate single-tenant pilot SPA registration, setting the
isolated web runtime's `ENTRA_CLIENT_ID` and API `AI4IA_CHAT_PILOT_ALLOWED_AZP`
to that same client ID. Register only the exact pilot HTTPS redirect URI and
grant the minimum delegated consent; do not edit the production SPA's redirect
list or apply tenant-wide admin consent. It validates the exact configured
`oid` and `tid`, tenant-matching
issuer, `ver=2.0`, v2 API-client-ID `aud`, the configured web-client `azp`, and
the delegated `access_as_user` scope. It rejects `sub` fallback and app-only
tokens. Registration metadata and the deployed web scope/client settings
establish intended configuration only; no real token was captured, and no
approved pilot OID is configured. The candidate therefore cannot currently
admit a pilot user.

| Change | Required boundary and effects | Interruption risk and rollback |
| --- | --- | --- |
| Pilot API app and configuration | Create one separate API app from an approved immutable image; apply `AI4IA_SHARED_GATEWAY_ENABLED=true` and the exact reviewed resolved manifest only there. Pilot v2.0 parsing rejects duplicate JSON keys. The pilot requires exactly one alias equal to one catalog model ID, one deployment/SKU target, and only `POST /chat/completions`; extra aliases, SKUs, Responses operations, or direct-name bindings fail closed. `/api/models` uses that exact model-ID/deployment/SKU mapping and dispatch rechecks it. No client schema, web URL, custom domain, serving traffic or production setting changes. Explicitly restrict ingress, scaling, worker/automation capabilities, diagnostics and attached credentials; normal API Bicep defaults do not prove zero user traffic. The pilot client disables environment-proxy discovery and startup rejects proxy environment variables, but this does not prove private egress for other SDKs or the hosting platform. | A separate app avoids replacing the serving Single-mode revision, but an exposed endpoint or inherited worker/credential can still admit unintended work. Under the reviewed pilot rollback plan, isolate ingress and stop/remove only the pilot app after test-data disposition, or restore a previously verified isolated revision. Selector-off alone fails pilot startup validation; do not disable the isolation guard or route to a legacy service as a workaround. Identity, APIM, and network rollback remain separate reviewed actions. |
| Caller identity and data | Use a separately reviewed caller identity with proven narrow RBAC; do not reuse the serving API identity, introduce an unverified caller-identity override, or accept client-supplied identity headers. Normal API Bicep hardcodes `AI4IA_SESSION_STORE=cosmos`; a clone therefore is not an in-memory or isolated store. Use an independently approved test database and narrowly scoped data access, or a separately reviewed test-store implementation; do not silently point the pilot at production Cosmos. Isolate other canonical/derived stores and owner data as well. Chat requests persist conversation data and model calls are billable even with zero user traffic. | An identity/configuration error can affect any resource the identity can access. Remove only the pilot app's attachment/configuration; do not assume copying an API revision rolls identity back. Delete only approved synthetic test data through its owner-scoped procedure. |
| Dedicated proxy and APIM partition | Reuse the gateway-owned dedicated bearer-validating S7P source; do not create an AI4IA proxy fork. The reviewed gateway input must retain the existing shared Catalog 3 partition/routes and add only the approved AI4IA partition. It creates a dedicated proxy UAMI and app, partition APIM identity/secret references and narrowly scoped model roles, plus an APIM policy/service identity update. Exact policy, routes, IDs, model subset and ingress CIDR remain unresolved. | The APIM service identity/policy is shared infrastructure; a mistaken partition or policy update can interrupt existing gateway consumers. Capture exact prior policy and identity state; restore those gateway-owned resources under their change procedure and verify both partitions. API revision rollback alone does not undo these changes or role assignments. |
| Private network and test access | Establish and verify the exact private API-to-proxy path, DNS, ingress and egress restrictions. Current source evidence does not establish VNet reachability; do not infer it from public ingress or a hostname. Keep these options distinct: an ACA private endpoint targets the whole managed environment and requires public network access disabled; Dedicated Plan Management is charged in addition to Private Link, including for a Consumption workload-profile environment. An internal VNet-integrated ACA environment with private DNS is a separate design and does not itself imply a private endpoint. Cost is unverified until the current region/rate and billing mapping are checked; do not sum meters or assert a price. Environment-scoped `Microsoft.App/managedEnvironments/httpRouteConfigs/write` can target any app in that environment, including one with `external=false`, without permission on the target app, and may create an external entry point where the environment/network allows. A momentary absence of routes is not durable isolation. Effective/inherited route-writer RBAC, route-change governance and inbound network controls require review; actual routes, RBAC and network state are unknown. Caller admission and the web-to-API path remain open gates for either design. No web configuration is changed. | Routing/DNS changes can interrupt existing private dependencies. Capture exact pre-state and use a reviewed, scoped rollback; do not add guessed peering, CIDRs or public fallback. |

No separate test job is equivalent unless it exercises the same API deployment,
identity and storage boundary. A separately scoped, default-OFF web
compatibility path now exists: it creates sessions with `toolsEnabled=false`,
sends `allowTools=false` and `allowAutomaticMemory=false`, and blocks unsupported
UI/API paths. It does not choose or verify its backend. A deployment must pair
`CHAT_PILOT_UI_ENABLED=true` with the separately approved HTTPS pilot
`API_BASE_URL` and exact `CHAT_PILOT_API_ALLOWED_HOST` for an ACA internal
FQDN (`*.internal.*.azurecontainerapps.io`). The web route refuses
missing/mismatched or non-internal host pins before fetch and refuses upstream
3xx without retrying or forwarding redirect headers. The hostname must be
selected only after the internal API target is verified. The web auth scope is unchanged;
configured registration values establish the intended API audience,
delegated scope, and web client, but no real access token was captured and the
approved pilot user OID remains unavailable. Flag-off against the pilot still
fails the API guard; flag-on against an ordinary API only sends request denials
and does not create an isolated pilot. The path is not a UI cutover or readiness
claim. Process-local sessions are lost on API restart, and isolation,
identity/admission, endpoint, and rollback gates remain open.
Do not weaken the API guard or change deployed routing. Synthetic API callers
must explicitly disable tools and automatic memory. Keep
request/response capture disabled. The offline
MockTransport matrix validates only AI4IA's request and caller-visible error
boundaries; live tests would be a separately approved, small, billable synthetic
acceptance on this isolated app, never a user canary or a substitute for verified
APIM/S7P policy and network evidence.

Do not change the shared factory base URL, use profile headers as user identity
proof, reuse automatic-memory consent, or provision a review sink. The Settings
notice is an unavailable-state disclosure, not saved opt-in or live capture
evidence. Review/study capture and user attribution remain unavailable pending
separate verified identity, global-deny, consent, reviewer and retention
controls.

### Group policy and reviewed publishing

These are source capabilities, not an approved live identity configuration.
Keep both flags off until the operator has reviewed the mapping and named the
independent reviewer identities. Enabling a flag does not create Entra roles,
assign groups, publish existing assets, or migrate user data.

`AI4IA_GROUP_POLICY_JSON` is a strict version-1 object. `domains` can configure
`models` (catalog categories), `zones` (actual inference processing scope),
`tools` (exact canonical governance names), `documents` (read, upload, process,
compute, export, share, annotate, memory, analyzers, index), `publication`
(submit, review, consume), and `admin` (explicit operation names).

Set the repository variable (or `azd env set` value) to that raw JSON, unescaped
and unencoded, at most 64 KiB. The deploy workflow and the azd preprovision hook
derive `AI4IA_GROUP_POLICY_JSON_B64`, the only form azd substitutes into
`main.parameters.json`, and Bicep decodes it, so the API receives the exact raw
value. Never set the transport yourself: `validate-feature-prereqs.py` refuses a
transport that does not decode to the raw variable byte for byte. Before this
transport existed, any policy containing a quote failed `azd provision` before it
changed anything
([deployment §7.18](deployment.md#718-provision-infrastructure-fails-immediately-error-unmarshalling-bicep-template-parameters)).

Each configured domain requires `default`; it has `allow`, `deny`, and optional
`restrict` lists. Its optional `mappings` list uses an exact `claim` of `roles`
or `groups`, an exact `value`, and the same rule fields. Grants union within
the existing individual/server ceiling, restrictions intersect, and denies win.
Unknown values never become wildcard grants. App roles are the case-sensitive
**claim values**, not directory app-role GUIDs. Groups are exact object IDs.
Malformed, oversized or overage claims cannot restore an unrestricted domain.
There is no Graph lookup or fallback membership inference.

An illustrative mapping structure (the role strings below are examples, not
roles this repository creates or assigns):

```json
{
  "version": 1,
  "domains": {
    "publication": {
      "default": {"allow": ["consume"]},
      "mappings": [
        {"claim": "roles", "value": "example.publisher", "allow": ["submit"]},
        {"claim": "roles", "value": "example.reviewer", "allow": ["review"]}
      ]
    }
  },
  "adminCeiling": []
}
```

`spend` has a `default` limit object and optional claim mappings with `limits`.
The fields match existing entitlements; numeric limits take the minimum of
individual, default and matched restrictions. An unrestricted admin's own
individual entitlement never applies (see
[admin identities](../configuration-reference.md#required-deployment-ownership-values)),
but the `spend` default and matched restrictions still compose onto it: the
shipped policy has none, and exempting admins from a future group restriction
needs its own decision. Usage accounting remains soft:
concurrent work can overshoot, and missing usage/prices are not a bill cap.
Active policy reads distinguish unavailable state from permission. The existing
hard-admission gate, reservations and activation restrictions are separate.

Mapped administration is per operation and additionally intersects
`adminCeiling`, which defaults empty. Existing bootstrap identities and the
configured admin secret remain explicit; group membership does not set a global
administrator flag or proxy priority. Identified usage requires
`admin.directory.read`; entitlement-enriched views require
`admin.entitlements.read`; official MCP refresh is separate from inspection.
A publication reviewer cannot administer entitlements by virtue of review.

Publishing preserves owner/name draft keys and adds conditional revisions.
Owner submission freezes source, audience, model/version constraints,
dependencies and supported tool profiles. A different authorized reviewer
decides that exact snapshot; the freshly authenticated owner then activates it.
Concurrent edits or changed tool/resource/model metadata require a new review.
Only the current active version executes; old receipts and immutable decisions
remain historical. Withdrawal/deletion cannot resurrect through name reuse.

Required contracts cannot disappear. Optional contracts can narrow only for an
explicit supported reason such as an empty selected document scope or a
request-level tool prohibition; discovery failure or unknown metadata is not
such a reason. Receipts and consent bind both the approved profile and actual
subset. `skillMode: "excluded"` is an explicit reviewed no-skill profile;
`"versioned"` requires an explicitly versioned official resource when a loader
is offered. Neither option copies skill bodies, private MCP credentials or
unreviewed private dependencies. Required skills cannot be excluded.

Public means **tenant-visible**, never anonymous. Consumer ownership, current
claims, model/tool permissions, approvals, destinations and budgets are checked
again before dispatch. The publisher's authorization does not transfer.
Current claims mean the current verified token until expiry, not instantaneous
directory revocation. Unattended group-dependent work requires fresh interactive
authorization; queued claims and last-login membership are not authority.
Expiry stops the next protected dispatch, not accounting, status or cleanup
for already accepted work.

Optional `canaryActor` and `evaluationActor` markers each contain exact
`tenantId` and `subject` values and must designate different identities. They
grant nothing. They require a current non-admin, non-publisher model-only policy,
explicit tool/data denial, and applicable numeric limits. Actual model
dispatch additionally requires the real owner-bound one-shot fresh-v1-session
guard with tools and automatic memory prohibited. The monitor is sentinel-only
and bounded to 64 output tokens; authored evaluation has a separate bounded
single-prompt profile and at most 256. Other model/tool/media paths are refused.
`GET /api/execution-capabilities` is a current compatibility observation, never
a bearer grant. Missing profile, policy, v1 readiness or real guard is not ready.

Each execution-actor marker may explicitly opt into a `restrictions` block.
Its required `models` list contains exact categories from the authoritative
model catalog, never deployment names. Its required `spend` object uses the
existing strict entitlement fields and must contain at least one applicable
numeric request/token/cost limit; a compute-only limit is insufficient.
These are existing **soft** limits, not reserved tokens, hard admission or an
Azure bill cap. Numeric values intersect the owner, shared defaults and matched
claim caps by minimum; any disabled flag remains disabled.

The block intersects the current model domain and materializes empty tools and
documents for that exact authenticated tenant/subject/owner only. An omitted
ordinary domain is unrestricted, so narrowing it for the dedicated actor is a
restriction, not a grant. Existing denies, restrict sets, unavailable state and
incomplete claim evidence cannot be removed. Admin/publication domains are not
erased: an underlying administrator or publisher still fails the actor envelope.
Ordinary users retain their existing model, tool, document and privileged
operation behavior. No directory role/group, caller profile selector or writable
user grant field is introduced.

For example, separately approved roleless/no-group monitor and realtime
identities can coexist without restrictive shared defaults. This synthetic
schema illustration is **not an activation configuration or approval of limits**:

```json
{
  "version": 1,
  "canaryActor": {
    "tenantId": "<approved-tenant-guid>",
    "subject": "<dedicated-monitor-service-principal-object-guid>",
    "restrictions": {
      "models": ["chat", "chat-fast"],
      "spend": {"requestsPerMinute": 2}
    }
  },
  "realtimeCanaryActor": {
    "tenantId": "<approved-tenant-guid>",
    "subject": "<distinct-realtime-service-principal-object-guid>",
    "restrictions": {
      "models": ["realtime"],
      "spend": {"requestsPerMinute": 2}
    }
  }
}
```

`evaluationActor` supports the same explicit block but remains a separate
authenticated profile. Omission or `null` preserves the previous behavior and
policy digest: the existing envelope must still be satisfied by ordinary
policy/entitlement composition. Previously incompatible shared-default
configurations do not become compatible automatically. Empty model lists
deny model access; the unchanged envelope refuses an unrestricted catalog.
Unknown categories/fields, malformed blocks and missing applicable limits
fail closed, including configured JSON while policy evaluation is paused.
Enabled actor spend requires both existing soft entitlements and usage metering
at startup. Restrictions participate in current catalog/tool filtering and
configuration digests; an in-flight explicitly restricted actor refuses changed
or removed configuration instead of falling back to ordinary authority.

If current policy becomes malformed or unknown after startup, authentication
still binds the verified owner for canonical session/message reads, accepted-work
accounting and owner-resumed cleanup. The request retains explicit policy
unavailability and any known restricted profile; model/tool catalogs and
protected operations fail unavailable rather than returning a healthy empty
catalog or falling back to ordinary authority. Restoring or pausing policy
cannot authorize protected work in that failed binding; a later authenticated
request must resolve valid current policy. Invalid startup configuration still
fails, and valid actor changes are refreshed even for previously ordinary users.

The distinct optional `realtimeCanaryActor` marker uses the same exact
`tenantId`/`subject` shape but selects only `realtime-setup-canary`. All three
markers must differ. It requires a model domain restricted to `realtime`, empty
tool/document permissions, current non-admin/non-publisher claims and applicable
limits, plus the server's GA selection. Every non-realtime metered surface is
denied. The real factory guard permits one resolved application-relay opening,
one exact setup update, no audio/responses/tools/agent/session context, and only
ordered setup acknowledgements within a 15-second processing deadline that also
covers connection establishment. Current authority is rechecked before frames
are sent or delivered. Socket close and accounting still finish after processing
stops. This is not a provider bill cap.

`GET /api/canary/realtime-capabilities` is the separate setup compatibility
reader; a caller profile/query/header cannot select actor authority. An absent
marker is inert, and pausing group evaluation with a marker still configured
refuses the restricted actor rather than making it an ordinary caller. Keep
explicit policy JSON valid while paused. Before removing an actor configuration
entirely, revoke its API access or disable its individual entitlement and retire
outstanding credentials; an application cannot infer an identity removed from
its configuration after a restart. These are source contracts, not approval to
create actors, change federation, select GA or run a paid canary.

### Resumable conversation deletion

Do not enable this as an ordinary convenience flag. The [deletion
runbook](conversation-deletion.md) defines the separately approved cutover evidence,
minimal retained coordination records, unresolved-upload recovery limits, and
single-write-region/no-TTL startup checks. The template creates no approval record
and merging source starts no reconciler.

The enabled mode never enrolls unversioned conversations: their owner's delete
is the existing 204 best-effort cascade, with no retained status, and any
protocol marker fails closed. Only conversations created under the new protocol
participate. An owner's Delete runs at most six bounded cleanup passes for that
conversation in that page; otherwise owners explicitly resume cleanup, and
opening or refreshing status never runs it.
Disabling the gate pauses new protocol work but does not remove v1 access/write
guards, tombstones or fences. Rolling back to binaries that ignore the protocol
is unsafe once v1 data exists. Existing-record migration, production retention
approval and unattended reconciliation remain separate work.

### Applying runtime-contract changes

New image gates and the
Search-region metrics endpoint are emitted by
Bicep. Release these changes through the normal **provision and deploy** path,
not an API-image-only deployment that skips configuration reconciliation.
The recorded live observation above belongs to its stated deployed commit;
it does not claim these later code/IaC corrections are already live.

Disabling media generation stops new work; it does not authorize deletion of
retained Azure resources or artifacts. An enabled nonlocal media feature with
missing durable storage fails startup rather than silently using a per-replica
artifact store.

### Voice Live

Set:

```text
voiceLiveEnabled=true
voiceLiveToolsEnabled=true        # optional
```

The Origin allowlist is **derived, not configured**: Bicep always folds the
deployed web origins (the Container Apps default FQDN, plus `webCustomDomain`
when one is bound) into `AI4IA_REALTIME_ALLOWED_ORIGINS`, so enabling Voice Live
in a new environment needs no hostname entry and cannot inherit a stale one from
another tenant. Set `AI4IA_REALTIME_ALLOWED_ORIGINS` only to add *extra* origins
(it is union'd with the derived set, never a replacement).

The browser connects directly to the API ingress for `/api/voice/live`; the API
relay validates auth and Origin, resolves the realtime deployment from the model
catalog, and opens the upstream socket through the model gateway. An empty Origin
allowlist is allowed only in local.

The upstream socket is `FastAPI -> APIM -> Foundry`. It does **not** traverse
SimpleL7Proxy because that worker does not support WebSockets. The relay's APIM
subscription is scoped to the realtime API only. The APIM plane must be the
WebSocket-capable Basic v2 service; the retired Consumption SKU did not support
WebSocket APIs at all. Startup fails closed when the `/openai` URL or distinct
realtime subscription key is absent or malformed.

Basic v2 capacity 1 has an approximately $150/month base cost before calls and is
a single-region, single-unit production gateway. It is now the only APIM service in
the environment — the prior Consumption service has been deleted.

### Staged GA Realtime

**Source-ready is not activation.** The GA adapter and conditional APIM objects
ship with `realtimeGaEnabled=false` and `realtimeProtocol=preview`. The default
realtime model is unchanged. The separate [model migration](#ga-voice-model-migration)
below prepares desired inventory changes; it does not activate these flags or
prove a deployed model version. All live work requires separate approval under
[`deploy-with-an-agent.md`](../deploy-with-an-agent.md).

[Anonymous uptime monitoring](deployment.md#anonymous-uptime-monitoring) does not
open a realtime session, select `ga`, or establish voice acceptance. The former
scheduled model/setup monitor was removed. The audio, tools, interruption,
persistence, cutover and rollback acceptance below remain separate.

1. Reconfirm the intended catalog deployment's current offering, entitlement,
   regional capacity and lifecycle evidence. The existing GA `gpt-realtime`
   deployment can be the protocol canary target; staging does not require a
   speculative replacement model. Do not infer a shared or duplicated
   cross-region quota pool from equal availability counters.
2. With approval, stage `AI4IA_REALTIME_GA_ENABLED=true` while leaving
   `AI4IA_REALTIME_PROTOCOL=preview`. Provision and verify the separate
   `openai-realtime-ga` WebSocket API, generated `onHandshake` policy, scoped
   subscription and API secret before updating callers. Existing APIM identity
   and account-scoped role assignments are reused. Check that legacy, model,
   Speech and MCP credentials cannot authorize the GA API and vice versa.
3. Use an approved isolated API environment/revision with
   `AI4IA_REALTIME_PROTOCOL=ga` for a non-sensitive authenticated canary. Confirm
   `/api/voice/live/config` reports `openaiRealtimeProtocol=ga`, then correlate
   the run with the relay completion's `protocol=ga` and the GA APIM handshake.
   The existing voice canary's provider name alone does **not** prove GA coverage:
   both versions use `azure_openai`, and a browser `?protocol=ga` does not select
   it. Exercise microphone/audio and transcript output, session/persona linkage,
   governed tool opt-in and denial, interruption/truncation, close/error cleanup
   and persisted conversation turns. Repeat the unaffected preview and Speech
   controls. Offline fixtures and management-plane reads cannot satisfy this step.
4. Only after approved live evidence and an explicit cutover decision, change
   the intended callers' server selection to `ga`. Keep the preview API, URL/key
   and last known-good application image for a bounded rollback window; record
   owner, canary results, target and rollback conditions.

**Rollback:** set the server selection back to `preview` and deploy the approved
revision, keeping `realtimeGaEnabled=true` while its resources are retained.
Selection is fixed when each connection is resolved: do not retry or replay an
accepted response/tool/audio frame on another protocol. End affected sessions and
start a new connection rather than silently downgrading an active one. Turning
off the staging gate, deleting legacy resources, changing model versions or
reallocating capacity are separate approval decisions, not automatic rollback.

Issue [#413](https://github.com/ian-t-adams/AI4IA/issues/413) remains open until
approved live protocol canaries, cutover/rollback evidence, the realtime-model
lifecycle decision and any approved legacy cleanup are delivered. The GA TTS
item was completed separately by [#492](https://github.com/ian-t-adams/AI4IA/pull/492):
the existing mini-TTS deployment is version `2025-12-15`, and an authenticated
application speech request returned structurally valid PCM/WAV. This does not
prove audio quality or GA realtime acceptance. Contradictory public versus
subscription realtime-version observations must not be silently reconciled
into a new retirement date. The
[configuration reference](../configuration-reference.md#staged-ga-realtime-protocol)
documents the exact wire boundary and prerequisites.

### GA voice model migration

**Phase 1 approved for merge (owner, 2026-09-26).** This is phase-1 source for
[#413](https://github.com/ian-t-adams/AI4IA/issues/413). Merging it to main
provisions the three GA-only deployments below through deploy.yml's
`azd provision`. It is not a live realtime canary result, a GA protocol cutover,
or completed cleanup: keep `AI4IA_REALTIME_PROTOCOL=preview` until a separately
approved cutover, so preview users see no new model. The TTS upgrade
already shipped in #492; this candidate preserves it rather than scheduling it
again. It also preserves the retired-model removals and default-off external
Claude integration from current main.

| Desired entry | Phase-1 source posture |
| --- | --- |
| `gpt-realtime-2` / `2026-05-06` | Runtime-disabled (`runtimeEnabled: false`) ahead of the authoritative subscription inference deprecation `2026-10-31T00:00:00Z`: no preview, GA or HTTP route and no listing. The eastus2 / GlobalStandard / baseline 10, maximum 10 and pool metadata stay as desired inventory until the separately approved phase-2 removal. |
| `gpt-realtime-1.5` / `2026-02-23` | Added only in the old model's eastus2 footprint, GlobalStandard baseline 10. `requiredRealtimeProtocol=ga`; no unverified maximum, pool, additional region or production-profile values. The maximum profile uses the existing portable-baseline fallback, not a new quota assertion. |
| `gpt-realtime-2.1` and `gpt-realtime-2.1-mini` / `2026-07-07` | Two additional GA-only choices, each eastus2 GlobalStandard baseline 10 with no maximum, pool, extra region or production-profile values. Full 2.1 is the subscription-verified successor to RT2, not an in-place version upgrade. |
| `gpt-4o-mini-tts` / `2025-12-15` | Already deployed and structurally validated by #492. Preserve the same eastus2 name, SKU, baseline 10, maximum 600 and pool metadata; no additional upgrade, overlap deployment or capacity change. |
| Existing `gpt-realtime`, `gpt-realtime-mini`, `tts-hd` | Unchanged models, versions, footprints and defaults. Speech Voice Live keeps its independent managed-model subset. Its own Microsoft-hosted `gpt-realtime-1.5`, `gpt-realtime-2.1` and `gpt-realtime-2.1-mini` entries, added 2026-10-02, never use these deployments or their GA gate. |

**RT2 owner decision, 2026-09-23:** preserve user choice rather than runtime-disable
the existing deployment from a public reference date. The authoritative
subscription `models/list` observation in
[retirement report run 35722868193](https://github.com/ian-t-adams/AI4IA/actions/runs/35722868193)
is dated `2026-09-22T11:42:21Z`. Its inventory covered 90 deployments with zero
unknown and zero omitted; for RT2 `2026-05-06`, eastus2 GlobalStandard, it records
Preview, deployed Succeeded without drift, and both `skus[].deprecationDate` and
`deprecation.inference` at `2026-10-31T00:00:00Z`. That is dated subscription
evidence, not a fresh inference test or a claim about this candidate's inventory.
The public August 31 reference file/table remains unchanged and separately labeled.

**Retirement follow-up, 2026-09-26:** RT2 is now runtime-disabled
(`runtimeEnabled: false`), as the owner decision above required. From
`2026-10-24T00:00:00Z`, the existing seven-day retirement policy treats new/changed
targets as unsafe; exact Succeeded reconciles only warn. The change therefore
had to be **merged and deployed before `2026-10-31T00:00:00Z`**; do not re-enable
the row. The default `gpt-realtime` and `AI4IA_REALTIME_PROTOCOL=preview` are
unchanged. Saved RT2 choices are refused explicitly rather than rewritten, and
the retained deployment carries no route. The change introduces no automatic
runtime date cutoff. Phase 2 resource/desired-row removal still needs its own
approval.

**Successor evidence, 2026-09-23 approximately 12:55 UTC:** the owner supplied
read-only subscription model lists for eastus2 and swedencentral. Both
`gpt-realtime-2.1` and `gpt-realtime-2.1-mini` `2026-07-07` are
GenerallyAvailable with inference through `2027-07-31T00:00:00Z`. Full 2.1 offers
GlobalStandard and DataZoneStandard; mini offers GlobalStandard only. Each
GlobalStandard counter reads 0/10 in both regions. Equal counters do not prove
independent quota pools or permit duplicate regional allocations; this source
chooses only the approved eastus2 portable baseline, not a maximum or Data Zone.

**Fresh provisioning evidence, 2026-09-26 at 16:31 UTC (read-only):** the eastus2
subscription model list offers all three additions at their catalog versions as
GenerallyAvailable GlobalStandard models. Their deprecation dates are
`2027-08-24T00:00:00Z` for 1.5 and `2027-07-31T00:00:00Z` for 2.1 and 2.1-mini.
Each `OpenAI.GlobalStandard.<model>` counter reads 0/10 in eastus2 and
swedencentral. Whether a counter is regional or subscription-wide, each single
10-unit deployment fits and leaves zero headroom. The preprovision preflight,
`scripts/check-model-availability.py` with the maximum capacity profile,
reported no blocking problem in any catalog region.

Those lists offer RT2 only as `2026-05-06`, with the October 31 inference date:
there is **no in-place newer RT2 version**. `gpt-realtime-2.1` is the verified
successor. They also offer `gpt-realtime-mini` `2025-10-06` with inference through
`2027-04-06T00:00:00Z`, later than the catalog's `2025-12-15` version
(`2026-12-15T00:00:00Z`). Record that discrepancy without changing the existing
mini pin or treating it as an approved downgrade.

The [Learn audio-model table](https://learn.microsoft.com/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure#audio-models)
identifies both 2.1 models as minor RT2 updates with improved silence/noise
handling. Its public preview label differs from the subscription GA observation;
keep those evidence scopes distinct. Its 32,000-input/4,096-output limits also
differ from the broader 2.x overview's 256,000-token context. The new catalog
entries therefore mirror the existing realtime metadata rather than asserting
an uncertain context cap or adding a new reasoning-effort/image-input surface.

The [public GA supported-model list](https://learn.microsoft.com/azure/foundry/openai/how-to/realtime-audio-websockets#supported-models)
names RT2 `2026-05-07`, not this subscription's `2026-05-06`; do not upgrade or
alias that version. The [2.x preview overview](https://learn.microsoft.com/azure/foundry/openai/concepts/realtime-2)
describes reasoning effort, multiple output items and `phase`, stricter instruction
following, and lack of `session.update.truncation` support. The application does
not generate that property; the adapter preserves unrelated explicitly supplied
fields rather than imposing a new model-specific configuration policy. Item phases,
audio and tool events remain observable through the existing protocol boundary.
These source controls do not prove live GA/2.x acceptance or enable a new effort UI.

`runtimeEnabled` is an optional strict Boolean, default true. False means
**operator-disabled for runtime**, not a claim that the provider has retired it.
The row still participates in Bicep desired inventory, allocation/quota and
retirement reporting. `Test-ModelDeployments` keeps its exact inventory check:
there is no stale-name exemption. The runtime-disabled RT2 row stays in desired
inventory alongside the three GA-only additions; phase 2 removes the old resource and desired row together through a
separate reviewed change. Omitting a desired row while retaining its resource
would fail that postprovision check, not constitute completed migration.

The runtime catalog, dev fallback, model/tool lookups, `/api/models`, voice
selector and generated gateway routes enforce these fields. A saved Realtime 2
choice is now unavailable. It, like any other explicitly
runtime-disabled choice, or a GA-only choice after preview rollback, stays visible
as unavailable and requires an available model or Default. No persisted
conversation/model version is rewritten, and there is no automatic substitution
or protocol downgrade. Unavailable new connections are denied before provider
egress. Already accepted connections are not replayed or migrated.

`provisioningEnabled` is a separate strict optional Boolean, default true for
legacy rows. New candidate rows must explicitly set it to `false` until their
deployment scope is approved. False excludes a row from both the main stack and
the separately invoked Claude-target template before deployment records or
Anthropic `modelProviderData` are constructed. It does not imply
`runtimeEnabled: false`, change runtime catalog availability, or delete an
already-existing deployment. The templates use incremental deployment behavior:
omitting a resource preserves it, so any physical cleanup requires a distinct
reviewed and approved operation. Do not use this flag as proof that an existing
deployment has been removed.

**Required rollout order (separate approvals):**

1. Revalidate exact AIServices model/version/SKU offerings, lifecycle evidence,
   current quota counters, live allocations and the selected capacity profile.
   Regenerate any capacity evidence against this exact catalog hash; do not reuse
   an earlier hash or change the operator's profile. Historical September 10
   capacity observations are not current allocation approval, cross-region pool
   identity, TPM or overlap headroom. The September 23 observations are also dated,
   not reusable provisioning authority for Realtime 1.5, 2.1 or 2.1-mini.
2. Read back the staged GA APIM API, policy, scoped subscription and API-secret
   wiring on the **pre-migration desired catalog**, leaving production
   `realtimeProtocol=preview`. Use the existing `gpt-realtime` on an approved
   isolated GA API revision to establish the protocol baseline described above.
   A deployment whose GA infrastructure is not yet staged needs separate staging
   approval first. Do not run this candidate's full provision before approving
   its new realtime allocation. RT2 was still selectable at this step; the TTS row is unchanged
   from the accepted #492 release and needs no second migration.
3. After that evidence and explicit owner approval, reconcile the phase-1 desired
   inventory, retaining Realtime 2 while provisioning the approved GA-only additions and preserving
   the accepted TTS deployment. Read back exact resource IDs, names, versions, SKU/capacity,
   provisioning state and active image references. Confirm Realtime 2 retains its
   exact desired version/allocation, and after the retirement follow-up has no
   preview or GA serving route, without enabling the server's GA selector.
   None of these management-plane observations prove inference.
4. On the approved isolated GA revision, exercise each newly approved model
   through the app relay and GA APIM route. Exercise audio/transcripts, tools and
   denial, session ownership, interruption/truncation and cleanup, alongside
   unchanged preview and Speech controls. The separate
   [speech output canary](#speech-output-canary) can recheck the unchanged speech
   path only under fresh explicit approval, not by replaying #492's consumed
   allowance. Bind results to the exact catalog,
   deployed version readbacks and application image, not the requested model ID
   alone.
5. Only after accepted results and a separate cutover decision, select `ga` on the
   intended production API revision. Keep the existing `gpt-realtime` default;
   Realtime 1.5, 2.1 and 2.1-mini become available explicit choices, not a bulk preference
   migration. Retain the preview route/key and known-good application image for
   the recorded rollback window.
6. **Phase 2 requires another approval.** Inventory the exact retained Realtime 2
   deployment resource ID, subscription, resource group, account, model/version
   and remaining connections. After live acceptance, prepare the reviewed
   desired-row removal and authorize deletion of that exact obsolete resource.
   Coordinate the source/removal window so an old desired template cannot
   recreate it. No wildcard cleanup, automatic deletion, quota reclamation from
   catalog absence, or issue closure before evidenced cleanup.

**Rollback boundaries:** preview selection can use the retained compatible
`gpt-realtime`/mini models, not the runtime-disabled RT2 or the GA-only additions.
The RT2 retirement deadline applies during rollback too: do not restore a
disabled or expired target. End affected connections
and establish a new one, without replaying a possibly accepted frame.
Do not roll back the already accepted TTS upgrade as part of realtime
rollback. Any later TTS version change is a separately approved operation:
an advertised preview version does not prove an in-place downgrade, immediate
availability or zero interruption. Do not assume spare capacity at a full counter.

The [generated public retirement references](../region-capability-matrix.md#public-voice-model-retirement-references)
come from the same typed evidence file as the source checks, not a manually merged
retirement date. The [official GA model list](https://learn.microsoft.com/azure/foundry/openai/how-to/realtime-audio-websockets#supported-models)
identifies Realtime 1.5 / `2026-02-23`; the
[retirement schedule](https://learn.microsoft.com/azure/foundry/openai/concepts/model-retirement-schedule)
identifies the TTS / `2025-12-15` GA version. TTS keeps the existing
deployment-qualified native `/audio/speech` request through
`SimpleL7Proxy -> APIM -> Foundry`, including the current audio API version and
JSON `model`, `input`, `voice`, `response_format` fields. Its delivered change was
a model-version upgrade, not a rewrite to a different speech protocol.

`pricing.json` keeps the [Realtime 1.5 OpenAI modality schedule](https://developers.openai.com/api/docs/models/gpt-realtime-1.5)
unchanged as reference-only data. The two 2.1 rows use verified public
[Azure Retail Prices API](https://prices.azure.com/api/retail/prices?api-version=2023-01-01-preview)
meters observed September 23, effective July 1, 2026. Filter `serviceName`
`Foundry Models`, `productName` `Azure OpenAI Media`, `armRegionName` `eastus2`,
and `priceType` `Consumption`; select each exact model's `Gl 1M Tokens` meter,
not its `DZ` counterpart. The recorded primary, tier-zero meters use `1M` units
and USD, with exact meter IDs retained alongside the following rates:

| Model | Text input / cached / output | Audio input / cached / output | Image input / cached |
| --- | --- | --- | --- |
| `gpt-realtime-2.1` | 4 / 0.4 / 24 | 32 / 0.4 / 64 | 5 / 0.5 |
| `gpt-realtime-2.1-mini` | 0.6 / 0.06 / 2.4 | 10 / 0.3 / 20 | 0.8 / 0.08 |

All values are USD per million tokens of the named modality. Mini meters were
verified independently; no full-model rate was copied or guessed. Published
mini `DZ` prices do not prove a subscription DataZoneStandard offering.
`retailPricesVerified=true` records public price evidence, while
`azureBillingVerified=false` and `runtimeEstimate=unknown` retain the distinction
from actual billed usage. The reconciled compact price version is
`2026-09-26-voice-avatar-opus55`: it combines these realtime references with
main's GPT-6 Sol/Luna and GPT-5.5 rates, photo avatar meters, Claude Opus 5.5
rates and Claude Sonnet 5 Data Zone rate. Every input numeric rate, the old 1.5
reference and historical receipts are unchanged.

These remain `referenceModalityModels`, never flat `models` estimates. Text,
cached text, audio, cached audio and image rates are not interchangeable. The
current ledger lacks complete modality/cache accounting and a bounded session
envelope, so mixed realtime cost remains unknown; TTS usage is also unknown.
Image prices do not enable an image-input surface. Token/dollar-capped paths
still refuse unsupported bounds; do not weaken admission to obtain a canary result.

### Speech output canary

`scripts/speech-canary.py` is separate from the audio-free WebSocket setup canary.
It requires a checkout and the existing API `aiohttp` dependency. Inspect the
catalog target without credentials or requests:

```powershell
python scripts\speech-canary.py `
  --url https://<approved-api-host>/api/voice/speech `
  --model gpt-4o-mini-tts --region eastus2
```

The default emits `outcome=not_run` and exits 2. **Only after approval**, supply an
existing Entra bearer token through the explicitly named environment variable
(not a command-line token, URL query, azd value, file or committed setting) and
add `--execute --token-env <approved-token-variable>`. It makes exactly one
billable app request using fixed synthetic text, `alloy` and WAV; it never
acquires credentials, calls APIM/Foundry directly, plays or saves audio, changes
resources, or retries.

Use a separately authorized speech caller, not the continuous monitor's
sentinel-chat actor or its setup-only realtime actor. Their fixed request
profiles reject REST speech even when a broader model category is allowed.
`--execute` grants no API permission and does not relax that boundary. This
command reuses the published canary contracts for strict, bounded catalog/report
JSON; it does not join the scheduled monitor or inherit its actor authority.

The request deadline is at most 30 seconds and the outer worker deadline is at
most 35 seconds, including DNS/shutdown. Responses are bounded to 1,000,000 bytes,
64 headers/8 KiB, and 32 RIFF chunks. Success requires HTTP 200, `audio/wav`,
the requested `X-Model`, no compressed payload, consistent lengths, and 16-bit
mono/stereo PCM at 8-48 kHz spanning 100 ms to 15 seconds. Invalid structure,
header/type mismatches, redirects, errors, truncation, oversized or missing audio
fail closed. Ambient proxy credentials, cookies and redirects are disabled.

Exit 0 means only that this structural audio check succeeded. Every other outcome
exits 2; a timed-out/failed request may still have been accepted and billed, so
review it before any new approved invocation. Output contains bounded metadata,
the source catalog hash and `modelVersionEvidence=declared-only`, not audio, text,
tokens, headers or exception bodies. It is not intelligibility evaluation or
proof of the live deployed version; correlate the approved app call and exact
version readback separately. CI uses synthetic bytes/transports only and never
executes this command against a live service.

### Speech Voice Live (second voice provider)

Set:

```text
speechVoiceLiveEnabled=true
voiceProviderAllowlist=azure_openai,speech_voice_live
voiceDefaultProvider=azure_openai        # keep Azure OpenAI default-safe
```

`speechVoiceLiveBaseUrl` and `speechVoiceLiveGatewayApiKey` are wired
module-to-module from the gateway's outputs and never hand-entered; do not set
`AI4IA_SPEECH_VOICE_LIVE_BASE_URL` / `AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY`
directly. `speechVoiceLiveEnabled=true` requires `voiceLiveEnabled=true` and
`speech_voice_live` present in `voiceProviderAllowlist`; the API refuses to start
with any other combination.

Speech Voice Live routes `Browser -> FastAPI /api/voice/live -> a second,
separately scoped APIM WebSocket API (/speech/voice-live/realtime) on the same
shared active Basic v2 APIM -> the existing eastus2 AIServices account`. It never
traverses SimpleL7Proxy and never adds a new APIM service or Foundry account. The
stable `2026-04-10` catalog allows native-audio `gpt-realtime` (the default),
`gpt-realtime-mini`, `gpt-realtime-1.5`, `gpt-realtime-2.1` and
`gpt-realtime-2.1-mini` with `gpt-4o-transcribe`. It also allows `gpt-4.1`,
`gpt-4.1-mini`, `gpt-5-mini`, `gpt-5.1`, `gpt-5.2`, `gpt-5.4`, `gpt-5.6-terra` and
`gpt-5.6-luna` through the Azure Speech chain with `azure-speech` transcription.
The [region matrix](../region-capability-matrix.md#speech-voice-live-managed-model-catalog)
records each model's deployment type and tier, the models it omits, and the
unconfirmed transcription pairing of the newer realtime models. Run the
authenticated Speech canary for each model added on 2026-10-02 after it deploys.
All are initially `eastus2`; only curated
`azure-standard` built-in voices/capabilities from the generated voice provider
catalog are offered, and no custom endpoint, lexicon, or personal voice is
accepted. The shared APIM managed identity additionally needs **Cognitive
Services User** and **Foundry User** (formerly Azure AI User) on that one
account; the `speechVoiceLiveManagedIdentityAudience` parameter (default
`https://ai.azure.com`) is deployment-only, never an app runtime setting.
Verify the selected account accepts this audience by running the authenticated
Speech canary after any account or audience change.

**Public-preview MAI options.** The catalog also offers 14 MAI voices
(`MAI-Voice-2.1-Flash` and `MAI-Voice-2.1` for en-US Ethan, Grant, Harper, Iris,
Jasper, Olivia and Sage) and the selectable `mai-transcribe-2` input transcription.
Each managed model's default voice and transcription are unchanged, and a user
opts in under **Setup > Voice**. These are public previews without an SLA, and the
evidence differs by option (Microsoft Learn, reviewed 2026-10-02):

- Microsoft documents Voice Live use for MAI-Voice-2.1-Flash. MAI-Voice-2.1
  favors fidelity over latency, so replies may start later.
- The pinned `2026-04-10` Voice Live reference lists `mai-transcribe-2` for
  `gpt-realtime`, `gpt-realtime-mini` and every other model. The separate
  MAI-Transcribe-2-Streaming product lists East US 2 as "coming soon", so East US 2
  support through Voice Live is unconfirmed.
- Microsoft neither confirms nor excludes MAI voices with photo avatars.

Treat those combinations as unverified until a signed-in session proves them. If
Azure refuses a choice, the session ends with Azure's error rather than switching
models. A turn that fails to transcribe is flagged in the call bar while the
session continues. Voice Live usage stays cost-unknown in the usage ledger; no
Azure retail meter for MAI voices or MAI transcription was published at review.

**More voices, speaking rate and HD voice variation.** The catalog also offers
11 more GA Dragon HD voices and 28 GA multilingual voices, all en-US, named
exactly as Microsoft Learn lists them (reviewed 2026-10-03). `voices.hdOptions`
lists the Dragon HD voices. Two catalog-owned ranges bound the Voice Live voice
fields a user may set under **Setup > Voice**: `speakingRate` (0.5 to 1.5, any
voice) and `hdVoiceTemperature` (0 to 1, Dragon HD voices only, separate from the
model temperature). The relay clamps both and sends neither when unset, so an
untouched session's `session.update` is unchanged. No deployment variable gates
them. Until a signed-in session proves it, treat as unverified each added voice's
acceptance by Voice Live in East US 2, the rate on MAI voices (Microsoft documents
it for standard voices) and the HD voice temperature's effect. A refused voice or
value ends the session with Azure's error; it never switches voices.

**Preview Live-Reference AEC for photo avatars.** **Keep listening with precise
echo cancellation (preview)** is a per-user choice under **While the avatar
talks**. It has no deployment variable. It is reviewed catalog data:
`capabilities.echoCancellation.clientReference` in `infra/voice-providers.json`.

- Only an avatar session that chooses it connects at `2026-07-15` with
  `features=client_ec_reference:true`. The generated Speech APIM policy admits
  only that exact pair and refuses any other `features` value.
- The browser sends interleaved stereo microphone and playback audio. Azure
  strips the reference channel before audio billing.
- After a deployment, verify it with a signed-in avatar session on speakers:
  - Choose this mode and confirm the session starts.
  - Talk over the avatar. It should stop rather than answer itself.
  - Confirm `voice_live_completion` carries `echoReference: client`.
- If Azure refuses the version or flag, the session ends with Azure's error and
  points the user back to **Pause my microphone**. Nothing else changes.

**Enablement status and standing rules.** This provider is **enabled in production**
(`AI4IA_SPEECH_VOICE_LIVE_ENABLED=true`, with `speech_voice_live` in
`AI4IA_VOICE_PROVIDER_ALLOWLIST`). The gates below governed that rollout; the ones
that are standing rules still apply to any future change to this surface:

1. Repository validation passes: catalog/schema checks (including
   `gen-voice-provider-catalog.py --check`), API (`ruff`, `pyright`, `pytest`),
   web (`lint`, `test`, `build`), and IaC/quality gates (schema checks, policy
   tests, `bicep build`, docs drift). These run in CI on every PR.
2. Independent code review, a security review of the WebSocket/secret/event/tool
   surface, and an Azure/Bicep specialist review of the additive APIM/MI/RBAC
   changes.
3. **Standing rule — separate, explicit approval** before running the live APIM
   WebSocket policy compiler (`scripts/test-apim-policy-compiler.ps1`) against the
   target APIM: it creates and deletes temporary Azure resources, so it is never
   run automatically.
4. **Standing rule** — any change touching APIM is reviewed against a zero-delete
   production what-if containing no deletes, replacements, or APIM SKU changes.
5. After deployment, run `scripts/voice-live-canary.py` with an operator Entra
   token against the authenticated FastAPI `wss://.../api/voice/live` path for
   each enabled model, then manually retest a signed-in microphone session,
   provider/model changes on the next connection, and transcript persistence.
   Derive the socket from `AZURE_API_URL`; never use the web/Next.js hostname,
   which cannot proxy WebSockets. Direct APIM handshakes are infrastructure
   diagnostics, not app proof.

Run authenticated canaries against the direct API Container App for both
`speech_voice_live/gpt-realtime` and `azure_openai/gpt-realtime` after enabling
and verify `outcome=success` for each. The signed-in manual microphone retest in step 5 is
the remaining audio/UX validation. Deploying and merging remain separate,
explicitly authorized decisions that this runbook does not grant.

**Rollback and retained resources.** Disabling Speech Voice Live is immediate
and non-destructive:

1. Set `speechVoiceLiveEnabled=false`, or drop `speech_voice_live` from
   `voiceProviderAllowlist` — either alone returns the app to Azure OpenAI-only,
   which remains the default and does not require Speech to be present. With the
   flag `false`, no Speech URL or subscription key is wired into the running API,
   and a fresh deployment does not create the conditional Speech APIM
   API/policy/subscription/named values or Speech-specific Foundry User role
   assignment.
2. For a managed-model regression, narrow the Speech catalog allowlist/default to
   `gpt-realtime`; roll back the API/web revision if needed. v2 browser preferences
   migrate into `ai4ia.voiceLive.prefs.v3`, where Speech's model defaults to
   `gpt-realtime` and remains isolated from the Azure OpenAI deployment choice.
3. ARM Incremental mode does **not** delete a Speech API, operation policy,
   subscription, named values, or deterministic Speech-specific Foundry User
   assignment created by an earlier deployment. The retained API remains
   subscription-key protected and the app has no Speech key, so it cannot call
   the API; nevertheless, the retained objects are dormant privilege and
   inventory. No automatic teardown occurs.
4. Leave those retained objects dormant for diagnosis during an incident. Full
   deactivation is a separate destructive change: refresh the live inventory,
   suspend or revoke `ai4ia-api-speech-voice-live` first, then target only the
   Speech API and operation policy, the `speech-voice-live-wss-endpoint` and
   `speech-voice-live-mi-audience` named values, and the deterministic
   Speech-specific Foundry User role assignment. Review a targeted what-if with
   no unplanned deletes and obtain explicit approval before applying it. Never
   use complete deployment mode on the shared resource group or APIM.

Provider/model/settings changes in the inline selector are persisted separately
and apply only to the next connection; they never reconnect or mutate an active
session. Incident rollback is therefore allowlist/default narrowing plus the prior
app revision, not teardown or deletion of shared APIM/AIServices resources.

### Multi-application gateway controls

Normal HTTP/SSE model calls flow:

```text
application -> SimpleL7Proxy -> APIM -> catalog-selected Foundry deployment
```

App Configuration is always connected with the proxy managed identity. The
postprovision hook reconciles the label-aware `Warm:Sentinel` through the OIDC
deployment identity using Entra authentication and its store-scoped App Configuration
Data Owner role: every attempt PUTs the key through the data-plane REST API with a
fresh `azd auth token` for the documented `https://appconfig.azure.com` audience
(see [deployment §7.17](./deployment.md#717-app-configuration-sentinel-fails-after-a-long-provision-aadsts700024)).
The proxy keeps only Data Reader; the web and API have no App
Configuration data role. This avoids local credentials and the same-deployment ARM
pass-through RBAC race while keeping bootstrap and refresh real. The proxy applies
only `Warm:Sentinel` and two reviewed request limits from the store, each within a
reviewed range (`Request:DefaultTimeout` 180,000 to 1,200,000 ms,
`Request:DefaultTTLSecs` 300 to 1,200 s); after a sentinel change they refresh on the
configured interval. Every other key, including every `Cold:` key and the
circuit-breaker settings, is refused, and so is an out-of-range value. Those settings
come from the Container App environment and change with a new revision. Making another
setting App Configuration-writable is a reviewed change to the
[App Configuration key policy](../../proxy/README.md#app-configuration-key-policy).

- `proxyPrioritiesEnabled=true` requires `proxyPriorityWorkers` such as
  `1:2,3:1`. Reserved capacity and fairness are in-memory **per replica**.
  This one parameter drives **both** halves of the feature, deliberately: it
  reserves workers on the proxy *and* sets `AI4IA_PROXY_PRIORITIES_ENABLED` on
  the API so FastAPI stamps the `x-S7PPriority` band. Half-enabled is useless in
  either direction — a band with no reservation is inert, and a reservation with
  no band starves, because `simplel7proxy_inbound_post_32.xml` defaults a
  header-less request to the *lowest* band. Bands are `1` high / `2` standard /
  `3` batch, matching `PriorityKeys`/`PriorityValues` in `gateway.bicep`.
  - The band is derived **server-side** from the authenticated principal in
    `ai4ia_api.gateway.priority` and carried in a ContextVar. An inbound
    `x-S7PPriority` from a browser is never read or forwarded; treating one as
    authoritative would let any user claim the reserved workers.
  - Admins (`AI4IA_ADMIN_SUBJECTS` / `AI4IA_ADMIN_EMAILS` / the `admin` app role)
    resolve to band 1; every other authenticated user resolves to band 2. Admin
    membership comes from `ai4ia_api.auth.identity`, the same predicate the
    entitlement API uses, so the two cannot drift.
  - Under spoofable auth (dev provider outside `local`) nobody is promoted:
    identity is client-supplied there, so the feature fails closed.
  - The reservation reaches the proxy as the **`PriorityWorkers`** container env
    var — plural. `ProxyConfig` also declares a singular `PriorityWorker` string
    property, but nothing converts it into `PriorityWorkerDict`, the dictionary
    `WorkerFactory` actually reserves from, so the singular name parses, passes
    validation, and is discarded. `gateway.bicep` emitted the singular name until
    this was measured against the vendored parser: the dict stayed at its
    `2:1,3:1` default, meaning band 1 — the band admins resolve to — got **zero**
    reserved workers while every surface reported the feature as enabled. Pinned
    from both sides by `PriorityWorkerConfigTests.cs` (parser) and
    `test_priority_reservation_uses_the_env_name_the_parser_reads` (bicep).
  - Reserve fewer workers than `Workers` (default 10) in total, or the unreserved
    bands starve. The live value is `1:2` — two workers dedicated to band 1 so
    operators keep capacity when users saturate the app. Band 3 gets no
    reservation on purpose: nothing in this deployment emits it, and the
    remaining workers run as `AnyPriority`, which dequeues the lowest band number
    first and therefore already favours band 1.
  - Unrelated to Azure's paid **Priority Processing** meters, which bill at 2x
    standard. This is queue fairness inside our own proxy and costs nothing.
### Retired scaffolding and operational add-ons

The incomplete private-network foundation, multi-application proxy projection,
proxy durable async, Event Hub export and hosted CompanionApp console are
removed. They are not flag-gated alternatives to the supported data tier.
The separately reviewed [API-only private Cosmos recovery](deployment.md#api-only-private-cosmos-recovery)
uses a new finite phase contract, not those retired switches, and creates no
other data-service private endpoints. One trusted FastAPI application still authenticates to the proxy
with its distinct ingress key; never share it and trust `X-AI4IA-App-Id` as an
independent application's identity. A real multi-application or private-network
design needs a separately reviewed implementation.

The proxy explicitly sets `UseProfiles=false`, `AsyncModeEnabled=false` and
`EVENT_LOGGERS=none`. Profile secrets and mounts, async storage/queue settings,
telemetry endpoints, console provisioning and its image promotion/build path
are gone. App Insights, request/header redaction, shared-key checks, the reviewed
App Configuration key policy and synchronous priority reservations remain.
Ordinary Durable Task workflows, approvals/scheduling, offline behavioral
evaluations, and live Speech/avatar media are not retired by this change.
The vendored `proxy/CompanionApp` source and its provenance-bound patches remain
unchanged as an unbuilt snapshot, not a supported hosted service.

**Stale input fails closed.** `scripts/validate-feature-prereqs.py` rejects these
removed root parameters even when their values are false or empty:
`vnetIsolationEnabled`, `dataTierPrivate`, `proxyProfilesEnabled`,
`proxyProfileProjectionJson`, `proxyProfileProjectionJsonBase64`,
`proxyEventHubTelemetryEnabled`, `proxyAsyncEnabled`, `companionAppEnabled`,
`companionAppImage`, `companionAppEntraClientId`, `companionAppAdminGroupIds`,
`companionAppAdminPrincipalIds`, `companionAppAllowedIpRanges` and
`companionAppMinReplicas`. Direct Bicep also rejects undeclared parameters.

For inherited process/azd configuration, the four retired flags
`AI4IA_PROXY_PROFILES_ENABLED`, `AI4IA_PROXY_EVENTHUB_TELEMETRY_ENABLED`,
`AI4IA_PROXY_ASYNC_ENABLED` and `AI4IA_COMPANION_APP_ENABLED` permit only empty
or explicit false. Any other nonempty value refuses preprovision. Any nonempty
`AI4IA_PROXY_PROFILE_PROJECTION_JSON` or
`AI4IA_PROXY_PROFILE_PROJECTION_JSON_B64`, or any of the former console's
`AI4IA_COMPANION_APP_IMAGE`, `AI4IA_COMPANION_APP_ENTRA_CLIENT_ID`,
`AI4IA_COMPANION_APP_ADMIN_GROUP_IDS`, `AI4IA_COMPANION_APP_ADMIN_PRINCIPAL_IDS`,
`AI4IA_COMPANION_APP_ALLOWED_IP_RANGES` and `AI4IA_COMPANION_APP_MIN_REPLICAS`
settings also refuses, even with its flag off. Errors name settings, never
projection contents or encoded values. The deployment workflow no longer reads
the retired repository variables/secrets; the JSON transport helper never
derives the retired projection. Removing stored settings is a separate operator
action, not performed by this cleanup.

**Retained physical inventory.** [ARM Incremental mode](https://learn.microsoft.com/azure/azure-resource-manager/templates/deployment-modes#incremental-mode)
does not delete resources omitted from the template. Source retirement does not establish that earlier
experiments created nothing, stop an existing console, revoke roles, drain an
async queue, erase a Blob, or remove a DNS dependency. Inventory exact resource
IDs and live dependencies before considering the following historical objects:

| Retired plane | Potentially retained objects |
| --- | --- |
| Private networking | `vnet-<workload>-<env>`, `snet-infra`, `snet-pep`, and the alternate `cae-<workload>-<env>-vnet` Container Apps environment; the four private DNS zones for Cosmos, Blob, Key Vault and Service Bus with `link-<workload>-<env>` links; `pe-cosmos`, `pe-docstorage`, `pe-imgstorage`, `pe-keyvault`, `pe-proxyasyncblob`, `pe-proxyasyncbus`, their service connections and `default` DNS zone groups |
| Proxy async | The account named by the first 11 characters of `st<workload-without-hyphens>async` plus the original uniqueness suffix, its `requests` container/results; the namespace named by the first 37 characters of `sb-<workload>-<env>-proxy-async-` plus that suffix, its `requeststatus` queue, diagnostics, and proxy Blob Contributor / Service Bus Sender / Receiver assignments |
| Event Hub export | `evhns-<workload>-<env>-<suffix>` (50-character cap), its `telemetry` hub, consumer groups, diagnostics, and namespace-scoped proxy sender or separately configured receiver assignments |
| Hosted console | `ca-companion-<env>` and its `current` auth configuration; `id-companion-<env>`; its registry AcrPull and hub-scoped Event Hubs Data Receiver assignments; the `companion` consumer group, earlier images/attestations, and the separately registered Entra sign-in app and assignments |
| Profiles and evaluation clients | Historical projection secrets/configuration, synthetic owner conversations, unresolved uploads, reports and configured monitor/evaluation identities; none is a permission to delete canonical profiles, identities, Cosmos/Blob artifacts or accounting |

Before any physical cleanup, suspend or revoke only the separately approved
retired caller's access, prove no live dependency, review an exact-ID what-if,
and obtain explicit owner approval under the
[teardown/data-loss rules](teardown.md). Do not use complete deployment mode,
resource-group deletion, wildcard cleanup, a sweep, or a deployment hook.
Never remove the shared public Container Apps environment, ACR, App Configuration,
Key Vault, canonical Cosmos, document/media Blob stores, Foundry/Speech/avatar
home accounts or ordinary Durable Task resources as part of this retirement.
An experimental VNet deployment needs a reviewed migration before provisioning
the public-only source; this change does not authorize moving its apps.

The dormant live authored-evaluation client and schedule are also retired.
Retain configured `canaryActor`, `evaluationActor` and `realtimeCanaryActor`
restrictions and the API's one-shot guards, including during a policy pause or
refresh failure. Removing a client must never turn its identity into an
unrestricted ordinary user. Existing synthetic owner data and unresolved work
remain subject to the normal owner-scoped lifecycle, not automatic cleanup.

### Document library and multimodal understanding

Set:

```text
documentUnderstandingEnabled=true
searchEnabled=true
```

Outside local (both `dev` and `prod`), this requires `AI4IA_SESSION_STORE=cosmos`,
`AI4IA_DOCUMENT_BLOB_ACCOUNT_URL`, a configured HTTPS `AI4IA_SEARCH_ENDPOINT`,
and an embedding deployment resolved from `AI4IA_MEMORY_EMBEDDING_MODEL` under
the active catalog/residency policy. The embedding selection remains an API-side
default, not an azd variable. CU is the ingest front door for parsed
Markdown, grounded fields, and media timelines; ready documents feed summary
cards, RAG chunks, `fetch_document`, annotations, save/forget memory, sharing,
and the media player.
The normal azd path derives the Content Understanding endpoint from the primary
Foundry account; `cuBaseUrl` is a direct-Bicep override, not a repository variable.
The Search endpoint is derived from the provisioned service. Both azd
preprovision shells reject library-on/Search-off before model preflight and ARM.
Missing runtime configuration refuses API startup without contacting Search;
in-memory chunks remain a `local` development option only.

**Before adopting this runtime contract:** an environment still relying on
nonlocal in-memory retrieval must obtain approval to enable/provision Search and
confirm embedding resolution, or set `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED=false`
before upgrading. When disabling the library, also disable
`AI4IA_DOCUMENT_COMPUTE_ENABLED` and `AI4IA_CU_PREVIEW_ENABLED` and clear any
`AI4IA_CU_AGENTIC_ANALYZER_ID`. The independent inline-attachment path need not be
disabled. Existing Search-enabled environments retain their tenancy and embedding
configuration. This release does not provision Search, delete indexes, switch
tenancy or rebuild chunks; any necessary derived-index rebuild is a separate
approved operation.

**During a Search outage:** chat reports `library_retrieval_unavailable`, or
`library_retrieval_partial` if some owner-scoped searches succeed. These safe
codes persist in the existing execution receipt's `notes` with `partial=true`
and are visible beside the answer, even if its library prompt block was dropped
for space. Successfully queried zero matches are not an outage. Summary cards,
owned/access-controlled parsed reads and `fetch_document` remain usable when
Cosmos/Blob are healthy; authentication and unrelated plain chat are not
disabled. The Conversation Inspector's document inventory is canonical metadata,
not a live Search query. Semantic-reranker errors still use the same backend's
hybrid fallback and bounded breaker; never resolve a query outage by changing
the tenancy mode or starting an automatic reindex.

Keep rollout work open until configuration compatibility and the approved
rollout's retrieval and source-access behavior are evidenced.

Gaps: the web upload UI is document-centric, custom analyzer authoring is not
surfaced, folder-level sharing is not implemented, and `public` documents remain
tenant-walled rather than anonymous public links.

### Document compute and inline attachment compute

Library compute uses Azure OpenAI Responses API Code Interpreter over ready
library documents:

```text
documentComputeEnabled=true
```

Inline attachment compute reuses the same endpoint/model but is independent of
the library flag:

```text
inlineDocumentComputeEnabled=true
```

Outside local, both fail closed without the dedicated APIM URL, API-scoped key,
and model. The normal azd path creates the isolated API on the existing Basic v2
APIM, targets the primary Foundry account, and fixes the catalogued GPT-5.4 Mini
deployment in policy.

**Both spend an Azure-managed sandbox container per execution, billed per
session rather than per token.** They bypass SimpleL7Proxy but not APIM: the
dedicated policy constrains model/tool/storage posture while equivalent
ownership, approval, and spend controls still run at the call site. Per-user cost
control is the
`computeExecutionsPerDay` entitlement — a rolling 24h cap on sandbox executions,
its own axis because a token or dollar budget cannot express it. Like every
entitlement, it does not bind an unrestricted admin's own executions:

```bash
# Cap a user at 25 sandbox executions per rolling 24h. Omit the field (or DELETE
# the override) to return to unlimited, which is the shipped default.
curl -X PUT "$API/api/admin/entitlements/$INTERNAL_USER_ID" \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"computeExecutionsPerDay": 25}'
```

Four properties worth knowing before you set one:

- **It is scoped.** Exhausting it denies `run_code` / `analyze_attachment` and
  nothing else — the user keeps chatting normally. Conversely a chat turn for a
  user whose only limit is this one does no extra ledger read.
- **Both tools share it.** A per-tool allowance would be evaded by asking for the
  other tool; they drive the same sandbox primitive.
- **It charges on attempt.** A sandbox that starts and then fails still cost
  money and still created provider resources, so it still counts. The ledger row
  carries `status: "error"` so the failure is visible in the admin rollups.
- **It can be reached mid-turn.** A turn may perform up to three executions, and
  the check runs before each. The refusal comes back to the model as a tool
  result it can explain, not as a failed turn.

Sandbox spend is reported separately from chat spend: ledger rows carry provider
`azure_openai_code_interpreter` and agent `code_interpreter`, so the admin
by-provider and agents panels break it out. Those rows are deliberately
usage-unknown (the surface reports no tokens) and therefore never priced — an
unknown cost is never rendered as zero. Use `computeExecutions` on the usage
summary, not the token totals, to see how much sandbox was consumed.

Enforcement requires the usage ledger: `AI4IA_ENTITLEMENTS_ENABLED=true` with
`AI4IA_USAGE_METERING_ENABLED=false` is refused at startup, so a limit you set
can never silently fail to apply for lack of a ledger.

### Image editing

`AI4IA_IMAGE_EDITING_ENABLED` (Bicep `imageEditingEnabled`, azd/CI
`AI4IA_IMAGE_EDITING_ENABLED`) turns on the `edit_image` chat tool, the
`/edit_image` command, `POST /api/images/edits` and the **Edit** buttons on
conversation images and owned library images. It is `false` in code, Bicep and
the checked-in profile. It requires `AI4IA_IMAGE_GENERATION_ENABLED`, because
edits read and write the same durable image artifact store; the API refuses to
start, and preprovision validation fails, when editing is on without generation.

What it does and does not change:

- **Models are catalog-owned.** Only rows declaring `imageEditing` in
  `infra/models.json` can edit: `gpt-image-1-mini`, `gpt-image-1.5`,
  `gpt-image-2`, `gpt-image-2.5-flare` and `gpt-image-2.5-sunburst`.
  `imageEditingDefault` marks Sunburst as the preferred default; when it is not
  routable the first routable editing model is used, and an explicitly chosen
  model is never substituted. A runtime-disabled row is not offered.
  `/api/images/options` advertises each editing model's `editSizes` and
  `editQualities`, the exact lists the endpoint and tool validate; an omitted
  value defaults to `auto` where the model allows it.
- **The gateway route is generated.** Every image row carries an APIM
  operation allowlist: `images/generations`, plus `images/edits` only for
  `imageEditing` rows. Any other operation returns `404 operation_not_allowed`
  before a rewrite, body parse or send. The multipart body is forwarded unparsed
  through SimpleL7Proxy and APIM to the deployment-scoped
  `images/edits?api-version=2025-04-01-preview` operation. The allowlist ships
  with the policy regardless of the flag.
- **Sources are owned, never fetched.** An edit reads an image attachment from
  the same conversation, or the caller's own ready PNG/JPEG library image inside
  that conversation's library selection. Shared and tenant-public documents,
  WebP/GIF/TIFF, sources above 20 MB, and region edits of EXIF-rotated photos
  are refused before any provider call.
- **Accounting is unchanged.** Edits meter as one image request, remain
  cost-unknown (no Azure per-edit price is mapped), count as one request on the
  hard-admission `image` surface, and refuse token or dollar caps there.

Enable it:

```bash
gh variable set AI4IA_IMAGE_EDITING_ENABLED --body true   # then run deploy.yml
```

Verify after the deploy, with an authenticated user in a disposable
conversation:

1. `GET /api/images/options` returns `editingEnabled: true`,
   `defaultEditModel: "gpt-image-2.5-sunburst"`, and `editSizes` starting
   with `auto` on each editing model.
2. Generate an image, choose **Edit**, and submit a whole-image edit. A second
   image appears with "edited from an earlier image", and its receipt names the
   Sunburst deployment and `api: images/edits`.
3. Repeat with **Selected region**. A region edit exercises the mask path.
4. Confirm the gateway accepts the multipart request on
   `2025-04-01-preview`. A provider 404 or 400 naming the API version means the
   configured `AI4IA_GATEWAY_IMAGE_EDIT_API_VERSION` must change; nothing is
   retried automatically.

Sunburst has one eastus2 GlobalStandard deployment at capacity 2, so 429s are
expected under load; users can choose another editing model.

Roll back by setting the variable to `false` and redeploying. Edited images stay
in their conversations and remain viewable, because serving artifacts is not
gated by the flag.

### Memory

`AI4IA_MEMORY_STORE` selects and gates the backend:

- `disabled` — off.
- `in_memory` — ephemeral local/dev store.
- `cosmos` — canonical production store with user-partitioned text/vectors, full
  CRUD, ETags, idempotency, and concurrency-safe scoped forgetting.

IaC defaults `memoryStore='cosmos'` from `AI4IA_MEMORY_STORE`. During cutover,
operators deliberately set it to `disabled` to freeze writes before migration,
then restore `cosmos` only after verification. Startup fails closed if the Cosmos
endpoint is missing or either catalog-driven memory model cannot resolve.

The Conversation Inspector exposes a default-on **Automatic memory** switch,
create, inline edit, and confirmed delete. The per-user preference is canonical
state in the existing `memories` container, not a new resource or consent grant.
Missing historical fields default on without a backfill. Off gates automatic
recall, planner writes, and model memory tools at execution time, including
delayed/resumed work; a changed preference generation prevents pre-disable
automatic writes from committing even after reenable. Explicit CRUD, document
save/forget, and scoped forgetting remain available.

Automatic recall and planner consolidation remain best-effort. An unreadable
preference withholds automatic memory, never defaults to enabled; explicit CRUD,
preference updates, and forget operations surface failures. Roll out the
preference-aware API to every replica and durable worker before relying on the
control; an older writer cannot enforce or preserve the new state fields.
Execution receipts identify the memories admitted to a turn, with versions,
hashes, and admitted text. That proves supplied context, not causal influence
on the answer. The collapsed **Memories supplied** view provides focused owner
navigation and identifies unrecorded or bounded evidence without backfilling old
answers. Disabling/deleting memories does not erase historical messages/receipts.
See [Memory architecture](../memory.md).

### Custom photo avatars

Photo avatars generated from a text description are implemented and
default-off. The design, the provider contract and the risks are in
[`../photo-avatars.md`](../photo-avatars.md). Turning the flag on is not
approval to create avatars: the prerequisites below are held outside the
repository, and creation stays refused until the home account itself reports
the Limited Access capability.

**Prerequisites, before any enablement:**

1. **Limited Access approval** for custom text to speech avatar, for the
   subscription that owns the home account, and a registered use case that
   covers AI-generated characters. Keep the approval evidence with the change
   record, never in the repository.
2. **Responsible AI re-approval.** A new modality (synthetic likeness) is a
   trigger-3 change under the [decision record](../rai-decision-record.md). The
   existing annotate-only decision does not cover it until the owner re-approves.
3. **A named owner for the report queue.** Reports land in the owner-partitioned
   `photoAvatars` container, and each one emits a content-free
   `photo_avatar_report` event. Someone must review them and, where the Limited
   Access terms require it, forward them to Microsoft at the report link the API
   returns.

**Enable:**

```text
photoAvatarsEnabled=true
photoAvatarMaxPerUser=5            # optional; 1-50
photoAvatarMaxCreationsPerDay=5    # optional; 1-50
photoAvatarLiveMaxMinutesPerSession=10   # optional; 1-60, live avatar sessions
photoAvatarLiveIdleTimeoutSeconds=120    # optional; 30-900, live avatar sessions
```

`azd provision` then creates:

- the `photoAvatars` Cosmos container (`/userId`, per-item TTL for reports only);
- an `avatars` container on the shared generated-media account;
- the `ai4ia-photo-avatars-v1` APIM API with its six exact operations and generated
  policy, the `photo-avatar-project` named value and an API-scoped subscription;
- the `Host-photoavatars` proxy host holding that subscription's key.

Live use additionally requires both `AI4IA_VOICE_LIVE_ENABLED=true` and
`AI4IA_SPEECH_VOICE_LIVE_ENABLED=true` in the approved environment. The main
template already wires the relay and browser voice control to the same root
flag, and the photo avatar settings to the API. The gallery reads the
authenticated API config; there is no browser-only avatar enablement switch.
Keep the source avatar default off rather than replacing an operator's approved
environment settings with a new global default.

For an existing deployment, apply these settings through the
[routine release workflow](deployment.md). A standalone `azd provision` is not
an application release and can leave a placeholder image serving.

No role assignment is added: APIM's system identity already has Cognitive
Services User on every regional account. Outside local, startup refuses unless
Entra, Cosmos, durable HTTPS Blob and usage metering are configured, and unless
the residency policy is one the catalog home region satisfies.

To limit creation to a pilot group, add an `avatars` domain to the group policy.
Owners outside the group can still list, view, delete and report the avatars they
already have; only creation (`create`) and previews (`use`) need a grant:

```json
{"version": 1, "domains": {"avatars": {
  "default": {"allow": []},
  "mappings": [{"claim": "groups", "value": "<pilot group object id>", "allow": ["create", "use"]}]
}}}
```

**Live checks at enablement.** Run each one once, as a pilot user, and record
the outcome:

1. `GET /api/photo-avatars/config` reports `reason: available`, which means the
   features read returned the catalog's feature name. `capability_unavailable`
   means the approval has not reached the account; stop.
   `capability_unknown` together with an APIM 400 `invalid_photo_avatar_request`
   on `/features` (a 49-byte body in the proxy log, or `responseCode_d=400` in
   GatewayLogs) means the generated policy refused the request itself. No backend
   call happened, so it says nothing about the approval. Confirm the deployed API
   policy equals `infra/policies/photo-avatars.xml` with its subscription
   placeholder substituted, and that GatewayLogs shows the `ai4ia-photo-avatars-v1`
   API, the `photo-avatar-features` operation and the
   `<workload>-proxy-photo-avatars` subscription. A policy deployed before the
   2026-09-26 guard fix compared `context.Api.Path` without the leading slash APIM
   supplies, and refused every call.
2. Create one avatar. The provider must accept the create, and status must reach
   `ready` with a stored preview. This also proves that APIM's Cognitive
   Services User role can read and create the avatar project and create, read and
   delete avatars. A 403 on any of those stops enablement; a scoped Speech role on
   the home account is a separate owner approval.
3. If a `Succeeded` avatar stays `generating` and the API logs
   `photo avatar preview blocked code=host_not_in_catalog`, the provider issued the
   link from a host other than the catalog's `preview.host`. Nothing was fetched and
   the avatar is not failed: confirm the new host with a read-only observation, and
   change the catalog through review; the next status read then stores the preview.
   `preview_rejected` means the link itself failed a check (shape, a non-public
   address, a redirect, or content that is not a PNG within bounds); stop and
   investigate.
4. Delete the avatar, and confirm the record, the Blob preview and the provider
   avatar are all gone.
5. Confirm the usage ledger holds one known $2 estimate for the create.
6. **Live avatar (Phase 2).** This needs Speech Voice Live enabled. In the gallery,
   choose **Use in Voice Live** on a ready avatar, then **Start talking** on the
   conversation's avatar stage.
   Selection must switch to Azure Speech without opening the microphone or a
   billed session. The start action opens the existing API Container App socket,
   whose relay reaches the separately scoped APIM Voice Live API.
   - The avatar must appear and speak within a few seconds, with the
     `AI-generated` label visible.
   - The `voice_live_completion` log must show `avatar.confirmed=true` and no
     provider id.
   - The usage ledger must hold one `photo_avatar_live` row whose `billableUnits`
     match the connected seconds at $0.60 per minute.
   - Then stay silent past the idle timeout and confirm the session ends with the
     idle notice. This is the first proof through AI4IA's own APIM path.

**Limits and cost.** Each dispatched create is metered once at the catalog
price; an outcome that is still unknown is recorded as cost-unknown, never as
free. A daily creation is spent when the create is dispatched, even if the
provider later rejects it or the avatar is deleted. Creation refuses under any
cost cap if the price is missing. Hard admission covers avatar creation as a
request-only surface; token and dollar caps refuse it. Unrestricted admins (see
[admin identities](../configuration-reference.md#required-deployment-ownership-values))
skip `photoAvatarMaxPerUser` and `photoAvatarMaxCreationsPerDay`; their creations
are still counted and metered, and the gallery's 200-record listing bound still
applies.

Live avatar time (Phase 2) bills per second at $0.60 per minute while the session
is connected, idle included.
- Each session is capped by the smaller of `realtime_max_session_seconds` and
  `photoAvatarLiveMaxMinutesPerSession`, and ends after
  `photoAvatarLiveIdleTimeoutSeconds` without conversation. An unrestricted admin
  skips `photoAvatarLiveMaxMinutesPerSession`, so only a positive
  `realtime_max_session_seconds` caps their session; the idle timeout still ends it.
- It is admitted on its own request-only `avatar_live` surface, which requires the
  `avatar.use` grant, before the voice session's own admission.
- An unpriced live meter refuses under any cost cap.
- Media stays on the existing Voice Live WebSocket (`output_protocol: websocket`):
  there is no WebRTC, no TURN and no new network path to allow.

**Changing the home account.** Each avatar exists only in the account that
created it, and each record keeps that home region. After the catalog's
`homeRegion` changes, APIM routes to the new account, whose answers say nothing
about older avatars. So the API never reads, reconciles or re-verifies those
records, never marks them failed, reports them `usable: false`, and refuses to
delete them with 409 `avatar_home_changed`. Delete every avatar before the change
if you can. Otherwise, removing each one is an operator data change: delete the
provider avatar in the previous home account, then its preview Blob and its record
and ledger entry in the owner's partition, and record the change.

**Model refresh and cleanup.** Updating the HTTP model catalog does not change
the avatar's home account or add models to Speech's curated managed subset.
Retiring an old model deployment is a separate, exact-resource operation: do not
remove the shared Foundry account/project, the avatar APIM API, Cosmos records or
Blob previews as part of freeing model quota. Removing or disabling catalog
rows is not proof of physical deletion; ARM Incremental retains resources no
longer declared by the template. The existing realtime protocol/cutover approval
and the [staged GA procedure](#staged-ga-realtime) still apply.

**Degradation and rollback.**

1. If the capability disappears, creation refuses and existing avatars stay
   visible and deletable, with `usable: false`. Nothing is deleted automatically.
2. To stop the feature, first delete any avatars that should not be kept, while
   deletion still works. Then set `photoAvatarsEnabled=false`. The next provision
   removes the API's photo avatar settings, the proxy's `Host-photoavatars` host
   and its `proxy-apim-photo-avatars-key` secret, so nothing in the app can reach
   the avatar API or hold its key.
3. ARM Incremental mode does **not** delete what an earlier provision created:
   the `ai4ia-photo-avatars-v1` API with its six operations and policy, the
   `photo-avatar-project` named value, and the API-scoped
   `<workload>-proxy-photo-avatars` subscription, which stays active with the same
   keys. The `photoAvatars` Cosmos container, the `avatars` Blob container and
   their data remain, and so does every provider avatar in the home account. The
   retained API still requires that subscription's key, which the app no longer
   holds; the retained objects are nevertheless dormant privilege and inventory.
   No automatic teardown occurs.
4. Full deactivation is a separate destructive change: refresh the live
   inventory, suspend or revoke the `<workload>-proxy-photo-avatars` subscription
   first, then target only the photo avatar API with its operations and policy,
   and the `photo-avatar-project` named value. Review a targeted what-if with no
   unplanned deletes, and obtain explicit approval before applying it. Never use
   complete deployment mode on the shared resource group or APIM. Removing the
   Cosmos or Blob container deletes user data: that is a separate data-deletion
   decision.

No user-data deletion or offboarding path exists yet; until one does, remove a
departing user's avatars through the API or by an operator delete of the provider
avatar, the preview and the records in that user's partition.

### Custom MCP tools

Set:

```text
customToolsEnabled=true
```

Outside local, startup requires Cosmos session storage, a Key Vault URI for
durable MCP secrets, and Entra auth. The API applies the SSRF guard, discovers
remote tools, stores credentials in Key Vault, and projects selected tools into
the same governed executor used by built-ins.

Each user may register up to 20 servers. The API-only
`AI4IA_CUSTOM_TOOLS_MAX_SERVERS_PER_USER` overrides that limit; its default `0`
means the module default of 20, not no cap. Unrestricted admins (see
[admin identities](../configuration-reference.md#required-deployment-ownership-values))
skip the limit for their own servers, as they do the per-user limits of 50
saved agents and 50 workflows. The SSRF guard, discovery, Key Vault secret
storage and per-call approvals still apply to every server they register.

### Official MCP plane

A curated, admin-defined set of MCP servers reached **through the shared active
APIM front door** (`infra/modules/apimcore.bicep` owns the Basic v2 service;
`infra/modules/mcpgateway.bicep` owns its MCP children), gated on an
MCP-product-scoped app-global subscription key — distinct from
per-user BYO MCP, which the API calls directly behind the SSRF guard. The bicep
defaults are empty and OFF, but this repo's live parameters enable the plane and
register the portable `ai4ia-toolbox` Foundry toolbox entry. The MCP product contains only MCP APIs, so this key cannot invoke model or realtime APIs.

To register a server and enable the plane:

1. Add an entry to `infra/mcp-servers.json`:

   ```json
   { "name": "ms-learn", "displayName": "Microsoft Learn",
     "description": "Official Microsoft Learn MCP server",
     "upstreamUrl": "https://learn.microsoft.com/api/mcp",
     "upstreamAuthMode": "none" }
   ```

2. Regenerate the packaged runtime catalog (the API image cannot read `infra/`
   at build time):

   ```text
   python scripts/gen-mcp-catalog.py
   ```

3. Set `enableOfficialMcp=true`.

Provision creates/retains the shared `apim-mcp-*` Basic v2 APIM and, when enabled, exposes one governed MCP server per entry at
`https://<mcp-apim>/<name>/mcp`, and wires the gateway URL + subscription key into
the API (`AI4IA_OFFICIAL_MCP_GATEWAY_URL` plus a Container App secret). Startup
fails closed if the plane is enabled without both. Official servers are
admin-curated and marked trusted for discovery/attachment; that standing trust is
**not invocation approval**. Interactive external/destructive calls on both
official and BYO planes still use the exact-argument approval policy described
above unless explicit, current session/run consent covers the enabled contract.
Direct/durable workflows also require authority for gated calls; they do not
inherit an unattended approval bypass.

### Foundry Agent Service toolbox (bridge)

A Foundry **toolbox** is itself an MCP endpoint, so AI4IA consumes it as a single
entry in the official MCP plane above — **no new runtime code, no dedicated app
flag**. This routes the toolbox tools (web/AI search, code interpreter, and tool
search) through the same MCP APIM front door. **Activated in this
repo:** `foundry/toolbox.manifest.json` is the canonical `ai4ia-toolbox` and
`enableOfficialMcp`/`enableFoundryToolbox` are `true`.

To reproduce in a new subscription/environment (full runbook + preview caveats in
[`../foundry-toolbox.md`](../foundry-toolbox.md)), reconcile the ordered data-plane assets
after `azd up`:

1. Verify data-plane access, then provision the toolbox in that environment's Foundry project:

   ```text
   uv pip install -e "app/api[foundry]"
   python scripts/provision-foundry-toolbox.py --check-access
   python scripts/provision-foundry-toolbox.py --create
   ```

2. No per-environment catalog edit needed: the `infra/mcp-servers.json` entry is
   **portable** (`foundryToolbox: true`, no hardcoded URL). `main.bicep` computes
   the toolbox URL from that environment's project endpoint. (Adding a *different*
   toolbox name still means editing the entry + regenerating with
   `python scripts/gen-mcp-catalog.py`.)

3. `enableOfficialMcp` and `enableFoundryToolbox` are already `true` in
   `infra/main.parameters.json`.

`enableFoundryToolbox` grants the MCP APIM managed identity the **"Foundry User"**
role on the project (data-plane scope), so APIM's injected bearer for
`https://ai.azure.com` can invoke the toolbox. `main.bicep` emits the project
endpoint as `AZURE_FOUNDRY_PROJECT_ENDPOINT` for the provisioning scripts. The
bridge still uses the preview `Toolboxes=V1Preview,Skills=V1Preview` contract and
the live toolbox keeps the preview tool-search spelling, although Foundry made
toolboxes (for hosted agents) and tool search GA in September 2026; see the
[Foundry platform updates evaluation](../foundry-platform-evaluation.md#tool-search)
before switching either. The access check requires the
workflow/deployment identity to hold project-scoped Foundry User; Azure OIDC login alone
does not grant data-plane access.

### Private tool catalog (Azure API Center)

`enablePrivateToolCatalog=true` (activated in this repo) provisions an Azure API Center
(`infra/modules/apicenter.bicep`) as a governed inventory of the APIM-fronted MCP
servers. Its region is `apiCenterLocation` (default `eastus`; override via
`AI4IA_API_CENTER_LOCATION`) because API Center is unavailable in some regions,
including `eastus2`. It requires `enableOfficialMcp=true` and has no app-runtime
setting.

Run `azd up`; no follow-up registration command is required. For each official MCP
server, Bicep creates an MCP API, preview version, Streamable HTTP definition, shared
APIM environment, and active deployment whose runtime URI is
`https://<shared-apim>/<name>/mcp`. Definition and environment references use API-Center-scoped
`/workspaces/default/...` IDs. The nonempty deployment principal receives only Azure API Center
Data Reader at the service scope for catalog inspection/reconciliation. API Center MCP inventory
remains public preview. ARM incremental mode does not delete unrelated portal-created samples;
remove `swagger-petstore` only through the exact-ID cleanup procedure in the teardown runbook.

### Web IQ tools

Set:

```text
webSearchEnabled=true
webIqApiKey=<key>
# or AI4IA_WEBIQ_USE_ENTRA=true
```

The API exposes eleven tools to tool-enabled chat and workflow turns:
`web_search`, `news_search`, `video_search`, `image_search`, `browse_url`,
`classic_search`, `finance_search`, `places_search`, `sports_search`,
`sonic_search`, and `web_autosuggest`. Classic covers all 30 documented answer
types, including weather, rather than scraping ordinary web snippets for every
structured answer. Autosuggest is internal beta; all verticals remain subject to
the credential's upstream entitlements.

The client uses fixed v3 REST routes through the official SDK's public
authentication and transport APIs. This preserves documented features that are
not present in every generated SDK resource method, including classic search.
Supported request/response contracts are sourced from the
[SDK reference](https://pypi.org/project/webiq/0.1.6/) and
[WebIQ OpenAPI](https://webiq.microsoft.ai/documentation/openapi.json).
No model traffic or existing gateway routing changes.

Optional azd/repository variables `AI4IA_WEBIQ_BASE_URL`,
`AI4IA_WEB_SEARCH_MAX_RESULTS` (default 5, range 1-50), and
`AI4IA_WEB_SEARCH_MAX_CONTENT_CHARS` (default 6000, range 1-500000) now reach
the API through Bicep. Empty base URL selects `https://api.microsoft.ai/v3`.
The result cap applies to each collection and is additionally clamped by the
provider's endpoint limit; the content cap applies to each content field. All
eleven tools share five calls per turn. Every complete serialized response fits
WebIQ's 8192-byte response limit, including JSON escaping and the nonce fence; the
additional 100000-character turn ceiling never widens this limit. Metadata is
retained before verbose content, and depth/node/list limits bound structured
responses. Truncation is explicit and preserves the outer nonce fence. Strict safe search, credentials,
endpoint choice and retry policy are not model-settable. Automatic retries and
crawl polling remain off, so a single tool invocation cannot silently multiply
outbound calls. `browse_url` rechecks public HTTPS/DNS before each fetch and
requires approval unless valid scoped consent covers it.

Outside local, enabling WebIQ fails closed unless an API key or Entra managed
identity is configured. Configuration does not prove endpoint entitlement.

In CI, `webIqApiKey` is supplied by the `AI4IA_WEBIQ_API_KEY` **`production`
environment secret** (mapped into `.github/workflows/deploy.yml`). If that secret is
empty at provision time, bicep drops the `webiq-api-key` Container App secret and the
api falls back to its managed identity — which must be **entitled to Web IQ**, or
every call returns 401. Set it with `gh secret set AI4IA_WEBIQ_API_KEY --env
production`; see
[`greenfield-standup.md`](greenfield-standup.md#32-secrets).

**Diagnosing failures.** The admin dashboard has a **Web search health** panel
(`GET /api/admin/metrics/web-search`, admin-gated) that reports per-replica call
counts, the auth posture (`authMode`: `api_key` / `managed_identity` /
`unconfigured`), and recent failures by category. The categories are
remediation-oriented: `config` (feature on, no credential), `credential` (a
managed-identity token could not be acquired at all), `auth` (a token was acquired
but Web IQ rejected it — usually the identity is not entitled), `permission`,
`rate_limit`, `timeout` vs `connection`, and `bad_request` / `not_found` /
`server_error` (bucketed from the upstream HTTP status), plus `unknown`. The panel's
headline hint turns `(authMode, recent categories)` into the likely root cause and
fix — e.g. `managed_identity` + `auth` failures means the managed identity is not
entitled to Web IQ, so set the API key secret.

### Azure Monitor alerting baseline

`enableAlerts=true` creates one action group plus two static metric alerts — api
container-app `Requests` filtered to `5xx` (> 10 in 15 min) and Cosmos
`TotalRequests` filtered to `429` (> 10 in 15 min). Both are severity 2, evaluate
every 5 minutes, and auto-mitigate. The module is purely additive: no other
resource depends on it, so turning it on cannot fail an otherwise-good deploy.

**The receiver is the part that silently fails.** An action group with an empty
`emailReceivers` array is valid ARM and deploys clean, so `enableAlerts=true` with
no `alertEmail` gives you alert rules that evaluate, fire, and record in the
portal's Alerts blade while notifying **nobody**. Nothing errors. That is why
`validate-feature-prereqs.py` emits a warning for exactly that combination —
degraded, not broken, so it is deliberately a warning and not a hard failure.

This environment now sets `AI4IA_ALERT_EMAIL=ian@nomad-analytics.com`, a
deliverable mailbox, so the action group has a live email receiver and the
`validate-feature-prereqs.py` warning is clear (the checked-in
`${AI4IA_ALERT_EMAIL=}` default is empty, so a bare local validate still warns).
Do not point it at a non-deliverable `*.onmicrosoft.com` MCAPS owner account —
Graph reports `mail: null` with no Exchange recipient, and a receiver that never
delivers looks configured but notifies nobody.

**The same shape was live one layer down, in the cost budget.** The
resource-group budget (`budget-${workload}-${environmentName}`, $1500/month) is
created unconditionally, but its `budgetAlertEmails` parameter was never
surfaced in `main.parameters.json`. It therefore stayed at its `[]` default and
`cost.bicep`'s `empty(alertEmails) ? {} : ...` produced an **empty notifications
map** — Azure accepted it, the portal rendered a normal-looking budget, and no
threshold could ever email anyone. `main.bicep` now falls back to `alertEmail`
so one address drives both paths, `validate-feature-prereqs.py` warns when
neither is set, and `scripts/tests/test_feature_prereqs.py` locks both halves
in. Set `budgetAlertEmails` explicitly only if budget notices should go
somewhere different from the Monitor action group.

### Key Vault purge protection is off on purpose

`keyvault.bicep` has carried a `purgeProtection` parameter described as "Set true
for production" since it was written, but `main.bicep` never passed it — so no
deployment could turn it on, whatever an operator put in a variable. It is now
reachable via `AI4IA_KEYVAULT_PURGE_PROTECTION`, and it still **defaults to
false**.

That default is a deliberate trade, not an oversight. Purge protection cannot be
switched back off once enabled — Azure offers no path, at any support tier — and
while it is on, a deleted vault's globally-scoped name stays reserved for the
full soft-delete retention window (7 days here). This repo's teardown scripts and
its documented wipe-and-rebuild flow both recreate the environment under the same
name, so enabling purge protection converts a routine rebuild into a week-long
wait for the name to free up.

Turn it on when the environment is genuinely permanent and you have accepted that
you can no longer rebuild it in place. Soft delete — the protection that actually
recovers an accidentally deleted secret — is **always on** regardless, so leaving
this false does not leave secrets unrecoverable; it only leaves the vault itself
purgeable by someone holding the purge permission.

### Durable workflow execution provisions a paid resource

`enableDurableWorkflows` is the only feature flag in this repo that creates a new
**billable Azure resource** when flipped: `infra/modules/durabletask.bicep` stands
up a Durable Task Scheduler plus a task hub. Per AGENTS.md that is a stop-and-ask
change; the `${AI4IA_ENABLE_DURABLE_WORKFLOWS=true}` token is retained
so a second environment can still opt out without a code change.

What it changes when on. `POST /api/workflows/{name}/run` gains an opt-in
`"durable": true`, which returns **202** with a run id instead of executing the
workflow inside the HTTP request; progress is polled from
`GET /api/workflows/runs/{run_id}`. Requests without that field keep running
synchronously on the existing in-request path — the two share one implementation
(`run_workflow_step()` in `workflows/runner.py`).

Sharing that function is necessary but **not sufficient**, and this was learned
the hard way. A durable run reaches it through a serialized orchestration
payload, which is a second place the two paths can diverge: both sides once
hand-listed the fields they carried, so a step's `extraTools` vanished in
transit and a durable step silently ran with different tools than the
byte-identical synchronous step. `build_orchestration_payload` and
`_step_from_dict` therefore use `model_dump(mode="json")` / `model_validate`,
which are exact inverses — any field added to `WorkflowStep` survives by
construction. **Do not reintroduce an explicit field list at that boundary**;
adding a field and forgetting to list it fails no test and raises no error, it
just quietly changes what a durable run executes.

Enabling it in a new environment, in order:

0. Confirm `Microsoft.DurableTask` is registered in the target subscription and
   that the **region supports it** — it is not available everywhere, and the
   scheduler inherits the resource group's location. `azd` deploys run
   `scripts/check-resource-providers.py --register` automatically; for a manual
   provision run it yourself. This is not hypothetical: the provider can be
   `NotRegistered` in a subscription right up until this flag is flipped, because
   a flag-gated module never submits its resource type while the flag is off, so
   nothing had ever caused ARM to register it.
1. Set the repo variables `AI4IA_ENABLE_DURABLE_WORKFLOWS=true` and — only if you
   want something other than the defaults — `AI4IA_DURABLE_TASK_SKU`
   (`Consumption` | `Dedicated`, default `Consumption`) and
   `AI4IA_DURABLE_WORKFLOW_TIMEOUT_SECONDS` (default `1800`).
2. Deploy. Bicep provisions the scheduler and hub, assigns the API's managed
   identity **Durable Task Data Contributor scoped to the task hub** (not the
   scheduler — a second app sharing the scheduler must not be able to read this
   hub's payloads, which carry user prompts and model output), and injects
   `AI4IA_DURABLE_TASK_ENDPOINT` / `AI4IA_DURABLE_TASK_HUB_NAME`.
3. Confirm `AI4IA_SESSION_STORE=cosmos`. `validate_runtime` fails closed if it is
   not: a resumed orchestration can land on any replica, so durable execution
   over an in-memory session store would silently lose state on resume.

Note that steps 2 and 3 fail **closed and loudly**: `validate_runtime` raises if
the endpoint, the hub name, or the Cosmos session store is missing, which stops
the API from starting rather than accepting durable work nothing will execute.
That is the intended trade, but it does mean a half-applied enable is an outage,
not a degraded mode — so do not set `AI4IA_ENABLE_DURABLE_WORKFLOWS=true` without
deploying the infrastructure that supplies the other two values.

Failure posture is deliberate and worth knowing before you page someone:

- Flag **off**: `"durable": true` returns **422**. It never falls back to running
  synchronously, because a silent fallback is indistinguishable from success and
  would hide a misconfigured deploy.
- Flag **on** but the scheduler is unreachable at startup: the app logs the
  failure and keeps serving; durable requests then get the same 422. The feature
  refuses rather than taking the whole API down.
- `scheduler.properties.ipAllowlist` is `0.0.0.0/0`. Container Apps egress IPs are
  dynamic without VNet integration, so any narrower literal list would silently
  lock the API out on the next scale event. The data plane is still Entra-
  authenticated and RBAC-gated at hub scope, so the allowlist is defence in depth
  here, not the primary control.

Payload ceiling: the Durable Task Scheduler caps each JSON-serialized
orchestration payload at **1 MB**. The binding surface is the orchestrator's
return value, which carries *every* step's output at once (the `previous` text
handed to the next step is replaced each time, so it is bounded by a single
result). Six steps of unbounded model output clear 1 MB easily — a reasoning
model can emit well over 100k tokens in one turn — and the SDK would reject the
payload only at the *end* of the run, after all the model work had been paid
for. The orchestrator therefore truncates each step's text to a per-step budget
**derived from `MAX_STEPS`**, with a visible `[truncated: durable run payload
limit]` marker rather than a silent drop.

## Operational reminders

- Private networking is not an enableable feature posture. Its incomplete
  scaffold is removed; the [retired cleanup boundary](#retired-scaffolding-and-operational-add-ons)
  does not authorize deleting retained resources or moving experimental apps.
- Enabling a feature is a deploy and cost action; validate in an isolated
  environment before changing a live one. A full model catalog may require a
  separate subscription; a reduced same-subscription profile proves only the
  capabilities it retains. See the [teardown validation boundary](./teardown.md#1-validate-iac-without-pretending-subscription-wide-quota-is-duplicable).
- `infra/main.parameters.json` documents this repo's checked-in live posture, not
  the universal defaults.
- If a feature is disabled, its route/service either refuses with 404/disabled
  semantics or is never constructed.
