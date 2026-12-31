// FastAPI backend (app/api) running on Container Apps.
// azd builds app/api/Dockerfile, pushes to ACR, and deploys into this app
// (matched by the `azd-service-name: api` tag).
@description('Region for the API Container App.')
param location string

@description('Tags for resources created by this module.')
param tags object

@description('Environment name used in resource names.')
param environmentName string

@description('Exact API app name. Private recovery creates a separate app rather than moving the original.')
param appName string = 'ca-api-${environmentName}'

@description('Stage a read-only candidate for health and options checks without recovery or durable workers.')
param recoveryCandidate bool = false
param privateCosmosRequired bool = false

@description('Enable owner-only Activity views of execution metadata.')
param activityEnabled bool = false

@description('Same-environment API used for private recovery secret references. Use none for ordinary deployments.')
@allowed([
  'none'
  'legacy'
  'private'
])
param recoverySource string = 'none'

@sealed()
type RecoverySecretDescriptor = {
  name: 'webiq-api-key' | 'admin-api-secret' | 'official-mcp-subscription-key'
  keyVaultUrl: string?
  identity: string?
}

@description('Verified secret names and reference metadata for recovery. Never supply secret values.')
@maxLength(8)
param recoverySecretDescriptors RecoverySecretDescriptor[] = []

var inheritsSecrets = recoverySource != 'none'
var effectiveIdentityId = inheritsSecrets
  ? resourceId('Microsoft.ManagedIdentity/userAssignedIdentities', 'id-api-${environmentName}')
  : apiIdentityResourceId
var inheritedSecretNames = inheritsSecrets ? map(recoverySecretDescriptors, secret => secret.name) : []

resource secretSource 'Microsoft.App/containerApps@2025-07-01' existing = {
  name: recoverySource == 'private' ? 'ca-api-private-${environmentName}' : 'ca-api-${environmentName}'
}

var inheritedSecrets = map(recoverySecretDescriptors, secret => !empty(secret.?keyVaultUrl ?? '') ? {
  name: secret.name
  keyVaultUrl: secret.?keyVaultUrl
  identity: secret.?identity
} : {
  name: secret.name
  value: first(filter(secretSource.listSecrets().value, current => current.name == secret.name))!.value
})

@description('Resource ID of the Container Apps environment.')
param containerEnvId string

@description('Resource ID of the Log Analytics workspace for diagnostics.')
param logAnalyticsWorkspaceId string

@description('Resource ID of the user-assigned identity attached to the API.')
param apiIdentityResourceId string

@description('Client ID the API uses to select its managed identity.')
param apiIdentityClientId string

@description('Registry hostname for pulling the application image.')
param acrLoginServer string

@description('API container image. The quickstart default is a placeholder, not a release.')
param apiImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Stage legacy proxy attempt metadata. This does not select an apps route or enable retries. Startup still validates legacy prerequisites when set.')
param gatewayAttemptsV1Staged bool = false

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

@description('API revision mode. Multiple requires a named serving revision.')
@allowed([
  'Single'
  'Multiple'
])
param activeRevisionsMode string = 'Single'

@description('Revision to receive all traffic in Multiple mode. Leave empty in Single mode.')
param trafficRevisionName string = ''

@secure()
@description('Decoded legacy activation manifest. With appsGatewayEnabled, the API ignores it and reads the issued apps manifest instead.')
param sharedGatewayActivationManifest string = ''

@description('Cosmos DB endpoint for sessions, memory and other app records.')
param cosmosEndpoint string

@description('Cosmos DB database for application records.')
param cosmosDatabase string

@description('Memory backend: disabled, in_memory or cosmos.')
@allowed([
  'disabled'
  'in_memory'
  'cosmos'
])
param memoryStore string = 'disabled'

@description('Application Insights connection string for API telemetry.')
param appInsightsConnectionString string

@description('Runtime environment for the application.')
@allowed([
  'dev'
  'prod'
])
param appEnvironment string = 'dev'

@description('Expose the OpenAPI schema and interactive API documentation.')
param apiOpenapiEnabled bool = false

@description('API authentication method: dev or entra.')
@allowed([
  'dev'
  'entra'
])
param authProvider string = 'dev'

