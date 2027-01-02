# Configuration Reference

This is the operator map from deployment inputs to Bicep parameters and runtime
settings. Input variables, generated outputs, raw module defaults, and the
showcase profile are different authorities; do not treat any of them as a live
inventory. Use [feature enablement](runbooks/feature-enablement.md) for rollout
prerequisites and dated observations.

The Conversation Inspector and its session/tool/memory/usage endpoints require no
new feature flag. They expose only capabilities already enabled by the authoritative
API settings below; disabled library, memory, voice, or telemetry sources return an
explicit disabled/unavailable state.

**Chat media tools.** Conversation overrides and user agents can select
`generate_image` and `draft_video` for typed, tool-capable chat. Neither is a
voice or workflow-step tool. Ordinary workflow steps can still run with saved
or inherited selections, but report these tools as chat only and cannot invoke
them. Tool-enabled v3 automation and nested workflows retain their existing
chat-only selection checks. The chat
stream emits `mediaAttachment` from the private result sink, not model text;
saved messages carry those references in `attachments`. Image generation needs the existing image flag,
private store, eligible model, tool policy and entitlement. The store retains a
create-only marker per owner, session and tool-call ID before generation; a
duplicate or uncertain claim cannot spend again. A fresh model call with a new
ID is a distinct request. Video drafts require an available ordinary submission
profile from the authenticated video capability, not a qualification window.
Only `prompt` and `model` are accepted. Profile defaults and the quote come
from the service, never model-supplied settings. Member prompts use fixed-v1;
the API retains the stricter pilot rule.
Drafting adds only an owner-message attachment, never a paid claim or consent.
The existing video endpoint checks eligibility and explicit consent again.
No new gateway route, grant or deployment setting is added.

## Owner-private Activity

`AI4IA_ACTIVITY_ENABLED` maps to the `activityEnabled` Bicep parameter and the
API and Next.js runtime setting of the same name. It defaults **false** in code,
modules and azd parameters. The deployment workflow forwards the repository
variable; the API is authoritative even if the web setting differs.

When enabled, **Activity** (`#/activity`) lists only the signed-in owner's
retained receipts and usage ledger entries from the last 90 days: chat, voice
(Voice Live, published and avatar sessions) and workflow (interactive, durable
and scheduled runs) receipts stored on assistant messages, library document
records, and ledger entries. Each row carries its surface (`chat`, `voice`,
`workflow`, `library` or `usage`). `GET /api/activity?limit=25&cursor=...` returns at most 50 entries
with an opaque keyset cursor and fixed upper time boundary; detail is
`GET /api/activity/{actionIdOrTraceId}`. Identity is derived solely from the
validated token/session. Foreign or expired IDs return 404. There are no
cross-user/admin modes and no new container or model calls.

The drawer displays a bounded
[`gwtrace.summary/v1`](schemas/trace-summary.v1.schema.json) summary. Stored
summaries are validated against that contract, then projected more strictly:
labels that are not short identifier tokens (span names may be
`{operation} {model}`) become null, and unpriced span costs drop their amount.
Older records without a conforming summary show available metadata and ledger
evidence, not invented spans. Missing
counts, prices and timings display **Unknown**, never zero. Prompt/response
text, tool arguments/results, document names and user identity fields are
excluded. Receipt reads do not reprice historical usage. Ledger amounts are the
billing values; span costs are separately labelled by source and are not added
to ledger costs. Ledger entries with no exact session/correlation receipt link
remain visible as usage actions. Library history without a durable ledger link
does not guess at attribution. This list is not an additive billing report.

## Resumable workflow automation

| Input and runtime variable | Bicep parameter | Default | Runtime contract |
| --- | --- | --- | --- |
| `AI4IA_WORKFLOW_APPROVALS_ENABLED` | `workflowApprovalsEnabled` | `false` | Enables explicit v3 exact-call suspension on the existing durable host; requires metering, a finite runtime and approved protocol-v1 sessions. Entra and Cosmos are required outside local. |
| `AI4IA_WORKFLOW_SCHEDULING_ENABLED` | `workflowSchedulingEnabled` | `false` | Enables finite once/daily/weekly safe-only schedules. Requires resumable approvals; no standing consent, fresh-claim impersonation or hard dollar guarantee. |

The API advertises availability at `/api/workflows/automation/config`; there is
no independent web enable flag. Disabled features do not dispatch new work.
Existing owner status, cancellation and accounting remain separate from new
execution authority. Both variables flow through the existing deployment job;
neither provisions another resource. See
[resumable workflow automation](workflow-automation.md) for bounds, DST,
idempotency, unsupported group/dollar-cap cases and recovery.

## Per-user automatic memory

The **Automatic memory** switch in **Context > Memory** is on by default when
the configured backend is available. It is not a deployment feature flag or
session/run tool consent. The owner-scoped `GET` / `PATCH
/api/memories/preference` contract persists the preference and a monotonic
generation in the existing per-user Cosmos memory state. Historical absent
fields default on; no new resource, RBAC, index, migration, or azd variable is
required. `AI4IA_MEMORY_STORE=disabled` still prevents automatic memory regardless
of the per-user setting.

Off preserves explicit record management and historical messages/receipts while
fencing automatic recall and planner/model-tool mutations. Storage failures are
not enabled defaults. Deploy the preference-aware API to all replicas and durable
workers before relying on the switch; mixed older writers cannot enforce it.
See [memory architecture](memory.md) for the API and concurrency contract.

## Admin operations queries

| API setting / environment | Source | Purpose |
|---|---|---|
| `log_analytics_workspace_id` / `AI4IA_LOG_ANALYTICS_WORKSPACE_ID` | Existing workspace `customerId` output | Managed-identity `LogsQueryClient` target for fixed admin KQL |
| `log_analytics_workspace_resource_id` / `AI4IA_LOG_ANALYTICS_WORKSPACE_RESOURCE_ID` | Existing workspace ARM id | Azure Portal diagnostics link only |

`infra/modules/monitoring.bicep` exports the existing workspace customer id and
`infra/modules/api.bicep` supplies both values to the API Container App. No workspace
is added. Monitoring Reader on the app resource group covers the existing workspace
and single-resource ARM metrics; if it cannot query the workspace, panels return
`unavailable`. Legacy `AI4IA_METRICS_ENDPOINT` and `AI4IA_METRICS_SEARCH_ENDPOINT`
are accepted but ignored by platform metrics; no regional endpoint is required.
The operations queries consume metadata-only custom events in the existing
workspace `AppEvents` table. No additional workspace, diagnostic setting, or role
assignment is created.

## Required deployment ownership values

