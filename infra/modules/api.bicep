// FastAPI backend (app/api) running on Container Apps.
// azd builds app/api/Dockerfile, pushes to ACR, and deploys into this app
// (matched by the `azd-service-name: api` tag).
@description('Location for the api container app.')
param location string

@description('Tags applied to all resources.')
param tags object

@description('Environment name (e.g. ai4ia-dev).')
param environmentName string

@description('Exact API resource name; private recovery uses a new app and never moves the existing app between environments.')
param appName string = 'ca-api-${environmentName}'

@description('Readiness/options-only staging, with no document recovery or durable workers. Not a permission grant.')
param recoveryCandidate bool = false
param privateCosmosRequired bool = false

@description('Default-off same-environment secret reuse for the private API only; never an arbitrary source resource selector.')
@allowed([
  'none'
  'legacy'
  'private'
])
param recoverySource string = 'none'

@sealed()
type RecoverySecretDescriptor = {
  name: 'model-gateway-api-key' | 'webiq-api-key' | 'admin-api-secret' | 'realtime-gateway-api-key' | 'realtime-ga-gateway-api-key' | 'speech-voice-live-gateway-api-key' | 'code-interpreter-api-key' | 'official-mcp-subscription-key'
  keyVaultUrl: string?
  identity: string?
}

@description('Verified current secret names/reference metadata only; never literal secret values.')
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

@description('Container Apps managed environment resource ID.')
param containerEnvId string

@description('Central Log Analytics workspace resource ID for diagnostic settings.')
param logAnalyticsWorkspaceId string

@description('Resource ID of the api user-assigned identity.')
param apiIdentityResourceId string

@description('Client ID of the api user-assigned identity (for AZURE_CLIENT_ID / Managed Identity auth).')
param apiIdentityClientId string

@description('ACR login server the api image is pulled from.')
param acrLoginServer string

@description('Container image for the api; azd replaces the default with the built app/api image.')
param apiImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Model gateway base URL (SimpleL7Proxy front door + /openai).')
param modelGatewayUrl string

@description('Comma-separated SimpleL7Proxy ingress hostnames the API may call in production.')
param modelGatewayAllowedHosts string

@description('Inbound auth mode the api uses when calling the model gateway (none|api_key|bearer). Must not be none in prod.')
@allowed([
  'none'
  'api_key'
  'bearer'
])
param modelGatewayAuthMode string = 'none'

@description('Model gateway API key (only used when modelGatewayAuthMode == api_key). Stored as a Container App secret.')
@secure()
param modelGatewayApiKey string = ''

@description('Header carrying the model gateway API key. Use a proxy-only header when the upstream APIM also uses a subscription key.')
param modelGatewayApiKeyHeader string = 'Ocp-Apim-Subscription-Key'

@description('Infrastructure staging posture only. Default OFF; runtime selection still requires independently verified deployment compatibility.')
param gatewayAttemptsV1Staged bool = false

@description('Select the AI4IA stateless shared-gateway route only with resolved issued configuration for the selected consumer mode and separate canary approval. Default OFF.')
param sharedGatewayEnabled bool = false

@description('Default legacy; thin selects the issued canonical-name consumer configuration without provider deployment/SKU routing.')
@allowed([
  'legacy'
  'thin'
])
param sharedGatewayConsumerMode string = 'legacy'

@description('Refuse every legacy model route in thin consumer mode. Default OFF; emitted only when true.')
param sharedGatewayStrict bool = false

@description('Select the strict canonical apps gateway using the packaged gateway-issued allowlist (as-built default).')
param appsGatewayEnabled bool = true

@description('Comma-separated exact catalog deployment names opted into the shared gateway outside the pilot. Empty emits no variable; unlisted deployments stay on the legacy proxy.')
param sharedGatewayDeployments string = ''

@description('Container App revision mode. Single preserves current behavior; Multiple is only for a reviewed staged traffic cutover.')
@allowed([
  'Single'
  'Multiple'
])
param activeRevisionsMode string = 'Single'

@description('Serving revision pinned at 100% when activeRevisionsMode is Multiple, so a provision PUT cannot fall back to the latest-revision default. Required with Multiple; must be empty with Single.')
param trafficRevisionName string = ''

@secure()
@description('Private issued activation configuration for the selected shared gateway consumer mode. Empty unless privately supplied after approved synthetic proof.')
param sharedGatewayActivationManifest string = ''