@description('Allow dev auth outside local for non-production demos only. This module defaults to true; main.bicep defaults to false and forces false in production.')
param allowDevAuth bool = true

@description('Tenant ID for Microsoft Entra authentication.')
param entraTenantId string = ''

@description('Expected audience for Entra tokens sent to the API.')
param entraAudience string = ''

@description('Comma-separated list of subjects allowed to manage entitlements.')
param adminSubjects string = ''

@description('Enforce atomic request-count limits with an approved rollout. This is not a spending cap.')
param hardQuotaEnabled bool = false

@description('ID of the approved hard_quota_rollout_v1 record checked at startup.')
param hardQuotaRolloutId string = ''

@description('Shared secret for entitlement administration under development authentication.')
@secure()
param adminApiSecret string = ''


@description('Summarize older turns automatically as context fills. Manual /summarize remains available when off.')
param autoSummarizationEnabled bool = false

@description('Enable the document library, analysis and retrieval.')
param documentUnderstandingEnabled bool = false

@description('Blob account URL for library originals, parsed content and chunks.')
param documentBlobAccountUrl string = ''

@description('Container for document library files and analysis.')
param documentBlobContainer string = 'documents'

@description('Direct Content Understanding base URL. The apps route ignores it and uses the issued gateway path.')
param cuBaseUrl string = ''

@description('GA Content Understanding API version for automatic analysis.')
param cuApiVersion string = '2025-11-01'

@description('Allow explicit preview analyzers. Automatic analysis stays on the GA version.')
param cuPreviewEnabled bool = false

@description('Existing agentic analyzer ID. Requires preview and 400K TPM or more for completions. Leave empty to hide it.')
param cuAgenticAnalyzerId string = ''

@description('Completion model expected in Content Understanding defaults.')
param cuCompletionModel string = 'gpt-5.2'

@description('Exact primary deployment for Content Understanding completions.')
param cuCompletionDeployment string = ''

@description('Embedding model expected in Content Understanding defaults.')
param cuEmbeddingModel string = 'text-embedding-3-large'

@description('Exact primary deployment for Content Understanding embeddings.')
param cuEmbeddingDeployment string = ''

@description('Run durable workflows through the configured scheduler and hub.')
param durableWorkflowsEnabled bool = false

@description('Data endpoint of the Durable Task Scheduler.')
param durableTaskEndpoint string = ''

@description('Task hub shared by the workflow client and worker.')
param durableTaskHubName string = ''

@description('Maximum run time for a durable workflow, in seconds.')
param durableWorkflowTimeoutSeconds int = 1800

@description('Allow owner review of exact calls in durable workflows. Requires protocol-v1 session readiness.')
param workflowApprovalsEnabled bool = false

@description('Allow finite schedules for safe workflows. Requires workflow approvals and does not grant consent.')
param workflowSchedulingEnabled bool = false

@description('Enable the Image task and let chat models and agents opt into generate_image. Defaults off here and on in main.parameters.json. Also passes storage settings for video jobs and clips.')
param imageGenerationEnabled bool = false

@description('Request image editing. Requires image generation and an eligible model; the apps gateway forces it off.')
param imageEditingEnabled bool = false

@description('Blob account URL for private generated media. Required for image generation outside local development.')
param imageBlobAccountUrl string = ''

@description('Container for private generated images and related media.')
param imageBlobContainer string = 'images'

@description('Azure AI Search endpoint for document retrieval. Leave empty to omit the endpoint from the API environment.')
param searchEndpoint string = ''

@description('Use one index per user instead of a shared index. Changing this requires reindexing.')
param searchIndexPerUser bool = true

@description('Azure AI Search resource ID for the admin metrics panel.')
param metricsSearchResourceId string = ''

@description('Legacy Search metrics region. Retained for compatibility; resource-scoped reads ignore it.')
param metricsSearchLocation string = ''

@description('Workspace customer ID (GUID) for the fixed admin log queries, not the ARM resource ID.')
param logAnalyticsWorkspaceCustomerId string = ''

@description('Cosmos DB account resource ID for the admin metrics panel.')
param metricsCosmosResourceId string = ''

@description('Let users connect their own MCP servers. Store connection credentials in Key Vault.')
param customToolsEnabled bool = false

@description('Key Vault URI for user-managed MCP connection secrets.')
param customToolsKeyVaultUri string = ''