| Purpose | azd / CI variable | Bicep parameter | Notes |
| --- | --- | --- | --- |
| Deployment posture | `AI4IA_APP_ENVIRONMENT` | `appEnvironment` | `dev` or `prod`; the template defaults to `dev`, but the deploy workflow requires an explicit value. Set `prod` for any real environment. Reaches both the API and web Container Apps. |
| Model capacity profile | `AI4IA_MODEL_CAPACITY_PROFILE` | `modelCapacityProfile` | `baseline` (unchanged portable default) or `production`. Production requires a complete reviewed `productionCapacityPolicy` and explicit per-deployment selections in `infra/models.json`; it refuses missing policy before Azure reads and rechecks asserted pool reserves before ARM. The shipped catalog intentionally has no production assignments. Model capacity writes belong to the gateway; these profiles select app verification expectations only. See [production policy and offline recommendations](runbooks/deploy-to-azure.md#production-capacity-policy-and-offline-recommendations). |
| API schema and interactive docs | `AI4IA_OPENAPI_ENABLED` | `apiOpenapiEnabled` | Bicep explicitly emits true or false; the deployed default is false in both dev and prod. A raw local API with the setting unset retains its environment-dependent default. This reduces accidental surface exposure; it is not an authorization control. |
| Accountable owner tag | `AI4IA_OWNER` | `owner` | Do not leave this as a personal fork default. It lands on resource tags. |
| Auth provider | `AI4IA_AUTH_PROVIDER` | `apiAuthProvider` | `entra` or `dev`; **defaults to `dev`**. `dev` derives identity from the client-supplied `X-Dev-User` header, so it is only ever safe locally. Any deployed environment wants `entra`, which additionally requires `AI4IA_ENTRA_TENANT_ID`, `AI4IA_ENTRA_AUDIENCE`, and `AI4IA_ENTRA_WEB_CLIENT_ID`. The API refuses to start when its Entra values are incomplete, and the web renders a configuration-error screen rather than falling back to dev auth when its tenant, scope, or client ID is missing. |
| Permit dev auth outside local | `AI4IA_ALLOW_DEV_AUTH` | `apiAllowDevAuth` | **Defaults to `false`, and leave it there.** Setting it `true` lets a *deployed* environment accept `X-Dev-User` client-asserted identity — any caller can name itself, so admin checks and per-user isolation stop meaning anything. It exists only for a throwaway demo with no Entra tenant. `AI4IA_APP_ENVIRONMENT=prod` ignores it outright. With both this and `AI4IA_AUTH_PROVIDER` left at their defaults, a fresh deploy **fails at startup** rather than serving insecurely; that is deliberate. |
| Cost center tag | `AI4IA_COST_CENTER` | `costCenter` | Defaults to `genai-demo`; override for real chargeback. |
| Identity-only auth on Foundry | `AI4IA_FOUNDRY_DISABLE_LOCAL_AUTH` | `foundryDisableLocalAuth` | **Defaults to `true`, and leave it there.** It is what makes gateway-only model routing an IAM boundary instead of a convention: with account keys live, anything holding one can call a Foundry deployment directly and skip APIM's rate limiting, residency policy, usage metering and priority routing. Nothing in this repo needs a Foundry account key — APIM authenticates with managed identity, Content Understanding uses its narrow managed-identity role, and Voice Live/Code Interpreter reach dedicated APIM APIs. Set `false` only to recover from a proven key dependency a live deploy uncovered, and record why. |
| Claude legal entity | `AI4IA_CLAUDE_ORGANIZATION_NAME` | `claudeOrganizationName` | Required for direct federation/target provisioning, not for consuming an already deployed upstream APIM. Legal entity sent in Anthropic `modelProviderData`; never derive it from `AI4IA_OWNER` or use a placeholder. |
| Claude country | `AI4IA_CLAUDE_COUNTRY_CODE` | `claudeCountryCode` | Required for direct federation/target provisioning. Uppercase ISO-2 country code accurately describing the organization accepting Anthropic terms. |
| Claude industry | `AI4IA_CLAUDE_INDUSTRY` | `claudeIndustry` | Required for direct federation/target provisioning. Lowercase Foundry Marketplace industry value accurately describing the organization. |
| APIM publisher email | `AI4IA_APIM_PUBLISHER_EMAIL` | `apimPublisherEmail` | Required by API Management. Use an operator-owned mailbox, not a person. |
| Monthly budget amount | `AI4IA_BUDGET_AMOUNT` | `budgetAmount` | Defaults to `1500` in the subscription billing currency. Set this to an approved envelope before provisioning. |
| Budget start date | `AI4IA_BUDGET_START_DATE` | `budgetStartDate` | Required by the real-provision gate in `yyyy-MM-01` form. Pin it to the environment's creation month; Azure rejects changing an existing budget start date. |
| Budget and alert recipient | `AI4IA_ALERT_EMAIL` | `alertEmail` (also the fallback for `budgetAlertEmails`) | Required by the real-provision gate so the unconditionally created budget cannot track thresholds without notifying anyone. |
| Additional budget recipients | Bicep override only | `budgetAlertEmails` | Optional array for Bicep callers that need budget mail sent somewhere other than `AI4IA_ALERT_EMAIL`. |
| Entitlement admin shared secret | `AI4IA_ADMIN_API_SECRET` | `adminApiSecret` (`@secure()`) | Optional; empty by default. Only meaningful under spoofable dev auth — empty means identity-only admin, which is the fail-closed posture under Entra. When set it flows to the api as the `admin-api-secret` Container App secret. Leave unset in a production tenant. It gates admin API calls only, not the admin usage exemption below. |
| Admin identities | `AI4IA_ADMIN_SUBJECTS` | `adminSubjects` | Comma-separated Entra user object ids (`oid`); empty by default. A token whose `roles` claim contains `admin` is also an admin, as is an address in the API-only `AI4IA_ADMIN_EMAILS` allowlist. Admin API access still goes through `require_admin`, including the secret above when it is set. **Every admin is also unrestricted on their own usage** (`auth.identity.admin_is_unrestricted`): the entitlement default and their own override, `disabled` included, the per-user photo avatar, live avatar minute and document library caps, and the per-user limits on saved agents (50), workflows (50) and custom MCP servers don't apply to them. `GET /api/entitlement` reports `source: "admin"`, and their usage is still metered. Spoofable dev auth never makes anyone unrestricted. Security checks and approvals, global feature switches and their prerequisites, Limited Access terms and the AI-generated disclosure, content filtering, technical bounds, Azure quotas, gateway throttling, group-policy restrictions and hard quota still apply, so grant admin sparingly. |

## Naming tokens (subscription / tenant portability)

These are **not** env vars or Bicep parameters — they live in `infra/models.json` under `naming`,
the single source of truth read by Bicep, the catalog scripts, and the app runtime. Change them
(and regenerate the model catalog) when standing the stack up in a new subscription/tenant. Full
procedure: [greenfield standup §5](runbooks/greenfield-standup.md#5-select-environment-posture-and-names).

| Token | `infra/models.json` path | What it names |
| --- | --- | --- |
| Subscription token | `naming.subscriptionToken` (default `slurmfactory`) | Every model deployment: `{model}-<token>-<region>-<sku>`. Must match between Bicep (creates the deployments) and the runtime catalog (routes to them) — a single edit + `scripts/gen-model-catalog.py` keeps them in sync. |
| Foundry token | `naming.foundryToken` (default `aiforia`) | Foundry accounts/projects (`mf-<token>-<env>-<region>`) and the computed toolbox MCP URL. |

Each model's optional `provisioningEnabled` catalog Boolean defaults to `true`;
`false` excludes that row from the main-stack model deployment template, independently of `runtimeEnabled`. Omission preserves
existing catalog behavior. A default-off staged candidate must explicitly set
**both** `provisioningEnabled: false` and `runtimeEnabled: false` until its scope
is approved. Provisioning opt-out alone does not disable runtime and can be
intentional for an externally managed deployment. Only an absent property takes
the legacy default: explicit null and other non-Booleans are rejected by catalog
validation and cause Bicep evaluation to fail even if that validation is bypassed.
The primary-region Content Understanding completion and embedding deployments
remain required by unconditional infrastructure outputs even when document
understanding is disabled; preflight rejects opting either required row out.
The gateway alone sets primary-account Content Understanding defaults using
receipt-backed manual REST until a gateway module exists. AI4IA postprovision
only GETs defaults (`2025-11-01`) and analyzer readiness. The `gpt-5.2`,
`prebuilt-analyzer-completion-mini` and `prebuilt-analyzer-completion` keys must
exactly match `AZURE_CONTENT_UNDERSTANDING_COMPLETION_DEPLOYMENT`;
`text-embedding-3-large` and `prebuilt-analyzer-embedding` must exactly match
`AZURE_CONTENT_UNDERSTANDING_EMBEDDING_DEPLOYMENT`. Missing/wrong keys fail
immediately by key name only and require gateway correction. Only transient/auth
GET errors retry, refreshing the token within a 15-minute budget.
This is a desired-template
opt-out, not deletion: the current incremental deployment mode does not delete an
already-deployed resource when it is omitted. Physical cleanup requires a separate
reviewed, operator-approved operation.

All availability profiles omit a dual-disabled candidate from offering and
capacity admission only after complete successful regional inventory proves
absence. Unknown inventory and missing runtime-on/provisioning-off deployments
remain blocking. Video categories remain rejected by gateway generation; this
staging contract does not establish a video transport or enable a route.

Capacity evidence retains both flag intentions and reports a conclusively absent
optional deployment as `absent`, not an incomplete catalog inventory. Its usage
remains unknown, never measured zero; incomplete sources or usage still prevent
a complete measurement report. Pool accounting preserves observed counter usage,
actual retained allocations and outside/unattributed allocation. Production
recommendations hold provisioning-disabled pools with an explicit unsupported
code and no proposed budget, rather than predicting non-reconciling changes.
These are source/offline contracts, not activation or live inventory evidence.

Production availability preflight requires successful terminal inventory for all
catalog regions before excluding an absent dual-disabled source candidate.
An absent candidate may lack production metadata and causes no offering or quota
request of its own. Runtime-on/provisioning-off deployments remain required.
Present provisioning-disabled rows require reviewed production capacity/bounds,
exact scoped deployment ID, canonical account name, model format/name/SKU, an
observed version admitted by the pool's operator-reviewed version list, Succeeded
state and `OnceNewDefaultVersionAvailable` (plus an exact router subset when
applicable). A version Azure rolled to stays unreviewed until the operator adds
it to that pool's reviewed versions. Missing,
duplicate, continued, failed or mismatched evidence refuses admission.
The pool calculation preserves each such deployment's proven **actual** positive
integer allocation within its reviewed bounds; it never substitutes a smaller
selected capacity for a reduction the template will not execute. Outside
allocation and all reserve components remain included. This conservative pool
accounting does not reconcile a retained deployment to its selected capacity.
Across baseline and production, preflight also rejects a present
provisioning-disabled deployment whose proven positive integer capacity differs
from the selected profile's exact postprovision evidence. Unknown expected or
actual capacity is blocking, not an inferred historical allocation. Provisioned
rows retain their existing addition/reconciliation behavior.

An account-list response is not proof of absence if target candidate names,
kinds or locations are malformed, or prior endpoint output conflicts with
owned-looking account candidates. Such evidence is unavailable, not an empty
regional deployment inventory. A successful complete empty account list can
still establish optional absence; it does not establish freed quota.

The source-target postprovision gate consumes additive version-1 evidence in
`AZURE_EXPECTED_MODEL_DEPLOYMENTS`: exact account IDs and catalog-derived
deployment identity, required/optional status, selected capacity and upgrade
policy. The existing `deploymentNames` projection is unchanged. Legacy outputs
without versioned fields retain their strict names/state gate; partial or invalid
versioned evidence cannot fall back to it. Only dual-disabled source rows are
optional. Runtime-on/provisioning-off rows remain required, as do
provisioning-on/runtime-off rows. A successful complete inventory can establish
optional absence for that observation, never deletion or freed quota. Every
present row must match its exact account/resource ID, model format/name, SKU,
positive integer capacity and Succeeded state, report a non-blank observed
version, and use the `OnceNewDefaultVersionAvailable` policy. The evidence's
catalog version is a creation baseline, not a pin: an upgraded version within
the same format/name passes. Evidence naming any other desired policy fails. An
observed legacy `OnceCurrentVersionExpired`, null or absent policy is reported as
a WARN drift (gateway-owned, not repaired by AI4IA), never accepted as the
target; any other observed policy, such as `NoAutoUpgrade`, fails.
Unknown resources, duplicate identities, failed/continued inventories and missing
or mismatched evidence fail closed.

> **Rolling model versions (owner decision 2026-12-09).** The gateway owns and
> writes every model deployment with
> `versionUpgradeOption=OnceNewDefaultVersionAvailable` and omits
> `model.version` from its writes; AI4IA only references them as `existing` and
> issues no deployment PUT/PATCH. Exact-version reproducibility is deliberately
> given up. `infra/models.json` versions are creation baselines and identity
> metadata; the preflight and postprovision gates validate format/name,
> capabilities, dimensions, SKU/capacity and the policy instead. Exceptions stay
> exact: the model-router routing subset, `scripts/external-model-deployments.json`
> fleet rows and production pools' reviewed version lists. Auto-upgrade is
> neither a retirement extension nor a guarantee that a newer version exists.

The separate checked-in `scripts/external-model-deployments.json` declares only
fleet-owned live rows outside that catalog. Its exact account ARM ID, deployment
name, model format/name/version and SKU must match the complete live inventory;
patterns, prefixes, extra fields, missing rows and mismatches fail closed.
Matching declarations are reported as `INFO` and are excluded from Bicep,
catalog inventory and AI4IA allocation.
The five Fal video deployments moved into the gateway-owned account are no
longer declared there; AI4IA must not recreate or re-capacity them.

Verification capacity uses the selected profile, never an observed value as its
own expectation. For an optional production row lacking a configured allocation,
the output carries explicit null without evaluating strict production selection.
Such a row may be absent, but a retained deployment fails verification until
reviewed expected capacity is available. There is no baseline/zero fallback or
inference of its historical allocation. Required production rows still fail
evaluation without production metadata. Resource construction and the existing
deployment set are unchanged; this metadata does not deploy retained resources
or reconcile their capacity.

## Feature flags and prerequisites

A flag is set one of two ways, and they are not interchangeable.

- **azd / CI variable** — a repo variable that `deploy.yml` forwards into the azd
  environment and `infra/main.parameters.json` reads with a `${VAR=default}`
  token. Both halves are required. Set it in repo settings; no code change.
- **checked-in parameter** — a literal value in `infra/main.parameters.json`.
  Changing it is a pull request, not a repo-variable edit.

The distinction matters because getting it wrong is silent: setting a repo
variable that no `${…}` token reads leaves the deploy green and the value
ignored. The **Runtime setting emitted** column below is what Bicep writes into
the container — those names are *outputs*, not knobs you set.

> **Template default vs observed state.** Every posture statement in this file
> describes the **template default**: what a fresh `azd up` produces from the
> checked-in Bicep and `infra/main.parameters.json`, including the `=default`
> half of each `${VAR=default}` token. It does **not** describe what any
> particular environment currently has, because azd environment variables
> override these without changing a tracked file.
>
> Do not infer "and live in this deployment" from a parameter row. A separately
> labeled, dated observation may record evidence gathered from repository
> variables, running Container App settings, deployed resources, and authenticated
> canaries; it is not a template default and must not be copied into a standup.

| Feature | azd / CI variable | Bicep parameter | Runtime setting emitted | Required companion config |
| --- | --- | --- | --- | --- |
| Atomic request-count admission | `AI4IA_HARD_QUOTA_ENABLED`, `AI4IA_HARD_QUOTA_ROLLOUT_ID` | `hardQuotaEnabled`, `hardQuotaRolloutId` | `AI4IA_HARD_QUOTA_ENABLED`, `AI4IA_HARD_QUOTA_ROLLOUT_ID` | **Defaults `false` and empty.** Outside the explicitly seeded local test fake it requires Entra, Cosmos and an approved `hard_quota_rollout_v1` record selected by the id; API startup validates that record, single-write Session consistency and the no-TTL `usage` container, and refuses otherwise. Request-count scope only: token/USD caps, durable execution and workflow automation stay refused, API startup refuses while any global default token/USD cap (API-only `AI4IA_DEFAULT_TOKENS_PER_DAY`, `AI4IA_DEFAULT_COST_PER_DAY_MICRO_USD`, `AI4IA_DEFAULT_TOKENS_PER_MONTH`, `AI4IA_DEFAULT_COST_PER_MONTH_MICRO_USD`) is set, and owners without an operator-bootstrapped document (including new sign-ups) are refused. Group-policy spend limits stay soft. A flag/id is not proof of writer drain. See [hard admission](hard-quota-admission.md#request-count-activation-contract) before activation. |
| Voice provider allowlist / default | n/a (server-authoritative) | `voiceProviderAllowlist`, `voiceDefaultProvider` | `AI4IA_VOICE_PROVIDER_ALLOWLIST` (default `azure_openai`), `AI4IA_VOICE_DEFAULT_PROVIDER` (default `azure_openai`) | Allowlist must always include `azure_openai`; default provider must be an allowlist member. The browser may only select an advertised, allowlisted provider. |
| Data residency | API-only setting; not mapped through azd/CI | n/a (API setting) | `AI4IA_DATA_RESIDENCY` (default `global`) | `global` \| `zonal` \| `us` \| `eu`. Restricts model routing by processing boundary. The available model set depends on the current catalog, not a fixed count; see [Data residency](#data-residency). |
| Document library / Content Understanding | `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED` | `documentUnderstandingEnabled` | `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED`, `DOCUMENT_LIBRARY_ENABLED` | Profile default `true`. Outside local, requires Cosmos, Blob, CU, configured Search and a catalog-resolved embedding deployment. Preprovision requires `searchEnabled=true`. CU endpoint defaults to the primary Foundry endpoint unless overridden. On the apps lane the packaged `contentUnderstandingPath` replaces that endpoint and any CU key with the apps route and lane identity, and caps library uploads at 44,040,192 bytes; see the [Content Understanding contract](runbooks/gateway-ownership.md#content-understanding-contract). |
| Content Understanding preview | `AI4IA_CU_PREVIEW_ENABLED` | `cuPreviewEnabled` | `AI4IA_CU_PREVIEW_ENABLED` | Profile default `true`. Enables only explicitly selected `2026-06-01-preview` capabilities. Production keeps the automatic/default analyzer on GA `2025-11-01`; synchronous Read/Layout are the preview choices exposed when this is true. `AI4IA_CU_API_VERSION` is **not** the preview switch: it pins the automatic path and `validate_runtime` fails startup if it is set to anything but `2025-11-01`, because preview analyzers carry their own API version. Turning preview off while a preview-analyzed document is awaiting enrichment fails that document (`The selected analyzer is not currently available.`) rather than silently re-analyzing it with the default analyzer. |
| Content Understanding Agentic analyzer | `AI4IA_CU_AGENTIC_ANALYZER_ID` | `cuAgenticAnalyzerId` | `AI4IA_CU_AGENTIC_ANALYZER_ID` | Existing, operator-created analyzer whose resolved `config.workflow` is `agentic.*`. Empty means unavailable. Provision validation requires preview and at least 400K TPM on the effective primary GPT-5.2 deployment. The portable 50K baseline is insufficient; source capacity metadata is not a substitute for configuring and validating the analyzer. |
| Azure AI Search | `AI4IA_SEARCH_ENABLED`, `AI4IA_SEARCH_LOCATION`, `AI4IA_SEARCH_SKU`, `AI4IA_SEARCH_SEMANTIC_PLAN`, `AI4IA_SEARCH_INDEX_PER_USER` | `searchEnabled`, `searchLocation`, `searchSku`, `searchSemanticPlan`, `searchIndexPerUser` | `AI4IA_SEARCH_ENDPOINT` and `AI4IA_SEARCH_INDEX_PER_USER` when provisioned | Profile default `true`; `AI4IA_SEARCH_LOCATION` profile default `eastus` (the raw Bicep default is empty, meaning "use the primary location"), and the region must have Search SKU capacity. Retrieval is hybrid vector + BM25, with the L2 semantic reranker on top when semantic ranking is on. `AI4IA_SEARCH_INDEX_NAME` (default `ai4ia-doc-chunks`) and `AI4IA_SEARCH_SEMANTIC_RANKING` (default `true`) are **API-side defaults that Bicep does not emit** — change them in code, not by setting a container env var, which a deploy would replace. **`AI4IA_SEARCH_INDEX_PER_USER=true` gives each user their own index** (`<AI4IA_SEARCH_INDEX_NAME>-u<hash>`), so the index name is a *prefix* in that mode; the per-user `user_id` filter is applied on every query either way, so isolation never rests on index routing alone. The trade is that the tier's index limit becomes a ceiling on **users** — 15 basic / **50 standard S1** / 200 S2-S3 — and the user past it cannot upload; that is raised as a named quota error, not a bare 400. Set `AI4IA_SEARCH_INDEX_PER_USER=false` for one shared index. Switching this value **strands existing chunks in the previous index** and needs a reindex (see [deployment runbook](runbooks/deployment.md#switching-the-search-index-tenancy-model)). Defaults are SKU `standard` (S1) and the **`standard` semantic plan**, which is billed per query (~$1 per 1,000) and has no monthly cap. Setting `AI4IA_SEARCH_SEMANTIC_PLAN=free` reverts to the free plan's 1,000 semantic queries/month, past which every semantic query fails, retrieval degrades to plain hybrid, and the store suppresses further semantic attempts for a cooldown that starts at 5 minutes, doubles per consecutive failure to a 1-hour cap, and clears on the first success. That breaker is retained on the paid plan too — only service-level failures (403/408/429/5xx/transport) open it; a request-specific rejection falls back for that query alone. Set `AI4IA_SEARCH_SEMANTIC_RANKING=false` to force plain hybrid. **`AI4IA_SEARCH_SKU` is not applied to an existing service by `azd provision`** — re-tier it explicitly with `az search service update --sku`, then align this value (see [deployment runbook](runbooks/deployment.md#changing-the-azure-ai-search-tier)). |
| Durable workflow execution | `AI4IA_ENABLE_DURABLE_WORKFLOWS` | `enableDurableWorkflows`, `durableTaskSkuName`, `durableWorkflowTimeoutSeconds` | `AI4IA_DURABLE_WORKFLOWS_ENABLED`, `AI4IA_DURABLE_TASK_ENDPOINT`, `AI4IA_DURABLE_TASK_HUB_NAME`, `AI4IA_DURABLE_WORKFLOW_TIMEOUT_SECONDS` (default 1800) | **Provisions a paid Azure resource** (Durable Task Scheduler + task hub), so enabling it needs an approved deploy; the azd token is retained for per-environment opt-out. Requires `AI4IA_SESSION_STORE=cosmos` — durability without shared storage is theatre, since a resumed orchestration on another replica must see the same session state. Both the endpoint and hub name are required outside `local`; `validate_runtime` fails closed if either is missing. When off, `POST /api/workflows/{name}/run` with `"durable": true` returns **422**, never a silent synchronous fallback. |
| Image generation | `AI4IA_IMAGE_GENERATION_ENABLED` | `imageGenerationEnabled` | `AI4IA_IMAGE_GENERATION_ENABLED` plus `AI4IA_IMAGE_BLOB_ACCOUNT_URL` when provisioned | Raw API/module default `false`; profile default `true`. The Boolean gates advertisement and generation, independently of storage presence. Enabled nonlocal generation requires durable media storage. |
| Image editing | `AI4IA_IMAGE_EDITING_ENABLED` | `imageEditingEnabled` | `AI4IA_IMAGE_EDITING_ENABLED` | **Default `false`** in the API, Bicep and the profile. Requires image generation (API startup and preprovision validation refuse otherwise) and reuses its durable image store. `edit_image`, `/edit_image` and the edit endpoints are offered only while a runtime-enabled `imageEditing` catalog model exists; `gpt-image-2.5-sunburst` is the preferred default. The API-only `AI4IA_GATEWAY_IMAGE_EDIT_API_VERSION` defaults to `2025-04-01-preview`, the dated inference version that documents `images/edits`. Edits stay cost-unknown. See [image editing](runbooks/feature-enablement.md#image-editing). |
| Custom MCP tools | `AI4IA_CUSTOM_TOOLS_ENABLED` | `customToolsEnabled` | `AI4IA_CUSTOM_TOOLS_ENABLED`, `CUSTOM_TOOLS_ENABLED` | Profile default `true`; requires Cosmos + Key Vault and Entra auth outside local/dev. Each user may register up to 20 servers. The API-only `AI4IA_CUSTOM_TOOLS_MAX_SERVERS_PER_USER` overrides that limit; its default `0` means the module default of 20, not no cap. Unrestricted admins (see admin identities above) skip it for their own servers; the SSRF egress check, Key Vault secret storage and per-call approvals still apply to them. |
| Session/run tool auto-approval | `AI4IA_TOOL_AUTO_APPROVE_ENABLED` | `toolAutoApproveEnabled` | `AI4IA_TOOL_AUTO_APPROVE_ENABLED`; availability read from the API | Default `false` in code, Bicep, and the profile. Allows explicit user consent; does not itself approve calls. Requires Entra auth and Cosmos outside local, preserves execution authorization and receipts, and creates no new Azure resources. |
| Application group policy | `AI4IA_GROUP_POLICY_ENABLED` | `groupPolicyEnabled` | `AI4IA_GROUP_POLICY_ENABLED` | Default `false`. Applies operator mappings to already-validated Entra role/group claims. Numeric restrictions remain per-user soft limits, not a pooled quota or Azure bill cap. |
| Operator policy mapping | `AI4IA_GROUP_POLICY_JSON` | `groupPolicyJsonBase64` (decoded to `groupPolicyJson`) | `AI4IA_GROUP_POLICY_JSON` | Empty/unconfigured by default; at most 64 KiB. Version-1 strict JSON with domain defaults, exact claim mappings, optional spend limits, and a default-empty mapped-admin ceiling. Execution-actor markers may opt into restriction-only model categories and soft limits without changing ordinary defaults; see [group policy](runbooks/feature-enablement.md#group-policy-and-reviewed-publishing). No credentials or directory lookups. Set the raw JSON; `main.parameters.json` reads its derived `AI4IA_GROUP_POLICY_JSON_B64` transport, and the API still receives the raw value (see [JSON-valued variables](#json-valued-variables)). |
| Reviewed asset publishing | `AI4IA_ASSET_PUBLISHING_ENABLED` | `assetPublishingEnabled` | `AI4IA_ASSET_PUBLISHING_ENABLED`; availability read from the API | Default `false`. Requires group policy, Entra, one tenant, and Cosmos outside local. Uses existing owner partitions; no migration, container, role assignment or publication is created by enabling the source gate. |
| Resumable conversation deletion | `AI4IA_SESSION_DELETION_ENABLED`, `AI4IA_SESSION_DELETION_ROLLOUT_ID` | `sessionDeletionEnabled`, `sessionDeletionRolloutId` | Same API env names; status read from the API | Defaults `false` and empty. New conversations only; no automatic enrollment or background cleanup. Outside local requires Entra, Cosmos, an approved durable cutover/recovery record, single-write-region semantics and compatible no-TTL partitions. A flag/id is not proof that old workers drained. See the [deletion runbook](runbooks/conversation-deletion.md) before activation. |
| Official MCP plane | `AI4IA_ENABLE_OFFICIAL_MCP` | `enableOfficialMcp` | `AI4IA_OFFICIAL_MCP_ENABLED`; legacy only: `AI4IA_OFFICIAL_MCP_GATEWAY_URL`, `AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY` (secret) | Profile default `true`. The apps lane requires the packaged `foundryToolboxMcpPath` and `ai4ia-toolbox` catalog entry, uses the existing apps managed identity, and ignores both legacy settings. Outside the apps lane, the legacy APIM URL and key are required when enabled. |
| Foundry toolbox (bridge) | `AI4IA_ENABLE_FOUNDRY_TOOLBOX` | `enableFoundryToolbox` (+ `enableOfficialMcp`) | consumed via the official MCP plane; `AZURE_FOUNDRY_PROJECT_ENDPOINT` output feeds `scripts/provision-foundry-toolbox.py` | Profile default `true`, but the toolbox asset itself is provisioned separately. The flag grants project-scoped Foundry User to the MCP APIM identity and deployment principal. See [`foundry-toolbox.md`](foundry-toolbox.md). |
| Private tool catalog (API Center) | `AI4IA_ENABLE_PRIVATE_TOOL_CATALOG`, `AI4IA_API_CENTER_LOCATION` | `enablePrivateToolCatalog`, `apiCenterLocation` | IaC creates MCP APIs, versions, definitions, an APIM environment, and active deployments | Profile default `true`; requires `enableOfficialMcp`. Every deployment uses the APIM consumer URL, never a raw upstream. Preview. |
| WebIQ search and retrieval | `AI4IA_WEB_SEARCH_ENABLED`, `AI4IA_WEBIQ_API_KEY` (secret), `AI4IA_WEBIQ_BASE_URL` | `webSearchEnabled`, `webIqApiKey`, `webIqBaseUrl` | Same names; `AI4IA_WEBIQ_USE_ENTRA=true` is derived when enabled without a key | Profile default `true`. Eleven tools use fixed WebIQ v3 routes through the official SDK's public auth/transport. Empty base URL uses `https://api.microsoft.ai/v3`. API key or entitled managed identity required; individual endpoints, especially beta autosuggest, may require additional upstream access. No new Azure resources. |
| WebIQ output limits | `AI4IA_WEB_SEARCH_MAX_RESULTS`, `AI4IA_WEB_SEARCH_MAX_CONTENT_CHARS` | `webSearchMaxResults`, `webSearchMaxContentChars` | Same names, emitted only when WebIQ is enabled | Defaults 5 results per collection and 6000 characters per content field; ranges 1-50 and 1-500000, further clamped by provider and shared output limits. Five calls per turn; each complete WebIQ response is bounded to 8192 bytes, including JSON escaping and nonce fences. The additional 100000-character turn ceiling cannot widen those limits. Safe search stays strict; no automatic retries or crawl polling. |
| Memory / semantic recall | `AI4IA_MEMORY_STORE` | `memoryStore` (default `cosmos`) | `AI4IA_MEMORY_STORE` | Use `disabled` for the migration freeze and `cosmos` after verification. Cosmos requires its endpoint/database, `EnableNoSQLVectorSearch`, the `/userId`-partitioned `memories` container, and catalog entries for the embedding and extraction models. |
| Rolling conversation summarization | `AI4IA_AUTO_SUMMARIZATION_ENABLED` | `autoSummarizationEnabled` | `AI4IA_AUTO_SUMMARIZATION_ENABLED` | Profile default `true`. Off sends the full transcript and leaves manual `/summarize` working; on folds the oldest turns into a running summary once the transcript passes the model-derived threshold. |

The IaC-only `foundryToolboxUseRegionalHost` Boolean is set to the literal `true`
in `infra/main.parameters.json` (no runtime setting or azd environment token;
the Bicep default is also `true`). Toolbox MCP dials the existing
Foundry account's actual regional Cognitive Services host with its account
`Host` header, preserving MI authentication and TLS validation. To roll back,
change that value in `infra/main.parameters.json` to `false`, then reprovision
through the approved deployment path; off restores the account project URL and
original catalog headers. See [regional dial host and rollback](foundry-toolbox.md#regional-dial-host-for-apim-v2);
this does not remove the gateway-owned private endpoint or enable model egress.

**Not served (refused under apps-lane strict mode).** Azure OpenAI realtime,
staged GA Realtime, legacy Speech gateway routes, legacy Claude, Code Interpreter
library/inline/raw-file compute, the attempts-v1 staging API and the hosted
SimpleL7Proxy settings are retired from the template and deploy workflow. The
API forces the corresponding runtime switches off whenever the apps gateway is
selected, so setting a leftover repository variable has no effect. The optional
apps Speech transport is API-only, not an IaC feature.

### JSON-valued variables

`AI4IA_GROUP_POLICY_JSON` holds JSON.
Set it to the raw JSON,
exactly as the runtime reads it, and never set its transport yourself.

azd substitutes environment values into `infra/main.parameters.json` without JSON
escaping, so a raw value that contains `"` makes the file invalid before anything
is provisioned (see
[deployment §7.18](runbooks/deployment.md#718-provision-infrastructure-fails-immediately-error-unmarshalling-bicep-template-parameters)).
The parameters file therefore reads a transport of each variable, and
`main.bicep` decodes it with `base64ToString()`:

| Setting | Raw variable (operator contract) | Transport azd reads | Bicep parameter | Decoded value reaches |
| --- | --- | --- | --- | --- |
| Group policy | `AI4IA_GROUP_POLICY_JSON` | `AI4IA_GROUP_POLICY_JSON_B64` | `groupPolicyJsonBase64` | API env `AI4IA_GROUP_POLICY_JSON` |

A transport is padded standard base64 of the raw value's UTF-8 bytes. Its
alphabet needs no JSON, dotenv or shell escaping. An unset or empty raw variable
gives an empty transport, which stays an empty string, so the defaults are
unchanged.

- **CI.** Before `azd provision`, `deploy.yml` runs
  `python scripts/derive-json-transport.py --github-env`. It writes the
  transport to `$GITHUB_ENV` without printing their values. The raw variable stays exported unchanged.
- **Local `azd provision`.** The first `preprovision` hook entry runs
  `python scripts/derive-json-transport.py --azd-env`. It stores each transport
  that no longer matches its raw variable in the azd environment through a
  private dotenv file (`azd env set --file`), never a command line. azd 1.29.0
  runs command hooks before it resolves the parameters file and reloads its
  environment after every hook entry, so the checks in the second entry and the
  parameters file both see the result. Keep setting the raw variables with
  `azd env set`.
- **Validation.** `scripts/validate-feature-prereqs.py` decodes each transport
  strictly and validates the decoded JSON exactly as it validated the raw value.
  It refuses a transport that is not canonical base64 or does not decode to the
  raw variable byte for byte, and any parameter that substitutes a raw `*_JSON`
  variable.

### Document-library retrieval configuration and availability

An enabled library in `AI4IA_ENV=dev` or `prod` requires a nonblank HTTPS
`AI4IA_SEARCH_ENDPOINT` without embedded credentials, a path, query or fragment.
The embedding model selected by `AI4IA_MEMORY_EMBEDDING_MODEL` must have category
`embedding` and resolve in the active catalog under the configured residency
policy. This is enforced even when memory recall is disabled. Only `local`
retains the in-memory chunk-store option.

Memory and the library store vectors in one shared embedding space
(`text-embedding-3-large` at `AI4IA_MEMORY_EMBEDDING_DIMENSIONS=3072`). Outside
`local`, startup with either feature enabled also refuses a non-embedding model
and any issued model the apps gateway lists as not runtime-qualified, such as
`embed-v-4-0`: a different model would start an incompatible space. The catalog
records no native dimensions, so the Cosmos and Search stores refuse a
wrong-width vector before any write, index creation or query. The gateway client
requests float encoding and refuses anything but one finite float vector per
input, including base64 strings and short or duplicated result lists.

The normal deployment path binds `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED` and
`AI4IA_SEARCH_ENABLED` through CI and `main.parameters.json`. Both azd
preprovision shells reject library-on/Search-off before continuing to model
preflight or ARM. Bicep supplies the actual Search endpoint to the API;
`AI4IA_MEMORY_EMBEDDING_MODEL` remains an **API-side default, not an azd/CI input**.
It is resolved through the packaged catalog, not a hardcoded deployment name.

Configuration validation does not probe service health. A configured Search
outage keeps healthy chat/auth and canonical source reads available, while the
turn's existing receipt reports `library_retrieval_unavailable` or
`library_retrieval_partial` in `notes` with `partial=true`. The chat warning is
not inferred from zero excerpts. Semantic-to-hybrid fallback stays on the same
Search backend with the existing bounded breaker; no in-memory failover, tenancy
switch or automatic reindex is performed.

**Rollout checkpoint:** environments using nonlocal ephemeral retrieval must
obtain approval to enable/provision Search, or disable the library and dependent
features before adopting this stricter startup contract. Keep an existing
Search tenancy/embedding configuration unchanged. Any rebuild of derived chunks
requires separate approval. See the
[feature runbook](runbooks/feature-enablement.md#document-library-and-multimodal-understanding).

## Custom domains

| Host | azd / CI variable | Bicep parameter | Failure mode |
| --- | --- | --- | --- |
| Web app vanity host | `AI4IA_WEB_CUSTOM_DOMAIN` | `webCustomDomain` | Empty value removes the custom domain binding on provision. |
| Existing web managed certificate | `AI4IA_WEB_MANAGED_CERT_NAME` | `webManagedCertName` | Empty value derives a cert name and can create/adopt a different cert. |

For an **existing** environment, set both values before every provision;
omitting them removes the binding. A **new** environment is necessarily
two-phase: leave both values empty for the first provision, create the public
DNS records, add each hostname to its Container App, create the managed
certificate, then set both values and provision again so Bicep adopts and
maintains them. Azure refuses to issue a managed certificate until the hostname
already exists in the Container Apps environment
(`RequireCustomHostnameInEnvironment`). The complete sequence is
[greenfield standup §6.2](runbooks/greenfield-standup.md#62-bind-custom-domains-optional).
Treat skipping either phase as an outage risk, not as a harmless omission.

## Model gateway direction and trust

### Thin gateway consumer (as-built default ON)

`AI4IA_APPS_GATEWAY_ENABLED` (Bicep `appsGatewayEnabled`) defaults to `true` in
`infra/main.parameters.json`, `main.bicep` and `api.bicep`, and the repository
variable is `true`, so a later deploy cannot silently revert. `true` selects
strict thin routing for every
model caller using the packaged gateway-issued
`app/api/src/ai4ia_api/data/apps_gateway.json`. **`false` is not a rollback.**
The hosted SimpleL7Proxy, its APIM `openai` API and the legacy model-gateway
URL/key wiring are removed from the template, so the API refuses startup when
the switch is off and no legacy model gateway URL is configured. Roll back with
the steady apps release lane (`apps-rollback`, or a reverted main image through
`apps-rollout`); see
the [rollback procedure](runbooks/deployment.md#steady-apps-gateway-release-lane). An
operator may supply `AI4IA_APPS_GATEWAY_CONFIG_PATH` pointing to an exact,
secretless consumer JSON file with the same schema; missing, malformed,
identity-mismatched or unsupported catalog/operation bindings refuse startup.
Model discovery is annotated, not filtered. `/api/models` adds a
`gatewayDiscovery` list covering every model in the vendored, reduced gateway
consumer catalog snapshot (`app/api/src/ai4ia_api/data/gateway_consumer_catalog.json`,
contract version 2) plus every app catalog row. Each entry records the
per-operation grant and gateway enablement separately from `callable` and an
availability `state`/`reason`: `callable`, `release-held`,
`not-granted`, `operation-not-enabled`, `unsupported-operation`,
`not-integrated` or `not-issued`. Callable is the explicit intersection of
the snapshot's enabled operations, an operation the released app supports for
that category and the absence of an app release hold; a model-name grant alone
never makes a model callable. Only callable entries are invocable, and startup
refuses a packaged mapping that the snapshot marks non-callable. Discovery adds
no names, regions, retries or routes.
The allowlist contains `baseUrl`, `audience`, `scope`, `callerClientId`, `models`
and mandatory per-catalog-ID `modelOperations`. Canonical names are opaque;
never derive a deployment name or infer another operation.

Four optional, non-default GPT-6 chat choices are bound by their exact issued
names, used unchanged as catalog IDs: `gpt-6-1-terra`, `gpt-6-2-sol-dz`,
`gpt-6-2-astra-dz` and `gpt-6-3-astra`. Their `infra/models.json` rows declare
a `chatGatewayPlacement` (SKU, baseline version and, for DataZoneStandard, the
data zone) and no deployments, so AI4IA provisions, verifies and allocates
nothing for them. The two `-dz` names are single US Data Zone targets with no
Global fallback. They are not aliases of the bare `gpt-6-2-sol` and
`gpt-6-2-astra` names, which remain not granted and uncallable. Each choice
uses only stateless Responses (`store: false`) and is text-only, with no tool
calling. Usage is cost-unknown because the price book has no rate for these
models. All four are `candidate-not-qualified` pending app-origin acceptance,
and the manifest's exact-name `adminPending` list makes them admin-pending
(see below).

`AI4IA_PROOF_OWNER_OID` is not an azd or repository variable. Only
`apps-stage` injects it into the single staged proof revision's template from
the `proof_owner_oid` dispatch input. On revision and label hosts, the API then
admits only that Entra object ID, and only for health checks,
`POST /api/sessions` and `POST /api/chat`. Unset, those hosts admit nobody. The
main FQDN and custom domain ignore it; see the
[staged proof procedure](runbooks/deployment.md#staged-proof-apps-stage-apps-promote-apps-discard).

The API-only `AI4IA_APPS_GATEWAY_TRANSCRIPTION_ENABLED` defaults **unset** and
follows exact transcription operation issuance in the resolved apps manifest. The packaged
manifest issues `gpt-transcribe` and `whisper` with
`"/deployments/{deployment}/audio/transcriptions"` in `modelOperations`, so
**no production environment change is required** after release. Explicit `false`
disables the model and transport; `true` cannot bypass the manifest, gateway
enabled-operation intersection or any remaining release hold. The strict apps
lane is required; no grant is injected. The packaged snapshot grants both
operations. The default is `gpt-transcribe` in East US 2 (US Data Zone) when
eligible; Whisper stays selectable while issued and is only a pre-dispatch
fallback. Apps-lane transcription has a 240-second minimum read timeout.
Both bindings remain `candidate-not-qualified` pending separate app-origin
acceptance. See the [transcription contract and provenance](runbooks/gateway-ownership.md#apps-lane-transcription-contract).

The API-only, default-off apps-lane text-to-video pilot is separate from the
retired video generation surface and from the provider-free gateway proof CLI.
**Off by default.** The five packaged IDs are held, not callable merely
because they appear in the grant. These are API settings, not azd parameters.
The [signed qualification profile](runbooks/deployment.md#signed-video-qualification)
can project them only for a separately approved operator window.
`AI4IA_APPS_VIDEO_JOBS_MODE` is `off` (default), `read_only` or `paid`. Any
non-off mode requires the strict apps lane and durable private Blob storage, and
refuses startup under hard quota or chat-pilot isolation. In every mode an
authenticated caller (isolation excepted) can read `GET /api/video-jobs/capability`,
which lists all five confirmed fal profiles (MiniMax H3 Max, MiniMax H3 Max
Turbo, LTX 2.5 Fast and LTX 2.5 Pro in Global Standard; Kling v3 Pro in the US
Data Zone) as not issued, held or available. Submission additionally requires
`paid` mode, the profile in the packaged `apps_video_models.json` grant,
a confirmed data boundary (a profile without one stays
held), the caller's validated Entra tenant/object pair in
`AI4IA_APPS_VIDEO_JOBS_PILOT_PRINCIPALS` (`<tenantGuid>/<objectGuid>`, comma
separated; unset admits nobody), and that profile ID in
`AI4IA_APPS_VIDEO_JOBS_PAID_MODELS` (comma-separated profile IDs; unset is a zero
allowance). For pilots each listed ID is claimed once, durably and create-only, across
every identity before egress, and the release is capped at three submissions in
total even if all five are listed; an unknown outcome still consumes the claim.
This counts submissions only and holds no money. Every submission needs explicit
per-request consent to the external-provider notice. The service sends exactly
one POST with a server-minted UUIDv7 key and never retries or resubmits; an
uncertain outcome is shown as unknown. Estimates come only from the separately
packaged, SHA-256-pinned `apps_video_prices.json` gateway price data, shown in
every mode (even before issuance) while inside their window and otherwise
unknown, never zero; they are requested-job estimates, not actual charges.
Price data grants nothing and does not affect the provider-free proof CLI, which
requires the grant to be empty. The nonempty package refuses that CLI before
configuration, any ledger claim or egress. Do not clear it to repeat an
earlier check. On a first-step HTTP 400 the CLI adds
`refusalCategory`: `unsupported_video_headers` or `state_proof_body_required`
only for an exact matching JSON error and header with a valid gateway request
ID, otherwise `unknown`. No response text or header dump is retained. The
failure still ends that run; it does not authorize another attempt.
A caller limited by entitlements sees the profiles but none as available.

**Member access.** `AI4IA_APPS_VIDEO_MEMBER_ACCESS` (default `false`) opens
generation to every verified member of the home Entra tenant instead of listed
pilots. Startup refuses it unless mode is `paid`, the paid list names only
issued profiles, the pilot list and both qualification settings are unset,
non-spoofable Entra auth has `AI4IA_ENTRA_TENANT_ID` among its allowed tenants,
group policy, entitlements and usage metering are on,
`AI4IA_APPS_GATEWAY_CONFIG_PATH` is unset and
`AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES` names all three video operations. A
member is a verified caller whose token tenant is the home tenant and whose
subject is its object ID. No role, group, enrollment, admin subject, invite or
window is needed, and a token with group or role overage is refused. Members
never use the release ledger above: no per-model claim, no three-submission
cap and no app-side spend counter. The gateway owns rate (two submissions a
minute per app and model, one status read per five seconds per job); the
existing monthly subscription alert is the spend signal, not a cap. A gateway
429 on submit shows the job as failed (`throttled`) and is never retried; the
member may submit again. Every member send (create, status and content) must
carry exactly the three labels and a `traceparent`, or it is held before
egress. Members play back only their own clips; anyone else gets 404. Clearing
the flag holds generation and playback without deleting records. Release it
only through the [signed member profile](runbooks/deployment.md#signed-member-video-profile).

A member submission also needs a current estimate for that profile's fixed
default, because the gateway dispatches fixed-v1 only inside its issued price
window and the charge must be disclosed before consent. Outside the packaged
window (`validUntil` is exclusive) or without a price, the capability shows
each affected profile as `held`, and a submit is refused with 409
`profile_held` before any record, admission or send. A price that lapses
between validation and the send boundary fails the job as `not_sent`. Pilot
and release-ledger paths keep their own rules. Replace the packaged prices
with the gateway's next issued window before the current one ends.

Members send only their own prompt for one of the five fixed-v1 profiles. The
capability offers each profile's `default` option alone, without `durations`,
`rate` or `controls`, so the browser shows fixed settings. A member request
naming another `optionId` or carrying any override, including a negative
prompt or a value equal to the default, is refused with 422 `invalid_settings`
before anything is sent or charged.

Member prompts follow the gateway's fixed-v1 plain-text
rule, checked before anything is sent or charged: no `\`, `@`, `//`, `<<<`,
`>>>`, `www.`, `%2f` or `%3a` (any case); no `http`, `https`, `ftp`, `file`,
`data`, `blob`, `mailto` or `cid` followed by `:` at a word boundary; no
dotted name ending in a 2–63-letter label (`example.com`) or IPv4 address;
and no control, format or surrogate character. Decimals such as `2.5 meters`
and words such as `metadata:` are text. The browser pre-check uses fixed-v1.
The API still applies the stricter original rule to pilot and qualification
prompts and can reject text that passes the browser check.

Outside member access, each profile advertises `options` with effective
settings, `durations`, a per-second `rate` and a requested `estimate`. The
model's `controls` lists the independent settings. `optionId` selects a
resolution (MiniMax), resolution and frame rate (LTX), or audio choice
(Kling). Omission selects `default`.
The original five default bodies and the operator-only qualification defaults
are unchanged. Neither qualification nor member access accepts an override.

| Profile | `durationSeconds` | Other controls |
|---|---|---|
| MiniMax H3 Max / Turbo | 0.92–15 in 0.01-second increments | 480P, 768P or 1080P; six aspect ratios; audio; disabled, balanced or quality prompt expansion; optional integer seed 0–2147483647 |
| LTX 2.5 Fast | Even 6–20 at 720p or 1080p and 24 or 25 fps; even 6–10 otherwise; or `auto` | 720p–2160p; 24, 25, 48 or 50 fps; landscape or portrait; audio; optional camera motion |
| LTX 2.5 Pro | 6, 8, 10 or `auto` | 720p or 1080p; 24, 25 or 50 fps; landscape or portrait; audio; optional camera motion |
| Kling v3 Pro | Integer 3–15, sent as a string by the server | Audio, landscape, portrait or square; prompt adherence 0–1; optional negative prompt |

The API accepts only the offered `aspectRatio`, `audio`, `promptExpansion`,
`seed`, `cameraMotion`, `cfgScale` and `negativePrompt` overrides for that
profile. Both text fields independently follow the same 1,000 UTF-16-unit
limit and plain-text rules. The server constructs the bounded 8,192-byte
provider request and rejects unsupported combinations before claiming an
allowance. The job retains effective settings and the estimate, never either
prompt (only whether a negative prompt was supplied). `/#/video/<handle>`
opens only the authenticated owner's job snapshot (`poll=false`), without
fetching media or advancing a pending job.

The version 2 price package has one UTC validity window and retail response
digest. `rateBy` selects an exact, case-sensitive resolution in `usdPerSecond`
or the string `false`/`true` for Kling's `generate_audio`. A missing rate,
expired price or automatic duration yields **Unknown**, not a free job.
Version 1 fixed prices never extend to a different tuple. Actual usage remains
one dispatched attempt with unknown cost. Price evidence does not change the
separate version 1 grant or media permit.

The API-only `AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES` is an empty-by-default
comma-separated list of supported operations. Enable a name only after gateway
acceptance of that operation's metadata. `video-create`, `video-status` and
`video-content` use `x-gw-session: vid.<app handle>`; `avatar-create`,
`avatar-read`, `avatar-delete` and `avatar-live` use `av.<app record ID>`.
The suffix is the opaque 32-hex app identifier, never a gateway job or
provider avatar ID. Both send the selected
`x-gw-feature`, the existing 24-hex app-scoped owner pseudonym in
`x-gw-end-user` and a generated W3C `traceparent`. The gateway owns any further
aliasing. Only an authenticated, matching Entra owner qualifies. The web proxy
discards browser-supplied gateway headers. These labels never grant access,
contain a provider ID, or select a destination. No probe or qualification
traffic gets them. The private job keeps validated gateway request IDs; the
ordinary UI gets neither those IDs nor raw gateway data.

`AI4IA_GROUP_POLICY_ENABLED` is required for video in production. Each of the
five profile IDs is then a video-only catalog entry (category `video`, one
logical option: Global Standard, or `DataZoneStandard` in the US Data Zone for
Kling, subject to the usual residency check) that never appears in chat, agent,
tool or routing catalogs. Ordinary video `model.invoke` needs the `video`
category in the policy `models` domain **and** that exact ID in `videoModels` through
an exact verified role or group mapping; `videoModels` refuses default allows,
wildcards and unknown IDs, so an absent grant is `policy_held`. Denials, zones,
limits, group spend, entitlements and restricted execution profiles still
apply, the caller must still be a configured pilot whose verified Entra token,
owner and tenant agree, and the decision is rechecked immediately before every
gateway request. With member access on, a policy defining neither `models`
nor `videoModels` gets a video-only grant for exactly the paid profiles and
any member in place of the pilot list; a policy defining only one of them
denies, and one defining both applies its mappings, so an operator can narrow
members to a role or group.

Job records are owner-private Blobs updated only by ETag compare-and-swap. A
poll claim lasts at most 120 seconds and never outlives the ten-minute wait; an
abandoned or uncertain claim expires to unknown instead of being replayed.
Stop-waiting fences an in-flight poll or submit, and a stale worker cannot
overwrite a newer state, so status and stop no longer depend on a single API
replica. Owner reads of an expired job return 410, and expired jobs leave the
list.

Ordinary media stays held: the source per-model media permit list is empty, so
a succeeded ordinary pilot job shows content held and its clip routes refuse.
Member access is the only ordinary exception: it plays an owner's clip while
every member check still holds. A
separate qualification API exists for the sole admin pilot. Unset
`AI4IA_APPS_VIDEO_QUALIFICATION_RELEASE` (default) disables it. Setting it to an
opaque release label (7–64 characters from letters, digits, `.`, `_` and `-`)
requires `paid` mode, group policy, Entra auth, exactly one pilot principal and
the model in `AI4IA_APPS_VIDEO_JOBS_PAID_MODELS`, and it holds every ordinary
submission. Without a signed browser window each attempt needs its own operator-written, create-only private
gate Blob, `_ai4ia-control/video-jobs/qualification/v1/<model>.json`, in the
private **image** container (`AI4IA_IMAGE_BLOB_CONTAINER`, normally `images`),
not the retired video container:

```json
{"schema": "ai4ia.video-qualification-gate/v1", "app": "ai4ia", "release": "<label>",
 "model": "<profile id>", "principal": "<digest>", "issuedAt": "<UTC>",
 "expiresAt": "<UTC>", "windowEndsAt": "<UTC>", "state": "open"}
```

`principal` is the lowercase SHA-256 hex of
`ai4ia.video-qualification/v1\n<label>\n<tenantGuid>\n<objectGuid>` (lowercase
GUIDs), so a gate never stores an identity. A gate lives at most 30 minutes and
admits nothing before its `issuedAt` (no clock-skew allowance) or at or after
its `expiresAt`. All gates share one release window: the
`fal-minimax-h3-max-turbo` gate comes first and its `windowEndsAt` fixes the
cutoff, at most 30 minutes after that gate's `issuedAt`, so all five attempts
fit inside one short window. Every later gate must
repeat that exact cutoff, expire no later than it, and be issued no earlier
than the previous gate's `acceptedAt`, so no gate extends the window or is
scheduled ahead. The API copies each consumed gate's cutoff into that attempt's
private job record, so rewriting an accepted gate's cutoff later also halts.
Any later model is admitted only when every other
gate present has the same release and identity and is operator-`accepted`, its
job succeeded with a verified private clip, and the release-wide ledger matches
that history exactly. The capability offer, the gate close and the final
pre-egress check each reread and recheck all of this, and each rechecks the
deadline against a fresh clock after its slow history, ledger and policy reads
and immediately before it returns the offer, consumes the gate or sends. A second open gate, or an
attempt awaiting acceptance,
returns 409 `qualification_busy`; malformed, foreign, expired, revoked, missing,
out-of-window or inconsistent history returns 403 `policy_held`. When that pilot is also an
authorized, verified app admin, capability reports `qualificationModel` and
`qualificationExpiresAt` (otherwise both null), and
`POST /api/video-jobs/qualify` takes the ordinary body with normal consent and
exactly the prompt `A red paper boat floats across a calm pond in daylight.`
The API consumes the gate by compare-and-swap before the allowance claim, then
rereads the whole history, policy, admin and token state before egress. A lost
acknowledgement or storage failure returns 503, and nothing is retried. Only the
operator moves a consumed gate to `accepted` (adding `acceptedAt`, by
conditional overwrite) after verifying private playback and accounting;
revoking or deleting a gate halts the sequence. Manual qualification uses the same
create-only ledger, one claim per model and at most five for this scope, while
ordinary submissions stay capped at three.

The operator sequence for one release window is:

1. Activate the release label with every prerequisite above. That single
   revision holds ordinary submissions; it is not repeated per attempt.
2. Create the `fal-minimax-h3-max-turbo` gate create-only (`If-None-Match: *`)
   with `state: open`, `issuedAt` set to the current UTC time, `expiresAt` at
   most 30 minutes later, and `windowEndsAt` at most 30 minutes after
   `issuedAt` and no earlier than `expiresAt`.
3. The pilot submits once through `/qualify` before `expiresAt`; the API marks
   the gate `consumed`. Nothing retries. An expired, unused gate halts
   qualification until the operator separately decides on a replacement; once
   the first attempt has consumed the `fal-minimax-h3-max-turbo` gate, its
   window is fixed and a replacement gate cannot move it.
4. After verifying that job's private playback and accounting, overwrite its
   gate conditionally (`If-Match` on its ETag) to `state: accepted` with
   `acceptedAt` set to the current UTC time. Never accept an uncertain,
   failed or unverified attempt.
5. For the next model only, create its gate create-only with `issuedAt` at or
   after that `acceptedAt`, the same `windowEndsAt`, and `expiresAt` no later
   than `windowEndsAt`. Repeat steps 3–5 one model at a time.
6. At the cutoff the window closes for every remaining model. A failed,
   revoked, uncertain or out-of-window history halts qualification; this
   method has no resume, reset or extension path.

**Signed-in operator variant.** `AI4IA_APPS_VIDEO_QUALIFICATION_WINDOW` is
absent by default. Only the signed release profile supplies this bounded v2 JSON
record. It binds the operator authorization digest, release, principal digest, UTC start and exclusive end
(at most 30 minutes) and two explicit default-deny mappings: `models` for
`video` and `videoModels` for the five issued IDs or Turbo alone. The paid
model list must match. A carried avatar-only Speech profile requires the
Turbo-only scope; the packaged five-entry grant stays intact. Both mappings require the
same exact verified role, group or separately approved
[release-bound subject](runbooks/deployment.md#signed-video-qualification).
Only this window accepts `subject`: the verified Entra tenant and object ID
must match the approved release digest and the configured pilot. Missing
roles or groups never select it automatically. These mappings never change
ordinary domains or override an existing restriction.
The sole Entra pilot must already be a configured subject and pass the app's
admin check, complete claims, entitlement and ownership checks on every call.
The packaged grant and regular playback permit remain independent.

Signed controls use the private image container under
`_ai4ia-control/video-jobs/qualification/v2/<authorization>/`, where `authorization`
is the lowercase SHA-256 of UTF-8 `ai4ia.video-authorization/v2\n<authorizationId>`
(one LF, no trailing LF). This directory contains `window.json`, `<model>.json`
and create-only `paid/model-<model>.json` and `paid/total-<n>.json` slots
(one per eligible model, up to five total). Replicas and replacement receipts for the same
authorization use the same controls. A changed release cannot use the old
marker or restart the sequence. No v1 window, manual gate or ordinary paid
slot is read, copied or reset by the signed pilot. The owner job index stays
shared so a new authorization cannot displace an active job.

Only this operator sees `qualificationPilot` in capability. An explicit
`POST /api/video-jobs/qualification/start` with the offered release and
`open: true` writes a create-only `window.json` marker and opens Turbo. It never
generates. `POST /api/video-jobs/qualify` also requires that release and fresh
consent, the fixed prompt and no overrides. The order is Turbo, Max, LTX Fast,
LTX Pro, Kling. In a Turbo-only window the client still displays the first
check of that five-model sequence, but accepting it removes the offer without
opening Max or reporting that all five passed. Each manual status check respects the poll floor; a transport
error ends waiting rather than retrying. No qualification request carries
Companion attribution headers.

Only a signed qualification submit can add `gatewayErrorCode` to the admin's
job and existing outcome log. The gateway must return HTTP 400, a valid request
UUID and matching `x-gw-error` and exact JSON error (at most 4,096 bytes).
The only codes are `unexpected_query_parameter`, `unsupported_framing`,
`length_required`, `length_mismatch`, `invalid_idempotency_key`,
`invalid_json_body`, `invalid_video_profile` and `unsupported_video_headers`.
The job remains `failed` / `rejected`, with its original receipt, consumed
allowance and unknown cost. No other response detail is retained. A status
or byte count alone never identifies a refusal.

After private playback, `POST /api/video-jobs/{handle}/accept-playback`
requires `played: true`, the matching release, the SHA-256 of the received
bytes and the three matching gateway request IDs. This is the operator's
attestation, not proof of human perception. The API rechecks the private clip
and durable owner usage operation, conditionally accepts only the current
consumed gate, then creates at most the next gate, never a submission. No
payment amount is inferred. Missing evidence, a changed version or a lost
acknowledgement is not permission to repeat a write. A partially advanced
sequence without a next gate stays held. Expiry never extends on refresh.

A qualification job fetches content once from `<apps base>/video/jobs/<id>/content`
with the same identity: no redirect or compression, one canonical
`Content-Length` from 1 to 33,554,432 bytes, `video/mp4` only, a 45-second
limit and structural MP4 validation of a narrow nonfragmented AVC subset.
The original bytes may include one C2PA `uuid` box (at most 16 KiB)
immediately after `ftyp`. Only the inline, single-manifest JUMBF layout with
the Fal info, actions v2 and BMFF hash v3 assertions, claim v2 and signature
is supported. Other UUIDs and malformed box framing stay held. The API
preserves this metadata without trusting its claims, verifying its signature
or following links. Length and digest cover the entire delivered file,
including provenance, not an optional upstream size estimate.
Only a job with generated audio selected may include a single self-contained
AAC-LC track. Interleaved chunks must cover the media bytes exactly once.
Unsupported formats stay held. The clip is stored create-only in the owner's
private Blob prefix, read back and hash-checked before the job shows
`succeeded`. An exact gateway `502 video_content_unverified` on either status
or content is terminal, including after `in_progress`: the app holds the clip,
preserves the consumed attempt and reports unknown cost. It never retries the
request or advances the gate. Framing and storage failures also stay held.
Playback and download recheck the digest, MP4 structure and authorization,
and return private, `no-store`,
`nosniff` responses with an explicit `Content-Length`. Qualification metadata,
including gateway request IDs, is shown only to that admin owner and never
includes provider URLs.

The API-only `AI4IA_APPS_GATEWAY_DOCUMENT_OCR_LARGE_BODY_ENABLED` setting
defaults to unset: on the apps lane it follows issuance of an OCR operation in
the resolved manifest. The packaged manifest issues OCR, so no new environment
variable is needed. Explicit `false` retains the 1 MiB OCR cap; `true` raises
**only** the `document_ocr` request limit to
44,040,192 bytes (42 MiB), inclusive; 44,040,193 bytes is rejected locally with
413 before dispatch. All other scopes retain exactly 1 MiB, with no configurable
increase. The larger limit fits a 30 MiB source document after base64 encoding plus its
JSON envelope; the existing 30-page limit and ingest concurrency of four remain.
The setting is not an azd/CI variable and cannot itself issue an OCR operation.
The gateway-issued consumer manifest must separately map the catalog OCR model
to its canonical name and explicitly allow
`/deployments/{deployment}/document/ocr` in that model's `modelOperations`.
Missing model/operation bindings or snapshot enablement refuse startup or dispatch.

The Decision preview is offline only. The packaged apps manifest issues no
Decision model. A synthetic opt-in requires a Microsoft Decision profile in
`adminPending`, exclusively mapped to `/deployments/{deployment}/systemone` on
the strict apps lane. Discovery must grant the same name and enable the full
`deployments/{deployment}/systemone` operation. Neither name discovery nor bare
`systemone` suffices. Only verified admins allowed by active group policy can
list or run it. Removing `adminPending` is not a promotion path for Decision.
The Microsoft-Decision-1.1 v1 fixture uses `GlobalStandard` (global processing).
A US-only app cannot list or run this choice, even for an approved admin.
With global processing allowed, the mock sends one native nonstreaming POST to
`<baseUrl>/deployments/decision-1-1/systemone` with `model: "decision-1-1"`
and `Accept-Encoding: identity`, without retry or fallback. The mock does not
establish live availability.

The body is serialized once as compact UTF-8 JSON and sent with
`Content-Type: application/json` and a fixed `Content-Length`. The 1–65,536-byte
bound applies to exactly those bytes. There is no query, compression or stream.
Each user may have only one Run in flight per API replica; a second Run gets
409 and is never queued or resent. Only a documented inbound gateway refusal
proves that no provider attempt happened. That means an `x-gw-error` code with
its exact status plus a UUID `x-gw-request-id`:
`model_operation_not_enabled` 404, `caller_not_authorized` or `app_id_mismatch`
403, `unsupported_query_parameter`, `user_identity_not_allowed` or
`invalid_json_body` 400, `length_required` 411, `request_body_too_large` 413,
and `unsupported_content_encoding` or `unsupported_content_type` 415.
Such a refusal records no usage row. Every other failure, including timeouts,
network loss, missing or mismatched headers, 429 and invalid 2xx responses,
remains "may have been billed" and is never retried. The API echoes a valid
gateway request id as `X-Gw-Request-Id` on the Run response for evidence.

The packaged manifest also maps `gpt-4o-mini-tts` with only `/audio/speech`
(gateway workstream C). `POST /api/voice/speech` sends `POST <baseUrl>/audio/speech`
with the apps-lane managed identity and a body of exactly `model`, `input`
(nonblank, at most 4,000 characters), `voice` and `response_format`. Voices are
`alloy`, `ash`, `ballad`, `cedar`, `coral`, `echo`, `fable`, `marin`, `nova`,
`onyx`, `sage`, `shimmer` and `verse`; formats are `aac`, `flac`, `mp3`, `opus`
and `wav` (no `pcm`). The API refuses any other field, including `instructions`,
`speed`, `stream_format` and `stream`, before egress, makes one attempt and
passes the binary audio through unchanged. The mapping is source-callable but
not runtime-qualified until a live app-origin acceptance. `tts-hd` is retired
(`runtimeEnabled: false`, deployment row retained): a saved or selected
`tts-hd` choice is served by `gpt-4o-mini-tts`.
The packaged bindings are `mistral-ocr-4-0` (preferred) and
`mistral-document-ai-2512`: both URL deployment and body `model` use that manifest-owned
name, never a legacy regional catalog deployment. Legacy non-shared routing is
unchanged. OCR keeps the 180-second image timeout, page-based billing, existing
raw-response storage/parsing, and no retry, failover or legacy fallback.
Requests use JSON with Content-Length, no chunked transfer or Content-Encoding.
A 502, 504 or client timeout is an unknown, potentially billed outcome, never
permission to replay. The 2512 model is deprecated December 15, 2026 and retires
February 15, 2027. Source readiness is not deployment or live OCR acceptance;
the separately approved AI4IA release and receipt verification remain required.

The apps lane supports only nonstreaming JSON chat completions, stateless
Responses (`store:false`), embeddings, Azure OpenAI image generation and MAI
image generation, document OCR in the packaged manifest, and Claude Messages on an issued
placement. Browser SSE remains an application delivery facade: one
nonstreaming model response is translated to the existing chunks, including
tool calls, private stateless continuation, usage and incomplete state.
There is no application retry, redirect following or cross-model fallback.
429 retains bounded Retry-After guidance; the gateway's monthly dollar figure
is a soft alert, not an application bill cap.

The selected catalog contains only existing app models with gateway-issued
routes. Image editing, Azure OpenAI realtime, the legacy Speech gateway, legacy Claude
and Code Interpreter are **not served (refused under apps-lane strict mode)**.
The only accepted non-gateway exceptions are toolbox MCP through the app APIM
`ai4ia-toolbox-mcp` API (not inference) and Content Understanding (a non-model
control plane).
Retained realtime/voice selectors (`AI4IA_REALTIME_PROTOCOL`,
`AI4IA_VOICE_PROVIDER_ALLOWLIST`, `AI4IA_VOICE_DEFAULT_PROVIDER`) are reset to
their off-state defaults in that process so they cannot refuse startup, except
the provider allowlist/default when explicitly enabling apps Speech Voice Live.

**Claude Messages (apps lane only).** The `claudeMessages` manifest block
binds canonical models to `global` or `us-data-zone`; qualifying a pair is
separate from its grant. A placement is `true` (qualified), `false` (not
admitted) or `"admin-pending"`. Only Claude Sonnet 5 `global` is qualified.
Claude Sonnet 5.5, Opus 5.5 and Haiku 5.5 `global`, and Claude Opus 5 (shown as
"Claude Opus 5 (US Data Zone)") at its only placement, `us-data-zone`, are
admin-pending. Each choice is bound to exactly that placement; there is no
Global/Data Zone fallback.

**Admin-pending choices.** Those four Claude placements and the four GPT-6
names in the top-level `adminPending` list are pending proof; admin-only until
promoted with recorded evidence. They are not qualified. Only a verified app
admin (the same check that backs `/api/admin`, from `AI4IA_ADMIN_SUBJECTS` and
the related admin settings) sees them in the model listing, labelled
"Preview (admin, pending proof)", and can dispatch them. For everyone else the
listing omits them, discovery reports them as release-held (`admin-pending`),
and any request naming one, including a saved session model, gets the same
refusal as an unknown model. Unattended and background work is never admitted.
Promotion is a later, separate release that changes one name's entry from
`"admin-pending"` to `true` (Claude) or removes it from `adminPending` (GPT-6).
`AI4IA_APPS_GATEWAY_CLAUDE_MESSAGES_ENABLED=false` disables Messages.
`AI4IA_APPS_GATEWAY_CLAUDE_UNQUALIFIED_PLACEMENTS_ENABLED` defaults to `false`;
keep it off until all remaining pairs are qualified. These are API runtime
settings, not azd or GitHub variables.

The API uses the existing gateway caller identity and sends one nonstreaming
`POST /messages` on the apps base with an explicit placement, a JSON
`Content-Length` of at most 1 MiB, and no `count_tokens` call. The API-only
`AI4IA_APPS_GATEWAY_CLAUDE_MAX_TOKENS` caps requested output at 1,024 by default
to fit the FDPO Consumption APIM's roughly 30-second request budget. The HTTPX
outer bounds are 240 seconds to read and 150 seconds each for connect, write
and pool. Timeouts, connection loss, and ambiguous failures are unknown
outcomes and never replayed. The gateway counts Claude usage against the
existing `fleet:ai4ia` limits (300,000 tokens/minute and 30 million/day) and
Claude subcounter; the app has no Claude bridge price or USD enforcement.

Catalog models without a gateway route are open migration requirements, not
retired features. They are listed in machine-readable form, with operation,
request/response shape and acceptance criteria, in
`docs/apps-gateway-requirements.json`. While the switch is on they stay
unavailable; there is no direct or legacy fallback.
Code Interpreter is tracked separately in that file's `separateRequirements`
(Responses `code_interpreter` tool plus Files upload/delete); it is not one of
the model requirements and is not served.
MAI Thinking, Cohere embeddings, audio chat
and unissued TTS have no eligible model route. Offline transcription is manifest-selected.
FLUX.2-pro and FLUX.2-flex are optional, generation-only image choices on the
existing `/images/generations` route (never the default image model or an edit
target). The app sends only `model`, `prompt`, `n=1` and an optional size of
`1024x1024`, `1024x1536` or `1536x1024`; the gateway owns every provider field.
Only one inline PNG `data[0].b64_json` is accepted; URL-only, empty, multi-item
or non-PNG responses fail closed. They share the existing image request limits,
and their cost remains an estimate, not billed usage.
Other saved choices are refused, not aliased.
Canonical records and previously stored artifacts remain; model disablement
does not authorize deleting resources or user data. Non-model CU/Search/Blob/
Cosmos services and toolbox MCP through APIM are not inference routing.

`AI4IA_SHARED_GATEWAY_CONSUMER_MODE=legacy` is the unchanged default.
`thin` additionally requires `AI4IA_SHARED_GATEWAY_ENABLED=true`, non-local
Entra authentication, and issued consumer JSON in the existing private
`AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST` setting. The existing base64
transport, Container App secret and managed identity are reused. The new
Bicep parameter is `sharedGatewayConsumerMode`; no web configuration changes.
Thin mode refuses the pilot, legacy deployment/scope selectors and capability
flags. It does not interpret v2/v2.4 provider or compatibility metadata.

`AI4IA_SHARED_GATEWAY_STRICT=false` is the unchanged default. Set it to `true`
(Bicep `sharedGatewayStrict`, deploy workflow repository variable of the same
environment name) only with shared routing enabled and consumer mode `thin`.
Strict mode exposes only manifest-issued chat/Responses/embedding models and
refuses all legacy model routes before network IO. Retained legacy gateway URLs,
keys and auth settings are ignored, not used as fallback; the model gateway URL
and proxy key are no longer required. See the
[strict-mode deployment boundary](runbooks/deployment.md#strict-gateway-only-thin-consumer).

The JSON has exactly `baseUrl`, `audience`, `scope`, `callerClientId`, and
`models`. `baseUrl` is the issued HTTPS gateway base without query, fragment
or trailing slash; `scope` must equal `<audience>/.default`, and the caller
must match the API's actual `AZURE_CLIENT_ID`, not the proxy's identity.
`models` maps existing enabled app model IDs to distinct, issued lowercase
hyphen-separated canonical names. Preserve meaningful versions (for example
`gpt-6-1-sol`); never derive deployment/account/SKU prefixes or normalize an
issued name. Gateway PR `ian-t-adams/planetexpress-gateway#7` at `0c4e893`
documents naming only: its discovery-only catalog is not live route evidence.
No active model bindings or live endpoint qualification are supplied by this change.

This illustrative AI4IA-only consumer JSON uses two literal issued names and no
provider target/SKU information. It is **not** an admitted manifest and is
never applied from documentation; the packaged `apps_gateway.json` is the
as-built apps-lane consumer:

```json
{
  "baseUrl": "https://gateway.example.invalid/ai4ia/v1",
  "audience": "api://1fbab12a-6526-44b5-ac43-b8dd54a25256",
  "scope": "api://1fbab12a-6526-44b5-ac43-b8dd54a25256/.default",
  "callerClientId": "39f0bdd7-4df0-4862-858c-fd96208d87cc",
  "models": {
    "gpt-5.4": "gpt-5-4",
    "gpt-6.1-sol": "gpt-6-1-sol"
  }
}
```

c2 owns the gateway ingress/identity switch.

Only explicitly mapped Chat Completions, stateless Responses and embeddings
are selected. Their logical routing target is the issued name, POSTed verbatim
as `body.model` to `/chat/completions`, `/responses` or `/embeddings`.
Streaming and function/tool calling retain the existing application protocol.
There is no physical deployment/SKU selection, provider fallback, redirect
following or application retry for a selected dispatch. Stateful Responses
(`store` other than false, `previous_response_id`, `background`, `conversation`)
refuse before dispatch, including on internal calls. Missing/invalid JSON,
identity, audience/scope or model mappings refuse startup; an unknown issued
target or unavailable selected configuration refuses at execution.

**Transitional app dependencies remain:** model capability and authorization
metadata, runtime disablement, prompt/output limits, owner/tool approvals,
receipts, soft entitlements, native token usage and hard-quota admission.
The logical option's `region` and `sku` are explicitly `gateway`, with no
provider-region/version claim. Only a Claude `us-data-zone` grant carries US
processing scope; region/residency constraints without supported evidence
cannot select a route. Selected models have unknown local prices rather than inherited
provider/SKU tariffs. Local ledger/receipt and quota machinery still runs;
unknown usage/prices are not zero, and this supplies no gateway accounting
or Azure bill cap. Hard-quota and finite-workflow refusals remain in force.

Unmapped models are unavailable, not routed elsewhere. Realtime, Speech Voice
Live/avatar, Code Interpreter, `gpt-audio`, provider-native audio/OCR/Decision,
legacy Claude and Foundry management/agent APIs are not generic thin operations;
OCR, speech, transcription and Decision are admitted only through their explicit
per-model apps-lane operations described above.
The apps-lane Messages bridge is separate. Embeddings retain the existing
3072-dimensional storage contract; no reduced dimension or embedding-space
compatibility is inferred. See the [enablement and rollback procedure](runbooks/feature-enablement.md#thin-gateway-consumer).

### Shared gateway canary (default OFF)

`AI4IA_SHARED_GATEWAY_ENABLED` defaults to `false`. The private resolved
contract is supplied as raw JSON through
`AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST`; the existing deploy/preprovision JSON
transport derives `AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST_B64`. Do not set the
transport variable directly. The manifest is limited to 64 KiB.
When OFF, the manifest is not selected and the existing model-gateway route,
request shaping, credentials, conversation persistence and specialty paths
remain unchanged. When ON, preprovision validation and API startup require a
strict `contractVersion: "2.0.0"`, `"2.1.0"` or `"2.2.0"` manifest with `status: "resolved"`; the API
also verifies that `callerClientId` matches
`AZURE_CLIENT_ID`, the API's existing managed identity. Its existing
data-plane permissions remain unchanged.
Only the exact HTTPS host, OAuth issuer/audience/scope, operation and model
allowlists in that manifest are used. No endpoint, tenant, audience, identity
or deployment value is supplied by this repository. A manifest is not proof of
gateway reachability or permission to activate a canary.

The additive 2.1 parser is metadata-only: it does not add Claude/video routes,
models, tools or UI, and does not restore retired video. It is pinned to gateway
draft PR `ian-t-adams/planetexpress-gateway#3`, schema blob
`70736d6b5793fa7f141207f49fdd4baf1046953f` (SHA-256
`ef90d1e5421338c9a7af0ee70f4d1e61a4ecdb1c11c72f1dc29e31d424f3180e`).
Unlike 2.0, 2.1 rejects duplicate JSON keys. It validates optional family URLs
against the exact base authority, including port, and requires complete explicit
capability metadata. Schema-only metadata must be synthetic and both families
off; it cannot enable any shared transport. The API-only settings
`shared_gateway_claude_messages_enabled` and `shared_gateway_video_jobs_enabled`
both default false; requesting either requires its resolved, enabled 2.1
capability and the existing Entra/API identity validation, or startup refuses.
These settings validate eligibility only; no family dispatcher or infrastructure
wiring is supplied in this slice. Provider targets, network reachability, runtime
transport, pricing and per-route activation approval remain separate dependencies.

Contract `2.2.0` (non-pilot only) is the 2.1 schema plus one dedicated lane
prefix: `gateway.pathPrefix` must match `/<dns-label>/v1` (for example
`/ai4ia/v1`), `gateway.baseUrl` must equal the exact host plus that prefix,
the gateway object carries only `baseUrl`, `allowedHosts` and `pathPrefix`,
and both capability families stay disabled with no models. 2.0/2.1 keep the
`/openai/v1` prefix; the isolated pilot rejects 2.2.0. The API posts to
`{baseUrl}/chat/completions`, `{baseUrl}/responses` or explicitly enabled
`{baseUrl}/embeddings`; the gateway owns how that prefix is routed.

Outside the pilot, ON also requires `AI4IA_SHARED_GATEWAY_DEPLOYMENTS`
(Bicep `sharedGatewayDeployments`), a comma-separated list of exact,
case-sensitive catalog deployment names. Each must resolve to a manifest
model (lowercased `deployment-name` key with the case-preserved target, or one
unique alias), and at API startup to exactly one eligible catalog chat,
Responses, embedding or provider-native route option with that SKU and operation;
otherwise preprovision or startup refuses. Unlisted deployments, stateful
Responses (`store` not `false`, or `previous_response_id`, `background`,
`conversation`), Claude, multipart/binary audio, image edits, video and realtime
stay on the configured legacy model gateway, which this template no longer
provisions; a gateway failure never falls back to it. Setting the list while the selector is
OFF fails validation. Empty (the default) emits no variable.

Expansion is explicit, never inferred from static catalog text: the operator
supplies the versioned resolved manifest and the exact opt-in deployment list.
Preprovision/startup first reject unresolved opt-ins; startup then requires each
listed deployment to resolve to exactly one eligible catalog option and its
manifest binding by exact deployment, SKU, and chat/Responses/embedding or
provider operation.
Dispatch repeats the model/operation/SKU check and additionally enforces that
operation's stream permission. The initial four-key canary remains a separate
small allowlist; matching 71 static text keys to a catalog is not a manifest,
capacity/entitlement observation, or streaming proof and does not expand that
canary. Every later addition needs its own resolved manifest and exact runtime
validation.

Coverage is source-only and default-off. An opted-in deployment by itself moves
only the ordinary chat router's stateless final chat/Responses dispatch for a
turn that ran no tool loop, exactly as before this scope setting existed. Every
other caller stays on its exact legacy path, including the post-tool-loop plain
answer, unless the API-only setting `AI4IA_SHARED_GATEWAY_SCOPES` (a
comma-separated list, empty by default) names its scope:

| Scope | Callers |
| --- | --- |
| `tool_loop` | agent/workflow/automation tool loops, streaming tool loops and the chat post-tool-loop plain answer |
| `summarization` | conversation summarization |
| `memory_planner` | automatic memory planning |
| `document_processing` | document processing |
| `embeddings` | `embed()` (also requires the manifest operation below) |
| `images` | image generation for OpenAI, MAI and BFL image rows |
| `document_ocr` | Mistral document OCR |
| `decision` | the Decision playground |
| `speech` | text-to-speech (`tts` rows), binary audio response |
| `image_edits` | multipart image edits for `imageEditing` image rows (the row also needs `images`) |
| `transcription` | multipart speech-to-text (`transcription` rows) |

Startup refuses an unknown scope, any scope while the selector is off or pilot
isolation is on, and a listed embedding deployment without `embeddings`. The
setting is not wired through Bicep, azd or `deploy.yml`; adding it to a release
needs its own reviewed change, attestation and canary. Opted-in callers use the
same exact catalog SKU binding. With `tool_loop`, a pre-dispatch tool
preparation failure can still use the ordinary completion path; an attempted
shared tool call that fails or returns no answer never triggers an application
retry or legacy fallback. Stateful
Responses retain their legacy route. The isolated pilot remains chat-only and
does not gain background-call eligibility.

JSON embeddings additionally require an explicit
`{"method":"POST","path":"/embeddings","stream":"forbidden"}` operation and
`/embeddings` in that model key's operation list, plus the exact opted-in catalog
deployment and SKU. The adapter translates the existing deployment-in-path
request to `{baseUrl}/embeddings` with the manifest model key in the JSON body.
Old manifests stay valid and keep embeddings on the legacy route, as does an
omitted `embeddings` scope; adding a
top-level operation alone never admits a model. Shared embeddings refuse
no-replay dispatches before token acquisition, disable redirects and have no
application retry or fallback.

Provider-native JSON routes exist only on a 2.2.0 dedicated-lane manifest. Its
operation allowlist may declare these nonstreaming paths, and only a
`deployment-name` model key may bind them:

| Scope | Shared path |
| --- | --- |
| `images` | `/deployments/{deployment}/images/generations` |
| `document_ocr` | `/deployments/{deployment}/document/ocr` |
| `decision` | `/deployments/{deployment}/systemone` |
| `speech` | `/deployments/{deployment}/audio/speech` |
| `image_edits` | `/deployments/{deployment}/images/edits` (multipart) |
| `transcription` | `/deployments/{deployment}/audio/transcriptions` (multipart) |

The adapter sends to `{baseUrl}` plus that path with the native deployment
name. It keeps the legacy request body and query string, including the BFL and
Mistral `api-version`. Shared image generation and OCR keep the
configured image timeout rather than the shared HTTP client's default.
Decision keeps `Accept-Encoding: identity`. Shared speech keeps the legacy
JSON body (including `model`), the audio `api-version` and the audio timeout,
and returns the response bytes unchanged; the voice router's existing empty,
size and audio-signature checks still run. Offline tests use a synthetic
non-UTF-8 payload through a mock transport; they do not prove that the deployed
proxy, APIM or provider preserves binary audio. Older manifests, the pilot,
`stream: allowed`, alias keys, a missing scope or an unlisted deployment refuse
at load or startup, or leave the route legacy. A route is never selected
implicitly from a deployment listed for chat. Shared provider routes refuse
no-replay dispatches before token acquisition, never follow redirects, return a
sanitized error and have no retry or legacy fallback. The shared lane does not
recreate the legacy cross-region `glbl` failover. Every provider route stays
hard-disabled at the gateway until its account binding and proofs are complete.

The two multipart routes forward the legacy form unchanged and unparsed: the
same fields, file parts and bytes, with httpx writing the boundary. Only the URL
(legacy query kept) and the bearer credential change; no legacy proxy key,
correlation or priority header is sent. Image edits keep the image timeout and
transcription the audio timeout. A listed editing-capable image deployment uses
its generation route under `images`; its edits stay legacy unless
`image_edits` is also selected, and then startup requires the manifest to bind
the edits path to the same model key. A non-JSON shared response is a sanitized
502. The frozen proxy appends `; charset=utf-8` to a Content-Type without a
charset, which includes `multipart/form-data; boundary=...`. Whether APIM and
each provider accept that parameter is unverified and is a provider
qualification item, not a proxy change. The offline tests use synthetic
non-UTF-8 parts through a mock transport and prove only the adapter's request.

Claude Messages, video, realtime, Voice Live and avatars (WebSocket) are not
added to shared routing.

This source change supplies no deployment, resolved manifest, secret or gateway
mapping. Activation requires separately reviewed c2 APIM mappings, a resolved
operation/model/SKU manifest, an attested release and operator approval; none is
proved by offline tests.

`AI4IA_API_ACTIVE_REVISIONS_MODE` (Bicep `apiActiveRevisionsMode`) defaults to
`Single`. `Multiple` exists only for a reviewed staged traffic cutover while
the deploy pipeline is frozen; see the feature-enablement runbook.
`AI4IA_API_TRAFFIC_REVISION_NAME` (Bicep `apiTrafficRevisionName`) is required
with `Multiple` and must be empty with `Single`. In Multiple mode the template
specifies that name at 100% traffic and never emits a `latestRevision` rule.
Validation checks the name's format, not whether it is the intended or current
serving revision. A provision can change an existing split or send traffic to a
stale pin. Keep the workflow frozen until a separately reviewed reconciliation;
the pin is not evidence of Azure's atomic transition behavior.

Onboarding dependency: `gateway.baseUrl` must identify a reachable,
dedicated bearer-validating SimpleL7Proxy, not APIM and not AI4IA's existing
key-only proxy. The API sends a managed-identity bearer token for the manifest
audience; the proxy must validate that audience and allowlist the API's
authenticated managed identity, then use its own distinct proxy UAMI for APIM.
The source option for a hub-hosted proxy is maintained in
`ian-t-adams/planetexpress-gateway`; AI4IA does not duplicate that proxy. Its
configuration is not proof that the mutable deployed image contains or loads
the same behavior: `UserConfigRequired=false` means readiness alone does not
prove that the caller allowlist loaded. Verify exact image provenance and
effective loaded auth configuration before treating caller validation or
allowlisting as established; do not infer upstream-image behavior from AI4IA's
vendored fork.
The current v2 global APIM policy accepts only the shared proxy UAMI. The
gateway owner is working on an app-facing v2 protocol backed by the existing
Catalog 3 partition policy; its exact compatible source and runtime behavior
remain pending. Cross-VNet reachability, DNS, exact base URL/host allowlist,
and runtime auth/retry behavior are also unproven. No endpoint, identity,
network value, or APIM grant is supplied or inferred here. Keep the selector
OFF until those gaps are resolved and the path is verified under a separately
approved plan.

The selector is limited to the standard chat router's final model dispatch:

| API operation | Eligibility |
| --- | --- |
| `POST /openai/v1/chat/completions` | Exact lowercase deployment name or alias, selected deployment SKU, and operation in the manifest; streaming only when that operation permits it |
| `POST /openai/v1/responses` | Exact lowercase deployment name or alias, selected deployment SKU, and operation in the manifest; explicit `store=false` and no `previous_response_id`, `background`, or `conversation`; streaming only when permitted |

The manifest can further narrow these operations by model. Embeddings, images,
speech, Anthropic, tool/service endpoints, Agent Service, Content Understanding,
Search, realtime/Voice Live, specialist clients, and every other direct or
stateful/background route are not eligible. The factory's current base URL is
not changed. An eligible request sent to the shared gateway gets no automatic
direct-path fallback. The gateway owns retries; AI4IA configures zero SDK
retries, does not fail over or retry after stream bytes, and does not repeat the
ordinary-path `stream_options` compatibility retry. The client retains upstream
status internally, but `/api/chat` does not expose arbitrary provider errors.
For a shared-gateway 429, non-streaming chat returns HTTP 429 with fixed
sanitized throttling text and a validated `Retry-After` delay when present.
Only ASCII delta-seconds or an HTTP-date are accepted, bounded to 0-86,400
seconds and normalized to integer seconds; malformed, oversized or out-of-range
guidance is omitted, not clamped into an invented wait.
For streaming chat, metadata may already have committed HTTP 200: the terminal
SSE event remains `{"error": "<sanitized actionable text>", "status": 429}`,
with optional integer `retryAfterSeconds` and the existing `persistenceFailed`
flag when saving fails. Here `status` describes the upstream throttle, not the
stream's HTTP status. The error text includes the validated wait or says to try
again later, so the existing UI displays it without retrying. Both paths retain
the failed assistant record when persistence succeeds; they never return the
upstream error body, credentials, endpoint or private headers. Other upstream
HTTP failures still map to sanitized HTTP 502 or generic SSE errors, and
ordinary/non-shared error handling is unchanged. Client disconnect closes the
upstream SSE stream. These MockTransport API controls are not deployed APIM or
SimpleL7Proxy proof; end-to-end live 429 acceptance remains an activation gate.
The gateway client retains upstream 400, 401 and 403 status internally, but
`/api/chat` maps non-429 failures to sanitized HTTP 502 or a generic terminal
SSE error after HTTP 200 has begun. These statuses are not returned as caller-
visible 401/403 responses, and do not trigger app retry or legacy fallback.

### Isolated chat-pilot source mode (default OFF)

`AI4IA_CHAT_PILOT_ISOLATION_ENABLED` is a source-level, default-OFF guard for a
separately built API candidate; it is not wired by the normal API Bicep module
and does not create an isolated deployment. When enabled, startup requires
`AI4IA_ENV=dev`, Entra auth, `AI4IA_SESSION_STORE=memory`,
`AI4IA_MEMORY_STORE=disabled`, the existing resolved shared-gateway contract,
and no Cosmos, Search, Blob, Content Understanding, Code Interpreter, WebIQ,
Durable Task, Azure Monitor, Log Analytics, or Application Insights endpoint.
It disables the legacy model-gateway route: configure
`AI4IA_MODEL_GATEWAY_AUTH_MODE=none` with no `AI4IA_MODEL_GATEWAY_API_KEY`.
Only the resolved shared-gateway manifest can route eligible chat; an
unavailable or ineligible shared call fails rather than falling back. This
exception is limited to the isolated pilot; ordinary deployments use the apps gateway
(a legacy `/openai` URL, if configured, keeps its validation).
The pilot manifest must contain exactly one model alias, bound to one deployment
and one SKU, and allow only `POST /chat/completions`. The alias must exactly match
the catalog model ID; model discovery and dispatch both enforce that binding.
Responses, additional aliases, SKUs, or operations fail closed.
It also requires explicit GUID values for `AI4IA_CHAT_PILOT_ALLOWED_OID` and
`AI4IA_CHAT_PILOT_ALLOWED_AZP`; the former is the approved user's Entra object
ID and has no default, while the latter is the verified web client application
ID. For a separate single-tenant pilot SPA registration, set the web runtime
`ENTRA_CLIENT_ID` and API `AI4IA_CHAT_PILOT_ALLOWED_AZP` to that same new
registration's client ID; do not modify the production SPA redirect array. Its
redirect URI must be the exact pilot HTTPS origin, with only the required
delegated consent. The v2 access-token audience is the API application's client-ID GUID, and
the delegated `scp` claim must contain the exact `access_as_user` token. The
API's `api://.../access_as_user` identifier is the requested scope, not the v2
token audience. Admission requires signed `oid`, `tid`, `iss`, `ver=2.0`, and
`azp` claims to match that configured contract; it never falls back to `sub`.
Although the API registration and web configuration declare the intended
version/scope/client contract, no actual access token was captured. No approved
pilot object ID is configured, so enabling the guard currently fails closed.
It also refuses enabled document, image, voice, tool, workflow, user-directory,
entitlement, hard-quota, group-policy, publication, Claude, and gateway-attempt
features. Validation runs before logging/telemetry setup.

The ASGI boundary permits only health, model listing, session create/list/read/
messages, and `POST /api/chat`; the session initialization/deletion routes,
other HTTP routes, and all WebSockets refuse.

Every pilot chat requires the raw request to contain exactly one integer
`params.max_tokens: 256`. The browser submits that fixed value with no editable
token control, and the API checks the normalized request and final serialized
gateway body immediately before dispatch; an absent, malformed, conflicting or
changed value is rejected without sending it. Reasoning tokens consume the same
256-token output budget, so a response may be short or have no visible answer.
The Chat Completions pilot refuses `max_output_tokens`, including when paired
with a valid limit. Raw input is checked before normalization; duplicate token
keys in serialized dispatch bodies are rejected rather than collapsed.
The final field must match the deployment's catalog-normalized spelling; for
GPT-5.4-mini this is `max_completion_tokens`, not the legacy `max_tokens` alias.

Sessions must set `toolsEnabled=false`, and chat requests must explicitly set
`allowTools=false` and `allowAutomaticMemory=false`; agents, documents, image
preferences, commands, and tool-capable turns are refused. Eligible chat remains
stateless over the shared gateway contract; an ineligible dispatch errors rather
than falling back to the existing proxy route. In pilot mode, v2.0 manifests also
reject duplicate JSON keys; model lookup is exact on deployment, SKU, and
operation. Direct names and aliases may split operations only when each lookup is
unique; conflicting matches fail validation, and `/api/models` lists only the
same manifest intersection that streaming dispatch accepts. The HTTP client
disables environment-proxy discovery, and startup refuses any set upper- or
lower-case HTTP/HTTPS/ALL proxy environment variable and `WEB_CONCURRENCY`
values other than `1`.
Conversation and usage records are process-local and are lost on restart. This
does not prove a single serving worker/replica/revision, a private ingress or
egress boundary, DNS, identity/RBAC isolation, or image provenance; those require
separate infrastructure review and evidence. This is not a review-capture feature
or a browser control. Normal API Bicep still selects Cosmos; ingress/egress,
identity/RBAC scope, logs, image provenance, APIM/S7P auth, redirect and
first-byte behavior remain separate review gates before any candidate is run.

The web has a separate default-OFF `chatPilotUiEnabled` / server-side
`CHAT_PILOT_UI_ENABLED` compatibility flag. When enabled, it creates sessions
with `toolsEnabled=false`, sends `allowTools=false` and
`allowAutomaticMemory=false` on chat, and restricts the interface/proxy to
models, session list/create/read/messages, and plain-text chat. Other API paths
are rejected by the same-origin proxy and out-of-scope controls are hidden.
The flag does not choose or verify a backend. The pilot-only
`CHAT_PILOT_API_ALLOWED_HOST` must exactly match the hostname in the HTTPS
`API_BASE_URL`, and that hostname must be an ACA internal FQDN
(`*.internal.*.azurecontainerapps.io`); missing, mismatched, non-HTTPS, public,
or non-origin values fail closed before the web proxy sends a request. The
hostname is operator-selected only after the internal API target is verified.
Pilot upstream redirects remain refused without retry or forwarding redirect
headers. Flag-off against the
pilot API remains incompatible and is rejected by the API guard; flag-on
against an ordinary API sends request-only denials and does not make that API
an isolated pilot. The browser auth path and `ENTRA_API_SCOPE` are unchanged.
This source path is not a UI cutover or readiness claim.

The proxy can delayed-requeue a 429 only when `S7PREQUEUE: true` is returned;
the shared-gateway policy must strip that header, but stripping it alone does
not establish APIM as the sole retry owner. Gateway v3 source deletes this header
on its outbound policy path,
and its offline tests cover that policy plus a simulated direct 429. This does
not prove APIM-generated 429/503 responses, inbound `return-response`, `on-error`,
retry-exhaustion responses, or inherited/global/workspace policies cannot return
`S7PREQUEUE`; those remain acceptance blockers for a sole-retry claim. This is
offline source evidence, not live route evidence.
The synthetic AI4IA API tests inject `S7PREQUEUE` from a fake per-app gateway
and assert it is not returned to the caller. Their test-only bearer-to-partition
map exercises Catalog 3 selection shape; it does not validate JWTs or prove the
deployed S7P/APIM policies strip the header on every response path.
Earlier default-status loopback observations for the vendored worker's ordinary
proxy route are not evidence about gateway #2's configured accepted statuses;
in particular, a default-status final-429 `Retry-After` loss must not be
attributed to that configuration. A separate synthetic loopback characterization
using gateway #2's source `AcceptableStatusCodes` observed 429 with
`Retry-After: 17` accepted for streaming and non-streaming with one API send,
one backend request and no requeue; injecting `S7PREQUEUE` on an accepted 429
also caused no requeue. A synthetic downstream 307 reached a second loopback
listener with the synthetic prompt and dummy key and returned 200. These used a
synthetic host, fake bearer ingress and dummy backend key, not the #2 image,
real UAMI auth, deployed APIM or complete runtime configuration. They neither
establish deployed retry/header behavior nor make redirects safe. The exact
onboarded proxy configuration must separately prove first-byte/no-replay,
retry-guidance preservation and redirect refusal before activation. The bounded
no-replay path is not a substitute: shared selection currently refuses that
contract. Neither the dedicated proxy topology nor this transport proof is
provided by AI4IA's selector.

At the API's own HTTPX boundary, shared dispatch explicitly disables redirect
following regardless of injected client defaults. Every HTTP 3xx is rejected
without reading its body or using its target, including responses without
`Location`; it maps to sanitized HTTP 502 or the existing generic SSE error
(HTTP 200 if streaming has already begun). There is no retry or legacy fallback.
Legacy HTTPX redirect behavior is unchanged. This client-side guard does not
prevent a proxy from following redirects on its own downstream connection.
The existing `AI4IA_GATEWAY_TIMEOUT_SECONDS` profile (120 seconds by default)
applies; HTTPX phase/read timeouts are not a total wall-clock deadline.

The gateway's catalog-v3 partition router is gateway-internal and preserves this
app-facing v2 activation-manifest schema and request shape. Partition selection
uses the validated proxy identity; AI4IA sends no partition or caller-identity
header. The v3 router remains an offline, default-off proposal, not an AI4IA
resolved partition configuration or live routing proof. Do not infer an AI4IA
proxy identity, endpoint, audience, model allowlist, alias, or backend mapping
from another app's catalog. The gateway owner has offline-validated a
source-backed candidate operation/deployment mapping; this is not a resolved
v2 manifest or runtime evidence, and private model/backend inventory is not
stored here. Until AI4IA-specific identity, endpoint, audience, scope, egress,
and allowlist values are issued in a resolved manifest and per-canary approval
is granted, leave the selector OFF and the existing v2 manifest contract
unchanged. Upstream 400, 401, and 403 statuses remain internal to the gateway
client for diagnostics, with no app retry or fallback; `/api/chat` returns
sanitized HTTP 502 for non-streaming calls or a generic SSE error after HTTP 200
has begun.
The v2 manifest continues to bind each routing key to the selected deployment
and SKU. The gateway-internal v3 catalog has no SKU field: Global and
DataZoneStandard options must be explicit target deployments, with no implicit
spillover. AI4IA's candidate mapping uses lowercase deployment-name keys
(including the deployed `-dz` names) while the gateway's target must retain
the exact catalog deployment spelling. The selector permits a mixed-case name
only when the resolved v2 manifest maps its lowercase key to the exact,
case-preserved deployment target. The request sends only that lowercase key; a
differently cased target is refused before token acquisition. This is an exact
mapping, not a general case-insensitive alias. The proposed friendly
`<model>` / `<model>-dz` alias convention is not yet ratified and is not inferred
here.

This source is not live activation evidence. A canary still requires a reviewed
deployment plan, a separately identified canary environment, a resolved
owner-issued manifest, synthetic authentication/routing/SSE proof, and explicit
operator approval. The current `deploy.yml` is production-scoped and is not an
approved canary executor. It reads `AI4IA_SHARED_GATEWAY_ENABLED` from a GitHub
Actions repository variable and the activation manifest from a GitHub Actions
secret; leave both unset in production so the parameter default remains false
and the manifest empty. Do not configure production values or use this workflow
for a canary. The reviewed plan must name the operator and rollback owner.
Execution remains held for coordinator review of the exact candidate and
sequencing and completion of the independent safety gates; this text is not
execution approval. The isolated-`azd` example is only for a separately approved
isolated test environment; it does not authorize use of either existing API app.
Do not use whole-estate `azd provision` for that pilot. Any pilot must use a
separately provisioned and reviewed API target; neither existing legacy nor
web-serving private API app may be selected or modified. Keep both untouched. A
distinct, separately authorized serving-app change would require capturing its
exact known-good serving revision, template, image and replica settings; it is
not part of this pilot. Do not change production variables, dispatch the
production workflow, deploy, or send live model traffic from this change.
Normal, separately authorized non-pilot rollback follows its own reviewed
configuration and revision procedure; it does not apply to this isolated pilot.
Turning `AI4IA_SHARED_GATEWAY_ENABLED` off by itself is not a pilot rollback:
`AI4IA_CHAT_PILOT_ISOLATION_ENABLED=true` requires the shared-gateway selector,
so selector-off fails startup validation. Do not disable the isolation guard or
route to a legacy service as a workaround. Under the reviewed pilot plan, isolate
ingress and stop/remove the pilot, or restore a previously verified isolated
revision after checking its actual ready serving revision. Revision copy does not
revert identity attachments, secrets, APIM policy/access, or network changes;
handle those separately under their reviewed rollback plans. See the deployment
runbook's [automatic and manual rollback](runbooks/deployment.md#automatic-and-manual-rollback).
The API never silently falls back while enabled. No hot in-process emergency
bypass is implemented.

Additional review/study capture and per-user gateway attribution remain
unavailable. The Settings notice is an unchecked disabled control and saves no
consent. There is no capture hook, collector or sink. Ordinary conversation
persistence, receipts, cost/usage metadata and content-free telemetry remain
unchanged. No display name, browser identity header, memory preference or
app-local toggle authorizes capture.

### Current production route

Model traffic uses only the gateway-owned apps route described in
[thin gateway consumer](#thin-gateway-consumer-as-built-default-on). The
app-local SimpleL7Proxy, its APIM `openai` model API, generated policy
fragments, the versioned attempts staging host, Claude, Realtime/Voice Live,
Code Interpreter and photo-avatar APIM APIs are removed from source. Per-model
`reasoning_effort` remains catalog-driven: the API exposes and forwards only
values listed in `infra/models.json` `reasoningEffort`.

The APIM plane is the shared `apim-mcp-*` Basic v2 service (capacity 1). Its
only app-declared children are the toolbox MCP APIs (not inference).

### Staged GA Realtime protocol

**Not served (refused under apps-lane strict mode).** The GA Realtime APIM WebSocket API, its base URL and scoped key are removed from source.

### Speech Voice Live (second voice provider)

API-only settings; no azd/IaC propagation is provided:

| Variable | Contract |
|---|---|
| `AI4IA_SPEECH_TRANSPORT` | `off` (default), `legacy_gateway` (existing routing and credentials where already configured; not admitted on strict lanes), or `apps_gateway` (requires the existing apps lane; the only Speech transport admitted on strict lanes). Chosen at startup; no fallback. |
| `AI4IA_SPEECH_APPS_MODEL` | Required when enabling Speech Voice Live in `apps_gateway`; no code default. One model from the packaged managed Voice Live catalog at API version `2026-04-10`; it must match the model bound on the gateway. Recommended value: `gpt-realtime`; apps avatars require exactly `gpt-realtime`. The browser cannot select a different one. |
| `AI4IA_SPEECH_APPS_REALTIME_ORIGIN` | Required when enabling Speech Voice Live in `apps_gateway`; no default. The separately issued private APIM origin `wss://<service>.azure-api.net`, optional `:443` and trailing slash only. Never derived from the apps REST base; no fallback. |
| `AI4IA_APPS_SPEECH_AVATAR_ONLY` | Default `false`. The signed avatar profiles require this on. Refuse a missing, repeated, unowned or unusable avatar before opening Speech. |
| `AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED` | Default `false`. Separately permits the text-only create path and temporary preview copy, subject to the verified owner, `use` and `create`, consent, capability, billing and storage checks. No uploaded likeness. |
| `AI4IA_APPS_AVATAR_DELETE_ENABLED` | Default `false` and explicitly off in both signed profiles. Enabling deletion needs a separate decision, provider route and explicit owner request. No local removal or provider DELETE while off. |
| `AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS` | 1–3,600 seconds; default 600. Transport deadline from before the upstream token through admission, handshake and relay, including admins. Smaller applicable session limits still win. No change to non-avatar sessions. |

The apps transport uses the existing apps bearer and audience, never a
subscription key. REST uses the apps base. Both voice-only and live avatar sessions connect to
`{AI4IA_SPEECH_APPS_REALTIME_ORIGIN}/ai4ia-realtime/voice-live/realtime?api-version=2026-04-10&model=<AI4IA_SPEECH_APPS_MODEL>`:
exactly those two query parameters, with the model taken only from the
validated startup value. The app does not choose or create a project,
connect directly to Speech, or retry a failed apps request. The
`AI4IA_PHOTO_AVATARS_ENABLED` switch gates management; live avatars also need
`AI4IA_SPEECH_VOICE_LIVE_ENABLED`. Set both `AI4IA_VOICE_PROVIDER_ALLOWLIST` and
`AI4IA_VOICE_DEFAULT_PROVIDER` to `speech_voice_live`; keep Azure OpenAI realtime
disabled and supply `AI4IA_REALTIME_ALLOWED_ORIGINS` outside local.
The browser offers tools only when both the API and web switches permit them.

Avatar playback needs no extra setting. Muxed audio takes precedence. Only a
confirmed video-only stream can use separate audio already received on that
same socket. This does not authorize a voice-only session, change the time
limit or request additional generation. The relay advertises support for
optional [client playback observations](runbooks/telemetry.md#voice-live-conversation-flow).
With group restrictions, the panel's managed Speech model needs the `realtime`
category if `models` is present, and `unscoped_service` if `tools` is present.
This is separate from `video` and `videoModels`. A `zones` restriction remains
unsupported for managed Speech. Avatar `create` and `use` grants are independent;
only the latter is needed to use an existing ready avatar.
On the apps lane the `avatars` domain must have an explicit empty default
allow and a single exact verified `roles` or `groups` mapping allowing `use`;
text creation additionally requires `create` on that mapping. The optional,
default-absent `{"claim": "admins", "value": "AI4IA_ADMIN_SUBJECTS"}` mapping
selects only existing admins listed in `AI4IA_ADMIN_SUBJECTS` for the canonical
Entra identity in the `AI4IA_ENTRA_TENANT_ID` home tenant
(`auth.identity.designated_admin_subject`). Admin emails and the `admin` app
role do not qualify. It is allowed only in `avatars`, only grants, carries no
identity value, creates no directory object and requires Entra plus a
nonempty `AI4IA_ADMIN_SUBJECTS` at startup. No membership,
admin identity or owner record alone replaces these checks. Each active
gallery record still belongs to exactly one authenticated subject. The
identity is the one the Entra provider validated: allowed tenant, its
canonical v2.0 issuer, the derived subject and the internal user ID derived
from them (`auth.identity.verified_entra_identity`). Raw token `oid`, `sub` or
`tid` claims and spoofable development identities never qualify, and the
caller must own the record. The API
returns `creationEnabled`, `canCreate`, `canDelete`, `useAvailable` and the
effective `liveMaxSeconds` for display, not authority.

If the ordinary web voice settings are absent, the separate signed web
profile may supply `AVATAR_LIVE_API_PUBLIC_URL`, the exact existing public
HTTPS origin of the app API. Web exposes only the app relay, with voice
tools off, and requires both the API's `avatarRequired` signal and the
authenticated owner's enabled gallery. A mismatched or noncanonical origin
does not fall back. This is not an APIM or provider URL.
See the [Speech enablement boundary](runbooks/feature-enablement.md#speech-voice-live-second-voice-provider).

### Conversation and request chat restrictions

Session create/PATCH accepts `toolsEnabled`, a strict Boolean defaulting to `true`
for legacy and new conversations. The owner-scoped **Agent & tools** switch
persists it without editing tool selections, consent or the independent account
memory preference. It applies to HTTP/SSE chat, not Voice Live configuration.
The API intersects it with request reductions and re-reads its value and
server-owned revision at tool dispatch. Any explicit switch update invalidates
the prior turn's tool authority; an off/on cycle cannot revive a waiting approval.

`POST /api/chat` accepts strict Boolean reduction controls. They are not
environment variables, role assignments, or persisted user preferences.

The composer has no separate per-message text-only setting. API clients can
still send either reduction independently; `true` cannot override durable tools
off or disabled automatic memory. Approval continuations retain the originating
turn's reductions and reject changed conversation settings. The conversation
switch does not set `requireFreshSession`, clear existing context, revoke consent
or select a particular member of a model router.

| Request field | Default | Effect |
|---|---|---|
| `allowTools` | `true` | `false` removes ambient offers and denies registry, synthetic, MCP and skill dispatch for the entire request, including SSE. A selected source that requires tools is refused rather than silently rewritten. Commands are incompatible with a tool-free request. |
| `allowAutomaticMemory` | `true` | `false` denies automatic recall, embeddings and planner writes. `true` still respects the current server/user preference; it cannot re-enable disabled memory. |
| `requireFreshSession` | `false` | `true` requires both reductions above, a new eligible v1 conversation, explicit `libraryDocumentIds: []`, and no agent, system prompt, summary, history or documents. The exact owner/session snapshot must win a one-shot claim before any model work. |

Fresh-turn claims use the existing Cosmos session ETag CAS (the local repository
uses its existing lock). Their server-owned marker survives saves, patches and
`/clear`, is excluded from API JSON, and cannot be set or reset through browser
input. A lost claim acknowledgement, post-claim failure or later empty scan does
not restore eligibility. Legacy conversations are not enrolled by this path.
Only the winning turn builds its prompt from its submitted plain text and empty
context; late document/history writes are not subsequently loaded. This is not
an atomic exclusion of all other child writers or a bill cap.

The factory also registers a reduction-only canary dispatch guard. When required
by a separately configured dedicated actor policy, it permits just one current
owner-bound, claimed-generation Chat/Responses dispatch with the fixed sentinel,
no tools or extra context, and at most 64 output tokens in the **adapted** body.
It rechecks the active parent and consumes its request-local allowance before
awaiting that read. This guard does not create an identity or permission, and
does not bound retries inside APIM or the model proxy.

A distinct evaluation guard reuses the same claim and the same one-dispatch
allowance for an operator-selected authored-synthetic-evaluation actor: one plain
user prompt of at most 4 KiB UTF-8 and at most 256 adapted output tokens. Policy,
not a browser profile label, chooses that guard. It neither widens the fixed
sentinel monitor nor creates a second allowance. These reductions do not attest
that a prompt belongs to an approved dataset or authorize a live evaluation run.

### Authenticated Voice Live operator canary

**Not served (refused under apps-lane strict mode).** Normal scheduled monitoring uses [anonymous uptime checks](runbooks/deployment.md#anonymous-uptime-monitoring). The operator-only `scripts/voice-live-canary.py` diagnostic remains in source but has no served relay to exercise while the apps gateway is selected.

### API-only private Cosmos recovery

This finite migration keeps public web/API ingress but moves only the API to an
external VNet-integrated Consumption environment. Cosmos public networking is
always Disabled; `legacy` is a source default, **not a working public fallback**.
Migration execution, network cost and each worker/traffic transition require
separate operator approval. See [the recovery procedure](runbooks/deployment.md#api-only-private-cosmos-recovery).
One approval may conditionally cover those phases. Pending migration pushes run
only the direct-module preview; the existing main-only workflow's `operation=deploy`
requires the exact `private_step` and a fresh `preview_binding` from the reviewed
packet. `operation=image` with `provision=false` is the explicit registry-only
API producer. Its unchanged `api_image_receipt` is required for candidate
preview/apply and activation; no rebuild or missing-evidence fallback is allowed.
These are workflow inputs, not new azd variables or activation grants. Default `auto`
returns to normal releases only after observed completed private cutover.

The distinct `operation=private-image` producer requires the separately default-off
`AI4IA_API_IMAGE_PRODUCER_ENABLED` repository variable, a manual dispatch from
`main`, `AI4IA_API_NETWORK_PHASE=private`, no pending/blocked migration, the exact
current `image_source_sha`, and `provision=false`. It can run while
`AI4IA_DEPLOYMENT_ENABLED=false`; it builds only the API image, scans its exact
registry digest for HIGH/CRITICAL vulnerabilities, and retains the existing signed
provenance/SPDX evidence and receipt. It does not provision, deploy, alter traffic,
or prove that an arbitrary currently serving web image is compatible. It still
uses the existing deploy job's Azure/registry identity; this adds no narrower Azure
role or permission. Do not use an API-only artifact as a paired application
release when the serving web may still call retired API routes.

The distinct `operation=private-pair` producer has its own default-off
`AI4IA_API_WEB_IMAGE_PRODUCER_ENABLED` repository variable and the same manual
main, exact source SHA, private-phase, no-pending-migration and `provision=false`
requirements. It builds, scans for HIGH/CRITICAL findings, and verifies signed
SLSA/SPDX evidence for exactly the web and API images built from the same main
commit. It uses the existing deploy job's Azure/registry identity and adds no
narrower Azure role or permission. The producer itself never stages revisions or
traffic. The separate default-off `AI4IA_WEB_RELEASE_ENABLED` repository gate
admits [signed web releases](runbooks/deployment.md#signed-web-release) from
manual main with `provision=false` and the exact current `image_source_sha`.
Only `web-preview` and `web-rollout` consume `pair_image_receipt`; the pair
is not API release authorization or compatibility proof. Disable both release
lanes and both producers as well as ordinary deployment for a release freeze.

| Variable | Default | Contract |
| --- | --- | --- |
| `AI4IA_API_NETWORK_PHASE` | `legacy` | `candidate` is readiness/options-only; `activate` requires drained legacy workers; `private` switches web/voice only after activated acceptance. No implicit return to legacy once the new API exists. |
| `AI4IA_API_PRIVATE_VNET_PREFIX` | Empty | Explicit reviewed standalone RFC1918 /24 or /25. AI4IA does not manage shared-gateway peerings or DNS; see the [connectivity ownership boundary](runbooks/deployment.md#shared-gateway-connectivity-ownership). |
| `AI4IA_API_PRIVATE_SUBNET_PREFIX` | Empty | Contained /26, delegated to Microsoft.App/environments. |
| `AI4IA_COSMOS_PRIVATE_ENDPOINT_SUBNET_PREFIX` | Empty | Contained, disjoint /27 for the single Cosmos Sql endpoint. |
| `AI4IA_API_PRIVATE_INITIAL_IMAGE` | Inert quickstart placeholder | Legacy root/preflight transport only. Scoped candidate creation instead requires the verified build-once producer receipt; no functional placeholder. Never hand-author a promotion image. |
| `AI4IA_PRIVATE_WEB_IMAGE` | Inert quickstart placeholder | Preflight-derived existing serving digest prevents infrastructure reconciliation replacing web code. |

The API's server-owned `AI4IA_PRIVATE_RECOVERY_CANDIDATE` blocks application
work, directory capture, document recovery and DTS workers. Only health and
authenticated Decision options remain. `AI4IA_PRIVATE_COSMOS_REQUIRED` adds
bounded runtime private-DNS proof before the unchanged canonical-store readiness
read. Both are phase-derived, not browser or operator bypass switches.
`AZURE_API_APP_NAME` pins azd and rollback to the actual deployment target;
`AZURE_API_URL` remains the serving backend and `AZURE_API_TARGET_URL` identifies
the staged target. Pages and uptime share the existing `AI4IA_UPTIME_API_URL`;
update it only with approved traffic cutover.

### Retired optional integrations

The former general private-network scaffold, multi-application proxy profiles, proxy async,
Event Hub export and the hosted CompanionApp console are removed, not
enableable configuration. Shared-key ingress is still not a verified application
identity boundary. The hosted proxy is removed. Its App Configuration store,
module inputs/outputs and postprovision sentinel writer are also removed from
source; the API and web have no readers. `AZURE_APP_CONFIG_ENDPOINT`,
`AZURE_APP_CONFIG_LABEL` and `AI4IA_PROXY_APPCONFIG_LABEL` are no longer consumed
and cannot restore the retired plane.

Deployment is incremental: removing declarations does not delete the live
`appcs-ai4ia-slurmfactory-vypvgrncoed2o` store, its diagnostics or its grants.
Live deletion is a separate, held step requiring gateway and user approval;
this source cleanup performs no cloud mutation.

The preprovision validator refuses stale retired parameters or populated
unsupported configuration instead of silently applying another posture.
See [the retired-input inventory and retained cleanup boundary](runbooks/feature-enablement.md#retired-scaffolding-and-operational-add-ons).
Removing a client or setting never removes actor restrictions, Azure resources,
identities, RBAC or user data. The bounded API/Cosmos recovery above does not
restore the old private-network flags or any other service's private endpoint.

## Validation

CI runs `scripts/validate-feature-prereqs.py` from `infra-validate.yml`. It
checks cross-parameter contradictions that Bicep syntax validation does not
catch: prod with dev auth, Entra without tenant/audience/client ID, Voice Live
tools without Voice Live, Speech Voice Live enabled without Voice Live or without
its allowlist/URL/key prerequisites, document compute without document
understanding, broken custom-domain/cert combinations, proxy scale/priority
errors, retired configuration, and personal ownership defaults. It also
decodes each [JSON transport](#json-valued-variables) and refuses one that does
not carry its raw variable exactly. CI also
regenerates and tests the HTTP/SSE endpoint fragment and realtime routing policy
against `infra/models.json`, and the voice provider catalog
(`scripts/gen-voice-provider-catalog.py --check`) against
`infra/voice-providers.json`.
The proxy Container App also uses the upstream listener on port `8080` for
startup, liveness, and readiness. The public, identity-gated data tier and the
existing durable workflow scheduler are unchanged.

### Gateway credential boundaries

The API holds no model-gateway key. It authenticates to the gateway-owned apps
route with its managed identity token for the manifest audience. The only
app-held APIM key is the toolbox MCP subscription, whose product contains only
MCP APIs and cannot invoke model APIs.

### Data residency

`AI4IA_DATA_RESIDENCY` (`global` | `zonal` | `us` | `eu`, default `global`)
restricts model routing to deployments whose **processing** is bounded to that
zone.

The distinction the control rests on is that a deployment's *endpoint geography*
is not its *processing scope*:

| SKU | Processing scope | Reported `residency` |
| --- | --- | --- |
| `GlobalStandard` | any Azure region worldwide | `global` |
| `DataZoneStandard` | the endpoint's data zone | `us` / `eu` |
| `Standard` | the provider's specified Azure geography | `us` / `eu` for this catalog's mapped regions |

So a `GlobalStandard` deployment in Sweden Central is reachable from the EU but
may be processed anywhere, and therefore **does not** satisfy `eu`. Only the
weaker, pre-existing `dataZone` field describes geography; `residency` describes
the guarantee.

**The four policies, weakest constraint first:**

| Policy | Means |
| --- | --- |
| `global` | No processing-location constraint (default) |
| `zonal` | Stay inside a supported data zone, without selecting which one |
| `us` | Stay inside the US processing boundary |
| `eu` | Stay inside the EU processing boundary |

Zone-bounded SKU availability is uneven, so these policies expose different
model sets. `zonal` accepts either supported zone; it is not interchangeable
with a requirement for one particular zone. Read the server's current
`GET /api/models` result rather than maintaining another model-count table.

A `zonal` caller still gets a real boundary — processing will not leave a data
zone — and can see which zone applies: `GET /api/models` returns each
deployment's `residency`, the model picker states it at the point of selection,
and the usage ledger records the region and data zone that actually served.

Enforcement lives on the catalog object every route resolves through
(`app.state.catalog`), not at individual call sites, so no route can bypass it.
A caller may narrow routing further with `region`/`dataZone`, never widen it.

Two consequences worth knowing before switching:

- **Available throughput may drop.** Zone-bounded deployments can have different
  quota pools and allocations from Global Standard; compare effective capacity
  rather than assuming regional/SKU parity.
- **Startup fails closed if an enabled feature loses its model.** Under a
  residency policy, `validate_runtime` refuses enabled capability models that
  cannot resolve rather than silently disabling them. Enabled nonlocal document
  libraries additionally require a resolvable embedding model even under
  `global`. Features that are *off* are not checked.

Adding a `DataZoneStandard` deployment does not itself cost anything: like
`GlobalStandard` it is billed per token consumed, not for reserved capacity
(unlike the `ProvisionedManaged` family). It does consume the model's
per-region `DataZoneStandard` TPM quota, which is a separate bucket from the
`GlobalStandard` quota and was verified to have headroom before these were added.

#### Why this is not an APIM product

A reasonable alternative is a second APIM product or API that only routes to the
zone-bounded deployments. It was considered and rejected:

- APIM **products** gate *which APIs a subscription key may call*, not which
  backends within an API. Routing to a subset of deployments would need a second
  API (a duplicated path) plus a second subscription key.
- The decision "which deployment serves this turn" is made in FastAPI, from the
  catalog. A second APIM path would still be *chosen* by FastAPI, so it adds a
  second credential to manage and no new trust boundary.
- Residency is a property of the deployment, and the deployment name already
  encodes the SKU (`…-dz` vs `…-glbl`), so the existing single model API already
  routes correctly once the catalog decides.

If gateway-level defence in depth is wanted later, the cheaper form is a policy
assertion on the existing API — reject a request whose target deployment does not
match a residency claim carried in a header — rather than a parallel product.
Note that FastAPI would mint that header, so it is a consistency check against
an API bug, not an independent boundary.
