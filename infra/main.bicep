// AI4IA root deployment (subscription scope). Creates the resource group and
// wires all application, data, gateway, observability, and feature modules.
targetScope = 'subscription'

import { selectedCapacity, verificationCapacity } from './capacity.bicep'
import { deploymentTarget, deploymentProvisioningEnabled, deploymentRuntimeEnabled, deploymentRouting, deploymentNameBase } from './model-targets.bicep'

@minLength(3)
@maxLength(20)
@description('Workload identifier used in resource names.')
param workload string = 'ai4ia'

@minLength(3)
@maxLength(20)
@description('Lowercase azd environment name. Use letters, digits and internal hyphens.')
param environmentName string

@description('Resource group containing the existing gateway-owned APIM service.')
param gatewayResourceGroupName string = 'rg-${workload}-${environmentName}'

@description('Existing gateway-owned APIM service for MCP. Defaults to the legacy derived name; main.parameters.json provides no override.')
param gatewayApimName string = take('apim-mcp-${workload}-${environmentName}-${uniqueString(subscription().id, environmentName)}', 50)

@description('Resource group containing the gateway-owned Foundry accounts and projects.')
param foundryResourceGroupName string = 'rg-${workload}-${environmentName}'

@description('Existing account names by region. Omitted regions use the derived names.')
param foundryAccountNameOverrides object = {}

@description('Region for the resource group and shared resources. Must be marked primary in the catalog.')
@allowed([
  'eastus2'
  'swedencentral'
])
param location string = 'eastus2'

@description('Capacity profile for verification: portable baseline or reviewed production values. Does not change deployments.')
@allowed([
  'baseline'
  'production'
])
param modelCapacityProfile string = 'baseline'

@description('API recovery phase: legacy, candidate, activate or private. Only private cuts over web traffic. Cosmos stays private.')
@allowed(['legacy', 'candidate', 'activate', 'private'])
param apiNetworkPhase string = 'legacy'

@description('Reviewed, non-overlapping RFC1918 address range for the API virtual network.')
param apiPrivateVnetPrefix string = ''
param apiPrivateSubnetPrefix string = ''
param cosmosPrivateEndpointSubnetPrefix string = ''

@description('API image for private recovery. Preserve the verified digest through activation and cutover.')
param apiPrivateInitialImage string = 'mcr.microsoft.com/k8se/quickstart:latest'
param privateWebImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Retained Marketplace legal entity. This template does not accept terms or deploy models.')
param claudeOrganizationName string = ''

@maxLength(2)
@description('Retained Marketplace country code (two uppercase letters). No model writes.')
param claudeCountryCode string = ''

@description('Retained lowercase Marketplace industry. No model writes.')
param claudeIndustry string = ''

@description('Object ID of the deployment identity for API Center reader access when the catalog is enabled.')
param deploymentPrincipalId string = ''

@description('Accountable owner recorded on resource tags. Set this for each deployment.')
param owner string = 'ai4ia-operator'

@description('Cost center for resource tags.')
param costCenter string = 'genai-demo'

@description('Monthly resource group budget in billing currency. Alerts do not stop spending.')
param budgetAmount int = 1500

@description('Budget recipients. An empty list uses alertEmail if set; otherwise the budget only tracks costs.')
param budgetAlertEmails array = []

@description('First day of a month (yyyy-MM-dd). Pin the original date for redeployments. Empty uses the current month.')
param budgetStartDate string = ''

@description('First day of the current UTC month, used only when budgetStartDate is empty.')
param budgetStartDateCurrentMonth string = utcNow('yyyy-MM-01')

@description('Operator mailbox retained for compatibility. The gateway owner manages the APIM publisher.')
param apimPublisherEmail string = 'ai4ia@example.com'

@description('Create the retained curated MCP APIs on existing APIM and enable official MCP in the API. The apps lane ignores their URL and key.')
param enableOfficialMcp bool = false

@description('Export the existing Foundry project endpoint for separate toolbox provisioning. Does not grant access.')
param enableFoundryToolbox bool = false

@description('Use the regional Foundry backend with the project Host header for the toolbox MCP API.')
param foundryToolboxUseRegionalHost bool = true