@description('Cosmos DB account endpoint for canonical session and memory data.')
param cosmosEndpoint string

@description('Cosmos DB database name.')
param cosmosDatabase string

@description('Memory store backend the api uses (disabled|in_memory|cosmos).')
@allowed([
  'disabled'
  'in_memory'
  'cosmos'
])
param memoryStore string = 'disabled'

@description('Application Insights connection string for api telemetry.')
param appInsightsConnectionString string

@description('Application runtime environment (maps to AI4IA_ENV). One of local|dev|prod.')
@allowed([
  'dev'
  'prod'
])
param appEnvironment string = 'dev'

@description('Expose FastAPI OpenAPI, Swagger UI, and ReDoc in this deployed API. Default OFF; false is explicitly enforced in both dev and prod.')
param apiOpenapiEnabled bool = false

@description('Auth provider the api enforces (dev|entra).')
@allowed([
  'dev'
  'entra'
])
param authProvider string = 'dev'

@description('Permit the dev auth provider outside local (set true only for non-prod demos without Entra).')
param allowDevAuth bool = true

@description('Entra tenant ID (required when authProvider == entra).')
param entraTenantId string = ''

@description('Entra audience / API app ID URI (required when authProvider == entra).')
param entraAudience string = ''

@description('Comma-separated admin subjects for the entitlement-management API (AI4IA_ADMIN_SUBJECTS).')
param adminSubjects string = ''

@description('Default-off atomic request-count application admission (AI4IA_HARD_QUOTA_ENABLED). Startup requires the approved rollout record; nothing here creates it.')
param hardQuotaEnabled bool = false

@description('Separately approved hard quota rollout record ID (AI4IA_HARD_QUOTA_ROLLOUT_ID); startup validates evidence and storage layout, never initializes it.')
param hardQuotaRolloutId string = ''

@description('Shared secret required for the entitlement-management API under spoofable dev auth (AI4IA_ADMIN_API_SECRET). Stored as a Container App secret.')
@secure()
param adminApiSecret string = ''

@description('Enable Anthropic Claude in the server-authoritative model catalog (AI4IA_CLAUDE_ENABLED).')
param claudeEnabled bool = false

@description('Cross-tenant Claude gateway staging gate. Must accompany claudeEnabled; not an identity or deployment proof.')
param claudeExternalEnabled bool = false
param claudeGatewayEnabled bool = false

@description('Emit the server-derived SimpleL7Proxy priority band header on outbound gateway calls (AI4IA_PROXY_PRIORITIES_ENABLED). Must match the proxy-side switch.')
param proxyPrioritiesEnabled bool = false

@description('Enable the Voice Live realtime WebSocket relay. Default OFF (the /api/voice/live route refuses, so the app is inert).')
param realtimeEnabled bool = false

@description('WebSocket-capable shared active APIM /openai URL for the realtime relay. This intentionally differs from modelGatewayUrl, which points at SimpleL7Proxy.')
param realtimeBaseUrl string = ''

@secure()
@description('Shared active APIM realtime subscription key. Kept separate from the proxy ingress key and model subscription.')
param realtimeGatewayApiKey string = ''

@description('Azure OpenAI realtime api-version the relay uses for the upstream WebSocket.')
param realtimeApiVersion string = '2025-04-01-preview'

@description('Enable the staged GA APIM route prerequisites. Does not select GA; default OFF.')
param realtimeGaEnabled bool = false

@allowed([
  'preview'
  'ga'
])
@description('Server-only protocol selection for Azure OpenAI realtime; Speech Voice Live is unaffected.')
param realtimeProtocol string = 'preview'

@description('Shared active APIM /openai/v1 URL for GA realtime; never a direct Foundry URL.')
param realtimeGaBaseUrl string = ''

@secure()
@description('Dedicated GA realtime API-scoped APIM key, distinct from legacy realtime and all other planes.')
param realtimeGaGatewayApiKey string = ''

@description('Comma-separated browser Origin allowlist for the live-voice relay handshake. Required (non-empty) when realtimeEnabled in a deployed env (the relay fails closed otherwise).')
param realtimeAllowedOrigins string = ''

@description('Enable governed tool calling inside a live session (the relay injects the safe built-in tools and executes the model\'s function calls in-process). Inert unless realtimeEnabled is also true.')
param realtimeToolsEnabled bool = true

