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
or RBAC resource is added. The existing subscription-scope Monitoring Reader posture
is reused; if it cannot query the workspace, panels return `unavailable`.
The operations queries consume metadata-only custom events in the existing
workspace `AppEvents` table. No additional workspace, diagnostic setting, or role
assignment is created.

## Required deployment ownership values

| Purpose | azd / CI variable | Bicep parameter | Notes |
| --- | --- | --- | --- |
| Deployment posture | `AI4IA_APP_ENVIRONMENT` | `appEnvironment` | `dev` or `prod`; the template defaults to `dev`, but the deploy workflow requires an explicit value. Set `prod` for any real environment. Reaches both the API and web Container Apps. |
| Model capacity profile | `AI4IA_MODEL_CAPACITY_PROFILE` | `modelCapacityProfile` | `baseline` (unchanged portable default), `production`, or operator-only `maximum`. Production requires a complete reviewed `productionCapacityPolicy` and explicit per-deployment selections in `infra/models.json`; it refuses missing policy before Azure reads and rechecks asserted pool reserves before ARM. The shipped catalog intentionally has no production assignments. Maximum retains its subscription-specific `maxCapacity` selection and baseline fallback; it can consume the full pool. See [production policy and offline recommendations](runbooks/deploy-to-azure.md#production-capacity-policy-and-offline-recommendations). |
| API schema and interactive docs | `AI4IA_OPENAPI_ENABLED` | `apiOpenapiEnabled` | Bicep explicitly emits true or false; the deployed default is false in both dev and prod. A raw local API with the setting unset retains its environment-dependent default. This reduces accidental surface exposure; it is not an authorization control. |
| Accountable owner tag | `AI4IA_OWNER` | `owner` | Do not leave this as a personal fork default. It lands on resource tags. |
| Auth provider | `AI4IA_AUTH_PROVIDER` | `apiAuthProvider` | `entra` or `dev`; **defaults to `dev`**. `dev` derives identity from the client-supplied `X-Dev-User` header, so it is only ever safe locally. Any deployed environment wants `entra`, which additionally requires `AI4IA_ENTRA_TENANT_ID`, `AI4IA_ENTRA_AUDIENCE`, and `AI4IA_ENTRA_WEB_CLIENT_ID`. The API refuses to start when its Entra values are incomplete, and the web renders a configuration-error screen rather than falling back to dev auth when its tenant, scope, or client ID is missing. |
| Permit dev auth outside local | `AI4IA_ALLOW_DEV_AUTH` | `apiAllowDevAuth` | **Defaults to `false`, and leave it there.** Setting it `true` lets a *deployed* environment accept `X-Dev-User` client-asserted identity — any caller can name itself, so admin checks and per-user isolation stop meaning anything. It exists only for a throwaway demo with no Entra tenant. `AI4IA_APP_ENVIRONMENT=prod` ignores it outright. With both this and `AI4IA_AUTH_PROVIDER` left at their defaults, a fresh deploy **fails at startup** rather than serving insecurely; that is deliberate. |
| Cost center tag | `AI4IA_COST_CENTER` | `costCenter` | Defaults to `genai-demo`; override for real chargeback. |
| Identity-only auth on Foundry | `AI4IA_FOUNDRY_DISABLE_LOCAL_AUTH` | `foundryDisableLocalAuth` | **Defaults to `true`, and leave it there.** It is what makes gateway-only model routing an IAM boundary instead of a convention: with account keys live, anything holding one can call a Foundry deployment directly and skip APIM's rate limiting, residency policy, usage metering and priority routing. Nothing in this repo needs a Foundry account key — APIM authenticates with managed identity, Content Understanding uses its narrow managed-identity role, and Voice Live/Code Interpreter reach dedicated APIM APIs. Set `false` only to recover from a proven key dependency a live deploy uncovered, and record why. |
| Claude entitlement | `AI4IA_CLAUDE_ENABLED` | `claudeEnabled` | **Defaults to `false`.** FastAPI and APIM refuse Claude while off. Select exactly one authentication mode: direct federation or the existing upstream APIM gateway. Main-stack Bicep never provisions external Claude rows. Both modes require their configured credentials/routes and approved rollout; a local CLI sign-in is not hosted-app authority. |
| External Claude staging | `AI4IA_CLAUDE_EXTERNAL_ENABLED` | `claudeExternalEnabled` | **Defaults to `false`.** Attaches the separately approved source UAMI alongside APIM's existing system identity and configures the exact target binding. Does not create an account, application, FIC, role or target-reader identity. Staging alone does not admit model calls. |
| Upstream Claude gateway | `AI4IA_CLAUDE_GATEWAY_ENABLED` | `claudeGatewayEnabled` | **Defaults to `false`.** Uses an already running APIM through the existing proxy and source APIM. Mutually exclusive with `claudeExternalEnabled`; never a fallback after failed federation. Stage while the old Claude route is disabled before changing the endpoint. |
| Upstream Claude URL | `AI4IA_CLAUDE_GATEWAY_URL` | `claudeGatewayUrl` | Exact HTTPS `*.azure-api.net/claude` endpoint without credentials, query, fragment or trailing slash. Server-owned, not browser-controlled; a Foundry URL is refused. |
| Upstream Claude credential | `AI4IA_CLAUDE_GATEWAY_API_KEY` | `claudeGatewayApiKey` | Dedicated AI4IA API-scoped upstream subscription key from a deployment secret, stored as an APIM secret named value. Never reuse Desktop/master keys or expose it to FastAPI, browser, source control or outputs. No Foundry account key or local-auth enablement. |
| Exact Claude binding | `AI4IA_CLAUDE_BINDING_JSON` | `claudeBindingJsonBase64` (decoded to `claudeBindingJson`) | Empty by default. Strict noncredential operator JSON described in the [Claude source contract](runbooks/feature-enablement.md#cross-tenant-claude-source-contract). Set the raw JSON; `main.parameters.json` reads its derived `AI4IA_CLAUDE_BINDING_JSON_B64` transport (see [JSON-valued variables](#json-valued-variables)). Configuration, a hash or an operator Boolean is not proof; enabled deployments read both tenants and actual APIM state. Network mode must be explicitly `public-keyless`; this does not provide Private Link. |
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
| Speech Voice Live MI audience | `AI4IA_SPEECH_VOICE_LIVE_MI_AUDIENCE` | `speechVoiceLiveManagedIdentityAudience` | Defaults to `https://ai.azure.com`, the audience the `azure-ai-voicelive` SDK requests for the api-version this stack pins. Surfaced as the APIM named value `speech-voice-live-mi-audience` so a future api-version can move it without a code change. Never caller-influenced; leave at the default unless Azure changes the audience. |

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
`false` excludes that row from both the main-stack and separate Claude-target
model deployment templates, independently of `runtimeEnabled`. Omission preserves
existing catalog behavior. A default-off staged candidate must explicitly set
**both** `provisioningEnabled: false` and `runtimeEnabled: false` until its scope
is approved. Provisioning opt-out alone does not disable runtime and can be
intentional for an externally managed deployment. Only an absent property takes
the legacy default: explicit null and other non-Booleans are rejected by catalog
validation and cause Bicep evaluation to fail even if that validation is bypassed.
The primary-region Content Understanding completion and embedding deployments
remain required by unconditional infrastructure outputs even when document
understanding is disabled; preflight rejects opting either required row out.
This is a desired-template
opt-out, not deletion: the current incremental deployment mode does not delete an
already-deployed resource when it is omitted. Physical cleanup requires a separate
reviewed, operator-approved operation.

All availability profiles omit a dual-disabled candidate from offering and
capacity admission only after complete successful regional inventory proves
absence. Unknown inventory and missing runtime-on/provisioning-off deployments
remain blocking. Video categories remain rejected by gateway generation; this
staging contract does not establish a video transport or enable a route.

Maximum/quota-reduction sync planning likewise omits only proven optional
absence. It explicitly refuses **every present provisioning-disabled catalog
deployment**, before projecting away native identity evidence or writing a plan
or catalog. This refusal applies to dry-run and `--apply`; retained capacity
planning is unsupported, not an imagined reduction/increase or freed quota.
Required missing deployments and malformed/continued inventories also refuse.
Provisioning-on/runtime-off and legacy rows retain their ordinary planning.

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
exact scoped deployment ID, canonical account name, model/version/SKU, Succeeded
state and `NoAutoUpgrade` (plus an exact router subset when applicable). Missing,
duplicate, continued, failed or mismatched evidence refuses admission.
The pool calculation preserves each such deployment's proven **actual** positive
integer allocation within its reviewed bounds; it never substitutes a smaller
selected capacity for a reduction the template will not execute. Outside
allocation and all reserve components remain included. This conservative pool
accounting does not reconcile a retained deployment to its selected capacity.
Across baseline, production and maximum, preflight also rejects a present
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
present row must match its exact account/resource ID, model format/name/version,
SKU, positive integer capacity, Succeeded state and `NoAutoUpgrade` policy.
Unknown resources, duplicate identities, failed/continued inventories and missing
or mismatched evidence fail closed.

The separate checked-in `scripts/external-model-deployments.json` declares only
fleet-owned live rows outside that catalog. Its exact account ARM ID, deployment
name, model format/name/version and SKU must match the complete live inventory;
patterns, prefixes, extra fields, missing rows and mismatches fail closed.
Matching declarations are reported as `INFO` and are excluded from Bicep,
catalog inventory and AI4IA capacity planning. `sync-model-capacity.py` checks
the same declarations and does not project them into its allocation plan.
The five Fal video deployments moved into the gateway-owned account are no
longer declared there; AI4IA must not recreate or re-capacity them.

### Direct gateway-owned image deployments (API env only)

These are API container environment settings, not azd/CI variables; no Bicep
parameter forwards them yet. All are default-off and current behavior is
unchanged when unset.

- `AI4IA_GATEWAY_DIRECT_IMAGE_ENABLED` (default `false`) sends image generation
  for bound gpt-image deployments directly to the gateway-owned account.
  It requires `AI4IA_IMAGE_GENERATION_ENABLED`, at least one binding, and is
  refused under strict thin-consumer mode, chat-pilot isolation, or the shared
  gateway `images` scope.
- `AI4IA_GATEWAY_DIRECT_IMAGE_BINDINGS` is a comma-separated list of
  `<catalog-deployment>=<account>/<gateway-deployment>/<provider-model>/<region>/<sku>`.
  Each catalog deployment has exactly one binding; there is no fallback list.
  Startup refuses malformed or duplicate rows, non-`chat` (MAI/FLUX) image
  protocols, and any provider model, region or SKU that does not equal the
  catalog row. Gateway deployment names are opaque and never interpreted.
- `AI4IA_GATEWAY_DIRECT_IMAGE_TIMEOUT_SECONDS` (default `120`, range `(0, 300]`)
  bounds each direct call. Timeouts and transport failures are reported as an
  unknown outcome, never retried; 429 keeps the provider `Retry-After`.
- `AI4IA_GATEWAY_DIRECT_VIDEO_ENABLED` is reserved. Setting it `true` refuses
  startup until a reviewed video job contract exists.

Calls use the API managed identity (`AZURE_CLIENT_ID`) for the
`https://cognitiveservices.azure.com/.default` scope. The gateway owns the
deployments and the inference role assignment (Cognitive Services OpenAI User
on each bound account); AI4IA never grants it.

Verification capacity uses the selected profile, never an observed value as its
own expectation. For an optional production row lacking a configured allocation,
the output carries explicit null without evaluating strict production selection.
Such a row may be absent, but a retained deployment fails verification until
reviewed expected capacity is available. There is no baseline/zero fallback or
inference of its historical allocation. Required production rows still fail
evaluation without production metadata. Resource construction and the existing
deployment set are unchanged; this metadata does not deploy retained resources
or reconcile their capacity.

The separate external-Claude target binding verifier distinguishes the two:
only a row with both flags explicitly false may be absent from a successful,
complete target inventory. A present optional row must still match its exact
account/deployment ID, model/version, SKU/capacity, Succeeded state and upgrade
policy; catalog capacities must be positive integers, never Booleans or coerced
values, even when the standalone verifier reads raw JSON without schema validation.
Required rows and unexpected resources still fail closed. Runtime-on,
provisioning-off externally managed rows remain required. Incomplete/failed
inventory is never absence evidence. The returned count includes every verified
present deployment, including optional retained rows, and does not establish
freed quota. A configured binding with zero observed deployments reports that
verified count, not a disabled binding. An entirely
optional catalog is not a new-target provisioning plan; that preflight refuses
before reads. This bounded verification change does not resolve the shared
availability, evidence or capacity blockers above, nor make
unsupported video categories routable.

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
| Stage versioned one-attempt gateway | `AI4IA_GATEWAY_ATTEMPTS_V1_STAGED` | `gatewayAttemptsV1Staged` | `AI4IA_GATEWAY_ATTEMPTS_V1_STAGED` | **Default `false`.** Conditional isolated API, three exact POST operations, policy and API-scoped proxy key on the existing APIM. No runtime selector or capability factory; verified deployment/topology evidence remains required. V1 Claude is unsupported. See [the source boundary](hard-quota-admission.md#versioned-route-staging-and-construction-contract). |
| Voice Live | `AI4IA_VOICE_LIVE_ENABLED` | `voiceLiveEnabled` | `AI4IA_REALTIME_ENABLED`, `VOICE_LIVE_ENABLED`, `API_PUBLIC_URL`, `AI4IA_REALTIME_ALLOWED_ORIGINS` | Profile default `true`. The Origin allowlist is derived in Bicep from the deployed web origins (ACA default FQDN + `webCustomDomain`); `AI4IA_REALTIME_ALLOWED_ORIGINS` is optional and only *adds* origins. |
| Voice Live tools | `AI4IA_VOICE_LIVE_TOOLS_ENABLED` | `voiceLiveToolsEnabled` | `AI4IA_REALTIME_TOOLS_ENABLED`, `VOICE_LIVE_TOOLS_ENABLED` | Profile default `true`; requires Voice Live. |
| Stage GA Realtime | `AI4IA_REALTIME_GA_ENABLED` | `realtimeGaEnabled` | `AI4IA_REALTIME_GA_ENABLED`, `AI4IA_REALTIME_GA_BASE_URL`, `AI4IA_REALTIME_GA_GATEWAY_API_KEY` | Default `false` in Bicep and the profile. Requires Voice Live; provisions a separate WebSocket API/key on the existing APIM. Does not select GA. |
| Realtime protocol selection | `AI4IA_REALTIME_PROTOCOL` | `realtimeProtocol` | `AI4IA_REALTIME_PROTOCOL` | Default `preview`. Server-only; `ga` requires the staging gate and complete GA URL/key configuration. Speech Voice Live is unaffected. Approval and live canaries are required before any cutover. |
| Speech Voice Live (second voice provider) | `AI4IA_SPEECH_VOICE_LIVE_ENABLED` | `speechVoiceLiveEnabled` | `AI4IA_SPEECH_VOICE_LIVE_ENABLED` | Requires `AI4IA_REALTIME_ENABLED=true`, `AI4IA_VOICE_PROVIDER_ALLOWLIST` to include `speech_voice_live`, and both `AI4IA_SPEECH_VOICE_LIVE_BASE_URL` + `AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY`. The managed models and their default are catalog-controlled. **Template default OFF** in both Bicep and `infra/main.parameters.json`; the default allowlist is only `azure_openai`. |
| Voice provider allowlist / default | n/a (server-authoritative) | `voiceProviderAllowlist`, `voiceDefaultProvider` | `AI4IA_VOICE_PROVIDER_ALLOWLIST` (default `azure_openai`), `AI4IA_VOICE_DEFAULT_PROVIDER` (default `azure_openai`) | Allowlist must always include `azure_openai`; default provider must be an allowlist member. The browser may only select an advertised, allowlisted provider. |
| Data residency | API-only setting; not mapped through azd/CI | n/a (API setting) | `AI4IA_DATA_RESIDENCY` (default `global`) | `global` \| `zonal` \| `us` \| `eu`. Restricts model routing by processing boundary. The available model set depends on the current catalog, not a fixed count; see [Data residency](#data-residency). |
| Document library / Content Understanding | `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED` | `documentUnderstandingEnabled` | `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED`, `DOCUMENT_LIBRARY_ENABLED` | Profile default `true`. Outside local, requires Cosmos, Blob, CU, configured Search and a catalog-resolved embedding deployment. Preprovision requires `searchEnabled=true`. CU endpoint defaults to the primary Foundry endpoint unless overridden. |
| Content Understanding preview | `AI4IA_CU_PREVIEW_ENABLED` | `cuPreviewEnabled` | `AI4IA_CU_PREVIEW_ENABLED` | Profile default `true`. Enables only explicitly selected `2026-06-01-preview` capabilities. Production keeps the automatic/default analyzer on GA `2025-11-01`; synchronous Read/Layout are the preview choices exposed when this is true. `AI4IA_CU_API_VERSION` is **not** the preview switch: it pins the automatic path and `validate_runtime` fails startup if it is set to anything but `2025-11-01`, because preview analyzers carry their own API version. Turning preview off while a preview-analyzed document is awaiting enrichment fails that document (`The selected analyzer is not currently available.`) rather than silently re-analyzing it with the default analyzer. |
| Content Understanding Agentic analyzer | `AI4IA_CU_AGENTIC_ANALYZER_ID` | `cuAgenticAnalyzerId` | `AI4IA_CU_AGENTIC_ANALYZER_ID` | Existing, operator-created analyzer whose resolved `config.workflow` is `agentic.*`. Empty means unavailable. Provision validation requires preview and at least 400K TPM on the effective primary GPT-5.2 deployment. The portable 50K baseline is insufficient; a maximum profile is not a substitute for configuring and validating the analyzer. |
| Library compute / export | `AI4IA_DOCUMENT_COMPUTE_ENABLED` | `documentComputeEnabled` | `AI4IA_DOCUMENT_COMPUTE_ENABLED`, `AI4IA_CODE_INTERPRETER_BASE_URL`, `AI4IA_CODE_INTERPRETER_MODEL`, `AI4IA_CODE_INTERPRETER_AUTH_MODE=api_key`, `AI4IA_CODE_INTERPRETER_API_KEY` | Profile default `true`; requires document understanding. The normal azd path creates a dedicated `/code-interpreter` API and API-scoped subscription on the existing APIM, fixes the primary-region `gpt-5.4-mini-*` deployment in policy, and removes direct OpenAI inference RBAC from FastAPI. |
| Inline attachment compute | `AI4IA_INLINE_DOCUMENT_COMPUTE_ENABLED` | `inlineDocumentComputeEnabled` | `AI4IA_INLINE_DOCUMENT_COMPUTE_ENABLED` plus the same Code Interpreter APIM values | Profile default `true`; uses the same APIM-fronted Responses/Files surface as library compute. |
| Raw-file compute | `AI4IA_CODE_INTERPRETER_RAW_FILES_ENABLED` | `codeInterpreterRawFilesEnabled` | `AI4IA_CODE_INTERPRETER_RAW_FILES_ENABLED` (Bicep default `false`; profile default `true`), `AI4IA_CODE_INTERPRETER_MAX_RAW_FILE_BYTES` (default 25 MiB) | Requires library compute (`documentUnderstandingEnabled` + `documentComputeEnabled` + a code-interpreter base URL; `api.bicep` emits the env var only when all three hold). When off, `run_code` sees only Content Understanding's **parsed text**; when on it uploads the document's **original bytes** to the sandbox so the model reads the real PDF/xlsx/csv. Falls back to parsed text on any unsupported type, oversize original, or upload failure. |
| Azure AI Search | `AI4IA_SEARCH_ENABLED`, `AI4IA_SEARCH_LOCATION`, `AI4IA_SEARCH_SKU`, `AI4IA_SEARCH_SEMANTIC_PLAN`, `AI4IA_SEARCH_INDEX_PER_USER` | `searchEnabled`, `searchLocation`, `searchSku`, `searchSemanticPlan`, `searchIndexPerUser` | `AI4IA_SEARCH_ENDPOINT` and `AI4IA_SEARCH_INDEX_PER_USER` when provisioned | Profile default `true`; `AI4IA_SEARCH_LOCATION` profile default `eastus` (the raw Bicep default is empty, meaning "use the primary location"), and the region must have Search SKU capacity. Retrieval is hybrid vector + BM25, with the L2 semantic reranker on top when semantic ranking is on. `AI4IA_SEARCH_INDEX_NAME` (default `ai4ia-doc-chunks`) and `AI4IA_SEARCH_SEMANTIC_RANKING` (default `true`) are **API-side defaults that Bicep does not emit** — change them in code, not by setting a container env var, which a deploy would replace. **`AI4IA_SEARCH_INDEX_PER_USER=true` gives each user their own index** (`<AI4IA_SEARCH_INDEX_NAME>-u<hash>`), so the index name is a *prefix* in that mode; the per-user `user_id` filter is applied on every query either way, so isolation never rests on index routing alone. The trade is that the tier's index limit becomes a ceiling on **users** — 15 basic / **50 standard S1** / 200 S2-S3 — and the user past it cannot upload; that is raised as a named quota error, not a bare 400. Set `AI4IA_SEARCH_INDEX_PER_USER=false` for one shared index. Switching this value **strands existing chunks in the previous index** and needs a reindex (see [deployment runbook](runbooks/deployment.md#switching-the-search-index-tenancy-model)). Defaults are SKU `standard` (S1) and the **`standard` semantic plan**, which is billed per query (~$1 per 1,000) and has no monthly cap. Setting `AI4IA_SEARCH_SEMANTIC_PLAN=free` reverts to the free plan's 1,000 semantic queries/month, past which every semantic query fails, retrieval degrades to plain hybrid, and the store suppresses further semantic attempts for a cooldown that starts at 5 minutes, doubles per consecutive failure to a 1-hour cap, and clears on the first success. That breaker is retained on the paid plan too — only service-level failures (403/408/429/5xx/transport) open it; a request-specific rejection falls back for that query alone. Set `AI4IA_SEARCH_SEMANTIC_RANKING=false` to force plain hybrid. **`AI4IA_SEARCH_SKU` is not applied to an existing service by `azd provision`** — re-tier it explicitly with `az search service update --sku`, then align this value (see [deployment runbook](runbooks/deployment.md#changing-the-azure-ai-search-tier)). |
| Durable workflow execution | `AI4IA_ENABLE_DURABLE_WORKFLOWS` | `enableDurableWorkflows`, `durableTaskSkuName`, `durableWorkflowTimeoutSeconds` | `AI4IA_DURABLE_WORKFLOWS_ENABLED`, `AI4IA_DURABLE_TASK_ENDPOINT`, `AI4IA_DURABLE_TASK_HUB_NAME`, `AI4IA_DURABLE_WORKFLOW_TIMEOUT_SECONDS` (default 1800) | **Provisions a paid Azure resource** (Durable Task Scheduler + task hub), so enabling it needs an approved deploy; the azd token is retained for per-environment opt-out. Requires `AI4IA_SESSION_STORE=cosmos` — durability without shared storage is theatre, since a resumed orchestration on another replica must see the same session state. Both the endpoint and hub name are required outside `local`; `validate_runtime` fails closed if either is missing. When off, `POST /api/workflows/{name}/run` with `"durable": true` returns **422**, never a silent synchronous fallback. |
| Image generation | `AI4IA_IMAGE_GENERATION_ENABLED` | `imageGenerationEnabled` | `AI4IA_IMAGE_GENERATION_ENABLED` plus `AI4IA_IMAGE_BLOB_ACCOUNT_URL` when provisioned | Raw API/module default `false`; profile default `true`. The Boolean gates advertisement and generation, independently of storage presence. Enabled nonlocal generation requires durable media storage. |
| Image editing | `AI4IA_IMAGE_EDITING_ENABLED` | `imageEditingEnabled` | `AI4IA_IMAGE_EDITING_ENABLED` | **Default `false`** in the API, Bicep and the profile. Requires image generation (API startup and preprovision validation refuse otherwise) and reuses its durable image store. `edit_image`, `/edit_image` and the edit endpoints are offered only while a runtime-enabled `imageEditing` catalog model exists; `gpt-image-2.5-sunburst` is the preferred default. The API-only `AI4IA_GATEWAY_IMAGE_EDIT_API_VERSION` defaults to `2025-04-01-preview`, the dated inference version that documents `images/edits`. Edits stay cost-unknown. See [image editing](runbooks/feature-enablement.md#image-editing). |
| Custom photo avatars | `AI4IA_PHOTO_AVATARS_ENABLED`, `AI4IA_PHOTO_AVATAR_MAX_PER_USER`, `AI4IA_PHOTO_AVATAR_MAX_CREATIONS_PER_DAY`, `AI4IA_PHOTO_AVATAR_LIVE_MAX_MINUTES_PER_SESSION`, `AI4IA_PHOTO_AVATAR_LIVE_IDLE_TIMEOUT_SECONDS` | `photoAvatarsEnabled`, `photoAvatarMaxPerUser`, `photoAvatarMaxCreationsPerDay`, `photoAvatarLiveMaxMinutesPerSession`, `photoAvatarLiveIdleTimeoutSeconds` | `AI4IA_PHOTO_AVATARS_ENABLED` always; `AI4IA_PHOTO_AVATAR_BLOB_ACCOUNT_URL`, `AI4IA_PHOTO_AVATAR_BLOB_CONTAINER` and all four limits only while on | **Default `false` in code, Bicep and the profile; limits default 5 and 5 (range 1-50).** Live avatar sessions on Speech Voice Live are capped at 10 minutes (range 1-60, tightened by `realtime_max_session_seconds`) and end after 120 idle seconds (range 30-900); their video stays on the Voice Live WebSocket. Unrestricted admins (see admin identities above) skip both per-user limits, keeping only the gallery's 200-record listing bound, and the 10-minute cap, so only a positive `realtime_max_session_seconds` caps their session; the idle timeout applies to everyone. Enabling creates a `photoAvatars` Cosmos container, an `avatars` container on the shared generated-media account, the exact-operation `ai4ia-photo-avatars-v1` APIM API with its API-scoped proxy key and a dedicated proxy host. Outside local it requires Entra, Cosmos, durable HTTPS Blob and usage metering; startup also refuses a residency policy the catalog home region cannot meet. Creation stays refused until the home account reports the Limited Access feature named in the catalog. The approval, the RAI re-approval and the live checks are enablement prerequisites, not settings: see [the runbook](runbooks/feature-enablement.md#custom-photo-avatars) and [the design](photo-avatars.md). |
| Custom MCP tools | `AI4IA_CUSTOM_TOOLS_ENABLED` | `customToolsEnabled` | `AI4IA_CUSTOM_TOOLS_ENABLED`, `CUSTOM_TOOLS_ENABLED` | Profile default `true`; requires Cosmos + Key Vault and Entra auth outside local/dev. Each user may register up to 20 servers. The API-only `AI4IA_CUSTOM_TOOLS_MAX_SERVERS_PER_USER` overrides that limit; its default `0` means the module default of 20, not no cap. Unrestricted admins (see admin identities above) skip it for their own servers; the SSRF egress check, Key Vault secret storage and per-call approvals still apply to them. |
| Session/run tool auto-approval | `AI4IA_TOOL_AUTO_APPROVE_ENABLED` | `toolAutoApproveEnabled` | `AI4IA_TOOL_AUTO_APPROVE_ENABLED`; availability read from the API | Default `false` in code, Bicep, and the profile. Allows explicit user consent; does not itself approve calls. Requires Entra auth and Cosmos outside local, preserves execution authorization and receipts, and creates no new Azure resources. |
| Application group policy | `AI4IA_GROUP_POLICY_ENABLED` | `groupPolicyEnabled` | `AI4IA_GROUP_POLICY_ENABLED` | Default `false`. Applies operator mappings to already-validated Entra role/group claims. Numeric restrictions remain per-user soft limits, not a pooled quota or Azure bill cap. |
| Operator policy mapping | `AI4IA_GROUP_POLICY_JSON` | `groupPolicyJsonBase64` (decoded to `groupPolicyJson`) | `AI4IA_GROUP_POLICY_JSON` | Empty/unconfigured by default; at most 64 KiB. Version-1 strict JSON with domain defaults, exact claim mappings, optional spend limits, and a default-empty mapped-admin ceiling. Execution-actor markers may opt into restriction-only model categories and soft limits without changing ordinary defaults; see [group policy](runbooks/feature-enablement.md#group-policy-and-reviewed-publishing). No credentials or directory lookups. Set the raw JSON; `main.parameters.json` reads its derived `AI4IA_GROUP_POLICY_JSON_B64` transport, and the API still receives the raw value (see [JSON-valued variables](#json-valued-variables)). |
| Reviewed asset publishing | `AI4IA_ASSET_PUBLISHING_ENABLED` | `assetPublishingEnabled` | `AI4IA_ASSET_PUBLISHING_ENABLED`; availability read from the API | Default `false`. Requires group policy, Entra, one tenant, and Cosmos outside local. Uses existing owner partitions; no migration, container, role assignment or publication is created by enabling the source gate. |
| Resumable conversation deletion | `AI4IA_SESSION_DELETION_ENABLED`, `AI4IA_SESSION_DELETION_ROLLOUT_ID` | `sessionDeletionEnabled`, `sessionDeletionRolloutId` | Same API env names; status read from the API | Defaults `false` and empty. New conversations only; no automatic enrollment or background cleanup. Outside local requires Entra, Cosmos, an approved durable cutover/recovery record, single-write-region semantics and compatible no-TTL partitions. A flag/id is not proof that old workers drained. See the [deletion runbook](runbooks/conversation-deletion.md) before activation. |
| Official MCP plane (APIM-fronted) | `AI4IA_ENABLE_OFFICIAL_MCP` | `enableOfficialMcp` | `AI4IA_OFFICIAL_MCP_ENABLED`, `AI4IA_OFFICIAL_MCP_GATEWAY_URL`, `AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY` (secret) | Profile default `true`. Requires the MCP-only product/subscription on shared APIM plus at least one `infra/mcp-servers.json` entry; enabled-without-gateway config fails closed at startup. |
| Foundry toolbox (bridge) | `AI4IA_ENABLE_FOUNDRY_TOOLBOX` | `enableFoundryToolbox` (+ `enableOfficialMcp`) | consumed via the official MCP plane; `AZURE_FOUNDRY_PROJECT_ENDPOINT` output feeds `scripts/provision-foundry-toolbox.py` | Profile default `true`, but the toolbox asset itself is provisioned separately. The flag grants project-scoped Foundry User to the MCP APIM identity and deployment principal. See [`foundry-toolbox.md`](foundry-toolbox.md). |
| Private tool catalog (API Center) | `AI4IA_ENABLE_PRIVATE_TOOL_CATALOG`, `AI4IA_API_CENTER_LOCATION` | `enablePrivateToolCatalog`, `apiCenterLocation` | IaC creates MCP APIs, versions, definitions, an APIM environment, and active deployments | Profile default `true`; requires `enableOfficialMcp`. Every deployment uses the APIM consumer URL, never a raw upstream. Preview. |
| WebIQ search and retrieval | `AI4IA_WEB_SEARCH_ENABLED`, `AI4IA_WEBIQ_API_KEY` (secret), `AI4IA_WEBIQ_BASE_URL` | `webSearchEnabled`, `webIqApiKey`, `webIqBaseUrl` | Same names; `AI4IA_WEBIQ_USE_ENTRA=true` is derived when enabled without a key | Profile default `true`. Eleven tools use fixed WebIQ v3 routes through the official SDK's public auth/transport. Empty base URL uses `https://api.microsoft.ai/v3`. API key or entitled managed identity required; individual endpoints, especially beta autosuggest, may require additional upstream access. No new Azure resources. |
| WebIQ output limits | `AI4IA_WEB_SEARCH_MAX_RESULTS`, `AI4IA_WEB_SEARCH_MAX_CONTENT_CHARS` | `webSearchMaxResults`, `webSearchMaxContentChars` | Same names, emitted only when WebIQ is enabled | Defaults 5 results per collection and 6000 characters per content field; ranges 1-50 and 1-500000, further clamped by provider and shared output limits. Five calls per turn; each complete WebIQ response is bounded to 8192 bytes, including JSON escaping and nonce fences. The additional 100000-character turn ceiling cannot widen those limits. Safe search stays strict; no automatic retries or crawl polling. |
| Memory / semantic recall | `AI4IA_MEMORY_STORE` | `memoryStore` (default `cosmos`) | `AI4IA_MEMORY_STORE` | Use `disabled` for the migration freeze and `cosmos` after verification. Cosmos requires its endpoint/database, `EnableNoSQLVectorSearch`, the `/userId`-partitioned `memories` container, and catalog entries for the embedding and extraction models. |
| Rolling conversation summarization | `AI4IA_AUTO_SUMMARIZATION_ENABLED` | `autoSummarizationEnabled` | `AI4IA_AUTO_SUMMARIZATION_ENABLED` | Profile default `true`. Off sends the full transcript and leaves manual `/summarize` working; on folds the oldest turns into a running summary once the transcript passes the model-derived threshold. |
| Proxy priority reservations | `AI4IA_PROXY_PRIORITIES_ENABLED`, `AI4IA_PROXY_PRIORITY_WORKERS` | `proxyPrioritiesEnabled`, `proxyPriorityWorkers` | `PriorityWorkers`, `PriorityKeys`, `PriorityValues`; API emits `x-S7PPriority` | Worker map must use `priority:count` pairs. Off means no reserved workers and no band header. Band is derived server-side from the authenticated principal (admins -> 1, other users -> 2); an inbound `x-S7PPriority` is never trusted. Queue fairness is per replica. Not Azure paid Priority Processing. |
| Proxy capacity | `AI4IA_PROXY_WORKERS`, `AI4IA_PROXY_MIN_REPLICAS`, `AI4IA_PROXY_MAX_REPLICAS` | `proxyWorkers`, `proxyMinReplicas`, `proxyMaxReplicas` | `Workers` + Container App scale | Minimum replicas cannot be zero on the active model path. More replicas increase capacity but split in-memory fairness state. |
| Proxy App Configuration label | `AI4IA_PROXY_APPCONFIG_LABEL` | `proxyAppConfigLabel` | `AZURE_APP_CONFIG_LABEL`, `AZURE_APPCONFIG_ENDPOINT`, label-aware `Warm:Sentinel`, 30-second refresh | Postprovision reconciles the sentinel with Entra auth through the deployment identity's narrow store-scoped Data Owner role; the proxy remains Data Reader only. The proxy applies only `Warm:Sentinel` and two reviewed request limits from the store, each within a reviewed range (`Request:DefaultTimeout` 180,000 to 1,200,000 ms, `Request:DefaultTTLSecs` 300 to 1,200 s), at startup and on refresh. Every other key, including every `Cold:` key and the circuit-breaker settings, is refused, and its setting comes from the Container App environment. See [the key policy](../proxy/README.md#app-configuration-key-policy). |

### JSON-valued variables

`AI4IA_GROUP_POLICY_JSON` and `AI4IA_CLAUDE_BINDING_JSON` hold JSON.
Set each one to the raw JSON,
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
| Claude binding | `AI4IA_CLAUDE_BINDING_JSON` | `AI4IA_CLAUDE_BINDING_JSON_B64` | `claudeBindingJsonBase64` | The APIM source identity and the gateway's external Claude routes, only while external Claude is staged |

A transport is padded standard base64 of the raw value's UTF-8 bytes. Its
alphabet needs no JSON, dotenv or shell escaping. An unset or empty raw variable
gives an empty transport, which stays an empty string, so the defaults are
unchanged.

- **CI.** Before `azd provision`, `deploy.yml` runs
  `python scripts/derive-json-transport.py --github-env`. It writes both
  transports to `$GITHUB_ENV` without printing their values. The raw variables stay exported, so the
  `fromJSON(...)` login inputs and `check-claude-binding.py` read them unchanged.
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
| Proxy vanity host | `AI4IA_PROXY_CUSTOM_DOMAIN` | `proxyCustomDomain` | Empty value removes the custom domain binding on provision. |
| Existing proxy managed certificate | `AI4IA_PROXY_MANAGED_CERT_NAME` | `proxyManagedCertName` | Empty value derives a cert name and can create/adopt a different cert. |

For an **existing** environment, set all four values before every provision;
omitting them removes the bindings. A **new** environment is necessarily
two-phase: leave all four values empty for the first provision, create the public
DNS records, add each hostname to its Container App, create the managed
certificates, then set the four values and provision again so Bicep adopts and
maintains them. Azure refuses to issue a managed certificate until the hostname
already exists in the Container Apps environment
(`RequireCustomHostnameInEnvironment`). The complete sequence is
[greenfield standup §6.2](runbooks/greenfield-standup.md#62-bind-custom-domains-optional).
Treat skipping either phase as an outage risk, not as a harmless omission.

## Model gateway direction and trust

### Thin gateway consumer (as-built default ON)

`AI4IA_APPS_GATEWAY_ENABLED` (Bicep `appsGatewayEnabled`) defaults to `true` in
`infra/main.parameters.json`, `main.bicep` and `api.bicep`, and the repository
variable is `true`, so a later deploy cannot silently revert. `false` is the
explicit C3 rollback route (`apps-demote`). `true` selects strict thin routing for every
model caller using the packaged gateway-issued
`app/api/src/ai4ia_api/data/apps_gateway.json`. This single switch replaces the
legacy selector in the process, not the stored rollback configuration. An
operator may supply `AI4IA_APPS_GATEWAY_CONFIG_PATH` pointing to an exact,
secretless consumer JSON file with the same schema; missing, malformed,
identity-mismatched or unsupported catalog/operation bindings refuse startup.
The allowlist contains `baseUrl`, `audience`, `scope`, `callerClientId`, `models`
and mandatory per-catalog-ID `modelOperations`. Canonical names are opaque;
never derive a deployment name or infer another operation.

The apps lane supports only nonstreaming JSON chat completions, stateless
Responses (`store:false`), embeddings, Azure OpenAI image generation and MAI
image generation. Browser SSE remains an application delivery facade: one
nonstreaming model response is translated to the existing chunks, including
tool calls, private stateless continuation, usage and incomplete state.
There is no application retry, redirect following or cross-model fallback.
429 retains bounded Retry-After guidance; the gateway's monthly dollar figure
is a soft alert, not an application bill cap.

The selected catalog contains only existing app models with gateway-issued
routes. Image editing, direct images, realtime/Voice Live, photo avatars, Claude
and Code Interpreter model surfaces are disabled in the selected process.
Retained realtime/voice selectors (`AI4IA_REALTIME_PROTOCOL`,
`AI4IA_VOICE_PROVIDER_ALLOWLIST`, `AI4IA_VOICE_DEFAULT_PROVIDER`) are reset to
their off-state defaults in that process so they cannot refuse startup.

Catalog models without a gateway route are open migration requirements, not
retired features. They are listed in machine-readable form, with operation,
request/response shape and acceptance criteria, in
`docs/apps-gateway-requirements.json`. While the switch is on they stay
unavailable; there is no direct or legacy fallback.
FLUX, MAI Thinking, Mistral document OCR, Cohere embeddings, audio, transcription
and TTS have no eligible model route. Saved choices are refused, not aliased.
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

The issued **staging** discovery snapshot at
[`8aff4b00541480419b9c461fb24df46357e2b5f1`](https://github.com/ian-t-adams/planetexpress-gateway/blob/8aff4b00541480419b9c461fb24df46357e2b5f1/infra/catalog/canonical-models.json)
contains 25 opaque names and 29 name/operation pairs, all unqualified.
The union is not a per-app grant. This illustrative AI4IA-only consumer JSON
uses two of those literal names and no provider target/SKU information.
It is **not** an admitted manifest and is never applied from documentation:

```json
{
  "baseUrl": "https://ca-pegw-eus2-s7p-candidate.thankfulbay-dd5d4573.eastus2.azurecontainerapps.io/ai4ia-prod/v1",
  "audience": "api://1fbab12a-6526-44b5-ac43-b8dd54a25256",
  "scope": "api://1fbab12a-6526-44b5-ac43-b8dd54a25256/.default",
  "callerClientId": "39f0bdd7-4df0-4862-858c-fd96208d87cc",
  "models": {
    "gpt-5.4": "gpt-5-4",
    "gpt-6.1-sol": "gpt-6-1-sol"
  }
}
```

Caller reachability and /26 ingress remain unqualified; c2 owns the
ingress/identity switch. The actual complete manifest remains the GitHub secret;
default `legacy` mode and all live variables/secrets remain unchanged.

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
data zone/version claim. Region/data-zone narrowing or restrictive residency
without supported evidence cannot select it; this is not physical serving
metadata. Selected models have unknown local prices rather than inherited
provider/SKU tariffs. Local ledger/receipt and quota machinery still runs;
unknown usage/prices are not zero, and this supplies no gateway accounting
or Azure bill cap. Hard-quota and finite-workflow refusals remain in force.

Unmapped models remain explicitly on the existing path; this is not migration
of all catalog rows. Realtime, Speech Voice Live/avatar, Code Interpreter,
`gpt-audio`, provider-native image/audio/OCR/Decision/Claude and Foundry
management/agent APIs are not thin operations. Embeddings retain the existing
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
prefix: `gateway.pathPrefix` must match `/<dns-label>/v1` (for production,
`/ai4ia-prod/v1`), `gateway.baseUrl` must equal the exact host plus that prefix,
the gateway object carries only `baseUrl`, `allowedHosts` and `pathPrefix`,
and both capability families stay disabled with no models. 2.0/2.1 keep the
`/openai/v1` prefix; the isolated pilot rejects 2.2.0. The API posts to
`{baseUrl}/chat/completions`, `{baseUrl}/responses` or explicitly enabled
`{baseUrl}/embeddings`, so the proxy route must
forward the prefix unchanged (strip-prefix off) to a separate APIM API.

Outside the pilot, ON also requires `AI4IA_SHARED_GATEWAY_DEPLOYMENTS`
(Bicep `sharedGatewayDeployments`), a comma-separated list of exact,
case-sensitive catalog deployment names. Each must resolve to a manifest
model (lowercased `deployment-name` key with the case-preserved target, or one
unique alias), and at API startup to exactly one eligible catalog chat,
Responses, embedding or provider-native route option with that SKU and operation;
otherwise preprovision or startup refuses. Unlisted deployments, stateful
Responses (`store` not `false`, or `previous_response_id`, `background`,
`conversation`), Claude, multipart/binary audio, image edits, video and realtime
stay on the existing proxy by configuration; a
gateway failure never falls back to it. Setting the list while the selector is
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
| `mai_chat` | nonstreaming MAI chat completions, only for a caller whose own scope (or the plain chat turn) is also selected |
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
| `mai_chat` | `/deployments/{deployment}/chat/completions` |
| `speech` | `/deployments/{deployment}/audio/speech` |
| `image_edits` | `/deployments/{deployment}/images/edits` (multipart) |
| `transcription` | `/deployments/{deployment}/audio/transcriptions` (multipart) |

The adapter sends to `{baseUrl}` plus that path with the native deployment
name. It keeps the legacy request body and query string, including the BFL and
Mistral `api-version`. Shared MAI chat sets the body `model` to the native
deployment because the provider requires it; MAI streaming stays legacy.
A streaming MAI tool turn's non-stream fallback (after an error, empty or
unknown-outcome stream, or a pre-dispatch failure) also stays legacy.
`mai_chat` never opts a surface in by itself: summarization, memory planning,
document processing and tool loops also need their own scope, and a shared MAI
dispatch that times out, fails or returns no answer is terminal, never replayed
without tools or on the legacy route. Shared image generation and OCR keep the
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

`scripts/prepare-gateway-cutover.py --stage C2` is an offline request-body
constructor only. Given a healthy latest/ready R0 snapshot, API C2 emits a
Multiple-mode patch that keeps the named R0 at 100%, changes only a new
digest-pinned image in R0's exact API repository and a unique revision suffix,
and requires the shared-gateway selector and pilot isolation flags to be absent
or literal `false`. Web C2 uses `--service web`, requires the exact
`web-<environment>` ACR repository derived from the app name and an independently
verified paired-producer image digest, and changes only the web image and
revision suffix. The helper does not verify producer provenance. Both paths use
the existing writable-template projection: only `revisionSuffix` and the
schema-declared read-only `resources.ephemeralStorage` fields in containers and
init containers are omitted; other differences are preserved or refused. This
defines the offline request shape, not Azure PATCH acceptance.
The revision rows must be collected with the fresh, complete, terminal-page ARM
revisions reader. Use the rows from
`preview-api-private.py::private_revision_rows`, which uses
`check-api-private-network.py::revision_continuation` to rebuild only the exact
`2024-10-02-preview` / `pageSize=20` scoped request and opaque `skipToken`;
collection is bounded to 31 pages, 639 rows, and 120 seconds. The helper checks
row shape, duplicate/candidate names, and a timezone-aware caller-supplied
timestamp within its 120-second window. It cannot authenticate that the rows
came from the collector or prove pagination completeness or freshness. It does
not accept a caller-authored `complete=true` claim or follow `nextLink` values.
C3 accepts only the separately classified manifest digest and C2's R1-OFF
baseline; it adds the selector, a hash-bound reviewed `--deployments` list and the
manifest literal, then runs the API shared-gateway validators. Schema validation
alone is not classification. No C1/C2/C3 apply consumer
exists, so helper output is not sent to Azure. Any future approved apply path
must re-read with the existing collector, independently bind any approved
manifest contract, and rebind the exact app/revision snapshot immediately before
dispatch. The helper performs no Azure read or write, and its offline merge
patch does not prove Azure acceptance, atomicity, current state at send time, or
traffic behavior. It is not approval to use a production app or a replacement
for the separately reviewed deployment/freeze gates.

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
exception is limited to the isolated pilot; ordinary deployments still require
their validated SimpleL7Proxy `/openai` URL and authentication.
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

Normal HTTP/SSE traffic uses
`AI4IA_MODEL_GATEWAY_URL=https://<proxy>/openai`. The proxy's normal backend is
`https://<apim>/openai`; APIM terminates at Foundry endpoints generated from
`infra/models.json`. Ordered, size-bounded policy fragments initialize the
catalog and routing setup; they rewrite region-specific deployment names and
reject unknown deployments rather than falling back.

Separately approved versioned staging adds a second exact, non-stripping proxy
Host entry for `/ai4ia-attempts-v1`, on the **same APIM origin** with a distinct
API-scoped subscription secret. It never changes `AI4IA_MODEL_GATEWAY_URL` or
the normal Host1 key. A trusted, verified bounded selection constructs the fixed
versioned path before owner admission; it cannot fall back on an error. Staging
alone leaves availability `None` because no shipping verifier exists.

Claude uses the same proxy ingress and API-scoped model APIM subscription, never
direct FastAPI/provider egress. The API adapts text and governed function tools to
Anthropic Messages. For the catalog's `external-claude` rows only, APIM gets a
source UAMI assertion for `api://AzureADTokenExchange`, exchanges it at the fixed
configured target-tenant token endpoint for `https://ai.azure.com/.default`, and
forwards only that target token to the bound account's `/anthropic/v1/messages`.
APIM owns `anthropic-version: 2023-06-01`. Ordinary routes keep their system
identity, audiences and retry behavior. Disabled or invalid Claude authentication
cannot select an ordinary backend. Catalog presence is not deployed availability;
FastAPI advertisement and APIM dispatch remain independently default-off.

The alternative upstream-gateway mode adds one hop:
**FastAPI -> SimpleL7Proxy -> existing APIM -> upstream APIM -> Foundry**.
The source APIM stamps only its dedicated upstream `x-api-key`; the upstream
APIM uses its own managed identity to the keyless Foundry account. No target-tenant
app registration or personal token is needed for this mode. The upstream API is
independently operated; this repository does not silently take over its resources,
roles, Desktop configuration or broader model inventory.

In production, `AI4IA_MODEL_GATEWAY_ALLOWED_HOSTS` is the server-owned,
comma-separated allowlist of exact SimpleL7Proxy ingress hostnames. IaC derives
the Container Apps FQDN and adds the configured proxy custom domain; startup
rejects any model gateway host outside that set, even when it otherwise has a
valid HTTPS `/openai` shape and the proxy-only `S7P-KEY` header.

Per-model `reasoning_effort` is also catalog-driven. The API only exposes and
forwards values listed in `infra/models.json` `reasoningEffort`. Models whose
catalog `api` is `responses` keep the same governed tool loop: FastAPI flattens
function schemas, sends `function_call_output` continuation items with
`store=false`, and requests encrypted reasoning only for the in-memory stateless
continuation. The route remains SimpleL7Proxy → model APIM → Foundry; Responses
does not create a direct provider path. APIM treats unsupported-value 400s as
permanent provider errors instead of requeueing or parking healthy backends.

The generated API policy is a sub-16 KB wrapper over bounded endpoint and
priority-section fragments. APIM block expressions misparse contiguous `://`
inside string literals, so generated `@{ ... }` expressions split URL slash
tokens.

`infra/policies/simplel7proxy-rollback-policy.xml` preserves the current minimal
live API policy as an explicit operator rollback target. Bicep never deploys it
automatically.

Voice Live uses `AI4IA_REALTIME_BASE_URL=https://<shared-active-apim>/openai` and
the separate secret `AI4IA_REALTIME_GATEWAY_API_KEY` from the FastAPI relay. The
shared active API is a WebSocket API and its subscription is scoped only to
`/openai/realtime`, so it cannot bypass the proxy for normal model calls. FastAPI
uses `AI4IA_MODEL_GATEWAY_URL=https://<proxy>/openai` with a distinct opaque
proxy-ingress key that belongs to an APIM product with no APIs; it cannot invoke
the model API. The shared active model subscription is held only by SimpleL7Proxy.
Caller `Authorization`, APIM key, and internal app/user headers are stripped at
the proxy; APIM derives correlation from the proxy-owned request ID and uses
managed identity for Foundry. Voice Live fails startup if its URL/key are empty,
not distinct, or do not describe an HTTPS/WSS `/openai` gateway endpoint.

Code Interpreter uses another independently scoped pair:
`AI4IA_CODE_INTERPRETER_BASE_URL=https://<shared-active-apim>/code-interpreter`
and `AI4IA_CODE_INTERPRETER_API_KEY`. The APIM API accepts only
`/openai/v1/responses`, file upload, and file delete; the Responses operation
requires the configured model, `store=false`, and exactly one
`code_interpreter` tool. Startup refuses a direct Foundry hostname, a non-APIM
path, bearer auth, a missing key, or a key reused by another gateway plane.

Custom photo avatars (default off) add no FastAPI credential. FastAPI calls
`https://<proxy>/ai4ia-photo-avatars-v1/...` with its existing proxy-ingress key.
A dedicated, flag-gated proxy host (`Host-photoavatars`: exact non-stripping path,
`retryafter=false`, its own API-scoped `Ocp-Apim-Subscription-Key`) is the only
candidate for that path, so the catch-all model host is never tried. It is a named
host because the proxy stops reading numbered `HostN` entries at the first gap,
and `Host2` is itself conditional. The generated `photo-avatars.xml` policy admits
six exact operations: the features read, the avatar project read and create, and
the avatar create, read and delete. It accepts only AI4IA-issued avatar ids, an
empty caller query and, for create, a bounded JSON object of catalog-enumerated
properties. APIM owns the provider paths, the api-version and the project body.
It authenticates with its system identity for `https://cognitiveservices.azure.com`
and forwards once, with no retry. The only direct fetch is the one-time copy of
the provider-issued preview link into AI4IA Blob, described in
[photo-avatars.md](photo-avatars.md).

The APIM plane is the shared `apim-mcp-*` Basic v2 service (capacity 1), and it is
now the only APIM service in the environment; the prior Consumption APIM and all of
its children have been deleted.

### Staged GA Realtime protocol

GA is implemented alongside preview, not enabled by this source change.
`AI4IA_REALTIME_GA_ENABLED=false` and `AI4IA_REALTIME_PROTOCOL=preview` remain
the template, deployment-profile and API defaults. Staging with the first flag
does not change the second. Browsers cannot select the upstream protocol through
a URL query or session payload.

The GA route stays `FastAPI -> shared active APIM -> Foundry`. Its IaC-derived
base is `AI4IA_REALTIME_GA_BASE_URL=https://<shared-active-apim>/openai/v1`.
`AI4IA_REALTIME_GA_GATEWAY_API_KEY` is a separate API-scoped secret, passed only
between secure Bicep module outputs/parameters and a Container App secret.
Startup requires the same APIM host as the retained preview base, a clean
HTTPS/WSS `/openai/v1` path, and a key distinct from preview, Speech, proxy
ingress, MCP and Code Interpreter. No new APIM, Foundry resource, model deployment
or role assignment is part of this staging surface.

APIM creates one immutable `onHandshake` operation per WebSocket API, so the
second path is a **separate WebSocket API**, `openai-realtime-ga`, with its own
subscription, not an extra HTTP operation or a widened preview subscription.
All its resources are gated by `realtimeGaEnabled`.
[APIM's WebSocket contract](https://learn.microsoft.com/azure/api-management/websocket-api#onhandshake-operation)
also limits which policies can run during that handshake.

The relay adapter preserves the existing application/browser wire contract:

| Application contract | GA provider contract |
| --- | --- |
| Catalog-selected handshake target | `/openai/v1/realtime?model=<deployment>`; no `api-version` or `OpenAI-Beta` |
| Flat session audio controls | `session.type=realtime`, server-owned `session.model`, nested `audio.input` / `audio.output` |
| PCM16, 24 kHz | `{"type":"audio/pcm","rate":24000}` |
| `modalities=["text","audio"]` | `output_modalities=["audio"]` (includes transcript) |
| `max_response_output_tokens` in session | `max_output_tokens` |
| Assistant seed `text` / `audio` content | `output_text` / `output_audio` |
| `response.text`, `response.audio`, `response.audio_transcript` delta/done events | Corresponding `response.output_*` events, normalized before browser delivery |
| `conversation.item.created` | GA `conversation.item.added`; new `item.done` remains distinct, not a duplicate creation |

Response-specific audio controls and assistant input/output items are translated
as well. Tool schemas, persona instructions and per-response overrides stay
server-governed; native MCP tools or hosted prompts cannot bypass that contract.
The same authorization runs when a function call executes, including rejecting
registered tools not offered in this session. Audio data, call/cancellation IDs,
usage, errors and unrelated events are not recursively rewritten.

GA has no temperature parameter. The relay omits saved preview temperature,
and `/api/voice/live/config` advertises only the safe `openaiRealtimeProtocol`
selection so the UI disables that control with an explanation. The saved
preference is retained for preview rollback. Speech temperature still reaches
the realtime and GPT-4.1 managed models; the GPT-5.x Speech models have no
sampling (catalog `samplingSupported: false`), so the relay omits it there too and
sends only the catalog's server-owned `reasoningEffort`.
There is no automatic retry, protocol downgrade or replay after a failed
handshake, provider error or possibly accepted frame.

Catalog `runtimeEnabled=false` retains a desired deployment for inventory and
quota reconciliation but removes it from new runtime selection and serving.
`requiredRealtimeProtocol=ga` restricts a model to the server-selected GA surface;
it never enables the GA flag or changes the selector. Both fields are enforced by
the API, generated gateway routes and voice model picker. Realtime 2 is
runtime-disabled ahead of its authoritative subscription inference deprecation
`2026-10-31T00:00:00Z`: its unchanged `2026-05-06` deployment stays in desired
inventory with no preview, GA or HTTP route until phase-2 removal. From
October 24, the existing retirement policy blocks new/changed unsafe targets;
exact reconciles only warn, so do not re-enable it. There is no automatic date
cutoff. The September 23 subscription evidence offers
only RT2 `2026-05-06`; its verified successor is the distinct `gpt-realtime-2.1`.
Realtime 1.5, 2.1 and 2.1-mini are GA-only, each eastus2 GlobalStandard baseline
10 without maximum/pool assumptions, not new defaults. Speech Voice Live's
same-named managed models are Microsoft-hosted and never use these deployments.
The two 2.1 entries pin `2026-07-07`; this does not upgrade or alias RT2.
Unavailable saved choices require an explicit replacement and never rewrite
stored conversations. See the
[two-phase model/TTS migration and speech canary](runbooks/feature-enablement.md#ga-voice-model-migration)
for separate model/capacity, cutover, rollback and exact-resource cleanup approval.

Contract sources are the
[Microsoft GA migration guide](https://learn.microsoft.com/azure/foundry/openai/how-to/realtime-audio-preview-api-migration-guide),
the [GA WebSocket examples](https://learn.microsoft.com/azure/foundry/openai/how-to/realtime-audio-websockets),
and [the referenced OpenAI generated schema snapshot](https://github.com/openai/openai-python/tree/41f0a2317759e8796ccfbde75536bd42e4aca7a2/src/openai/types/realtime).
The shared offline fixture in `app/web/test-fixtures/realtime_protocol.json`
is synthetic, not a live success record. Microsoft marks preview deprecated
since April 30, 2026; retaining it here is a bounded staging/rollback choice, not
a claim that it remains supported indefinitely. See the
[activation and rollback prerequisites](runbooks/feature-enablement.md#staged-ga-realtime)
before changing any environment.

### Speech Voice Live (second voice provider)

`speech_voice_live` is an additive, default-off second realtime provider selected
per connection by the browser's `provider` value (`azure_openai` remains the
server-authoritative default). It routes
`Browser -> FastAPI /api/voice/live -> separate shared Basic v2 APIM WebSocket API
-> Foundry`, never through SimpleL7Proxy, and never directly from the browser.

- `AI4IA_SPEECH_VOICE_LIVE_ENABLED` (`speechVoiceLiveEnabled` in Bicep, default
  `false`) is the master gate. It requires `AI4IA_REALTIME_ENABLED=true` and
  `speech_voice_live` present in `AI4IA_VOICE_PROVIDER_ALLOWLIST`. When `false`,
  the deployment emits no Speech URL/key into the API or web app and fresh
  deployments do not create the conditional Speech APIM children or
  Speech-specific Foundry User role assignment.
- `AI4IA_SPEECH_VOICE_LIVE_BASE_URL` must be an HTTPS/WSS APIM URL ending in
  `/speech/voice-live` (never a `services.ai.azure.com` or
  `cognitiveservices.azure.com` host), and `AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY`
  must be a secret distinct from both `AI4IA_REALTIME_GATEWAY_API_KEY` and
  `AI4IA_MODEL_GATEWAY_API_KEY`. Startup fails closed if either is missing,
  malformed, or reused.
- The account, region, and API version remain fixed: the initial existing
  `eastus2` AIServices account at stable `2026-04-10` — the same account already
  used as a Foundry model backend, not a new resource. The managed-model selector
  accepts only the catalog entries documented in the
  [region matrix](region-capability-matrix.md#speech-voice-live-managed-model-catalog).
  Native-audio models default to `gpt-4o-transcribe`; GPT text response models use
  the Azure Speech chain and default to `azure-speech` transcription. The newer
  native-audio models' pairing is not yet confirmed by Microsoft's reference; the
  region matrix records that gap. A user may
  choose the catalog's `mai-transcribe-2` (MAI Transcribe 2, public preview, pinned
  rather than the floating `mai-transcribe` alias) instead. The relay accepts only
  catalog options listed for the session's managed-model profile, and an upstream
  refusal reaches the browser as an error, never a switch to another model.
  Voice/locale/VAD/noise/echo capabilities come from the generated voice provider
  catalog (`infra/voice-providers.json`); only curated en-US `azure-standard`
  built-in voices are offered: GA Dragon HD (also listed in `voices.hdOptions`),
  multilingual and classic neural voices, plus the public-preview MAI-Voice-2.1 and
  MAI-Voice-2.1-Flash voices that `voices.previewOptions` marks. No custom
  endpoint, lexicon, or personal voice value is ever accepted. The catalog's
  `speakingRate` (0.5 to 1.5) and `hdVoiceTemperature` (0 to 1) bound the only
  other voice fields a user may set. The relay clamps a numeric rate and sends it
  as a decimal string, sends a voice temperature only with an `hdOptions` voice,
  and sends neither when unset. `GET /api/voice/live/config` advertises both. No
  setting gates the preview options or these fields; they ship with the catalog.
- One opt-in session type leaves that pinned version. A photo avatar session
  whose owner chooses **Keep listening with precise echo cancellation (preview)**
  asks the relay for Live-Reference AEC with `echoRef=client`. Only then does the
  relay connect at the catalog's `capabilities.echoCancellation.clientReference`
  version (`2026-07-15`) with `features=client_ec_reference:true`. The generated
  Speech APIM policy passes only that exact pair and refuses any other
  `features` value. This is reviewed catalog data, not a setting: no deployment
  variable turns it on or off, and every other session stays on `2026-04-10`.
- The shared active APIM's system-assigned managed identity authenticates to that
  account using a managed-identity audience set by the **deployment-only** Bicep
  parameter `speechVoiceLiveManagedIdentityAudience` (default `https://ai.azure.com`,
  matching the `azure-ai-voicelive` SDK default) — this is not an app runtime
  setting and the browser cannot influence it. The selected account accepted this
  audience during the authenticated Speech canary; do not change the
  default without repeating that validation.
- APIM grants that identity **Cognitive Services User** and **Foundry User**
  (formerly Azure AI User) roles scoped only to the one selected AIServices
  account, on top of (not instead of) the roles it already holds on every Foundry
  backend.
- The Speech Voice Live APIM subscription (`ai4ia-api-speech-voice-live`) is scoped
  only to the `/speech/voice-live/realtime` WebSocket API; it cannot invoke
  `/openai/realtime`, the normal model API, the MCP plane, or the proxy ingress
  product, and none of those keys can invoke it.
- ARM Incremental mode does not remove Speech resources created by an earlier
  deployment when the flag is later set to `false`. A retained Speech API remains
  subscription-key protected, and no Speech subscription key is wired into the
  running API, but its APIM inventory and account-scoped role assignment remain
  dormant privilege until a separately approved targeted teardown removes them.
  No automatic teardown occurs.
- Usage records add a `provider` field (default `azure_openai`, back-compatible
  with existing records) and a nullable `deployment`; Speech Voice Live turns are
  metered against a truthful `managed_voice_live` target rather than inventing a
  deployment name. When Voice Live usage is not present on a response, the turn is
  persisted as `usageKnown=false`, `billable=false` — never a fabricated zero cost.

Browser preferences now use `ai4ia.voiceLive.prefs.v3`. A valid v2 value is
normalized and copied forward once; the new Speech managed-model preference
defaults to `gpt-realtime`. Azure OpenAI's deployment choice and Speech's managed
model/settings are separate fields. Inline changes are applied only when the next
Voice Live connection opens.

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

Normal scheduled monitoring uses
[anonymous uptime checks](runbooks/deployment.md#anonymous-uptime-monitoring),
without model calls, monitoring identities or leases. The former scheduled
authenticated model monitor was removed. The operator diagnostic below keeps
its existing preview and Speech behavior and does not by itself prove GA
selection or repeatable cleanup.

`scripts/voice-live-canary.py` is an operator-only diagnostic, not an API endpoint.
It requires the FastAPI app's exact secure `wss://.../api/voice/live` URL, an
allowed HTTPS Origin, provider, model, and an Entra API token read from a named
environment variable (default `AI4IA_VOICE_CANARY_TOKEN`). It sends the same
default `session.update` and bounded synthetic history frame shapes as the browser,
then succeeds only on `session.created` followed by `session.updated`:

```powershell
$apiUrl = azd env get-value AZURE_API_URL
$voiceUrl = ($apiUrl -replace '^https://', 'wss://').TrimEnd('/') + '/api/voice/live'

python scripts/voice-live-canary.py `
  --url $voiceUrl `
  --origin https://<web-origin> `
  --provider speech_voice_live `
  --model gpt-realtime `
  --token-env AI4IA_VOICE_CANARY_TOKEN
```

Populate the environment variable through the approved operator sign-in flow;
never put the token on the command line. `--region` is Azure OpenAI-only.
`--agent` and `--tools` are explicit governed opt-ins and default off. A direct
bare APIM handshake tests infrastructure only; it does not prove app auth, Origin,
entitlement, catalog resolution, normalization, or relay behavior. `AZURE_API_URL`
must resolve to the direct FastAPI Container App origin. Never point this canary
at the web/Next.js hostname: that HTTP proxy does not support WebSockets. The web
origin is still required as `--origin`.

> **Verify current enablement by reading the deployed Container App environment.**
> Do not infer Voice Live or Speech Voice Live posture from repository variables
> alone: the template default for Speech Voice Live is off, and per-environment
> overrides take precedence. The `default` in the table above reflects the template
> default only.

To serve both voice providers, set `AI4IA_SPEECH_VOICE_LIVE_ENABLED=true` and
`AI4IA_VOICE_PROVIDER_ALLOWLIST=azure_openai,speech_voice_live`, and confirm the
shared APIM carries the Speech API. `azure_openai` remains the default provider;
the allowlist widens what a user may select, it does not change the default.
Prove the result rather than assuming it — an authenticated direct-FastAPI canary
must return `outcome=success` for both `speech_voice_live/gpt-realtime` and
`azure_openai/gpt-realtime` before you rely on either. None of this changes the
template-default table above.

The relay's `voice_live_completion` record carries `correlationId`, provider,
model/usage target, outcome, bounded protocol error and close metadata, source
event, directional frame counts/event types, allowlisted per-direction flow-event
counts, a `response.done` outcome histogram limited to documented status/reason
values, and the voice delivery guidance version. It deliberately excludes tokens,
keys, raw frames, audio, transcripts, prompts/history, and tool arguments/results.

APIM owns bounded immediate backend attempts. When all compatible regions are
throttled it returns `429`, `S7PREQUEUE: true`, and `retry-after-ms`.
SimpleL7Proxy makes one attempt per dispatch against its single catch-all host
(`SinglePass`, with `MaxAttempts=1` bounding `MultiPass`) and owns delayed
requeue, avoiding retry multiplication.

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
commit. Its receipt is evidence only: it is not consumed by a deployment path,
does not prove runtime compatibility, and does not stage revisions or traffic.
It uses the existing deploy job's Azure/registry identity and adds no narrower
Azure role or permission. Both private producer gates must be disabled during a
release freeze.

| Variable | Default | Contract |
| --- | --- | --- |
| `AI4IA_API_NETWORK_PHASE` | `legacy` | `candidate` is readiness/options-only; `activate` requires drained legacy workers; `private` switches web/voice only after activated acceptance. No implicit return to legacy once the new API exists. |
| `AI4IA_API_PRIVATE_VNET_PREFIX` | Empty | Explicit reviewed standalone RFC1918 /24 or /25. AI4IA does not manage shared-gateway peerings or DNS; see the [connectivity ownership boundary](runbooks/deployment.md#shared-gateway-connectivity-ownership). |
| `AI4IA_API_PRIVATE_SUBNET_PREFIX` | Empty | Contained /26, delegated to Microsoft.App/environments. |
| `AI4IA_COSMOS_PRIVATE_ENDPOINT_SUBNET_PREFIX` | Empty | Contained, disjoint /27 for the single Cosmos Sql endpoint. |
| `AI4IA_API_PRIVATE_INITIAL_IMAGE` | Inert quickstart placeholder | Legacy root/preflight transport only. Scoped candidate creation instead requires the verified build-once producer receipt; no functional placeholder. Never hand-author a promotion image. |
| `AI4IA_PRIVATE_WEB_IMAGE` / `AI4IA_PRIVATE_PROXY_IMAGE` | Inert quickstart placeholder | Preflight-derived existing serving digests prevent infrastructure reconciliation replacing web/proxy code. |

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
identity boundary. The proxy explicitly disables those runtime paths; its
authentication, header stripping, App Insights, reviewed App Configuration
limits and synchronous priority reservations remain.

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

`AI4IA_MODEL_GATEWAY_URL` remains the SimpleL7Proxy `/openai` URL. Its API key is an opaque proxy-ingress key from an APIM product with no APIs, carried in `AI4IA_MODEL_GATEWAY_API_KEY_HEADER` (`S7P-KEY` in the deployed stack), so FastAPI cannot invoke the model API directly. SimpleL7Proxy strips that inbound header and alone injects its separate `Ocp-Apim-Subscription-Key` for the shared model API. Voice Live uses `AI4IA_REALTIME_BASE_URL=https://<shared-active-apim>/openai` and a third core credential, `AI4IA_REALTIME_GATEWAY_API_KEY`, scoped only to `/openai/realtime`. Voice Live startup fails when the URL/key are missing, equal to the proxy ingress key, or do not name an HTTPS/WSS `/openai` endpoint. Speech Voice Live adds an optional fourth, independently scoped pair — `AI4IA_SPEECH_VOICE_LIVE_BASE_URL` (`/speech/voice-live`) and `AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY` — with fail-closed distinctness checks against the FastAPI-held proxy-ingress and realtime keys; the model-APIM key remains held only by SimpleL7Proxy.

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
