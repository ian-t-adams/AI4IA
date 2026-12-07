// AI4IA root deployment (subscription scope). Creates the resource group and
// wires all application, data, gateway, observability, and feature modules.
targetScope = 'subscription'

import { selectedCapacity, verificationCapacity } from './capacity.bicep'
import { deploymentTarget, deploymentProvisioningEnabled, deploymentRuntimeEnabled, deploymentRouting, deploymentNameBase } from './model-targets.bicep'

@minLength(3)
@maxLength(20)
@description('Workload token used in resource names.')
param workload string = 'ai4ia'

@minLength(3)
@maxLength(20)
@description('Lowercase azd environment name (for example ai4ia-dev). Use only letters, digits, and internal hyphens; the preprovision validator enforces this before Azure receives resource names.')
param environmentName string

@description('Existing gateway APIM resource group. Legacy name remains the default; gateway adoption must precede use.')
param gatewayResourceGroupName string = 'rg-${workload}-${environmentName}'

@description('Existing gateway APIM name; does not replace the legacy source default.')
param gatewayApimName string = take('apim-mcp-${workload}-${environmentName}-${uniqueString(subscription().id, environmentName)}', 50)

@description('Existing gateway-owned Cognitive Services resource group.')
param foundryResourceGroupName string = 'rg-${workload}-${environmentName}'

@description('Optional region-keyed existing account names. Unspecified regions retain catalog-derived legacy names.')
param foundryAccountNameOverrides object = {}

@description('Primary location for the resource group and shared resources. Must be a catalog region marked primary; scripts/tests/test_bicep_compilation.py keeps this list synchronized with models.json.')
@allowed([
  'eastus2'
  'swedencentral'
])
param location string = 'eastus2'

@description('Model capacity profile. baseline is portable; production requires a complete reviewed catalog policy and explicit capacities with reserved headroom; operator-only maximum uses subscription-specific maxCapacity, falling back to baseline where no maximum was recorded. No profile is selected automatically.')
@allowed([
  'baseline'
  'production'
  'maximum'
])
param modelCapacityProfile string = 'baseline'

@description('Explicit API-only private Cosmos recovery phase. candidate stages a read-only API without moving web traffic; private requires a verified candidate and drained legacy workers before cutover. legacy retains existing names but never reopens Cosmos public access.')
@allowed(['legacy', 'candidate', 'activate', 'private'])
param apiNetworkPhase string = 'legacy'

@description('Reviewed, collision-free standalone RFC1918 address space for the new API-only network.')
param apiPrivateVnetPrefix string = ''
param apiPrivateSubnetPrefix string = ''
param cosmosPrivateEndpointSubnetPrefix string = ''

@description('Run-bound existing candidate digest read by preflight. Preserves staged code during activation/cutover; first candidate provisioning uses only the inert placeholder.')
param apiPrivateInitialImage string = 'mcr.microsoft.com/k8se/quickstart:latest'
param privateWebImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Legal entity name sent to Anthropic in modelProviderData. Supplying it accepts the applicable Marketplace terms. Never use an inferred owner tag or placeholder.')
param claudeOrganizationName string = ''

@maxLength(2)
@description('ISO 3166-1 alpha-2 country code sent to Anthropic in modelProviderData (for example US). Must describe the organization using Claude.')
param claudeCountryCode string = ''

@description('Lowercase Anthropic Marketplace industry value sent in modelProviderData (for example technology). Must describe the organization using Claude.')
param claudeIndustry string = ''

@description('Object/principal id of the OIDC deployment identity. When set, it receives provisioning-only App Configuration Data Owner, Content Understanding Contributor on the primary account, Foundry User on the enabled primary toolbox project, and API Center Data Reader on the enabled private catalog. This is a principalId, never the managed identity clientId.')
param deploymentPrincipalId string = ''

@description('Accountable owner tag value. Override per deployment; do not rely on a personal repo default.')
param owner string = 'ai4ia-operator'

@description('Cost center tag value.')
param costCenter string = 'genai-demo'

@description('Monthly cost budget (billing currency) for the resource group.')
param budgetAmount int = 1500

@description('Emails notified on budget thresholds. Defaults to alertEmail when left empty, so one address drives both the budget and the Monitor action group; set this only to send budget notices somewhere different. Empty AND no alertEmail = tracking only, which means the budget silently notifies nobody.')
param budgetAlertEmails array = []

@description('Budget start date (first of a month, yyyy-MM-dd). Empty = first of the current month at deploy time. Pin this via the AI4IA_BUDGET_START_DATE repo variable to a fixed month so redeploys stay idempotent: Azure rejects changing an existing budget start date, so an unpinned value drifts and the first deploy of each new month fails ("Start date of budgets cannot be updated").')
param budgetStartDate string = ''

@description('Internal fallback: first of the current month. utcNow() is only valid in a parameter default, so it lives here and is used only when budgetStartDate is empty (greenfield budget creation). Do not set this.')
param budgetStartDateCurrentMonth string = utcNow('yyyy-MM-01')

@description('APIM publisher email for the shared active APIM front door. Override per deployment.')
param apimPublisherEmail string = 'ai4ia@example.com'

@description('Opt-in: provision curated "official" MCP backends/APIs/policies/subscription on the shared active Basic v2 APIM (infra/modules/mcpgateway.bicep), so MCP traffic is gated on an APIM subscription key. The param DEFAULT is false (a fresh consumer of this template provisions no MCP APIs); this repo sets it true in main.parameters.json to front the Foundry toolbox. The shared Basic v2 APIM is referenced unconditionally; it carries only the toolbox MCP plane for AI4IA (model inference uses the gateway-owned shared apps lane).')
param enableOfficialMcp bool = false

@description('Opt-in: enable the Foundry Agent Service toolbox bridge. Grants the shared active APIM system-assigned identity the "Foundry User" role on the primary Foundry project so it can mint the AAD bearer the toolbox MCP endpoint requires, and emits AZURE_FOUNDRY_PROJECT_ENDPOINT for the provisioning scripts. Requires enableOfficialMcp=true to have any effect (the toolbox is consumed as an official MCP server fronted by that APIM). Default OFF; no toolbox is created by the deploy itself (provisioning is a documented, opt-in script step).')
param enableFoundryToolbox bool = false

@description('Opt-in: provision an Azure API Center private catalog with one MCP asset and APIM deployment per official MCP server. Requires enableOfficialMcp. Default OFF.')
param enablePrivateToolCatalog bool = false

@description('Region for the API Center (private tool catalog). API Center is only available in a subset of regions (e.g. eastus, westeurope, swedencentral) and NOT in eastus2, so it needs its own region knob independent of the primary `location`. The catalog only inventories URLs, so its region is not latency-sensitive. Override via AI4IA_API_CENTER_LOCATION if eastus is unsuitable.')
param apiCenterLocation string = 'eastus'