@description('Enable Azure AI Speech Voice Live as a second selectable realtime provider. Default OFF (AI4IA_SPEECH_VOICE_LIVE_ENABLED unset); inert unless realtimeEnabled is also true, and the relay refuses the provider without a complete base URL + gateway key.')
param speechVoiceLiveEnabled bool = false

@description('Ordered, comma-separated server-authoritative voice provider allowlist (AI4IA_VOICE_PROVIDER_ALLOWLIST). Must include azure_openai.')
param voiceProviderAllowlist string = 'azure_openai'

@description('Server-authoritative default voice provider (AI4IA_VOICE_DEFAULT_PROVIDER); must be a member of voiceProviderAllowlist.')
param voiceDefaultProvider string = 'azure_openai'

@description('Dedicated APIM WebSocket API base URL for Speech Voice Live (.../speech/voice-live). Distinct from realtimeBaseUrl; never points at Foundry directly, and the relay appends /realtime itself.')
param speechVoiceLiveBaseUrl string = ''

@secure()
@description('Dedicated APIM subscription key for the Speech Voice Live API. Must differ from every other gateway key (proxy ingress, model, realtime, official MCP) or the api fails closed at startup.')
param speechVoiceLiveGatewayApiKey string = ''

@description('Enable automatic context summarization (auto-fold). Default OFF: the manual /summarize command still works, but the auto path that folds older turns into the running summary stays dormant, so the default chat path is byte-for-byte unchanged. When ON, once the assembled transcript would exceed the model-derived threshold, the oldest turns are folded into the session\'s running summary and only the newest turns are sent verbatim; the full transcript is always retained in storage + the UI scrollback.')
param autoSummarizationEnabled bool = false

@description('Enable the per-user document library and multimodal understanding. Default OFF (the /api/library API refuses with 404 and nothing is constructed, so the app is inert).')
param documentUnderstandingEnabled bool = false

@description('Blob account URL backing the document library raw + parsed + chunk artifacts (empty until document storage is provisioned).')
param documentBlobAccountUrl string = ''

@description('Blob container the document library writes to.')
param documentBlobContainer string = 'documents'

@description('Content Understanding endpoint base URL (e.g. the AI Services / Foundry account or the gateway fronting it). Required when enabling document understanding in a deployed env; the api fails closed at startup otherwise.')
param cuBaseUrl string = ''

@description('Content Understanding REST api-version the ingest worker uses.')
param cuApiVersion string = '2025-11-01'

@description('Enable selected Content Understanding 2026-06-01-preview operations.')
param cuPreviewEnabled bool = false

@description('Existing operator-provisioned agentic Content Understanding analyzer id. Empty keeps the analyzer unavailable.')
param cuAgenticAnalyzerId string = ''

@description('Completion model name mapped by Content Understanding defaults.')
param cuCompletionModel string = 'gpt-5.2'

@description('Exact primary Foundry deployment Content Understanding uses for completion.')
param cuCompletionDeployment string = ''

@description('Embedding model name mapped by Content Understanding defaults.')
param cuEmbeddingModel string = 'text-embedding-3-large'

@description('Exact primary Foundry deployment Content Understanding uses for embeddings.')
param cuEmbeddingDeployment string = ''

@description('Enable compute over the library: intent router + code_interpreter + "adjust & return" export. Layered ON TOP of documentUnderstandingEnabled. Default OFF (the chat hot path is byte-for-byte unchanged; neither synthetic tool is advertised).')
param documentComputeEnabled bool = false

@description('Azure OpenAI resource endpoint (e.g. https://<resource>.openai.azure.com) that serves the Responses API code_interpreter tool. Required when enabling document compute in a deployed env; the api fails closed at startup otherwise.')
param codeInterpreterBaseUrl string = ''

@description('Deployment/model name that serves the Responses API code_interpreter tool (e.g. gpt-4.1). Required when enabling document compute in a deployed env.')
param codeInterpreterModel string = ''

@description('Authentication mode for the Code Interpreter endpoint. Deployed AI4IA uses an API-scoped APIM subscription key; local/direct test setups may use bearer.')
@allowed([
  'api_key'
  'bearer'
])
param codeInterpreterAuthMode string = 'bearer'

@secure()
@description('API-scoped Code Interpreter APIM subscription key when codeInterpreterAuthMode is api_key.')
param codeInterpreterApiKey string = ''