@description('Register the official MCP APIs in Azure API Center. Requires enableOfficialMcp.')
param enablePrivateToolCatalog bool = false

@description('Region for the private API Center catalog. Choose a supported region.')
param apiCenterLocation string = 'eastus'

@description('Create the monitoring action group and alerts for API errors and Cosmos throttling.')
param enableAlerts bool = false

@description('Action group recipient and fallback for budget alerts even when metric alerts are off.')
param alertEmail string = ''

@description('Runtime environment for the application.')
@allowed([
  'dev'
  'prod'
])
param appEnvironment string = 'dev'

@description('Expose the OpenAPI schema and interactive API documentation.')
param apiOpenapiEnabled bool = false

@description('Authentication method for the API and web app: dev or entra.')
@allowed([
  'dev'
  'entra'
])
param apiAuthProvider string = 'dev'

@description('Allow development identity outside local use for non-production demos only.')
param apiAllowDevAuth bool = false

@description('Tenant ID for Microsoft Entra authentication.')
param entraTenantId string = ''

@description('Expected audience for Entra tokens sent to the API.')
param entraAudience string = ''

@description('Client ID of the Entra single-page application used for browser sign-in.')
param entraWebClientId string = ''

@description('Entra scope requested by the web app. Leave empty to use the API audience followed by /.default.')
param entraApiScope string = ''

@description('Legacy v2 canary only. With appsGatewayEnabled, the API forces shared routing regardless of this setting.')
param sharedGatewayEnabled bool = false

@description('Select legacy or thin routing outside the apps lane. With appsGatewayEnabled, the API always uses thin mode.')
@allowed([
  'legacy'
  'thin'
])
param sharedGatewayConsumerMode string = 'legacy'

@description('Block legacy routes in thin mode. With appsGatewayEnabled, the API always enforces strict mode.')
param sharedGatewayStrict bool = false

@description('Route supported model calls through the shared apps gateway. Turning this off does not restore the retired proxy.')
param appsGatewayEnabled bool = true

@description('Comma-separated deployment names for the legacy v2 canary. With appsGatewayEnabled, the API clears this list.')
param sharedGatewayDeployments string = ''

@description('API revision mode. Use Multiple only for a reviewed traffic cutover.')
@allowed([
  'Single'
  'Multiple'
])
param apiActiveRevisionsMode string = 'Single'

@description('Exact API revision to receive all traffic in Multiple mode. Leave empty in Single mode.')
param apiTrafficRevisionName string = ''

@description('Show the text-only pilot interface. This does not select the API target.')
param chatPilotUiEnabled bool = false

@description('Enable owner-only Activity views of execution metadata.')
param activityEnabled bool = false

@description('Pilot only: internal API hostname containing .internal. and ending in .azurecontainerapps.io. Must match the HTTPS API_BASE_URL hostname.')
param chatPilotApiAllowedHost string = ''

@secure()
@description('Base64-encoded UTF-8 legacy activation manifest. With appsGatewayEnabled, the API ignores it and reads data/apps_gateway.json or AI4IA_APPS_GATEWAY_CONFIG_PATH.')
@maxLength(87384)
param sharedGatewayActivationManifestBase64 string = ''

@description('Summarize older turns automatically as context fills. Manual /summarize remains available when off.')
param autoSummarizationEnabled bool = false

@description('Enable the document library, analysis and retrieval.')
param documentUnderstandingEnabled bool = false

@description('Direct Content Understanding base URL. The apps route ignores it and uses the issued gateway path.')
param cuBaseUrl string = ''

@description('Allow explicit preview analyzers. Automatic analysis stays on the GA version.')
param cuPreviewEnabled bool = false

@description('Existing agentic analyzer ID. Requires preview and 400K TPM or more for completions. Leave empty to hide it.')
param cuAgenticAnalyzerId string = ''

@description('Provision a paid Durable Task Scheduler and hub. Defaults off here; main.parameters.json enables it unless AI4IA_ENABLE_DURABLE_WORKFLOWS is false.')
param enableDurableWorkflows bool = false

@description('Scheduler pricing tier. Consumption bills by use.')
@allowed([
  'Consumption'
  'Dedicated'
])
param durableTaskSkuName string = 'Consumption'