@description('Opt-in: deploy a minimal Azure Monitor alerting baseline (action group + metric alerts). Default OFF so existing deployments are byte-for-byte unchanged and no alert can fire without explicit enablement.')
param enableAlerts bool = false

@description('Email address notified by the alerting baseline action group (empty => action group has no receiver). Only used when enableAlerts is true, EXCEPT as the fallback recipient for budget thresholds, which are independent of the metric-alert baseline: a cost overrun is worth an email whether or not the Monitor alerts are on.')
param alertEmail string = ''

@description('Application runtime environment for the api (maps to AI4IA_ENV).')
@allowed([
  'dev'
  'prod'
])
param appEnvironment string = 'dev'

@description('Explicitly expose the API OpenAPI schema and interactive docs. Production defaults to hidden.')
param apiOpenapiEnabled bool = false

@description('Auth provider the api enforces (dev|entra).')
@allowed([
  'dev'
  'entra'
])
param apiAuthProvider string = 'dev'

@description('Permit dev auth outside local (non-prod demos without Entra). Forced false in prod.')
param apiAllowDevAuth bool = false

@description('Entra tenant ID (required when apiAuthProvider == entra).')
param entraTenantId string = ''

@description('Entra audience / API app ID URI (required when apiAuthProvider == entra).')
param entraAudience string = ''

@description('Entra SPA app registration client ID for the web frontend (required to enable browser sign-in).')
param entraWebClientId string = ''

@description('API scope the web SPA requests (empty derives <entraAudience>/.default when an audience is set).')
param entraApiScope string = ''

@description('Select the AI4IA stateless shared-gateway route only with resolved issued configuration for the selected consumer mode and separate canary approval. Default OFF.')
param sharedGatewayEnabled bool = false

@description('Shared gateway consumer behavior. legacy preserves the versioned deployment/SKU contract; thin uses only issued canonical names, endpoint and managed identity. Requires separate activation approval.')
@allowed([
  'legacy'
  'thin'
])
param sharedGatewayConsumerMode string = 'legacy'

@description('Refuse every legacy model route in thin consumer mode. Requires sharedGatewayEnabled and thin; default OFF.')
param sharedGatewayStrict bool = false

@description('Route all supported model calls through the gateway-owned apps lane (as-built default). false is not a rollback: the legacy proxy path is removed and the API refuses to start without a gateway route.')
param appsGatewayEnabled bool = true

@description('Comma-separated exact catalog deployment names opted into the shared gateway outside the pilot. Empty emits no list; non-empty requires sharedGatewayEnabled.')
param sharedGatewayDeployments string = ''

@description('API Container App revision mode. Single (default) preserves current behavior; Multiple is only for a reviewed, pipeline-frozen staged traffic cutover.')
@allowed([
  'Single'
  'Multiple'
])
param apiActiveRevisionsMode string = 'Single'

@description('Exact API revision pinned at 100% traffic in Multiple mode; required with Multiple and empty with Single. Never emits latestRevision.')
param apiTrafficRevisionName string = ''

@description('Enable the default-off text-only chat-pilot UI compatibility path. This does not select or verify the API target.')
param chatPilotUiEnabled bool = false

@description('Exact API hostname allowed for the pilot web proxy; required when the pilot UI is enabled.')
param chatPilotApiAllowedHost string = ''

@secure()
@description('Private, resolved AI4IA activation manifest carried as UTF-8 base64; schema-only or empty values cannot enable the route.')
@maxLength(87384)
param sharedGatewayActivationManifestBase64 string = ''

@description('Enable automatic context summarization (auto-fold) on the API. Default OFF in bicep (no behavior change: the manual /summarize command still works, but the auto-fold path stays dormant and the default chat path is byte-for-byte unchanged). Set TRUE in main.parameters.json to enable it in the live env. No additional infra is required.')
param autoSummarizationEnabled bool = false

@description('Enable the per-user document library and multimodal understanding. Default OFF: the /api/library API refuses (404) and nothing is constructed, so there is no behavior change.')
param documentUnderstandingEnabled bool = false

@description('Content Understanding endpoint base URL. Required when enabling document understanding in a deployed env; the api fails closed at startup otherwise. Empty by default (feature off).')
param cuBaseUrl string = ''

@description('Enable Content Understanding 2026-06-01-preview capabilities such as synchronous Read/Layout. Default OFF; production opts in explicitly in main.parameters.json.')
param cuPreviewEnabled bool = false

@description('Existing remote Content Understanding analyzer whose workflow resolves to agentic.2026-06-01-preview. Empty keeps Agentic absent. Enabling requires preview plus at least 400K TPM on the CU completion deployment.')
param cuAgenticAnalyzerId string = ''

@description('Run multi-step workflows durably on an Azure Durable Task Scheduler instead of synchronously inside the HTTP request, so a run survives a replica restart, deploy, or scale-in. Default OFF: this PROVISIONS A PAID RESOURCE (a DTS scheduler + task hub), so enabling it is a deliberate, approved operator action. When on, callers may opt a single run in with "durable": true and poll GET /api/workflows/runs/{runId}; runs that do not ask for it are byte-for-byte unchanged. Model calls from a durable run still go through the shared apps gateway.')
param enableDurableWorkflows bool = false

@description('Durable Task Scheduler SKU. Consumption is pay-per-use and right for intermittent workflow load; Dedicated buys reserved capacity and predictable latency for sustained load. Only used when enableDurableWorkflows is true.')
@allowed([
  'Consumption'
  'Dedicated'
])
param durableTaskSkuName string = 'Consumption'

@description('Upper bound in seconds on how long a single durable workflow run may take before it is treated as stuck. Only used when enableDurableWorkflows is true.')
param durableWorkflowTimeoutSeconds int = 1800

@description('Enable exact-call resumable workflow approvals on the existing durable host. Default OFF; requires approved protocol-v1 session readiness and does not grant standing consent.')
param workflowApprovalsEnabled bool = false

@description('Enable finite safe-only workflow schedules on the existing durable host. Default OFF; requires workflowApprovalsEnabled and never supplies tool approval or a hard dollar cap.')
param workflowSchedulingEnabled bool = false

@description('Enable the agent-callable generate_image tool. Default OFF. When on, a dedicated image blob storage account is provisioned and any agent may attach generate_image; produced images persist durably and serve through an authenticated endpoint.')
param imageGenerationEnabled bool = false
@description('Enable governed image editing (edit_image tool and the image-edit endpoint) for catalog models that declare imageEditing. Default OFF. Requires imageGenerationEnabled: edits read and store generated-image artifacts in the same durable storage.')
param imageEditingEnabled bool = false

@description('Provision an Azure AI Search service (for indexing/retrieval). Default OFF: nothing is created. When on, the api identity gets data-plane RBAC (Index Data Contributor + Service Contributor) and AI4IA_SEARCH_ENDPOINT is emitted to the api.')
param searchEnabled bool = false