@description('Let users opt into auto-approval for enabled tools in one conversation or workflow run. Does not grant access.')
param toolAutoApproveEnabled bool = false

@description('Apply operator policy to validated Entra role and group claims.')
param groupPolicyEnabled bool = false

@description('Operator policy for validated claims. Supply JSON without credentials or directory lookups.')
@maxLength(65536)
param groupPolicyJson string = ''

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

@description('Enable the curated MCP toolbox. The apps route uses managed identity.')
param officialMcpEnabled bool = false

@description('Legacy MCP endpoint. The apps route uses its issued toolbox path instead.')
param officialMcpGatewayUrl string = ''

@description('Legacy MCP product key. The apps route ignores it and uses managed identity.')
@secure()
param officialMcpSubscriptionKey string = ''

var entraEnv = authProvider == 'entra' ? [
  {
    name: 'AI4IA_ENTRA_TENANT_ID'
    value: entraTenantId
  }
  {
    name: 'AI4IA_ENTRA_AUDIENCE'
    value: entraAudience
  }
] : []

var sharedGatewayManifestSecrets = !empty(sharedGatewayActivationManifest) ? [
  {
    name: 'shared-gateway-activation-manifest'
    value: sharedGatewayActivationManifest
  }
] : []
var sharedGatewayEnv = concat([
  {
    name: 'AI4IA_SHARED_GATEWAY_ENABLED'
    value: string(sharedGatewayEnabled)
  }
], sharedGatewayConsumerMode == 'thin' ? [
  // Emitted only for thin so the default legacy template stays byte-identical.
  {
    name: 'AI4IA_SHARED_GATEWAY_CONSUMER_MODE'
    value: sharedGatewayConsumerMode
  }
] : [], appsGatewayEnabled ? [
  {
    name: 'AI4IA_APPS_GATEWAY_ENABLED'
    value: 'true'
  }
] : [], sharedGatewayStrict ? [
  {
    name: 'AI4IA_SHARED_GATEWAY_STRICT'
    value: 'true'
  }
] : [], !empty(sharedGatewayActivationManifest) ? [
  {
    name: 'AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST'
    secretRef: 'shared-gateway-activation-manifest'
  }
] : [], !empty(sharedGatewayDeployments) ? [
  {
    name: 'AI4IA_SHARED_GATEWAY_DEPLOYMENTS'
    value: sharedGatewayDeployments
  }
] : [])
// Web IQ search (default-OFF). The API key is held as a Container App secret and
// referenced by env only when web search is enabled AND a key is supplied;
// otherwise the api falls back to EntraID (managed identity) when the feature is
// on, or stays fully dormant when off (no secret, no env — byte-for-byte inert).
var hasWebIqKey = webSearchEnabled && (!empty(webIqApiKey) || contains(inheritedSecretNames, 'webiq-api-key'))
var webIqSecrets = hasWebIqKey ? [
  {
    name: 'webiq-api-key'
    value: webIqApiKey
  }
] : []
var webSearchEnv = concat(
  webSearchEnabled ? [
    {
      name: 'AI4IA_WEB_SEARCH_ENABLED'
      value: 'true'
    }
    {
      name: 'AI4IA_WEB_SEARCH_MAX_RESULTS'
      value: string(webSearchMaxResults)
    }
    {
      name: 'AI4IA_WEB_SEARCH_MAX_CONTENT_CHARS'
      value: string(webSearchMaxContentChars)
    }
  ] : [],
  hasWebIqKey ? [
    {
      name: 'AI4IA_WEBIQ_API_KEY'
      secretRef: 'webiq-api-key'
    }
  ] : [],
  // No key supplied but the feature is on: authenticate Web IQ with the api's
  // managed identity (EntraID DefaultAzureCredential) so the deploy does not
  // fail closed at startup (validate_runtime requires a key OR use-entra).
  (webSearchEnabled && !hasWebIqKey) ? [
    {
      name: 'AI4IA_WEBIQ_USE_ENTRA'
      value: 'true'
    }
  ] : [],
  (webSearchEnabled && !empty(webIqBaseUrl)) ? [
    {
      name: 'AI4IA_WEBIQ_BASE_URL'
      value: webIqBaseUrl
    }
  ] : []
)