@description('Maximum run time for a durable workflow, in seconds.')
param durableWorkflowTimeoutSeconds int = 1800

@description('Allow owner review of exact calls in durable workflows. Requires protocol-v1 session readiness.')
param workflowApprovalsEnabled bool = false

@description('Allow finite schedules for safe workflows. Requires workflow approvals and does not grant consent.')
param workflowSchedulingEnabled bool = false

@description('Enable the Image task, selectable generate_image tool and media storage for images, video jobs and clips. Defaults off in Bicep and on in main.parameters.json.')
param imageGenerationEnabled bool = false
@description('Request image editing. Requires image generation and an eligible model; the apps gateway forces it off.')
param imageEditingEnabled bool = false

@description('Create Azure AI Search and grant the API access. Off here by default. main.parameters.json defaults AI4IA_SEARCH_ENABLED to true and AI4IA_SEARCH_SKU to standard.')
param searchEnabled bool = false

@description('Tier for a new Azure AI Search service. Changing this does not resize an existing service.')
param searchSku string = 'standard'

@description('Semantic ranking plan: free has a monthly limit; standard charges per query.')
@allowed([
  'disabled'
  'free'
  'standard'
])
param searchSemanticPlan string = 'standard'

@description('Use one index per user instead of a shared index. Changing this requires reindexing.')
param searchIndexPerUser bool = true

@description('Region for Azure AI Search. Leave empty to use the primary region.')
param searchLocation string = ''

@description('Let users connect their own MCP servers. Store connection credentials in Key Vault.')
param customToolsEnabled bool = false

@description('Let users opt into auto-approval for enabled tools in one conversation or workflow run. Does not grant access.')
param toolAutoApproveEnabled bool = false

@description('Apply operator policy to validated Entra role and group claims.')
param groupPolicyEnabled bool = false

@description('Operator group policy encoded as UTF-8 base64 for azd. Limit the JSON to 64 KiB and omit credentials.')
@maxLength(87384)
param groupPolicyJsonBase64 string = ''

@description('Allow independent review and publication of saved agents and workflows. Requires group policy and Entra.')
param assetPublishingEnabled bool = false

@description('Use resumable deletion for new conversations only. Existing records are not migrated.')
param sessionDeletionEnabled bool = false

@description('ID of the approved deletion rollout record checked at startup.')
param sessionDeletionRolloutId string = ''

@description('Enable WebIQ search and browsing tools.')
param webSearchEnabled bool = false

@description('Optional WebIQ key. When search is enabled without a key, the API uses Entra authentication.')
@secure()
param webIqApiKey string = ''

@description('Override the WebIQ service URL when web search is enabled.')
param webIqBaseUrl string = ''

@description('Maximum results per WebIQ collection. Individual endpoints may return fewer.')
@minValue(1)
@maxValue(50)
param webSearchMaxResults int = 5

@description('Maximum characters per WebIQ content field. Call and turn limits still apply.')
@minValue(1)
@maxValue(500000)
param webSearchMaxContentChars int = 6000

@description('Comma-separated list of subjects allowed to manage entitlements.')
param adminSubjects string = ''

@description('Enforce atomic request-count limits with an approved rollout. This is not a spending cap.')
param hardQuotaEnabled bool = false

@description('ID of the approved hard_quota_rollout_v1 record checked at startup.')
param hardQuotaRolloutId string = ''

@description('Shared secret for entitlement administration under development authentication.')
@secure()
param adminApiSecret string = ''

@description('Identity the web proxy supplies in X-Dev-User for non-production dev authentication only.')
param webDevUser string = 'dev@ai4ia.local'

@description('Web ingress hostname. An empty value removes the custom binding.')
param webCustomDomain string = ''

@description('Existing managed certificate for the web hostname. Leave empty to derive the name.')
param webManagedCertName string = ''

@description('API memory backend. This deployment setting is separate from each user\'s automatic memory preference.')
@allowed([
  'disabled'
  'in_memory'
  'cosmos'
])
param memoryStore string = 'cosmos'

// The app references adopted accounts. Changing this input cannot
// disable keys on an account or restore access during an outage.
// Account keys allow direct calls outside gateway policy and metering.
// Verify the account setting with the gateway owner.