@description('Azure AI Search SKU when searchEnabled. standard (S1) is the production default; basic is the cheaper single-tenant option. An existing service is re-tiered with `az search service update --sku`, not by a provision run — align this value afterwards (see docs/runbooks/deployment.md).')
param searchSku string = 'standard'

@description('Semantic ranker plan for the Search service. "standard" bills per query (~$1/1,000) and has no monthly cap; "free" stops working after 1,000 semantic queries/month and silently degrades retrieval to plain hybrid.')
@allowed([
  'disabled'
  'free'
  'standard'
])
param searchSemanticPlan string = 'standard'

@description('Give each user their own Search index instead of one shared index filtered by user_id. Per-user makes the tier index limit a ceiling on users (15 basic / 50 standard S1 / 200 S2-S3). Switching this strands existing chunks in the previous index until documents are reindexed (POST /api/library/documents/reindex, which re-embeds without re-running the analyzer).')
param searchIndexPerUser bool = true

@description('Region for the Azure AI Search service. Empty => use the primary location. Provided as a separate knob because Search SKU capacity is region-constrained: eastus2 returned InsufficientResourcesAvailable, so Search is placed in a region with capacity (overridable via AI4IA_SEARCH_LOCATION). The service is reached over its global *.search.windows.net endpoint, so a different region from the rest of the stack is fine.')
param searchLocation string = ''

@description('Enable custom tools / bring-your-own MCP servers. Default OFF: the per-user MCP registry is never built and /api/agents/mcp-servers refuses (404), so app behavior is unchanged. When on, the api managed identity is granted Key Vault Secrets Officer (to persist per-user MCP connection secrets) and the flag + vault URI are emitted to the api.')
param customToolsEnabled bool = false

@description('Allow users to explicitly auto-approve enabled tools for one session or workflow run. Default OFF. Consent does not grant tools, scopes, destinations, or budget; execution checks and activity/receipts remain enforced. Uses existing per-user Cosmos state; creates no resources.')
param toolAutoApproveEnabled bool = false

@description('Apply bounded operator role/group policy after existing Entra validation. Default OFF; grants never widen individual/server ceilings.')
param groupPolicyEnabled bool = false

@description('Operator-owned policy JSON (AI4IA_GROUP_POLICY_JSON), carried as its UTF-8 base64 transport because azd substitutes parameter values unescaped. At most the encoding of 64 KiB. No credentials, directory lookups or live assignments; empty is unconfigured.')
@maxLength(87384)
param groupPolicyJsonBase64 string = ''

@description('Enable independently reviewed user-asset publication using existing owner-partitioned Cosmos containers. Default OFF; requires group policy and Entra.')
param assetPublishingEnabled bool = false

@description('Opt in new conversations to resumable deletion. Default OFF; never enrolls existing records or runs background cleanup. Requires an approved single-write-region/no-TTL cutover record at API startup.')
param sessionDeletionEnabled bool = false

@description('ID of the separately approved deletion cutover record in the existing sessions control partition. Empty by default. This template never creates or approves the record.')
param sessionDeletionRolloutId string = ''

@description('Enable WebIQ web/news/video/image search, classic structured answers, finance, places, sports, Sonic, autosuggest and browsing. Default OFF: no client or tools. Uses an API key or entitled managed identity; endpoint-specific access still applies.')
param webSearchEnabled bool = false

@description('Web IQ API key (only used when webSearchEnabled). Supplied externally like adminApiSecret; flows to the api as a Container App secret. Empty falls back to EntraID (managed identity).')
@secure()
param webIqApiKey string = ''

@description('Optional Web IQ base URL override. Emitted to the api only when webSearchEnabled and set; empty uses the SDK default endpoint.')
param webIqBaseUrl string = ''

@description('Maximum WebIQ results per collection. Individual endpoints may have a lower provider limit; the shared call/output budgets also apply.')
@minValue(1)
@maxValue(50)
param webSearchMaxResults int = 5

@description('Maximum characters per WebIQ content field for search and browsing. The complete WebIQ response remains bounded to 8192 bytes including JSON/fences, plus the shared turn budget.')
@minValue(1)
@maxValue(500000)
param webSearchMaxContentChars int = 6000

@description('Comma-separated admin subjects for the entitlement-management API.')
param adminSubjects string = ''

@description('Default-off atomic request-count application admission. Enabling it requires hardQuotaRolloutId; API startup validates the operator-approved rollout record and storage layout.')
param hardQuotaEnabled bool = false

@description('ID of the separately approved hard_quota_rollout_v1 record in the existing usage container control partition. Empty by default. This template never creates or approves the record.')
param hardQuotaRolloutId string = ''

@description('Shared secret for the entitlement-management API under spoofable dev auth. Empty => identity-only admin (fail-closed under dev auth in a deployed env).')
@secure()
param adminApiSecret string = ''

@description('Dev user the web proxy injects as X-Dev-User (dev/demo only; ignored in prod).')
param webDevUser string = 'dev@ai4ia.local'

@description('Custom domain bound to the web app ingress (empty disables the binding).')
param webCustomDomain string = ''

@description('Existing Azure-managed cert name the web app adopts (empty derives a stable name).')
param webManagedCertName string = ''

@description('Memory backend emitted to the API. Use disabled during the migration freeze, then cosmos after verification.')
@allowed([
  'disabled'
  'in_memory'
  'cosmos'
])
param memoryStore string = 'cosmos'

@description('''Disable local (key) auth on the Foundry accounts, so Entra /
managed identity is the only way in. Default TRUE.

This is what makes gateway-only routing an IAM boundary rather than a convention:
with account keys live, anything holding one can reach a Foundry deployment
directly and skip APIM's rate limiting, residency policy, usage metering and
priority routing. See `infra/modules/foundry.bicep` for the evidence gathered
before this was turned on. FastAPI now holds no OpenAI inference role:
Content Understanding retains only its narrow data-plane role.''')
param foundryDisableLocalAuth bool = true

@description('''Enable Key Vault purge protection, which blocks permanent deletion of the
vault and its secrets for the soft-delete retention window. Default false so the
wipe-and-rebuild workflow can purge and recreate the vault under the same name --
keyvault.bicep has recommended true for production since it was written, but the
parameter was never threaded through main.bicep, so no deployment could actually
turn it on. Enabling it is IRREVERSIBLE: Azure offers no way to switch it back off,
and the name stays reserved for the retention period, so a teardown-and-redeploy
of the same environment name will fail until it lapses.''')
param keyVaultPurgeProtection bool = false

var tags = {
  workload: workload
  env: environmentName
  'azd-env-name': environmentName
  costCenter: costCenter
  owner: owner
  managedBy: 'azd-bicep'
}