// Admin API secret (entitlement management) held as a Container App secret and
// referenced by env when present. Optional: empty means identity-only admin.
var hasAdminSecret = !empty(adminApiSecret) || contains(inheritedSecretNames, 'admin-api-secret')
var adminSecrets = hasAdminSecret ? [
  {
    name: 'admin-api-secret'
    value: adminApiSecret
  }
] : []
var adminEnv = concat(
  empty(adminSubjects) ? [] : [
    {
      name: 'AI4IA_ADMIN_SUBJECTS'
      value: adminSubjects
    }
  ],
  hasAdminSecret ? [
    {
      name: 'AI4IA_ADMIN_API_SECRET'
      secretRef: 'admin-api-secret'
    }
  ] : []
)

var memoryEnv = [
  {
    name: 'AI4IA_MEMORY_STORE'
    value: memoryStore
  }
]

// Auto-summarization (context auto-fold). Default OFF: with the flag unset the
// chat assembler never folds older turns, so the default chat path is
// byte-for-byte unchanged and the manual /summarize command is unaffected. When
// enabled, the api folds the oldest turns into the session's running summary once
// the assembled transcript would exceed the model-derived threshold; only the
// newest turns are sent verbatim alongside the summary, while the full transcript
// is always retained in storage + the UI scrollback. The fold shaping
// (recent-turns kept, threshold ratio, fallback chars, max output) keeps its
// config defaults unless separately overridden.
var summarizationEnv = autoSummarizationEnabled ? [
  {
    name: 'AI4IA_AUTO_SUMMARIZATION_ENABLED'
    value: 'true'
  }
] : []

// The checked-in profile enables the library; the bare module does not.
// Outside local, the API requires Blob storage and Content Understanding.
// The root supplies the primary Foundry endpoint when cuBaseUrl is empty.
// The apps lane ignores AI4IA_CU_BASE_URL and requires the issued manifest's
// Content Understanding path instead. Other deployed lanes need the direct URL.
//
// With the library disabled, the API does not build the ingest pipeline
// and library routes return 404.
var documentBlobAccountEnv = (documentUnderstandingEnabled && !empty(documentBlobAccountUrl)) ? [
  {
    name: 'AI4IA_DOCUMENT_BLOB_ACCOUNT_URL'
    value: documentBlobAccountUrl
  }
] : []
var documentBlobEnv = (documentUnderstandingEnabled && !empty(documentBlobAccountUrl)) ? [
  {
    name: 'AI4IA_DOCUMENT_BLOB_CONTAINER'
    value: documentBlobContainer
  }
] : []
var documentCuEnv = (documentUnderstandingEnabled && !empty(cuBaseUrl)) ? [
  {
    name: 'AI4IA_CU_BASE_URL'
    value: cuBaseUrl
  }
  {
    name: 'AI4IA_CU_API_VERSION'
    value: cuApiVersion
  }
  {
    name: 'AI4IA_CU_COMPLETION_MODEL'
    value: cuCompletionModel
  }
  {
    name: 'AI4IA_CU_COMPLETION_DEPLOYMENT'
    value: cuCompletionDeployment
  }
  {
    name: 'AI4IA_CU_EMBEDDING_MODEL'
    value: cuEmbeddingModel
  }
  {
    name: 'AI4IA_CU_EMBEDDING_DEPLOYMENT'
    value: cuEmbeddingDeployment
  }
] : []
var documentCuPreviewEnv = (documentUnderstandingEnabled && cuPreviewEnabled) ? concat([
  {
    name: 'AI4IA_CU_PREVIEW_ENABLED'
    value: 'true'
  }
], !empty(cuAgenticAnalyzerId) ? [
  {
    name: 'AI4IA_CU_AGENTIC_ANALYZER_ID'
    value: cuAgenticAnalyzerId
  }
] : []) : []
var documentEnv = documentUnderstandingEnabled ? concat([
  {
    name: 'AI4IA_DOCUMENT_UNDERSTANDING_ENABLED'
    value: 'true'
  }
], documentBlobEnv, documentCuEnv, documentCuPreviewEnv) : []