@description('''
Expected Foundry posture: use managed identity, not account keys.
Retained for compatibility. This deployment does not set account policy.
''')
param foundryDisableLocalAuth bool = true

// AI4IA_KEYVAULT_PURGE_PROTECTION defaults to false so a rebuild can
// purge a deleted vault and reuse its name. Changing the parameter
// to false does not undo protection on an existing vault.

@description('''
Prevent permanent deletion during the seven-day soft-delete period.
Irreversible. Restore the deleted vault or wait seven days to reuse its name.
''')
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
  // Gateway-owned deployments roll to new default versions; model.version is the baseline.
  versionUpgradeOption: 'OnceNewDefaultVersionAvailable'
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
// demonstrated need. Never reuse this array for Key Vault.
var allPrincipalIds = map(identity.outputs.identities, x => x.principalId)
// The api identity owns the canonical data store (Cosmos).
var apiIdentity = filter(identity.outputs.identities, x => x.service == 'api')[0]
// The web identity runs the Next.js frontend container (ACR pull only).
var webIdentity = filter(identity.outputs.identities, x => x.service == 'web')[0]
// The api managed identity reads Azure Monitor platform metrics for the admin
// dashboard via single-resource ARM GETs. All metric targets are in the app RG;
// this read-only grant does not write any gateway-owned resources. The former
// live subscription grant is retired separately, never by this template/runtime.
module apiMonitoringReaderRg 'modules/monitoring-reader-rg.bicep' = {
  name: 'apiMonitoringReaderRg'
  scope: rg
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
    uniqueSuffix: uniqueSuffix
    // Container App secretRefs are resolved by ARM at deploy time; the web
    // workload does not need Key Vault data-plane access. The API's only
    // runtime vault path is the optional per-user MCP secret store, and Secrets
    // Officer already includes read/write when that feature is enabled.
    keyVaultReaderPrincipalIds: []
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
    // The checked-in profile enables the library and its storage.
    // Turning off the library also skips the account, container and grants.
    deployDocumentStorage: documentUnderstandingEnabled
    documentStoragePrivate: apiNetworkPhase == 'private'
    // The checked-in profile enables this account for generated images,
    // video job records and clips, independently of the document library.
    deployImageStorage: imageGenerationEnabled
    mediaStoragePrivate: apiNetworkPhase == 'private'
  }
}

// The module always runs. The checked-in profile enables the service
// and API data-plane roles. Setting searchEnabled to false skips both;
// an enabled document library still requires Search outside local.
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

// The retained CU setting defaults to the primary endpoint. On the apps route,
// FastAPI replaces it with the issued gateway path and uses managed identity.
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
// enableOfficialMcp adds the APIs from infra/mcp-servers.json. The MCP product
// and subscription above exist independently. The apps route uses managed
// identity and its issued toolbox path, not the product key.
//
// Portability: an entry flagged `foundryToolbox: true` deliberately omits its
// upstreamUrl in the JSON so the catalog is not pinned to one project/tenant. We
// compute it here from the PRIMARY project endpoint (or its regional dial host
// with the account Host header), so `azd up` in a fresh
// subscription/environment targets that environment's own toolbox.
//
// The account host uses the SAME naming the foundry module uses (foundryToken +
// environmentName + primary region). Only the regional dial host reads the
// existing account's actual location through the foundry module.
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
var primaryFoundryProjectHost = '${toLower(primaryFoundryAccountNameComputed)}.services.ai.azure.com'
var primaryFoundryProjectEndpoint = 'https://${primaryFoundryProjectHost}/api/projects/${primaryFoundryProjectNameComputed}'

var foundryToolboxProjectEndpoint = foundryToolboxUseRegionalHost
  ? 'https://${foundry[primaryFoundryIndex].outputs.accountLocation}.api.cognitive.microsoft.com/api/projects/${primaryFoundryProjectNameComputed}'
  : primaryFoundryProjectEndpoint