var resourceGroupName = 'rg-${workload}-${environmentName}'
var effectiveSearchLocation = empty(searchLocation) ? location : searchLocation

// Curated, data-driven model catalog (see infra/models.json + models.schema.json).
var models = loadJsonContent('models.json')
var skuShort = models.naming.skuShort
var catalog = models.catalog
// Evaluate both typed flags even when only provisioning selects resource construction.
var deployableCatalog = filter(catalog, model => deploymentTarget(model) == 'source' && model.format != 'Anthropic' && [deploymentProvisioningEnabled(model), deploymentRuntimeEnabled(model)][0])
// azd substitutes environment values into main.parameters.json without JSON
// escaping, so the JSON-valued settings arrive as UTF-8 base64 transports derived
// from the raw operator variables (scripts/_json_transport.py). Decode them here;
// every consumer still receives the raw JSON string, and empty stays empty.
var groupPolicyJson = empty(groupPolicyJsonBase64) ? '' : base64ToString(groupPolicyJsonBase64)
var sharedGatewayActivationManifest = empty(sharedGatewayActivationManifestBase64)
  ? ''
  : base64ToString(sharedGatewayActivationManifestBase64)

// Naming tokens come from models.json `naming` (the single source of truth also read by
// scripts/gen-model-catalog.py, scripts/validate-catalog.py, and the app runtime). Changing
// them there (plus AZURE_ENV_NAME) is what makes a subscription/tenant move 1:1.
// `foundryToken` names the Foundry accounts/projects (mf-<foundryToken>-<env>-<region>);
// `subscriptionToken` is stamped into every model deployment name.
var foundryToken = models.naming.foundryToken
var subscriptionToken = models.naming.subscriptionToken
var regionList = map(items(models.regions), r => {
  name: r.key
  dataZone: r.value.dataZone
  primary: r.value.primary
})

// Build deployment records once, then use the exact same objects for the model
// modules and for postprovision outputs. This prevents Content Understanding from
// reconstructing deployment names independently of the resources ARM creates.
var modelDeploymentsByRegion = [for r in regionList: flatten(map(deployableCatalog, m => map(filter(m.deployments, d => d.region == r.name), d => {
  deploymentName: '${deploymentNameBase(m)}-${subscriptionToken}-${r.name}-${skuShort[d.sku]}'
  modelName: m.name
  format: m.format
  version: d.version
  sku: d.sku
  capacity: selectedCapacity(d, modelCapacityProfile)
  routing: deploymentRouting(m)
})))]

// Verification includes retained identities, never additional resource construction.
// Unknown optional production capacity must not evaluate the strict selection.
// Constructing both Boolean elements validates both flags without OR short-circuiting.
var modelEvidenceByRegion = [for r in regionList: flatten(map(filter(catalog, m => deploymentTarget(m) == 'source' && m.format != 'Anthropic'), m => map(filter(m.deployments, d => d.region == r.name), d => {
  name: '${deploymentNameBase(m)}-${subscriptionToken}-${r.name}-${skuShort[d.sku]}'
  required: contains([deploymentProvisioningEnabled(m), deploymentRuntimeEnabled(m)], true)
  model: { format: m.format, name: m.name, version: d.version }
  sku: d.sku
  capacity: verificationCapacity(d, modelCapacityProfile, contains([deploymentProvisioningEnabled(m), deploymentRuntimeEnabled(m)], true))
  versionUpgradeOption: 'NoAutoUpgrade'
})))]

var uniqueSuffix = uniqueString(subscription().id, environmentName)

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: resourceGroupName
  location: location
  tags: tags
}

// --- Cross-cutting baselines (single instance, primary region) ---
module identity 'modules/identity.bicep' = {
  name: 'identity'
  scope: rg
  params: {
    location: location
    tags: tags
    environmentName: environmentName
  }
}

module monitoring 'modules/monitoring.bicep' = {
  name: 'monitoring'
  scope: rg
  params: {
    location: location
    tags: tags
    workload: workload
    environmentName: environmentName
  }
}

// All app identities pull images; runtime data-plane access is split below by
// demonstrated need. Never reuse this array for Key Vault or App Configuration.
var allPrincipalIds = map(identity.outputs.identities, x => x.principalId)
// The api identity owns the canonical data store (Cosmos).
var apiIdentity = filter(identity.outputs.identities, x => x.service == 'api')[0]
// The web identity runs the Next.js frontend container (ACR pull only).
var webIdentity = filter(identity.outputs.identities, x => x.service == 'web')[0]
// FastAPI has no direct OpenAI inference grant. Model traffic goes through the
// gateway-owned shared apps lane with the API managed identity.
var nativeFoundryPrincipalIds = []
// Content Understanding is configured only on the primary Foundry account.
// The API needs this role to analyze documents; the deploy identity needs it to
// PATCH the data-plane defaults after ARM provisioning. Keep this separate from
// nativeFoundryPrincipalIds: CU access must never imply OpenAI inference access.
var contentUnderstandingPrincipalIds = concat([
  apiIdentity.principalId
], empty(deploymentPrincipalId) ? [] : [
  deploymentPrincipalId
])
// The api managed identity reads Azure Monitor platform metrics for the admin
// dashboard's resource panels via the batch metrics API (metrics:getBatch), which
// requires Monitoring Reader at SUBSCRIPTION scope — per-resource grants are not
// sufficient. This single read-only assignment replaces the four former
// per-resource Monitoring Reader grants; it is acceptable because Monitoring Reader
// is read-only and this subscription is dedicated to AI4IA. It lives in a
// subscription-scoped module so the assignment name (a guid over the principalId)
// is calculable at deployment start (BCP120 — principalId must cross as a param).
module apiMonitoringReaderSub 'modules/monitoring-reader-sub.bicep' = {
  name: 'apiMonitoringReaderSub'
  params: {
    principalId: apiIdentity.principalId
  }
}

module keyvault 'modules/keyvault.bicep' = {
  name: 'keyvault'
  scope: rg
  params: {
    location: location
    tags: tags
    workload: workload
    environmentName: environmentName
    uniqueSuffix: uniqueSuffix
    // Container App secretRefs are resolved by ARM at deploy time; the web
    // workload does not need Key Vault data-plane access. The API's only
    // runtime vault path is the optional per-user MCP secret store, and Secrets
    // Officer already includes read/write when that feature is enabled.
    keyVaultReaderPrincipalIds: []
    // No runtime identity reads App Configuration.
    appConfigReaderPrincipalIds: []
    // The deployment identity reconciles Warm:Sentinel after ARM completes. Never
    // grant this write role to web or api runtime identities.
    appConfigDataOwnerPrincipalIds: empty(deploymentPrincipalId) ? [] : [deploymentPrincipalId]
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
    enablePurgeProtection: keyVaultPurgeProtection
    // Custom tools / BYO MCP: the api MI writes per-user MCP
    // connection secrets at runtime, which needs Secrets Officer (write), not the
    // read-only Secrets User above. Granted only when the feature is enabled.
    secretsOfficerPrincipalIds: customToolsEnabled ? [apiIdentity.principalId] : []
  }
}

