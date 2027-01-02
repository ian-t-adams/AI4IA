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

## Owner-private Activity (ships dark)

Leave `AI4IA_ACTIVITY_ENABLED=false` until reviewed rollout. The flag is shared
by the API and web runtime, and disabled endpoints return 404. Enabling this
read-only view does not enable metering, create a store, change retention or
grant access to another owner. Historical ledger rows remain the billing source
of truth even when metering is currently disabled.

Before enabling, reconcile the source-defined composite `/createdAt DESC,
/id DESC` indexes on the existing `messages`, `userDocuments` and `usage`
containers and wait for index transformation to finish. The feature fails
explicitly if a source read fails; it does not replace failed stores with empty
data. Messages additionally re-check their parent session's owner/active state.
Only retained data within the 90-day lookback is eligible; deletion and existing
retention remain authoritative. No backfill is needed for receipts without a
trace summary. Turn the flag off on both runtimes to hide the page and receipt
links and refuse new Activity reads.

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

Authentication uses a dedicated least-privilege identity, `id-ai4ia-canary`
(repository variable `AI4IA_CANARY_CLIENT_ID`), scoped to AcrPush and Reader on
the AI4IA registry only — not the deployment identity's broader grants. It
reuses the same already-required main-ref federation subject as the Pages
status build, `repo:ian-t-adams/AI4IA:ref:refs/heads/main`, with no GitHub
environment and no checkout permission beyond `id-token: write`. A guard step
immediately before `azure/login` fails closed if `AI4IA_CANARY_CLIENT_ID` is
empty, not a GUID, or equal (case-insensitively) to the deployment identity
(`AZURE_CLIENT_ID`), so the dedicated identity can never silently fall back to
the shared one. Repository-scoped `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`,
`AZURE_ENV_NAME` and optional `AI4IA_WORKLOAD` select the same registry
discovery pattern as the private producers. Missing configuration, federation,
inventory access or registry permission fails closed; do not add a credential,
role, environment or trust subject to make a run succeed. Source review is not
live authentication proof.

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
can become available again. That binding is the gateway-issued, admin-pending
`decision-1-1` apps operation. Its prequeue guard is described in the
configuration reference's apps gateway section. No deployment, quota, identity or credential change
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