// Durable workflow execution (default OFF). Emitted only when the scheduler was
// actually provisioned AND its endpoint is non-empty: an enable flag without an
// endpoint would fail startup validation, which is correct but a worse failure
// than simply not claiming the feature is on. The task hub is the isolation
// boundary, so both values must travel together.
var workflowAutomationEnv = [
  {
    name: 'AI4IA_WORKFLOW_APPROVALS_ENABLED'
    value: string(workflowApprovalsEnabled)
  }
  {
    name: 'AI4IA_WORKFLOW_SCHEDULING_ENABLED'
    value: string(workflowSchedulingEnabled)
  }
]

var durableWorkflowsEnv = (durableWorkflowsEnabled && !empty(durableTaskEndpoint)) ? [
  {
    name: 'AI4IA_DURABLE_WORKFLOWS_ENABLED'
    value: 'true'
  }
  {
    name: 'AI4IA_DURABLE_TASK_ENDPOINT'
    value: durableTaskEndpoint
  }
  {
    name: 'AI4IA_DURABLE_TASK_HUB_NAME'
    value: durableTaskHubName
  }
  {
    name: 'AI4IA_DURABLE_WORKFLOW_TIMEOUT_SECONDS'
    value: string(durableWorkflowTimeoutSeconds)
  }
] : []

// Always emit the Boolean gates; removing storage must never enable an
// in-memory generation fallback in a deployed API.
var mediaFeatureEnv = [
  {
    name: 'AI4IA_IMAGE_GENERATION_ENABLED'
    value: string(imageGenerationEnabled)
  }
  {
    name: 'AI4IA_IMAGE_EDITING_ENABLED'
    value: string(imageEditingEnabled)
  }
]

var imageEnv = (imageGenerationEnabled && !empty(imageBlobAccountUrl)) ? [
  {
    name: 'AI4IA_IMAGE_BLOB_ACCOUNT_URL'
    value: imageBlobAccountUrl
  }
  {
    name: 'AI4IA_IMAGE_BLOB_CONTAINER'
    value: imageBlobContainer
  }
] : []

// Azure AI Search endpoint, emitted only when a search service is provisioned.
// The api reaches the data plane via its managed identity (no keys); empty here
// leaves the env var unset and the feature dormant.
var searchEnv = !empty(searchEndpoint) ? [
  {
    name: 'AI4IA_SEARCH_ENDPOINT'
    value: searchEndpoint
  }
  {
    // Tenancy model for the chunk index. Emitted alongside the endpoint so the
    // documented escape hatch is actually reachable: a container env var set by
    // hand is replaced on the next deploy, which would make the ceiling
    // permanent without a code change.
    name: 'AI4IA_SEARCH_INDEX_PER_USER'
    value: string(searchIndexPerUser)
  }
] : []

// Container-app id is computed (not read off apiApp.id) so it can be emitted as an
// env value without a self-reference cycle on the apiApp resource. apiAppName is the
// single source of truth for the resource name below.
var apiAppName = inheritsSecrets ? 'ca-api-private-${environmentName}' : appName
var apiAppResourceId = resourceId('Microsoft.App/containerApps', apiAppName)

// The admin dashboard reads ARM metrics using AI4IA_METRICS_*_RESOURCE_ID.
// AI4IA_METRICS_ENDPOINT and AI4IA_METRICS_SEARCH_ENDPOINT are retained
// for compatibility only. The API does not use them for metrics queries.
// Without a Search resource ID the module omits both Search settings
// and the dashboard marks that panel unavailable.
var resourceMetricsEnv = concat(
  [
    {
      name: 'AI4IA_METRICS_ENDPOINT'
      value: 'https://${location}.metrics.monitor.azure.com'
    }
    {
      name: 'AI4IA_METRICS_CONTAINER_APP_RESOURCE_ID'
      value: apiAppResourceId
    }
    {
      name: 'AI4IA_METRICS_COSMOS_RESOURCE_ID'
      value: metricsCosmosResourceId
    }
  ],
  empty(metricsSearchResourceId) ? [] : [
    {
      name: 'AI4IA_METRICS_SEARCH_RESOURCE_ID'
      value: metricsSearchResourceId
    }
    {
      name: 'AI4IA_METRICS_SEARCH_ENDPOINT'
      value: 'https://${empty(metricsSearchLocation) ? location : metricsSearchLocation}.metrics.monitor.azure.com'
    }
  ]
)