module data 'modules/data.bicep' = {
  name: 'data'
  scope: rg
  params: {
    location: location
    tags: tags
    workload: workload
    environmentName: environmentName
    uniqueSuffix: uniqueSuffix
    apiPrincipalId: apiIdentity.principalId
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
    // Document library blob storage. Gated on the feature flag, so the
    // storage account + container + RBAC are created only when enabled — default OFF.
    deployDocumentStorage: documentUnderstandingEnabled
    // Generated-image blob storage. Dedicated, independent of the
    // library account; gated on the image-generation flag — default OFF.
    deployImageStorage: imageGenerationEnabled
  }
}

// Azure AI Search service (owner-requested, for indexing/retrieval). Always
// declared; resources are gated internally on searchEnabled so nothing is created
// by default. The api identity gets data-plane RBAC when provisioned.
module search 'modules/search.bicep' = {
  name: 'search'
  scope: rg
  params: {
    location: effectiveSearchLocation
    tags: tags
    workload: workload
    uniqueSuffix: uniqueSuffix
    apiPrincipalId: apiIdentity.principalId
    deploySearch: searchEnabled
    sku: searchSku
    semanticSearch: searchSemanticPlan
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
  }
}

module platform 'modules/containerapps.bicep' = {
  name: 'platform'
  scope: rg
  params: {
    location: location
    tags: tags
    workload: workload
    environmentName: environmentName
    uniqueSuffix: uniqueSuffix
    logAnalyticsName: monitoring.outputs.logAnalyticsName
    acrPullPrincipalIds: allPrincipalIds
  }
}

module cost 'modules/cost.bicep' = {
  name: 'cost'
  scope: rg
  params: {
    name: 'budget-${workload}-${environmentName}'
    amount: budgetAmount
    // budgetAlertEmails is not surfaced in main.parameters.json, so before this
    // fallback it was permanently [] and the deployed budget carried an empty
    // notifications map -- a $1500/month guardrail that alerted nobody. Reuse the
    // address already wired for the action group rather than adding a second knob
    // that can drift out of sync with it.
    alertEmails: !empty(budgetAlertEmails) ? budgetAlertEmails : (empty(alertEmail) ? [] : [alertEmail])
    startDate: empty(budgetStartDate) ? budgetStartDateCurrentMonth : budgetStartDate
  }
}

// --- Primary Foundry facts (Content Understanding control plane) ---
// Model inference uses the gateway-owned shared apps lane, not an AI4IA proxy.
var regionNames = map(regionList, r => r.name)
var primaryFoundryIndex = filter(range(0, length(regionList)), i => regionNames[i] == location)[0]

// Content Understanding remains a direct non-model data plane with its own narrow
// role; FastAPI never receives direct Foundry inference RBAC.
var primaryFoundryEndpoint = foundry[primaryFoundryIndex].outputs.endpoint
// Content Understanding consumes these exact deployment records. The plan-time
// validator proves both records exist in every catalog region allowed as primary.
var primaryModelDeployments = modelDeploymentsByRegion[primaryFoundryIndex]
var primaryCuCompletionDeployment = filter(primaryModelDeployments, d => d.modelName == 'gpt-5.2' && d.sku == 'GlobalStandard')[0]
var primaryCuEmbeddingDeployment = filter(primaryModelDeployments, d => d.modelName == 'text-embedding-3-large' && d.sku == 'GlobalStandard')[0]

var effectiveCuBaseUrl = !empty(cuBaseUrl) ? cuBaseUrl : primaryFoundryEndpoint

// `webAppName` is passed to the web module so the name stays in one place.
var webAppName = 'ca-web-${environmentName}'

module apimcore 'modules/apimcore.bicep' = {
  name: 'apimcore'
  scope: resourceGroup(gatewayResourceGroupName)
  params: {
    existingApimName: gatewayApimName
    location: location
    tags: tags
    workload: workload
    environmentName: environmentName
    uniqueSuffix: uniqueSuffix
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
    apimPublisherEmail: apimPublisherEmail
  }
}

// --- Official MCP children on the shared Basic v2 APIM (opt-in) ---
// Curated MCP servers (infra/mcp-servers.json) are fronted by the shared active
// APIM so MCP traffic is gated on an APIM subscription key. Ships with the Foundry toolbox registered;
// provisioned only when enableOfficialMcp is true.
//
// Portability: an entry flagged `foundryToolbox: true` deliberately omits its
// upstreamUrl in the JSON so the catalog is not pinned to one project/tenant. We
// compute it here from the PRIMARY project endpoint
// (`<projectEndpoint>/toolboxes/<name>/mcp`), so `azd up` in a fresh
// subscription/environment targets that environment's own toolbox.
//
// The endpoint is built from the SAME start-computable naming the foundry module
// uses (foundryToken + environmentName + primary region), NOT from foundry's module
// output -- that avoids a cycle, since the foundry module already depends on the MCP
// shared APIM identity for the toolbox role grant.
//
// The account names are computed ONCE here and indexed both by the foundry module
// loop below and by the primary-project endpoint, so the two cannot drift. They
// carry uniqueSuffix because a Foundry account takes a globally unique custom
// subdomain (<account>.services.ai.azure.com, built directly below): without it a
// deploy into a *different* subscription collides with whichever environment
// already holds the unsuffixed name. Project names are NOT suffixed -- a project is
// a child of the account, so it only has to be unique within it.
var foundryAccountNames = [for r in regionList: foundryAccountNameOverrides[?r.name] ?? take('mf-${foundryToken}-${environmentName}-${r.name}-${uniqueSuffix}', 60)]
var foundryProjectNames = [for r in regionList: take('proj-default-${foundryToken}-${environmentName}-${r.name}', 60)]
var primaryFoundryAccountNameComputed = foundryAccountNames[primaryFoundryIndex]
var primaryFoundryProjectNameComputed = foundryProjectNames[primaryFoundryIndex]
var primaryFoundryProjectEndpoint = 'https://${toLower(primaryFoundryAccountNameComputed)}.services.ai.azure.com/api/projects/${primaryFoundryProjectNameComputed}'
var rawMcpServers = loadJsonContent('mcp-servers.json').servers
var officialMcpServers = [
  for s in rawMcpServers: (contains(s, 'foundryToolbox') && bool(s.foundryToolbox))
    ? union(s, { upstreamUrl: '${primaryFoundryProjectEndpoint}/toolboxes/${s.name}/mcp' })
    : s
]
module mcpgateway 'modules/mcpgateway.bicep' = if (enableOfficialMcp) {
  name: 'mcpgateway'
  scope: resourceGroup(gatewayResourceGroupName)
  params: {
    apimName: apimcore.outputs.apimName
    gatewayBaseUrl: apimcore.outputs.gatewayUrl
    servers: officialMcpServers
    mcpProductName: apimcore.outputs.mcpProductName
  }
}