@description('Enable the inline-attachment code interpreter (analyze_attachment): the chat agent can crack/analyze an INLINE composer attachment in the Responses API code_interpreter sandbox, reusing the same endpoint/model as document compute. Default OFF: no original bytes retained, the tool is never advertised, no ephemeral container env is emitted — the chat hot path is byte-for-byte unchanged.')
param inlineDocumentComputeEnabled bool = false

@description('Dedicated short-lived blob container holding inline-attachment original bytes (inline code interpreter). Emitted as AI4IA_INLINE_ATTACHMENT_BLOB_CONTAINER only when the feature is on.')
param inlineAttachmentBlobContainer string = 'ephemeral-attachments'

@description('Hand the library code interpreter each document\'s ORIGINAL bytes instead of its Content Understanding parsed text. Layered ON TOP of documentComputeEnabled and reuses the same code_interpreter endpoint/model. Ineligible files (unsupported type, oversize, missing original, upload failure) transparently fall back to parsed text, so this only ever adds fidelity. Default OFF.')
param codeInterpreterRawFilesEnabled bool = false

@description('Run workflows durably on a Durable Task Scheduler rather than inside the HTTP request. Default OFF.')
param durableWorkflowsEnabled bool = false

@description('Durable Task Scheduler data-plane endpoint (https://<name>.<region>.durabletask.io). Empty unless the scheduler was provisioned.')
param durableTaskEndpoint string = ''

@description('Durable Task Scheduler task hub name. Runs in different hubs are fully isolated.')
param durableTaskHubName string = ''

@description('Upper bound in seconds on a single durable workflow run.')
param durableWorkflowTimeoutSeconds int = 1800

@description('Enable owner-reviewed exact-call durable workflow approvals. Default OFF.')
param workflowApprovalsEnabled bool = false

@description('Enable finite safe-only schedules on the existing durable worker. Default OFF.')
param workflowSchedulingEnabled bool = false

@description('Enable the agent-callable generate_image tool. Default OFF. When on (and an image blob account is provisioned) any agent may attach generate_image; produced images persist to dedicated blob storage and serve through an authenticated endpoint.')
param imageGenerationEnabled bool = false

@description('Enable governed image editing for catalog models that declare imageEditing. Default OFF. The API refuses to start with it on while image generation is off.')
param imageEditingEnabled bool = false

@description('Blob account URL backing generated images. Required for enabled image generation outside local development.')
param imageBlobAccountUrl string = ''

@description('Blob container tool-generated images are written to.')
param imageBlobContainer string = 'images'

@description('Enable custom photo avatars. Default OFF. The Boolean is always emitted; the Blob and limit settings only while it is on.')
param photoAvatarsEnabled bool = false

@description('Blob account URL backing photo avatar previews. Required for enabled photo avatars outside local development.')
param photoAvatarBlobAccountUrl string = ''

@description('Blob container photo avatar previews are written to.')
param photoAvatarBlobContainer string = 'avatars'

@description('Most photo avatars one user may hold at once.')
@minValue(1)
@maxValue(50)
param photoAvatarMaxPerUser int = 5

@description('Most photo avatar creations one user may dispatch in a rolling 24 hours.')
@minValue(1)
@maxValue(50)
param photoAvatarMaxCreationsPerDay int = 5

@description('Longest live photo avatar session, in minutes.')
@minValue(1)
@maxValue(60)
param photoAvatarLiveMaxMinutesPerSession int = 10

@description('Seconds without conversation before the relay ends a live photo avatar session.')
@minValue(30)
@maxValue(900)
param photoAvatarLiveIdleTimeoutSeconds int = 120

@description('Azure AI Search endpoint (e.g. https://<svc>.search.windows.net). Empty unless a search service is provisioned; when set, emitted as AI4IA_SEARCH_ENDPOINT so the api can index/query via managed identity.')
param searchEndpoint string = ''

@description('Give each user their own Azure AI Search index rather than one shared index filtered by user_id. Emitted as AI4IA_SEARCH_INDEX_PER_USER. Per-user turns the search tier index limit into a ceiling on users (15 basic / 50 standard S1 / 200 S2-S3); set false to fall back to a shared index when that ceiling is reached.')
param searchIndexPerUser bool = true

@description('ARM resource id of the Azure AI Search service for the admin Search resource panel (empty when search is not deployed).')
param metricsSearchResourceId string = ''