var logAnalyticsEnv = empty(logAnalyticsWorkspaceCustomerId) ? [] : [
  {
    name: 'AI4IA_LOG_ANALYTICS_WORKSPACE_ID'
    value: logAnalyticsWorkspaceCustomerId
  }
  {
    name: 'AI4IA_LOG_ANALYTICS_WORKSPACE_RESOURCE_ID'
    value: logAnalyticsWorkspaceId
  }
]

// Custom tools / BYO MCP. Default OFF: nothing is emitted, so the api
// keeps the feature dormant (404). When enabled, emit the flag and — for durable
// connection secrets (12B) — the Key Vault URI; the api MI holds Secrets Officer
// on that vault. An empty URI leaves the api on its in-memory secret store.
var customToolsVaultEnv = !empty(customToolsKeyVaultUri) ? [
  {
    name: 'AI4IA_CUSTOM_TOOLS_SECRET_VAULT_URI'
    value: customToolsKeyVaultUri
  }
] : []
var customToolsEnv = customToolsEnabled ? concat([
  {
    name: 'AI4IA_CUSTOM_TOOLS_ENABLED'
    value: 'true'
  }
], customToolsVaultEnv) : []

// Official MCP is independent of user connections. Emit the feature flag
// even without a product key: the apps route authenticates with managed
// identity and ignores the legacy URL and key.
// Outside that route, runtime validation requires both. Private recovery
// can reuse the existing secret by name.
var hasOfficialMcpKey = officialMcpEnabled && (!empty(officialMcpSubscriptionKey) || contains(inheritedSecretNames, 'official-mcp-subscription-key'))
var officialMcpSecrets = hasOfficialMcpKey ? [
  {
    name: 'official-mcp-subscription-key'
    value: officialMcpSubscriptionKey
  }
] : []
var officialMcpEnv = officialMcpEnabled ? concat([
  {
    name: 'AI4IA_OFFICIAL_MCP_ENABLED'
    value: 'true'
  }
  {
    name: 'AI4IA_OFFICIAL_MCP_GATEWAY_URL'
    value: officialMcpGatewayUrl
  }
], hasOfficialMcpKey ? [
  {
    name: 'AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY'
    secretRef: 'official-mcp-subscription-key'
  }
] : []) : []

var openapiEnv = [
  {
    name: 'AI4IA_OPENAPI_ENABLED'
    value: string(apiOpenapiEnabled)
  }
]

var toolApprovalEnv = [
  {
    name: 'AI4IA_TOOL_AUTO_APPROVE_ENABLED'
    value: string(toolAutoApproveEnabled)
  }
]

var groupPolicyEnv = [
  {
    name: 'AI4IA_GROUP_POLICY_ENABLED'
    value: string(groupPolicyEnabled)
  }
  {
    name: 'AI4IA_GROUP_POLICY_JSON'
    value: groupPolicyJson
  }
  {
    name: 'AI4IA_ASSET_PUBLISHING_ENABLED'
    value: string(assetPublishingEnabled)
  }
]

var sessionDeletionEnv = [
  {
    name: 'AI4IA_SESSION_DELETION_ENABLED'
    value: string(sessionDeletionEnabled)
  }
  {
    name: 'AI4IA_SESSION_DELETION_ROLLOUT_ID'
    value: sessionDeletionRolloutId
  }
]

var hardQuotaEnv = [
  {
    name: 'AI4IA_HARD_QUOTA_ENABLED'
    value: string(hardQuotaEnabled)
  }
  {
    name: 'AI4IA_HARD_QUOTA_ROLLOUT_ID'
    value: hardQuotaRolloutId
  }
]