// Foundry-toolbox bridge (opt-in): APIM needs Foundry User to invoke the toolbox;
// the deployment identity needs the same project-scoped role to reconcile the
// canonical toolbox assets. The latter is provisioning-only, never app runtime.
var foundryToolboxApimPrincipal = (enableOfficialMcp && enableFoundryToolbox) ? [apimcore.outputs.principalId] : []
var foundryToolboxDeploymentPrincipal = (enableFoundryToolbox && !empty(deploymentPrincipalId)) ? [deploymentPrincipalId] : []
var foundryToolboxPrincipalIds = union(foundryToolboxApimPrincipal, foundryToolboxDeploymentPrincipal)

// --- Private tool catalog (Azure API Center; opt-in) ---
var apiCenterCatalogReaderPrincipalIds = (enablePrivateToolCatalog && !empty(deploymentPrincipalId)) ? [deploymentPrincipalId] : []

// Inventories the APIM-fronted official MCP servers as a discoverable/governable
// private catalog (and integrates with Foundry private tool catalogs). Default OFF:
// no resources unless explicitly enabled. MCP APIs, versions, environment, and
// APIM-fronted deployments are all repeatable ARM resources in apicenter.bicep.
module apicenter 'modules/apicenter.bicep' = if (enablePrivateToolCatalog && enableOfficialMcp) {
  name: 'apicenter'
  scope: rg
  params: {
    location: apiCenterLocation
    tags: tags
    workload: workload
    environmentName: environmentName
    uniqueSuffix: uniqueSuffix
    servers: officialMcpServers
    gatewayBaseUrl: apimcore.outputs.gatewayUrl
    dataReaderPrincipalIds: apiCenterCatalogReaderPrincipalIds
  }
}

// --- Durable Task Scheduler (durable workflow execution) ---
// Default OFF: this is a PAID resource, so the checked-in deploy provisions no
// scheduler and enabling it is a deliberate, approved operator action. The API
// hosts the orchestrator and activities in-process, so no extra compute here.
module durabletask 'modules/durabletask.bicep' = if (enableDurableWorkflows) {
  name: 'durabletask'
  scope: rg
  params: {
    location: location
    tags: tags
    workload: workload
    environmentName: environmentName
    uniqueSuffix: uniqueSuffix
    skuName: durableTaskSkuName
    // Only the API talks to the scheduler; the web identity gets no
    // grant, so a compromised front end cannot read orchestration payloads.
    dataContributorPrincipalIds: [
      apiIdentity.principalId
    ]
  }
}

// Existing public environment/web remain untouched. This is not an
// in-place VNet attachment; ACA network type is immutable after creation.
module apiPrivateNetwork 'modules/api-private-network.bicep' = if (apiNetworkPhase != 'legacy') {
  name: 'api-private-network'
  scope: rg
  params: {
    location: location
    tags: tags
    workload: workload
    environmentName: environmentName
    logAnalyticsName: monitoring.outputs.logAnalyticsName
    cosmosAccountId: data.outputs.cosmosId
    vnetAddressPrefix: apiPrivateVnetPrefix
    apiSubnetPrefix: apiPrivateSubnetPrefix
    privateEndpointSubnetPrefix: cosmosPrivateEndpointSubnetPrefix
  }
}

var legacyApiUrl = 'https://ca-api-${environmentName}.${platform.outputs.containerEnvDefaultDomain}'
var servingApiUrl = apiNetworkPhase == 'private' || apiNetworkPhase == 'legacy' ? api.outputs.apiUrl : legacyApiUrl