@description('Azure AI Search resource location for its regional batch-metrics endpoint. Empty uses the API location for same-region callers.')
param metricsSearchLocation string = ''

@description('Existing Log Analytics workspace customer id (GUID) for fixed admin operations queries.')
param logAnalyticsWorkspaceCustomerId string = ''

@description('ARM resource id of the Cosmos DB account for the admin Cosmos resource panel.')
param metricsCosmosResourceId string = ''

@description('Enable custom tools / bring-your-own MCP servers. Default OFF: the per-user MCP registry is never constructed and /api/agents/mcp-servers refuses (404). When on, users register remote MCP servers behind the SSRF guard.')
param customToolsEnabled bool = false

@description('Key Vault URI backing durable MCP connection secrets. Set only when custom tools is enabled; the api managed identity holds Key Vault Secrets Officer on this vault. Empty leaves the api on its in-memory secret store.')
param customToolsKeyVaultUri string = ''

@description('Allow explicit user consent to auto-approve enabled tools for a session or workflow run. Default OFF; emitted as AI4IA_TOOL_AUTO_APPROVE_ENABLED. Ownership, scope, destination and budget checks plus activity/receipts remain mandatory.')
param toolAutoApproveEnabled bool = false

@description('Default-off validated-claim application policy; uses only operator JSON and existing identity/entitlement state.')
param groupPolicyEnabled bool = false

@description('Bounded noncredential operator policy JSON; no directory/membership queries.')
@maxLength(65536)
param groupPolicyJson string = ''

@description('Default-off independently reviewed publication in the existing agents/workflows owner partitions.')
param assetPublishingEnabled bool = false

@description('Default-off resumable deletion for new conversations only. No autonomous cleanup or implicit existing-record enrollment.')
param sessionDeletionEnabled bool = false

@description('Separately approved deletion rollout record ID; startup validates evidence and storage layout, never initializes it.')
param sessionDeletionRolloutId string = ''

@description('Enable WebIQ web/news/video/image search, classic structured answers, finance, places, sports, Sonic, autosuggest and browsing. Default OFF. Uses a secret-backed API key or entitled managed identity, subject to endpoint-specific access.')
param webSearchEnabled bool = false

@description('Web IQ API key (only used when webSearchEnabled). Stored as a Container App secret and surfaced as AI4IA_WEBIQ_API_KEY. Empty falls back to EntraID (DefaultAzureCredential).')
@secure()
param webIqApiKey string = ''

@description('Optional Web IQ base URL override. Emitted as AI4IA_WEBIQ_BASE_URL only when webSearchEnabled and set; empty uses the SDK default endpoint.')
param webIqBaseUrl string = ''

@description('Maximum returned results per WebIQ collection, further bounded by the endpoint limit and shared output budget.')
@minValue(1)
@maxValue(50)
param webSearchMaxResults int = 5

@description('Maximum characters per WebIQ content field; overall call/turn output limits remain enforced.')
@minValue(1)
@maxValue(500000)
param webSearchMaxContentChars int = 6000

@description('Enable the curated "official" MCP plane reached through the shared active APIM front door. Default OFF: the OfficialMcpService is not constructed and no official tool is advertised. When on, supply officialMcpGatewayUrl + officialMcpSubscriptionKey (config.validate_runtime fails closed without them).')
param officialMcpEnabled bool = false

@description('Base URL of the MCP APIM gateway (e.g. https://apim-mcp-….azure-api.net). Surfaced as AI4IA_OFFICIAL_MCP_GATEWAY_URL only when officialMcpEnabled.')
param officialMcpGatewayUrl string = ''

@description('APIM subscription key for the official MCP plane. Stored as a Container App secret and surfaced as AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY only when officialMcpEnabled and supplied.')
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

// Gateway API key is held as a Container App secret and referenced by env when present.
var hasGatewayKey = !empty(modelGatewayApiKey) || contains(inheritedSecretNames, 'model-gateway-api-key')
var gatewaySecrets = hasGatewayKey ? [
  {
    name: 'model-gateway-api-key'
    value: modelGatewayApiKey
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
var gatewayKeyEnv = hasGatewayKey ? [
  {
    name: 'AI4IA_MODEL_GATEWAY_API_KEY'
    secretRef: 'model-gateway-api-key'
  }
  {
    name: 'AI4IA_MODEL_GATEWAY_API_KEY_HEADER'
    value: modelGatewayApiKeyHeader
  }
] : []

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
  ] : [],
  proxyPrioritiesEnabled ? [
    {
      name: 'AI4IA_PROXY_PRIORITIES_ENABLED'
      value: 'true'
    }
  ] : []
)