var rawMcpServers = loadJsonContent('mcp-servers.json').servers
var officialMcpServers = map(rawMcpServers, s => (contains(s, 'foundryToolbox') && bool(s.foundryToolbox))
    ? union(s, {
        upstreamUrl: '${foundryToolboxProjectEndpoint}/toolboxes/${s.name}/mcp'
        upstreamHeaders: union(s.?upstreamHeaders ?? {}, foundryToolboxUseRegionalHost ? { Host: primaryFoundryProjectHost } : {})
      })
    : s
)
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

// --- Private tool catalog (Azure API Center; opt-in) ---
var apiCenterCatalogReaderPrincipalIds = (enablePrivateToolCatalog && !empty(deploymentPrincipalId)) ? [deploymentPrincipalId] : []

// The private catalog lists official MCP servers in API Center.
// Both switches default to false in this template and true in the
// checked-in profile. Either switch can prevent catalog deployment.
// The module registers APIs, versions, an environment and deployments.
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
// The checked-in profile enables this paid scheduler; the bare template
// does not. Confirm approval before provisioning. The API hosts the
// orchestrator and activities in-process.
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
    documentStorageAccountId: data.outputs.documentStorageId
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
    activityEnabled: activityEnabled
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
    // The checked-in profile enables automatic summaries. The API folds
    // older turns into a running summary at the model-derived threshold.
    // No additional infrastructure is required.
    autoSummarizationEnabled: autoSummarizationEnabled
    // The checked-in profile enables the library. When off, routes return 404.
    documentUnderstandingEnabled: documentUnderstandingEnabled
    // The library needs Blob storage and Content Understanding.
    // The apps gateway uses the issued manifest path, not this direct URL.
    // Other lanes receive the effective endpoint when the library is on.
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
    // reads via single-resource ARM metrics GETs (Monitoring Reader on rg above).
    // Empty when a resource is not deployed -> that panel stays 'unavailable'.
    metricsSearchResourceId: search.outputs.searchId
    metricsSearchLocation: effectiveSearchLocation
    logAnalyticsWorkspaceCustomerId: monitoring.outputs.logAnalyticsCustomerId
    metricsCosmosResourceId: data.outputs.cosmosId
    // The checked-in profile enables custom tools. When enabled, the flag is emitted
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
    // The checked-in profile enables WebIQ search tools. The operator
    // supplies the key externally. Only an enabled deployment passes it
    // to the API as a Container App secret.
    webSearchEnabled: webSearchEnabled
    webIqApiKey: webIqApiKey
    webIqBaseUrl: webIqBaseUrl
    webSearchMaxResults: webSearchMaxResults
    webSearchMaxContentChars: webSearchMaxContentChars
    // The checked-in profile enables official MCP. The apps lane clears
    // these legacy APIM settings and uses the issued toolbox path and
    // managed identity. It never falls back to the APIM subscription key.
    // When disabled, pass empty strings rather than reference outputs
    // from a module that may not be deployed.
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
    activityEnabled: activityEnabled
    chatPilotApiAllowedHost: chatPilotApiAllowedHost
    appEnvironment: appEnvironment
    // Dev user only matters while the api runs the dev auth provider.
    devUser: appEnvironment == 'prod' ? '' : webDevUser
    customDomain: webCustomDomain
    managedCertificateName: webManagedCertName
    appName: webAppName
    containerEnvName: platform.outputs.containerEnvName
    // Browser sign-in follows apiAuthProvider. Missing Entra settings
    // show a configuration error instead of falling back to dev auth.
    authProvider: apiAuthProvider
    entraClientId: entraWebClientId
    entraTenantId: entraTenantId
    entraApiScope: !empty(entraApiScope) ? entraApiScope : (empty(entraAudience) ? '' : '${entraAudience}/.default')
    // The web and API share the library switch. The bare template
    // defaults to false; main.parameters.json enables the library.
    // The web hides the control when the switch is off.
    documentLibraryEnabled: documentUnderstandingEnabled
    // The web and API share the custom tools switch. The bare template
    // defaults to false; main.parameters.json enables custom tools.
    // The web hides the MCP editor when the switch is off.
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
    disableLocalAuth: foundryDisableLocalAuth
    logAnalyticsWorkspaceId: monitoring.outputs.logAnalyticsId
  }
}]

// --- References to gateway-owned model deployments by region ---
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