// --- Backend API (FastAPI) Container App ---
module api 'modules/api.bicep' = {
  name: 'api'
  scope: rg
  params: {
    location: location
    tags: tags
    environmentName: environmentName
    containerEnvId: apiNetworkPhase == 'legacy' ? platform.outputs.containerEnvId : apiPrivateNetwork!.outputs.environmentId
    appName: apiNetworkPhase == 'legacy' ? 'ca-api-${environmentName}' : 'ca-api-private-${environmentName}'
    recoveryCandidate: apiNetworkPhase == 'candidate'
    privateCosmosRequired: apiNetworkPhase != 'legacy'
    apiImage: apiNetworkPhase == 'legacy' ? 'mcr.microsoft.com/k8se/quickstart:latest' : apiPrivateInitialImage
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
    apiIdentityResourceId: apiIdentity.resourceId
    apiIdentityClientId: apiIdentity.clientId
    acrLoginServer: platform.outputs.acrLoginServer
    sharedGatewayEnabled: sharedGatewayEnabled
    sharedGatewayConsumerMode: sharedGatewayConsumerMode
    sharedGatewayStrict: sharedGatewayStrict
    appsGatewayEnabled: appsGatewayEnabled
    sharedGatewayDeployments: sharedGatewayDeployments
    sharedGatewayActivationManifest: sharedGatewayActivationManifest
    activeRevisionsMode: apiActiveRevisionsMode
    trafficRevisionName: apiTrafficRevisionName
    cosmosEndpoint: data.outputs.cosmosEndpoint
    cosmosDatabase: data.outputs.cosmosDatabaseName
    // Cosmos is the canonical per-user memory store.
    memoryStore: memoryStore
    appInsightsConnectionString: monitoring.outputs.appInsightsConnectionString
    appEnvironment: appEnvironment
    apiOpenapiEnabled: apiOpenapiEnabled
    authProvider: apiAuthProvider
    // Never allow dev auth in prod regardless of the supplied flag.
    allowDevAuth: appEnvironment == 'prod' ? false : apiAllowDevAuth
    entraTenantId: entraTenantId
    entraAudience: entraAudience
    adminSubjects: adminSubjects
    hardQuotaEnabled: hardQuotaEnabled
    hardQuotaRolloutId: hardQuotaRolloutId
    adminApiSecret: adminApiSecret
    // Auto-summarization (context auto-fold). Default OFF; when on, the api folds
    // older turns into the session's running summary once the transcript exceeds
    // the model-derived threshold. No additional infra is required.
    autoSummarizationEnabled: autoSummarizationEnabled
    // Document library. Default OFF; the /api/library API refuses (404).
    documentUnderstandingEnabled: documentUnderstandingEnabled
    // Document ingest: the blob account/container the data module
    // provisions when enabled, and the Content Understanding endpoint. Emitted to
    // the api env only when the feature is on (and CU only when a base URL is set).
    documentBlobAccountUrl: data.outputs.documentBlobAccountUrl
    documentBlobContainer: data.outputs.documentBlobContainerName
    cuBaseUrl: effectiveCuBaseUrl
    cuPreviewEnabled: cuPreviewEnabled
    cuAgenticAnalyzerId: cuAgenticAnalyzerId
    cuCompletionModel: 'gpt-5.2'
    cuCompletionDeployment: primaryCuCompletionDeployment.deploymentName
    cuEmbeddingModel: 'text-embedding-3-large'
    cuEmbeddingDeployment: primaryCuEmbeddingDeployment.deploymentName
    durableWorkflowsEnabled: enableDurableWorkflows
    // Read the endpoint off the provisioned scheduler rather than rebuilding it
    // from name + region: a hand-built host would keep deploying happily while
    // pointing nowhere if the service's hostname format ever changed.
    durableTaskEndpoint: enableDurableWorkflows ? durabletask!.outputs.endpoint : ''
    durableTaskHubName: enableDurableWorkflows ? durabletask!.outputs.taskHubName : ''
    durableWorkflowTimeoutSeconds: durableWorkflowTimeoutSeconds
    workflowApprovalsEnabled: workflowApprovalsEnabled
    workflowSchedulingEnabled: workflowSchedulingEnabled
    // Explicit creation gates are independent of storage wiring. Enabled
    // deployed media must have durable storage; disabled media cannot fall back
    // to creating process-local artifacts.
    imageGenerationEnabled: imageGenerationEnabled
    imageEditingEnabled: imageEditingEnabled
    imageBlobAccountUrl: data.outputs.imageBlobAccountUrl
    imageBlobContainer: data.outputs.imageBlobContainerName
    // Azure AI Search (for indexing/retrieval). The endpoint is emitted to the api
    // env only when the service is provisioned (searchEnabled); the api reaches it
    // via managed identity (no keys). Empty string when off -> env var not set.
    searchEndpoint: search.outputs.searchEndpoint
    searchIndexPerUser: searchIndexPerUser
    // Admin resource-metric panels: ARM ids of the provisioned resources the api
    // reads Azure Monitor metrics from via the batch metrics API (Monitoring Reader
    // is granted once at subscription scope above, as the batch API requires).
    // Empty when a resource is not deployed -> that panel stays 'unavailable'.
    metricsSearchResourceId: search.outputs.searchId
    metricsSearchLocation: effectiveSearchLocation
    logAnalyticsWorkspaceCustomerId: monitoring.outputs.logAnalyticsCustomerId
    metricsCosmosResourceId: data.outputs.cosmosId
    // Custom tools / BYO MCP. Default OFF. When on, the flag is emitted
    // and durable MCP connection secrets are stored in the shared Key Vault (the
    // api MI holds Secrets Officer on it); only a secret reference lands in Cosmos.
    customToolsEnabled: customToolsEnabled
    customToolsKeyVaultUri: customToolsEnabled ? keyvault.outputs.keyVaultUri : ''
    toolAutoApproveEnabled: toolAutoApproveEnabled
    groupPolicyEnabled: groupPolicyEnabled
    groupPolicyJson: groupPolicyJson
    assetPublishingEnabled: assetPublishingEnabled
    sessionDeletionEnabled: sessionDeletionEnabled
    sessionDeletionRolloutId: sessionDeletionRolloutId
    // Web IQ search tools (default OFF). The key is supplied externally (mirrors
    // adminApiSecret) and only flows to the api as a Container App secret when the
    // feature is on; otherwise nothing is emitted and the path is byte-for-byte inert.
    webSearchEnabled: webSearchEnabled
    webIqApiKey: webIqApiKey
    webIqBaseUrl: webIqBaseUrl
    webSearchMaxResults: webSearchMaxResults
    webSearchMaxContentChars: webSearchMaxContentChars
    // Official MCP plane (default OFF). Wires the shared active APIM's
    // base URL + subscription key into the
    // api so OfficialMcpService can reach curated servers gated on the APIM key.
    // Guarded by the same flag so the conditional module's outputs are only
    // referenced when it is deployed; empty strings keep the api path inert.
    officialMcpEnabled: enableOfficialMcp
    officialMcpGatewayUrl: enableOfficialMcp ? apimcore.outputs.gatewayUrl : ''
    officialMcpSubscriptionKey: enableOfficialMcp ? apimcore.outputs.mcpSubscriptionKey : ''
  }
}

// --- Frontend web (Next.js) Container App ---
module web 'modules/web.bicep' = {
  name: 'web'
  scope: rg
  params: {
    webImage: apiNetworkPhase == 'legacy' ? 'mcr.microsoft.com/k8se/quickstart:latest' : privateWebImage
    location: location
    tags: tags
    containerEnvId: platform.outputs.containerEnvId
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
    webIdentityResourceId: webIdentity.resourceId
    acrLoginServer: platform.outputs.acrLoginServer
    apiBaseUrl: servingApiUrl
    chatPilotUiEnabled: chatPilotUiEnabled
    chatPilotApiAllowedHost: chatPilotApiAllowedHost
    appEnvironment: appEnvironment
    // Dev user only matters while the api runs the dev auth provider.
    devUser: appEnvironment == 'prod' ? '' : webDevUser
    customDomain: webCustomDomain
    managedCertificateName: webManagedCertName
    appName: webAppName
    containerEnvName: platform.outputs.containerEnvName
    // Browser sign-in mirrors the api: only enabled when the api enforces entra
    // and a web client id is supplied. Scope defaults to <audience>/.default.
    authProvider: apiAuthProvider
    entraClientId: entraWebClientId
    entraTenantId: entraTenantId
    entraApiScope: !empty(entraApiScope) ? entraApiScope : (empty(entraAudience) ? '' : '${entraAudience}/.default')
    // Document library: surface the same feature flag that drives the
    // API ingest/retrieval path so the browser shows the library UI only when the
    // feature is on. Default OFF -> no control, no change.
    documentLibraryEnabled: documentUnderstandingEnabled
    // Custom tools / BYO remote-MCP: surface the same feature flag that
    // drives the API's MCP-server CRUD + per-turn execution so the browser shows the
    // custom-tools UI only when the feature is on. Default OFF -> no control, no change.
    customToolsEnabled: customToolsEnabled
  }
}

// --- Optional alerting baseline (opt-in; default OFF) ---
// Action group + metric alerts (api 5xx, Cosmos 429) wired only when enableAlerts is
// true. Gated end-to-end so default deployments are unchanged and a missing email
// never fails a deploy.
module alerts 'modules/alerts.bicep' = if (enableAlerts) {
  name: 'alerts'
  scope: rg
  params: {
    tags: tags
    workload: workload
    environmentName: environmentName
    alertEmail: alertEmail
    apiContainerAppId: apiNetworkPhase == 'private' ? api.outputs.apiAppId : resourceId(rg.name, 'Microsoft.App/containerApps', 'ca-api-${environmentName}')
    cosmosAccountId: data.outputs.cosmosId
  }
}