var apiEnv = concat([
  {
    name: 'AI4IA_ACTIVITY_ENABLED'
    value: string(activityEnabled)
  }
  {
    name: 'PORT'
    value: '8080'
  }
  {
    name: 'AI4IA_ENV'
    value: appEnvironment
  }
  {
    name: 'AI4IA_AUTH_PROVIDER'
    value: authProvider
  }
  {
    name: 'AI4IA_ALLOW_DEV_AUTH'
    value: string(allowDevAuth)
  }
  {
    name: 'AI4IA_GATEWAY_ATTEMPTS_V1_STAGED'
    value: string(gatewayAttemptsV1Staged)
  }
  {
    name: 'AI4IA_SESSION_STORE'
    value: 'cosmos'
  }
  {
    name: 'AI4IA_COSMOS_ENDPOINT'
    value: cosmosEndpoint
  }
  {
    name: 'AI4IA_COSMOS_DATABASE'
    value: cosmosDatabase
  }
  {
    name: 'AZURE_CLIENT_ID'
    value: apiIdentityClientId
  }
  {
    name: 'APPLICATIONINSIGHTS_CONNECTION_STRING'
    value: appInsightsConnectionString
  }
], openapiEnv, toolApprovalEnv, groupPolicyEnv, hardQuotaEnv, sessionDeletionEnv, sharedGatewayEnv, entraEnv, memoryEnv, summarizationEnv, adminEnv, documentEnv, documentBlobAccountEnv, durableWorkflowsEnv, workflowAutomationEnv, mediaFeatureEnv, imageEnv, searchEnv, customToolsEnv, officialMcpEnv, webSearchEnv, resourceMetricsEnv, logAnalyticsEnv)

resource apiApp 'Microsoft.App/containerApps@2024-10-02-preview' = {
  name: apiAppName
  location: location
  tags: union(tags, recoverySource == 'private' ? {} : {
    'azd-service-name': recoveryCandidate ? 'api-private-candidate' : 'api'
  })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${effectiveIdentityId}': {}
    }
  }
  properties: {
    managedEnvironmentId: containerEnvId
    configuration: {
      activeRevisionsMode: activeRevisionsMode
      secrets: inheritsSecrets ? concat(inheritedSecrets, sharedGatewayManifestSecrets) : concat(adminSecrets, webIqSecrets, officialMcpSecrets, sharedGatewayManifestSecrets)
      // Single mode emits no traffic block (unchanged). Multiple mode always names
      // the pinned revision so an omitted rule never defaults to the newest revision.
      ingress: union({
        // API ingress remains external, including during private data recovery.
        // Browser voice sessions connect directly rather than via the web proxy.
        external: true
        targetPort: 8080
        transport: 'auto'
        allowInsecure: false
      }, activeRevisionsMode == 'Multiple' ? {
        traffic: [
          {
            revisionName: trafficRevisionName
            weight: 100
          }
        ]
      } : {})
      registries: [
        {
          server: acrLoginServer
          identity: effectiveIdentityId
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: apiImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: concat(apiEnv, [
            { name: 'AI4IA_PRIVATE_RECOVERY_CANDIDATE', value: recoveryCandidate ? 'true' : 'false' }
            { name: 'AI4IA_PRIVATE_COSMOS_REQUIRED', value: privateCosmosRequired ? 'true' : 'false' }
          ])
          // Wired to the app's own unauthenticated FastAPI probes
          // (ai4ia_api/routers/health.py). No Startup probe is defined here;
          // Container Apps applies its documented TCP-based default startup
          // probe on the ingress port when a type is omitted, which is
          // sufficient since the app has no separate warm-up endpoint.
          probes: [
            {
              type: 'Liveness'
              httpGet: {
                path: '/health/live'
                port: 8080
                scheme: 'HTTP'
              }
              initialDelaySeconds: 10
              periodSeconds: 30
              timeoutSeconds: 3
              failureThreshold: 3
              successThreshold: 1
            }
            {
              type: 'Readiness'
              httpGet: {
                path: '/health/ready'
                port: 8080
                scheme: 'HTTP'
              }
              initialDelaySeconds: 5
              periodSeconds: 10
              timeoutSeconds: 3
              failureThreshold: 3
              successThreshold: 1
            }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: recoveryCandidate ? 1 : 3
      }
    }
  }
}

// Per-app metrics for the api container app. Console/system logs already stream to
// LA via the managed environment's appLogsConfiguration (container-app logs are
// env-scoped only); this adds the per-app metric signal (HTTP 5xx, replica restarts,
// CPU/memory) into the same workspace for correlation and alerting.
resource apiDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (!inheritsSecrets) {
  name: 'to-log-analytics'
  scope: apiApp
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    metrics: [
      { category: 'AllMetrics', enabled: true }
    ]
  }
}

output apiAppName string = apiApp.name
output apiAppId string = apiApp.id
output apiUrl string = 'https://${apiApp.properties.configuration.ingress.fqdn}'