var memoryEnv = [
  {
    name: 'AI4IA_MEMORY_STORE'
    value: memoryStore
  }
]

// Voice Live realtime relay settings. Default OFF: with the flag unset
// the /api/voice/live WebSocket refuses immediately, so the relay is inert and the
// app's default behavior is unchanged. When enabled, the relay uses the APIM-only
// realtime base URL (SimpleL7Proxy does not support WebSockets) while reusing the
// separately scoped server-side credential.
var hasRealtimeGatewayKey = realtimeEnabled && (!empty(realtimeGatewayApiKey) || contains(inheritedSecretNames, 'realtime-gateway-api-key'))
var realtimeGatewaySecrets = hasRealtimeGatewayKey ? [
  {
    name: 'realtime-gateway-api-key'
    value: realtimeGatewayApiKey
  }
] : []
var realtimeGatewayKeyEnv = hasRealtimeGatewayKey ? [
  {
    name: 'AI4IA_REALTIME_GATEWAY_API_KEY'
    secretRef: 'realtime-gateway-api-key'
  }
] : []

var realtimeEnv = realtimeEnabled ? [
  {
    name: 'AI4IA_REALTIME_ENABLED'
    value: 'true'
  }
  {
    name: 'AI4IA_REALTIME_API_VERSION'
    value: realtimeApiVersion
  }
  {
    name: 'AI4IA_REALTIME_BASE_URL'
    value: realtimeBaseUrl
  }
  {
    name: 'AI4IA_REALTIME_ALLOWED_ORIGINS'
    value: realtimeAllowedOrigins
  }
  {
    name: 'AI4IA_REALTIME_TOOLS_ENABLED'
    value: realtimeToolsEnabled ? 'true' : 'false'
  }
] : []

var hasRealtimeGaGatewayKey = realtimeEnabled && realtimeGaEnabled && (!empty(realtimeGaGatewayApiKey) || contains(inheritedSecretNames, 'realtime-ga-gateway-api-key'))
var realtimeGaGatewaySecrets = hasRealtimeGaGatewayKey ? [
  {
    name: 'realtime-ga-gateway-api-key'
    value: realtimeGaGatewayApiKey
  }
] : []
var realtimeGaEnv = concat([
  {
    name: 'AI4IA_REALTIME_GA_ENABLED'
    value: realtimeGaEnabled ? 'true' : 'false'
  }
  {
    name: 'AI4IA_REALTIME_PROTOCOL'
    value: realtimeProtocol
  }
], realtimeGaEnabled ? [
  {
    name: 'AI4IA_REALTIME_GA_BASE_URL'
    value: realtimeGaBaseUrl
  }
] : [], hasRealtimeGaGatewayKey ? [
  {
    name: 'AI4IA_REALTIME_GA_GATEWAY_API_KEY'
    secretRef: 'realtime-ga-gateway-api-key'
  }
] : [])

// Speech Voice Live: a second, additive realtime provider. Inert unless
// realtimeEnabled is ALSO true (see config.py validate_runtime), matching the
// same master-gate posture as every other realtime setting above. The
// allowlist/default provider are meaningful only once the relay itself is
// enabled, so they are emitted in the same conditional bundle rather than
// unconditionally.
var hasSpeechVoiceLiveGatewayKey = realtimeEnabled && speechVoiceLiveEnabled && (!empty(speechVoiceLiveGatewayApiKey) || contains(inheritedSecretNames, 'speech-voice-live-gateway-api-key'))
var speechVoiceLiveGatewaySecrets = hasSpeechVoiceLiveGatewayKey ? [
  {
    name: 'speech-voice-live-gateway-api-key'
    value: speechVoiceLiveGatewayApiKey
  }
] : []
var speechVoiceLiveGatewayKeyEnv = hasSpeechVoiceLiveGatewayKey ? [
  {
    name: 'AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY'
    secretRef: 'speech-voice-live-gateway-api-key'
  }
] : []