// --- Foundry accounts + projects per region ---
// Account/project names are environment-scoped so parallel-RG validation and
// multi-env deploys don't collide on the globally-unique Cognitive Services subdomain.
// Deployment (model endpoint) names keep the region/datazone notation via subscriptionToken.
module foundry 'modules/foundry.bicep' = [for (r, i) in regionList: {
  name: 'foundry-${r.name}'
  scope: resourceGroup(foundryResourceGroupName)
  params: {
    location: r.name
    tags: tags
    accountName: foundryAccountNames[i]
    projectName: foundryProjectNames[i]
    dataPlanePrincipalIds: nativeFoundryPrincipalIds
    contentUnderstandingPrincipalIds: (i == primaryFoundryIndex) ? contentUnderstandingPrincipalIds : []
    disableLocalAuth: foundryDisableLocalAuth
    toolboxPrincipalIds: (i == primaryFoundryIndex) ? foundryToolboxPrincipalIds : []
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
  }
}]

// --- Curated model deployments per region (serial within each account) ---
module modelDeployments 'modules/models.bicep' = [for (r, i) in regionList: {
  name: 'models-${r.name}'
  scope: resourceGroup(foundryResourceGroupName)
  params: {
    accountName: foundry[i].outputs.accountName
    raiPolicyName: foundry[i].outputs.raiPolicyName
    claudeOrganizationName: claudeOrganizationName
    claudeCountryCode: claudeCountryCode
    claudeIndustry: claudeIndustry
    deployments: modelDeploymentsByRegion[i]
  }
}]

output AZURE_RESOURCE_GROUP string = rg.name
output AZURE_LOCATION string = location
output AZURE_TAGS object = tags
output AZURE_KEY_VAULT_NAME string = keyvault.outputs.keyVaultName
output AZURE_KEY_VAULT_URI string = keyvault.outputs.keyVaultUri
output AZURE_APP_CONFIG_ENDPOINT string = keyvault.outputs.appConfigEndpoint
output AZURE_COSMOS_ENDPOINT string = data.outputs.cosmosEndpoint
output AZURE_COSMOS_DATABASE string = data.outputs.cosmosDatabaseName
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = platform.outputs.acrLoginServer
output AZURE_CONTAINER_REGISTRY_NAME string = platform.outputs.acrName
output AZURE_CONTAINER_APPS_ENVIRONMENT_NAME string = platform.outputs.containerEnvName
output AZURE_CONTAINER_APPS_ENVIRONMENT_ID string = platform.outputs.containerEnvId
output AZURE_APIM_GATEWAY_URL string = apimcore.outputs.gatewayUrl
output AZURE_APIM_NAME string = apimcore.outputs.apimName
output AZURE_APIM_RESOURCE_ID string = apimcore.outputs.apimId
// Empty unless enableOfficialMcp; subscription key is intentionally NOT output
// (it is wired module->module to the api during the runtime phase).
output AZURE_OFFICIAL_MCP_GATEWAY_URL string = enableOfficialMcp ? apimcore.outputs.gatewayUrl : ''
// Primary Foundry project (Agent Service data-plane) endpoint, emitted only when
// the toolbox bridge is enabled. The provisioning scripts read this to create the
// toolbox; the toolbox MCP URL registered in mcp-servers.json is
// `<this>/toolboxes/<name>/mcp`. Empty otherwise so the default deploy is unchanged.
output AZURE_FOUNDRY_PROJECT_ENDPOINT string = enableFoundryToolbox ? foundry[primaryFoundryIndex].outputs.projectEndpoint : ''
// Private tool catalog (API Center) name, emitted only when both the catalog
// and its official MCP source plane are enabled.
#disable-next-line BCP318
output AZURE_API_CENTER_NAME string = (enablePrivateToolCatalog && enableOfficialMcp) ? apicenter.outputs.apiCenterName : ''
output AZURE_API_URL string = servingApiUrl
output AZURE_API_TARGET_URL string = api.outputs.apiUrl
output AZURE_API_APP_NAME string = api.outputs.apiAppName
output AZURE_API_NETWORK_PHASE string = apiNetworkPhase
output AZURE_SERVING_API_URL string = servingApiUrl
output AZURE_WEB_URL string = web.outputs.webUrl
output AZURE_WEB_APP_NAME string = web.outputs.webAppName
output APPLICATIONINSIGHTS_CONNECTION_STRING string = monitoring.outputs.appInsightsConnectionString
output AZURE_FOUNDRY_ENDPOINTS array = [for (r, i) in regionList: {
  region: r.name
  dataZone: r.dataZone
  endpoint: foundry[i].outputs.endpoint
  accountName: foundry[i].outputs.accountName
}]
// Exact desired deployment names per account for the postprovision hard gate.
// The check compares these records with ARM instead of treating any nonempty
// deployment list as proof that the catalog was fully provisioned.
output AZURE_EXPECTED_MODEL_DEPLOYMENTS array = [for (r, i) in regionList: {
  region: r.name
  accountName: foundry[i].outputs.accountName
  deploymentNames: map(modelDeploymentsByRegion[i], d => d.deploymentName)
  verificationVersion: 1
  accountId: foundry[i].outputs.accountId
  deploymentEvidence: modelEvidenceByRegion[i]
}]
// Explicit primary-region facts for the postprovision CU data-plane PATCH. The
// script consumes these outputs verbatim; it never chooses a region or rebuilds a
// deployment name from a naming convention.
output AZURE_CONTENT_UNDERSTANDING_ENABLED bool = documentUnderstandingEnabled
output AZURE_CONTENT_UNDERSTANDING_PREVIEW_ENABLED bool = cuPreviewEnabled
output AZURE_CONTENT_UNDERSTANDING_AGENTIC_ANALYZER_ID string = cuAgenticAnalyzerId
output AZURE_PRIMARY_FOUNDRY_REGION string = location
output AZURE_PRIMARY_FOUNDRY_ACCOUNT_NAME string = foundry[primaryFoundryIndex].outputs.accountName
output AZURE_PRIMARY_FOUNDRY_ENDPOINT string = primaryFoundryEndpoint
output AZURE_CONTENT_UNDERSTANDING_COMPLETION_DEPLOYMENT string = primaryCuCompletionDeployment.deploymentName
output AZURE_CONTENT_UNDERSTANDING_COMPLETION_CAPACITY int = primaryCuCompletionDeployment.capacity
output AZURE_CONTENT_UNDERSTANDING_EMBEDDING_DEPLOYMENT string = primaryCuEmbeddingDeployment.deploymentName
output AZURE_APP_IDENTITIES array = identity.outputs.identities
output AZURE_SEARCH_ENDPOINT string = search.outputs.searchEndpoint
output AZURE_SEARCH_SERVICE_NAME string = search.outputs.searchServiceName