Historical source contract (Decision is unavailable and the app-local proxy is
removed): native calls used the API -> SimpleL7Proxy -> APIM path. The proxy-facing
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
| Atomic request-count admission | `AI4IA_HARD_QUOTA_ENABLED` | none | `hardQuotaEnabled`, `hardQuotaRolloutId` (`AI4IA_HARD_QUOTA_ROLLOUT_ID`) | Default `false`; outside the local test fake needs Entra, Cosmos and the approved rollout record selected by `AI4IA_HARD_QUOTA_ROLLOUT_ID` (startup validates evidence shape and layout). Request-count only; owners need an operator bootstrap; drain before activation. See the note below |
| Document library + multimodal understanding | `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED` | `DOCUMENT_LIBRARY_ENABLED` | `documentUnderstandingEnabled` | Cosmos session store, Blob, CU, Search endpoint and catalog-resolved embedding deployment outside local; preprovision requires `searchEnabled=true` |
| CU synchronous/preview analyzers | `AI4IA_CU_PREVIEW_ENABLED` | analyzer selector | `cuPreviewEnabled` | Document understanding plus successful postprovision GETs for Read, Layout, and the five tax analyzers on `2026-06-01-preview`. Automatic stays GA. |
| CU Agentic document reasoning | `AI4IA_CU_AGENTIC_ANALYZER_ID` | analyzer selector only when valid | `cuAgenticAnalyzerId` | Preview enabled; existing analyzer resolves to `agentic.*`; effective primary GPT-5.2 deployment capacity ≥400K TPM. The 50K baseline is insufficient; capacity alone does not configure an analyzer. |
| Azure AI Search chunk store | `AI4IA_SEARCH_ENDPOINT` set | none | `searchEnabled` + `searchLocation` | Search service + API identity RBAC |
| Memory / semantic recall | `AI4IA_MEMORY_STORE=cosmos` | inspector create/edit/delete controls | `memoryStore` | Cosmos endpoint/database, vector capability/container, and catalog-resolved embedding/extraction models |
| Rolling conversation summarization | `AI4IA_AUTO_SUMMARIZATION_ENABLED` | none | `autoSummarizationEnabled` | None beyond the active chat model — once the transcript exceeds the model-derived threshold, older turns fold into a running summary while the full transcript stays in storage/scrollback. Off leaves the manual `/summarize` command working but never auto-injects a summary |
| Image generation | `AI4IA_IMAGE_GENERATION_ENABLED` | server-advertised imagery controls | `imageGenerationEnabled` | Image-capable deployment and durable media Blob storage outside local; storage presence alone does not enable generation |
| Admin video checks | `AI4IA_APPS_VIDEO_QUALIFICATION_WINDOW` | authenticated video capability | none | Default absent. [Signed video qualification](deployment.md#signed-video-qualification) only: one existing admin, one verified selector, one preapproved window, five human-triggered requests at most. No ordinary generation or playback grant. |
| Image editing | `AI4IA_IMAGE_EDITING_ENABLED` | server-advertised `editingEnabled` from `/api/images/options` | `imageEditingEnabled` | Default `false`. **Not served (refused under apps-lane strict mode)**; forced off while the apps gateway is selected. Requires image generation (startup and preprovision refuse otherwise) and its durable storage. Advertisement and execution check both flags, the store and a runtime-enabled `imageEditing` catalog model together. See [Image editing](#image-editing) |
| Custom MCP tools | `AI4IA_CUSTOM_TOOLS_ENABLED` | `CUSTOM_TOOLS_ENABLED` | `customToolsEnabled` | Cosmos, Key Vault URI, Entra auth outside local |
| Official MCP plane | `AI4IA_OFFICIAL_MCP_ENABLED` | none | `enableOfficialMcp` | Apps lane: manifest-issued toolbox route with the app's managed identity. Legacy lane: MCP-only APIM product/subscription and ≥1 catalog entry. |
| Foundry toolbox (bridge) | consumed via the official MCP plane (no dedicated flag) | none | `enableFoundryToolbox` (+ `enableOfficialMcp`) | Provisioned toolbox in the default Foundry project + a `foundry-toolbox` entry in `infra/mcp-servers.json`; grants APIM MI the project "Foundry User" role. See [`../foundry-toolbox.md`](../foundry-toolbox.md) |
| Private tool catalog (API Center) | admin/IaC only (no app-runtime env) | none | `enablePrivateToolCatalog` | Requires `enableOfficialMcp`; IaC registers each official MCP server with an APIM-fronted deployment. Preview. See [`../foundry-toolbox.md`](../foundry-toolbox.md) |
| Web IQ search tools | `AI4IA_WEB_SEARCH_ENABLED` | none | `webSearchEnabled` | Web IQ API key or Entra managed identity outside local |
| Session/run tool auto-approval | `AI4IA_TOOL_AUTO_APPROVE_ENABLED` | availability read from API | `toolAutoApproveEnabled` | Default `false`; explicit user consent plus Entra auth and Cosmos outside local. No new Azure resources. |
| Group policy | `AI4IA_GROUP_POLICY_ENABLED`, `AI4IA_GROUP_POLICY_JSON` | current capabilities from API | `groupPolicyEnabled`, `groupPolicyJsonBase64` | Default off/unconfigured; bounded operator mapping, validated Entra claims, explicit restrictive defaults. No Graph permissions or membership queries. |
| Reviewed agent/workflow publishing | `AI4IA_ASSET_PUBLISHING_ENABLED` | availability from API | `assetPublishingEnabled` | Default off; group policy, Entra, one tenant, durable Cosmos outside local, explicit owner submission and independent review. |
| Resumable exact-call workflow approvals | `AI4IA_WORKFLOW_APPROVALS_ENABLED` | owner inbox and resumable run controls; availability from API | `workflowApprovalsEnabled` | Default `false`; existing DTS host, metering, finite runtime and approved v1 conversation readiness. Entra + Cosmos outside local. No standing grant or existing-session enrollment. |
| Safe-only workflow scheduling | `AI4IA_WORKFLOW_SCHEDULING_ENABLED` | existing workflow builder; availability from API | `workflowSchedulingEnabled` | Default `false`; requires resumable approvals. Finite once/daily/weekly schedules, current owner/policy checks and explicit no-hard-dollar-cap mode. No new resource or Graph authority. See [workflow automation](../workflow-automation.md). |
| Resumable conversation deletion | `AI4IA_SESSION_DELETION_ENABLED` | owner deletion status / explicit resume | `sessionDeletionEnabled`, `sessionDeletionRolloutId` | Default `false`; new conversations only, approved rollout record selected by `AI4IA_SESSION_DELETION_ROLLOUT_ID`, Entra + single-write-region Cosmos + no-TTL layout. No background cleanup or automatic existing-record enrollment. |
| Admin resource panels | `AI4IA_RESOURCE_METRICS_ENABLED` + resource ids | admin dashboard | resource-id env from modules | Monitoring Reader on the app RG; single-resource ARM metrics GETs |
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
| Image generation, document understanding, Search, custom tools, Web IQ, summarization, official MCP, Foundry toolbox, private tool catalog | `true`, each through its own `AI4IA_*` binding | Enabled |
| Durable workflows | `${AI4IA_ENABLE_DURABLE_WORKFLOWS=true}` | Enabled |
| Session/run tool auto-approval | `${AI4IA_TOOL_AUTO_APPROVE_ENABLED=false}` | Availability gate enabled; users must still explicitly consent per session/run |
| Azure Monitor alerts | `${AI4IA_ENABLE_ALERTS=false}` | Enabled with a recipient |

The same observation found 115 model deployments across 48 enabled catalog
entries in exact name/version/SKU/region/capacity parity with the then-selected
capacity profile (now retired); Claude remained off. This is temporal evidence, not a portable quota
allocation. The primary GPT-5.2 Global Standard deployment was 500K TPM, but no
Agentic analyzer id was configured.

Run authenticated direct-FastAPI protocol canaries for both voice providers
after any change. Read the
deployed Container App env when you need the current answer; do not infer it from
the profile default.

## Cross-tenant Claude source contract

**Legacy Claude is not served (refused under apps-lane strict mode).** The
external target/identity/access Bicep units, binding checker and legacy APIM
routes remain retired. The apps lane only admits qualified, gateway-issued
model/placement pairs for [nonstreaming Claude Messages](../configuration-reference.md).
Unqualified pairs are off by default; enabling them and releasing the API
require separate approval. There is no legacy fallback for a saved choice.

## Enablement notes

### Thin gateway consumer

**As built:** production serves every model call through the gateway-owned
`s7p-apps` `/ai4ia/v1` route. The revision
`ca-api-private-slurmfactory--gwon-a0034ff-47739120631` (unlabeled, main
`a0034ff`, producer/activate run `47739120631`) serves 100%.
`AI4IA_APPS_GATEWAY_ENABLED` is true in both the repository variable and the IaC
default. The C3 and `apps-off` revisions are deactivated, and the app-local
SimpleL7Proxy, its APIM `openai` API and the legacy model-gateway URL/key
wiring are removed from source.

**Flag-off is not a rollback.** With `AI4IA_APPS_GATEWAY_ENABLED=false` and no
legacy model gateway URL configured, the API refuses startup; there is no
silent revival of the deleted path. Roll back with `operation=apps-rollback`
while the prior `gwon-` revision is still active; after `apps-retire`, revert on
main, produce a new image and run `apps-rollout`. See the
[release lane](deployment.md#steady-apps-gateway-release-lane).

The packaged secretless `apps_gateway.json` is the gateway-issued allowlist
projected onto existing AI4IA catalog IDs and protocols. The API caller is the
existing `id-api-slurmfactory` UAMI (client
`39f0bdd7-4df0-4862-858c-fd96208d87cc`, audience
`api://1fbab12a-6526-44b5-ac43-b8dd54a25256`, scope that audience plus
`/.default`).

All app model clients share strict dispatch: chat, Responses, agents/tool
loops, workflow/summarization/memory planning, embeddings/library retrieval and
images. Browser SSE is a nonstreaming-model facade, not gateway SSE proof.
Azure OpenAI realtime, the legacy Speech gateway and Code Interpreter are **not served
(refused under apps-lane strict mode)**, as are image edits, legacy Claude,
audio chat/TTS, Cohere embeddings and MAI
Thinking. FLUX.2 is served for generation only through the manifest-issued
`/images/generations` operation. Required follow-up operations must be qualified by the gateway owner,
not restored through an app escape path. The only accepted non-gateway
exceptions are toolbox MCP through the app APIM `ai4ia-toolbox-mcp` API (not
inference) and Content Understanding (a non-model control plane). Search, Blob,
Cosmos, identity and telemetry planes are not inference routing. The gateway
owner deletes live gateway APIM/Foundry objects; this repository's source
cleanup deletes nothing in Azure.
Speech Voice Live with or without an owned avatar and photo avatar management may use the
separately enabled apps transport; neither permits direct provider calls.

Whisper transcription is currently selected by the packaged apps manifest and its
owner-authorized snapshot operation delta. Gateway LIVE confirmation was received
2026-12-11T21:58:13Z; app-origin acceptance is still candidate-not-qualified.
`AI4IA_APPS_GATEWAY_TRANSCRIPTION_ENABLED` defaults unset and follows exact
manifest issuance, so **no env change is needed** when releasing on the serving
template. Explicit `false` disables catalog availability and dispatch. An issued
`gpt-transcribe` operation and matching snapshot grant make that US Data Zone
model the default when eligible, without a flag change. Whisper remains
selectable and a pre-dispatch fallback while issued. The app owner separately
merges, releases and runs one acceptance call. See the
[contract and activation details](gateway-ownership.md#apps-lane-transcription-contract).

Synchronous OCR is mapped in the packaged apps manifest for `mistral-ocr-4-0`
(preferred) and `mistral-document-ai-2512`. A reviewed consumer manifest must
explicitly map its OCR model and allow
`/deployments/{deployment}/document/ocr`; the manifest's canonical deployment
is used in both path and body, with gateway snapshot enablement also required.
The API-only `AI4IA_APPS_GATEWAY_DOCUMENT_OCR_LARGE_BODY_ENABLED` defaults unset,
following manifest OCR issuance on the apps lane: the packaged configuration
admits up to 44,040,192 bytes for `document_ocr` without a new environment variable.
Explicit `false` restores the OCR 1 MiB cap; every other scope stays at 1 MiB.
This size setting cannot grant an operation or bypass existing release gates.
The separately approved app release and receipt verification remain required;
source checks are not live OCR acceptance. The 180-second timeout,
no-retry/no-fallback posture, raw-response handling, page billing and four-way
ingest concurrency are unchanged. A 502, 504 or client timeout may be billed
and must not be replayed. The 2512 model is deprecated December 15, 2026 and
retires February 15, 2027; prefer OCR 4.0.

For completed nonstreaming HTTP requests, the API forwards only bounded native
gateway headers (`x-gw-request-id`, `apim-request-id`, `x-gw-partition`,
`x-gw-model`). `x-ai4ia-gateway-status` is the actual upstream HTTP status.
Require `x-ai4ia-gateway-call-count: 1` and
`x-ai4ia-gateway-evidence: complete` for a single-call evidence row. These
headers are transport evidence, not provider model identity, pricing or
authorization, and do not enter telemetry. Record only status, UTC time,
latency and those IDs; never prompts, output or credentials. Configuration
shape is in the [configuration reference](../configuration-reference.md#thin-gateway-consumer-as-built-default-on).

Local dependencies retained under thin routing: catalog capability/runtime/
actor admission, prompt/output limits, owner/tool approvals, receipts, soft
entitlements, native token usage and hard-quota admission. Selected models have
unknown local prices; unknown usage or prices are not zero.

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
image, OCR, Decision, speech, image-edit and transcription routes additionally need their named scope in the API-only `AI4IA_SHARED_GATEWAY_SCOPES`, which is not wired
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
Ordinary mode keeps the legacy `/openai` posture validation, which refuses
startup unless the apps gateway is selected or a legacy URL is configured. It also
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

### Apps media correlation

Keep `AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES` unset until each named media
operation has gateway support and separate release approval. It is an API
setting, not an azd variable. The [configuration reference](../configuration-reference.md)
lists the exact operations and header shapes. Verify a joined request using
only an opaque request ID, expected feature and owner-only item link. Never
copy a provider URL, user identity or prompt into a trace. Clear the setting
to stop labeling; that neither disables authorization nor retries any work.
Member video (`AI4IA_APPS_VIDEO_MEMBER_ACCESS`) requires all three video
operations, so set both only through the
[signed member profile](deployment.md#signed-member-video-profile); clearing a
video label with member access on refuses startup.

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

Azure OpenAI realtime is **not served (refused under apps-lane strict mode)**.
The default-off [Speech transport](#speech-voice-live-second-voice-provider)
uses a separately issued, gateway-owned WebSocket route, not the removed
app-local APIM APIs or keys.

### Staged GA Realtime

**Not served (refused under apps-lane strict mode).** The GA Realtime APIM WebSocket API, its base URL and scoped key are removed from source.

### GA voice model migration

**Not served (refused under apps-lane strict mode).** Realtime model migration has no served path while the apps gateway is selected; catalog rows remain inventory only.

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

**Source only, default off.** Strict mode admits Speech Voice Live only with
`AI4IA_SPEECH_TRANSPORT=apps_gateway`; Azure OpenAI realtime stays refused. The
relay retains browser authentication, Origin validation, policy and metering.
Ordinary voice-only works independently, except on an explicit avatar-only
release where it is refused. An avatar session additionally requires an
active owner-scoped avatar grant. Both use the
existing apps bearer in the server WebSocket handshake, never a browser
credential or gateway key. The handshake goes to the separately configured
`AI4IA_SPEECH_APPS_REALTIME_ORIGIN` (private APIM `wss://<service>.azure-api.net`), never the apps
REST host. It uses the startup-configured `AI4IA_SPEECH_APPS_MODEL`
(recommended: `gpt-realtime`); startup refuses either one unset or invalid. It does not offer
client-reference echo cancellation. Refusals do not trigger another transport.
See the [API settings](../configuration-reference.md#speech-voice-live-second-voice-provider).
The selected model must match the issued handshake. If group policy restricts
model categories, preserve existing grants and explicitly include `realtime`
for Speech users; a `video` grant does not include voice. Both the initial
connection and subsequent frames enforce it. The web and API tools switches
must agree before the UI offers tools. No access or release is implied.

ARM Incremental mode does not delete a previously provisioned Speech Voice Live
APIM API or its API-scoped subscription. Removing them is a separate change:
suspend or revoke the subscription first, review a targeted what-if, and obtain
approval. Never use complete deployment mode on the shared resource group or APIM.

### Multi-application gateway controls

**Not served (refused under apps-lane strict mode).** The app-local SimpleL7Proxy, its App Configuration-driven limits and the APIM `openai` model API are removed from source. Model traffic goes only to the gateway-owned apps route; see [thin gateway consumer](#thin-gateway-consumer).

### Retired scaffolding and operational add-ons

The incomplete private-network foundation, multi-application proxy projection,
proxy durable async, Event Hub export and hosted CompanionApp console are
removed. They are not flag-gated alternatives to the supported data tier.
The separately reviewed [API-only private Cosmos recovery](deployment.md#api-only-private-cosmos-recovery)
uses a new finite phase contract, not those retired switches, and creates no
other data-service private endpoints. A real multi-application or
private-network design needs a separately reviewed implementation.

The hosted app-local proxy itself is now removed from source; model traffic uses
only the gateway-owned apps route. Ordinary Durable Task workflows,
approvals/scheduling and offline behavioral evaluations are not retired.
The vendored CompanionApp source snapshot and the rest of the vendored proxy
source have been removed from the repository.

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

**On the apps gateway lane** Content Understanding uses only the packaged
manifest's `contentUnderstandingPath` on the apps base with the lane identity; the
serving template's direct `AI4IA_CU_BASE_URL` and any key are ignored, so the apps
release needs no environment change. Library uploads are capped at 44,040,192
bytes (GR-6), submits are never resent, and a disabled gateway hold (503
`content_understanding_disabled`) fails the document rather than going direct.
Rollback is the gateway hold or restaging a prior producer receipt. See the
[Content Understanding contract](gateway-ownership.md#content-understanding-contract)
for the operation allowlist, error mapping, evidence and the one-attempt proof.

Gaps: the web upload UI is document-centric, custom analyzer authoring is not
surfaced, folder-level sharing is not implemented, and `public` documents remain
tenant-walled rather than anonymous public links.

### Document compute and inline attachment compute

**Not served (refused under apps-lane strict mode).** Code Interpreter library, inline and raw-file compute are removed from the template; the dedicated Code Interpreter APIM API and keys are gone.

### Image generation acceptance

`/api/images/options` projects an advisory `retirementNotice` from the
catalog's `imageRetirement` only for the matching callable gateway snapshot
version (otherwise, off the apps lane, matching eligible deployment versions).
The [public Azure schedule](https://learn.microsoft.com/azure/foundry/openai/concepts/model-retirement-schedule#foundry-models-sold-by-azure)
lists FLUX.2 Pro and Flex v1 for January 20, 2027 with no replacement listed,
and GPT Image 1.5, 1 Mini and 2 for March 1, 2027. Missing or conflicting
version evidence suppresses the notice, not the model. These dates are not
subscription deprecation evidence, routing cutoffs, replacement grants or
price changes. Never reinterpret historical receipts. An unavailable saved
selection stops the chat image tool before any image claim or dispatch;
actual failures after dispatch still retain per-model results.

Use the signed-in owner's `/api/images/options` and the current price disclosure
before testing each model. Unknown estimates are not free. Use one authorized
attempt per case and stop on an unexpected result; do not replay a timeout or
an HTTP 200 that the app refused.

- `POST /api/images/generations` returns inline base64 only. Verify one
  decodable image; this route neither creates nor proves a stored artifact.
- The Image composer (`POST /api/images/session-generations`) and a chat turn
  with only `generate_image` selected must each yield one saved image attachment
  with the requested model. Reload the conversation and check the owner's
  `GET /api/images/artifacts/{id}` returns the image. A gateway 200 does not
  prove a successful Blob write or read.

Record UTC, serving revision, model, surface, app correlation ID and outcome.
Join the API console's `image_gateway_response` by that local correlation.
It records the issued model, HTTP status, decoded HTTP body byte count (not
APIM wire size), a fixed media type or `other`, and a validated gateway
request UUID when present. Use this UUID, not the app ID, to join gateway
evidence, especially for a multi-call chat turn. FLUX.2 requires a single
inline PNG: the app checks the entire bounded base64 and PNG container, not
just its signature. `image generation response refused` gives a fixed shape
category, not a provider diagnosis. Never capture prompts, image bytes,
response bodies or URLs, or fetch a returned URL.

### Image editing

**Not served (refused under apps-lane strict mode).** Image edits have no apps-gateway route and are forced off while the apps gateway is selected.

The [gateway owner's editing work](https://github.com/ian-t-adams/planetexpress-gateway/issues/11)
has an **offline** interoperability check. From `app/api`, run
`python -m pytest -q tests/test_apps_image_edits.py`. The synthetic black square
and fixed prompt must produce the reviewed 3,638-byte multipart body. Only
that exact body receives the offline request headers. The encoder supports
one 1024x1024 RGB8 PNG up to 1,000,000 bytes, whole-image edits only, with
fixed low quality. The reader checks a bounded, single-image inline
reply with `Cache-Control: no-store`, the original trace parent and trace ID,
and separate gateway and provider request IDs. These headers are evidence,
not authority or proof of placement. Missing usage and `unpriced` mean
unknown usage and cost respectively, not zero. Extra headers fail the
offline check; do not strip unexpected evidence to make it pass.

This check has no sender and grants no access. Do not send a test edit to the
generation path, use legacy credentials or replay an unverified result. Live
acceptance requires a separately issued edit operation in both the app
manifest and the gateway consumer snapshot, a reviewed owner-bound dispatcher
and a signed release. Generation success is not edit approval.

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

**Source only, default off.** Apps photo avatar management uses only the
existing gateway lane and its app-bound home project. Runtime never creates or
replaces that project; missing or unreadable project state makes avatars
unavailable. Limited Access and the `CustomAvatar` capability probe still gate
creation. Lists remain owner-scoped in Cosmos; previews retain their independent
host and content checks and never carry the apps bearer. Live avatars require
both features and the existing owner grant. Existing records and previews are
retained, not deleted. Disable the feature switches to turn off apps Speech; do
not switch to a legacy gateway as a rollback.

**Eligibility only.** After separate approval, run
`python -m ai4ia_api.photo_avatars.verify_gateway --confirm` once inside the
signed API workload with the packaged apps configuration, not on a workstation.
No Speech flag or additional deployment is required. It sends only a bodyless
GET to `/photo-avatars/features`, followed only on success by
`/photo-avatars/project`, relative to the issued apps base. Require `eligible`
and both gateway request IDs: HTTP 200, exact `CustomAvatar` feature and
`kind: PhotoAvatar` project, respectively. Retain only the fixed outcome,
operation, status and request IDs. No name, avatar inventory, owner ledger,
management write, WebSocket, retry, or billable call belongs in this check.
It does not verify the live model, preview copying or permission to create.
The gateway must bind both REST and WSS to the original owning account,
not just a different account in the same region. An ordinary signed API
rollout is **not** an activation packet. Never restore retired keys or weaken
strict mode. See the [signed avatar profiles](deployment.md#signed-avatar-profiles).

**Existing gallery.** The signed `avatar-use-v1` profile needs only the
existing project, `GET /photo-avatars/features`, `GET /photo-avatars/project`
and `GET /photo-avatars/{providerId}` on the apps base plus the separately
issued private APIM Voice Live handshake. No query, project write or
provider inventory. Resolve only the owner's Cosmos records and existing
private Blob previews. A pending status read may check state but cannot
follow a provider link. Live use checks readiness and home before opening
the governed relay. A browser without playable avatar video must not
start a stand-alone audio session. The server applies a hard deadline to
admins too. The $0.60 standard and $0.80 HD per-minute retail references
do not identify a confirmed VASA rate. At ten minutes they illustrate $6
or $8 respectively, **plus** Speech/model use, not a price promise or cap.
Actual billing remains unverified.

**Text creation only by separate approval.** `avatar-text-v1` adds `create`
to the same verified mapping and the exact single-attempt
`PUT /photo-avatars/{providerId}`. The API mints the ID. Only `properties`
with `prompt` and optional catalog `gender`, `age`, `ethnicity` and `style`
can leave. The app keeps the name private, checks the current fictional-adult
attestation and meters creation (estimated $2 per character). No upload,
enrollment, project creation, delete or replay of a possibly accepted write.

**Proposed temporary exception, not an issued content route.** The AI4IA
media owner must approve `previewCopy` for text creation. Only a successful
owned status response can supply the short-lived preview link in memory.
`app/api/src/ai4ia_api/photo_avatars/preview.py` accepts HTTPS port 443 at the exact packaged
preview host, no userinfo or fragment; bounded DNS (5 seconds), public IP
pinning, direct bare transport with 20-second HTTP timeouts, no redirects,
retries, cookies, ambient credentials, proxy, bearer or content encoding.
Only PNG or octet-stream responses up to 8 MiB and a validated PNG up to
4,096 pixels per dimension are copied into the owner's existing `avatars`
container. Never persist, return or log the signed URL. Use-only does not
perform this copy. Remove the exception when the gateway owner issues and
qualifies a fixed private institutional preview-delivery route; no direct
provider generation or media fallback is authorized.

**Degradation and rollback.** Enrolled owners can still see existing private
records when provider capability fails, with `usable: false`. Neither
signed profile permits deletion. ARM Incremental mode does not delete what an earlier provision
created: the `photoAvatars` Cosmos container, the `avatars` Blob container, their
data, any provider avatars in the home account, and any retained photo-avatar
APIM API, named value and API-scoped subscription stay until a separate change.
Full deactivation is destructive: refresh the live inventory, suspend or revoke
the retained subscription first, review a targeted what-if with no unplanned
deletes, and obtain explicit approval. Never use complete deployment mode on the
shared resource group or APIM. Removing either container deletes user data.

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

On the apps lane the API uses the packaged `foundryToolboxMcpPath` and the
existing apps managed identity. Both legacy MCP env settings are ignored, so no
serving-template update is needed. Outside that lane, provision wires the
legacy APIM gateway URL and subscription key; startup fails closed if either is
missing. Official servers are
admin-curated and marked trusted for discovery/attachment; that standing trust is
**not invocation approval**. Interactive external/destructive calls on both
official and BYO planes still use the exact-argument approval policy described
above unless explicit, current session/run consent covers the enabled contract.
Direct/durable workflows also require authority for gated calls; they do not
inherit an unattended approval bypass.

### Foundry Agent Service toolbox (bridge)

A Foundry **toolbox** is itself an MCP endpoint, so AI4IA consumes it as a single
entry in the official MCP plane above, with **no dedicated app flag**. This
routes toolbox tools and skills through the apps gateway on the apps lane.
**Activated in this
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