var speechVoiceLiveEnv = realtimeEnabled ? concat([
  {
    name: 'AI4IA_VOICE_PROVIDER_ALLOWLIST'
    value: voiceProviderAllowlist
  }
  {
    name: 'AI4IA_VOICE_DEFAULT_PROVIDER'
    value: voiceDefaultProvider
  }
], speechVoiceLiveEnabled ? [
  {
    name: 'AI4IA_SPEECH_VOICE_LIVE_ENABLED'
    value: 'true'
  }
  {
    name: 'AI4IA_SPEECH_VOICE_LIVE_BASE_URL'
    value: speechVoiceLiveBaseUrl
  }
] : []) : []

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

// Document understanding settings. Default OFF: the library repo
// + ingest pipeline are not constructed and the /api/library API refuses (404),
// so the feature is inert. When enabled, the blob env points the ingest path at
// the provisioned (AAD-only) storage account; the CU env is emitted only when a
// Content Understanding endpoint is supplied (without it, enrich is a no-op and a
// document stays at `stored` with its instant quick-text summary). The Cosmos
// containers it uses (userDocuments, analyzers) are created unconditionally by the
// data module — empty + harmless when the flag is off.
// The blob ACCOUNT url is shared infra: it backs both the document library and the
// inline code interpreter's EPHEMERAL original-byte retention (which writes to a
// SEPARATE container on the same account), so it is emitted when EITHER feature is
// on. The library-specific documents container is emitted only under understanding.
var documentBlobAccountEnv = ((documentUnderstandingEnabled || inlineDocumentComputeEnabled) && !empty(documentBlobAccountUrl)) ? [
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

// Code interpreter endpoint (base url + model + scoped credential) is shared by library
// compute AND the inline-attachment code interpreter, so it is emitted when EITHER
// is on (and a base url is supplied). Emitted once here to avoid duplicate env keys
// when both features are enabled; non-empty gating keeps the default-OFF posture.
var hasCodeInterpreterKey = codeInterpreterAuthMode == 'api_key' && (!empty(codeInterpreterApiKey) || contains(inheritedSecretNames, 'code-interpreter-api-key'))
var codeInterpreterSecrets = hasCodeInterpreterKey ? [
  {
    name: 'code-interpreter-api-key'
    value: codeInterpreterApiKey
  }
] : []
var computeCiEnv = (((documentUnderstandingEnabled && documentComputeEnabled) || inlineDocumentComputeEnabled) && !empty(codeInterpreterBaseUrl)) ? concat([
  {
    name: 'AI4IA_CODE_INTERPRETER_BASE_URL'
    value: codeInterpreterBaseUrl
  }
  {
    name: 'AI4IA_CODE_INTERPRETER_MODEL'
    value: codeInterpreterModel
  }
  {
    name: 'AI4IA_CODE_INTERPRETER_AUTH_MODE'
    value: codeInterpreterAuthMode
  }
], hasCodeInterpreterKey ? [
  {
    name: 'AI4IA_CODE_INTERPRETER_API_KEY'
    secretRef: 'code-interpreter-api-key'
  }
] : []) : []

var computeEnv = (documentUnderstandingEnabled && documentComputeEnabled) ? [
  {
    name: 'AI4IA_DOCUMENT_COMPUTE_ENABLED'
    value: 'true'
  }
] : []

// Raw-file compute (default OFF). Only meaningful when the library code interpreter
// is actually running, so it is gated on the same conditions as computeCiEnv rather
// than on its own flag alone — that keeps the flag from being independently "on" in
// an environment where nothing reads it. Ineligible files fall back to parsed text.
var computeRawFilesEnv = (codeInterpreterRawFilesEnabled && documentUnderstandingEnabled && documentComputeEnabled && !empty(codeInterpreterBaseUrl)) ? [
  {
    name: 'AI4IA_CODE_INTERPRETER_RAW_FILES_ENABLED'
    value: 'true'
  }
] : []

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

// Inline-attachment code interpreter (default OFF). Emits its enable flag + the
// dedicated ephemeral container name only when on; the code_interpreter endpoint it
// uses comes from computeCiEnv above, and the blob account from documentBlobAccountEnv.
var inlineComputeEnv = inlineDocumentComputeEnabled ? [
  {
    name: 'AI4IA_INLINE_DOCUMENT_COMPUTE_ENABLED'
    value: 'true'
  }
  {
    name: 'AI4IA_INLINE_ATTACHMENT_BLOB_CONTAINER'
    value: inlineAttachmentBlobContainer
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

// Always emit the Boolean so a deployed API can never fall back to an implicit
// default; storage and limits reach the API only while the feature is on.
var photoAvatarEnv = concat([
  {
    name: 'AI4IA_PHOTO_AVATARS_ENABLED'
    value: string(photoAvatarsEnabled)
  }
], photoAvatarsEnabled ? [
  {
    name: 'AI4IA_PHOTO_AVATAR_BLOB_ACCOUNT_URL'
    value: photoAvatarBlobAccountUrl
  }
  {
    name: 'AI4IA_PHOTO_AVATAR_BLOB_CONTAINER'
    value: photoAvatarBlobContainer
  }
  {
    name: 'AI4IA_PHOTO_AVATAR_MAX_PER_USER'
    value: string(photoAvatarMaxPerUser)
  }
  {
    name: 'AI4IA_PHOTO_AVATAR_MAX_CREATIONS_PER_DAY'
    value: string(photoAvatarMaxCreationsPerDay)
  }
  {
    name: 'AI4IA_PHOTO_AVATAR_LIVE_MAX_MINUTES_PER_SESSION'
    value: string(photoAvatarLiveMaxMinutesPerSession)
  }
  {
    name: 'AI4IA_PHOTO_AVATAR_LIVE_IDLE_TIMEOUT_SECONDS'
    value: string(photoAvatarLiveIdleTimeoutSeconds)
  }
] : [])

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

// Admin dashboard resource-metric panels. The regional batch-metrics endpoint and
// the container-app and Cosmos ids always resolve; the search id is only emitted
// when that resource is deployed (empty -> the api leaves that env var unset and
// the panel stays 'unavailable').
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

// Official MCP plane (default-OFF). The APIM subscription key is held as a
// Container App secret and referenced by env only when the feature is on AND a key
// is supplied; the gateway URL is a plain env var. config.validate_runtime fails
// closed if enabled without both, so this only emits the enable flag alongside
// them. When off, nothing is emitted and the path is byte-for-byte inert.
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

var claudeEnv = claudeEnabled ? [
  {
    name: 'AI4IA_CLAUDE_ENABLED'
    value: 'true'
  }
  {
    name: 'AI4IA_CLAUDE_EXTERNAL_ENABLED'
    value: string(claudeExternalEnabled)
  }
  {
    name: 'AI4IA_CLAUDE_GATEWAY_ENABLED'
    value: string(claudeGatewayEnabled)
  }
] : []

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
    name: 'AI4IA_MODEL_GATEWAY_URL'
    value: modelGatewayUrl
  }
  {
    name: 'AI4IA_MODEL_GATEWAY_ALLOWED_HOSTS'
    value: modelGatewayAllowedHosts
  }
  {
    name: 'AI4IA_MODEL_GATEWAY_AUTH_MODE'
    value: modelGatewayAuthMode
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
], openapiEnv, claudeEnv, toolApprovalEnv, groupPolicyEnv, hardQuotaEnv, sessionDeletionEnv, gatewayKeyEnv, sharedGatewayEnv, realtimeGatewayKeyEnv, realtimeGaEnv, speechVoiceLiveGatewayKeyEnv, entraEnv, memoryEnv, summarizationEnv, adminEnv, realtimeEnv, speechVoiceLiveEnv, documentEnv, documentBlobAccountEnv, computeEnv, computeCiEnv, computeRawFilesEnv, durableWorkflowsEnv, workflowAutomationEnv, inlineComputeEnv, mediaFeatureEnv, imageEnv, photoAvatarEnv, searchEnv, customToolsEnv, officialMcpEnv, webSearchEnv, resourceMetricsEnv, logAnalyticsEnv)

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
      secrets: inheritsSecrets ? concat(inheritedSecrets, sharedGatewayManifestSecrets) : concat(gatewaySecrets, realtimeGatewaySecrets, realtimeGaGatewaySecrets, speechVoiceLiveGatewaySecrets, codeInterpreterSecrets, adminSecrets, webIqSecrets, officialMcpSecrets, sharedGatewayManifestSecrets)
      // Single mode emits no traffic block (unchanged). Multiple mode always names
      // the pinned revision so an omitted rule never defaults to the newest revision.
      ingress: union({
        // External for v1 so the api is directly testable before the web app
        // exists. Flip to internal once web is the only public frontend.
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
