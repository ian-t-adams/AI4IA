// Governed model data plane:
// HTTP/SSE callers -> SimpleL7Proxy -> APIM -> catalog-driven Foundry backends.
// Realtime WebSockets deliberately bypass the proxy through a separately scoped
// APIM API because SimpleL7Proxy is an HTTP/SSE worker, not a WebSocket proxy.
// Gateway ownership requires prior adoption. All declarations below are existing
// references; retained routing/configuration inputs do not apply gateway changes.
@description('Location for the gateway resources.')
#disable-next-line no-unused-params
param location string

@description('Tags applied to all resources.')
#disable-next-line no-unused-params
param tags object

@description('Environment name (e.g. ai4ia-dev).')
param environmentName string

@description('Existing gateway proxy. Empty preserves the legacy derived name.')
param existingProxyAppName string = ''

@description('Resource group of the existing gateway-owned model/Speech accounts.')
param foundryResourceGroupName string = resourceGroup().name

@description('Workload token (e.g. ai4ia). APIM child entities share one flat namespace per service, so every product/subscription name below is derived from this token -- a second workload on the same shared gateway would otherwise collide on all of them.')
param workload string

@description('Container Apps managed environment resource ID.')
#disable-next-line no-unused-params
param containerEnvId string

@description('Name of the shared active Basic v2 APIM service.')
param sharedApimName string

@description('Resource ID of the shared active Basic v2 APIM service.')
param sharedApimResourceId string

@description('Gateway base URL of the shared active Basic v2 APIM service.')
param sharedApimGatewayUrl string

@description('System-assigned managed identity principalId of the shared active Basic v2 APIM service.')
#disable-next-line no-unused-params
param sharedApimPrincipalId string

@description('Central Log Analytics workspace resource ID for diagnostic settings.')
#disable-next-line no-unused-params
param logAnalyticsWorkspaceId string

@description('Resource ID of the proxy user-assigned identity.')
#disable-next-line no-unused-params
param proxyIdentityResourceId string

@description('Client ID of the proxy user-assigned identity.')
param proxyIdentityClientId string

@description('ACR login server the proxy image is pulled from.')
#disable-next-line no-unused-params
param acrLoginServer string

@description('Container image for the proxy; azd replaces the default with the built /proxy image.')
#disable-next-line no-unused-params
param proxyImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Catalog-driven Foundry backends: region, endpoint, and accountName.')
param foundryBackends array

param claudeEnabled bool = false
param claudeExternalEnabled bool = false
param claudeGatewayEnabled bool = false
param claudeGatewayUrl string = ''

@secure()
#disable-next-line no-unused-params
param claudeGatewayApiKey string = ''

@description('Validated operator binding. Never merged into source-region Foundry backends or source RBAC loops.')
param claudeBinding object = {}

@minLength(1)
@description('Foundry endpoint in the deployment primary region, used only as the non-looping APIM service URL fallback.')
param primaryFoundryEndpoint string

@description('Application Insights connection string for proxy telemetry.')
param appInsightsConnectionString string

@description('App Configuration endpoint used for managed-identity hot reload.')
param appConfigEndpoint string = ''

@description('Optional App Configuration label for this proxy deployment.')
param appConfigLabel string = ''

@minValue(10)
@description('Warm-setting refresh interval in seconds.')
param appConfigRefreshIntervalSeconds int = 30

@description('Enable priority-key mapping and reserved workers. Default OFF.')
param proxyPrioritiesEnabled bool = false

@description('Reserved workers in priority:count format. Used only when priorities are enabled.')
param proxyPriorityWorkers string = ''

@minValue(1)
@description('SimpleL7Proxy worker count per replica.')
param proxyWorkers int = 10

@minValue(1)
@description('Keep at least one proxy replica warm because the synchronous queue is in-memory per replica.')
#disable-next-line no-unused-params
param proxyMinReplicas int = 1

@minValue(1)
@description('Maximum proxy replicas.')
#disable-next-line no-unused-params
param proxyMaxReplicas int = 3

@description('Custom domain bound to the proxy ingress (empty disables custom-domain binding).')
param customDomain string = ''

@description('Existing Azure-managed certificate name to adopt (empty derives a stable name).')
param managedCertificateName string = ''

@description('Container Apps managed environment name (parent of the managed certificate).')
param containerEnvName string

@description('Provision the additive Speech Voice Live APIM API, subscription, named values, and account-scoped RBAC. Default OFF.')
param speechVoiceLiveEnabled bool = false

@description('Stage the separate GA Realtime WebSocket API and API-scoped subscription on the shared APIM. Default OFF; does not select the protocol or change any model deployment.')
param realtimeGaEnabled bool = false

@description('Stage the isolated one-attempt v1 HTTP API, three exact POST operations and API-scoped proxy subscription on the existing APIM. Default OFF; never supplies runtime capability verification.')
param gatewayAttemptsV1Staged bool = false

@description('Name of the existing AIServices account Speech Voice Live routes to. This is the SAME account already used as a Foundry model backend (see foundryBackends); no new AIServices account is created for this capability.')
param speechVoiceLiveAccountName string

@minLength(1)
@description('Endpoint of the existing AIServices account Speech Voice Live routes to (https://<account>.cognitiveservices.azure.com/ or the .services.ai.azure.com equivalent). Converted to WSS and combined with the fixed /voice-live/realtime path; never a user-suppliable value.')
param speechVoiceLiveAccountEndpoint string

@description('Managed-identity audience (APIM authentication-managed-identity "resource", without the /.default suffix) APIM authenticates to the Speech Voice Live AIServices account with. Defaults to the audience the azure-ai-voicelive SDK requests by default (https://ai.azure.com/.default) for the fixed api-version this module pins. Kept overridable via a named value (never caller-influenced) so a future api-version or account can move it without a code change.')
#disable-next-line no-unused-params
param speechVoiceLiveManagedIdentityAudience string = 'https://ai.azure.com'

@description('Provision the dedicated Code Interpreter Responses/Files API and API-scoped FastAPI subscription on the shared APIM. Default OFF.')
param codeInterpreterEnabled bool = false

@description('Exact primary-region deployment accepted by the Code Interpreter APIM policy.')
#disable-next-line no-unused-params
param codeInterpreterModel string

@description('Provision the exact-operation photo avatar APIM API, its API-scoped proxy subscription, the avatar project named value and the dedicated proxy host. Default OFF.')
param photoAvatarsEnabled bool = false

@description('Endpoint of the catalog home account (infra/voice-providers.json photoAvatars.homeRegion) that owns the photo avatar project. The generated policy routes to the same account through its foundry-<region>-endpoint named value.')
#disable-next-line no-unused-params
param photoAvatarAccountEndpoint string = ''

@description('Foundry project in the home account that owns the {project}_PhotoAvatar avatar project. Required when photoAvatarsEnabled.')
#disable-next-line no-unused-params
param photoAvatarProjectName string = ''

// APIM child entities (products, subscriptions) live in one flat namespace per APIM
// service. This gateway is a shared plane intended to front more than one workload,
// so each name is derived from ${workload} rather than hardcoded. For workload
// 'ai4ia' these still emit the original 'ai4ia-*' names, so an existing deployment
// sees no resource replacement and no subscription-key rotation.
var proxyModelSubscriptionName = '${workload}-proxy-models'
var proxyAttemptsSubscriptionName = '${workload}-proxy-attempts-v1'
var proxyIngressProductName = '${workload}-proxy-ingress'
var proxyIngressSubscriptionName = '${workload}-api-proxy-ingress'
var realtimeSubscriptionName = '${workload}-api-realtime'
var realtimeGaSubscriptionName = '${workload}-api-realtime-ga'
var speechVoiceLiveSubscriptionName = '${workload}-api-speech-voice-live'
var codeInterpreterSubscriptionName = '${workload}-api-code-interpreter'
var proxyPhotoAvatarSubscriptionName = '${workload}-proxy-photo-avatars'

var foundryBase = endsWith(primaryFoundryEndpoint, '/') ? primaryFoundryEndpoint : '${primaryFoundryEndpoint}/'
#disable-next-line no-unused-vars
var foundryOpenAiUrl = '${foundryBase}openai'
#disable-next-line no-unused-vars
var primaryFoundryRealtimeWssUrl = '${replace(endsWith(primaryFoundryEndpoint, '/') ? substring(primaryFoundryEndpoint, 0, max(length(primaryFoundryEndpoint) - 1, 0)) : primaryFoundryEndpoint, 'https://', 'wss://')}/openai/realtime'
#disable-next-line no-unused-vars
var primaryFoundryRealtimeGaWssUrl = '${replace(foundryBase, 'https://', 'wss://')}openai/v1/realtime'
// Speech Voice Live's backend host, independent of the foundryBackends loop
// above (that loop drives Azure OpenAI realtime routing across every region).
// The same underlying AIServices account may coincide with one of those
// backends, but this module never assumes that -- it only ever talks to the
// account named by speechVoiceLiveAccountName/-Endpoint.
var speechVoiceLiveAccountBase = endsWith(speechVoiceLiveAccountEndpoint, '/') ? substring(speechVoiceLiveAccountEndpoint, 0, max(length(speechVoiceLiveAccountEndpoint) - 1, 0)) : speechVoiceLiveAccountEndpoint
#disable-next-line no-unused-vars
var speechVoiceLiveWssBase = replace(speechVoiceLiveAccountBase, 'https://', 'wss://')
var proxyAppName = empty(existingProxyAppName) ? 'ca-proxy-${environmentName}' : existingProxyAppName
var proxyContainerConfig = loadJsonContent('../proxy-container-config.json')

// Retain the source policy inputs without applying them to gateway-owned resources.
#disable-next-line no-unused-vars
var retainedRoutingPolicies = [
  loadTextContent('../policies/realtime-routing.xml')
  loadTextContent('../policies/realtime-ga-routing.xml')
  loadTextContent('../policies/code-interpreter-routing.xml')
  replace(loadTextContent('../policies/photo-avatars.xml'), '__AI4IA_PHOTO_AVATAR_SUBSCRIPTION_ID__', proxyPhotoAvatarSubscriptionName)
  loadTextContent('../policies/speech-voice-live.xml')
]

// ---------------- APIM trust boundary ----------------
// The shared Basic v2 APIM is created and owned by apimcore.bicep; this module
// only attaches the model, realtime, and Speech Voice Live children to it.
resource sharedApim 'Microsoft.ApiManagement/service@2024-06-01-preview' existing = {
  name: sharedApimName
}

// Backend catalog shards. The count here MUST equal CATALOG_FRAGMENT_COUNT in
// scripts/gen-gateway-policy.py: loadTextContent requires literal paths, so this
// list cannot be generated, and Bicep deploys only what it lists. A shard the
// generator writes but this list omits would drop its models from routing with
// no error. scripts/tests/test_gateway_policy.py pins the two together.
// Shards beyond what the catalog currently needs hold an empty JObject and merge
// as a no-op, so spare capacity costs nothing but a tiny fragment resource.
var endpointSelectionFragmentDefinitions = [
  {
    baseName: 'endpoint_selection_catalog_0_32'
    description: 'Generated model/deployment catalog chunk 0 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-0.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_1_32'
    description: 'Generated model/deployment catalog chunk 1 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-1.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_2_32'
    description: 'Generated model/deployment catalog chunk 2 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-2.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_3_32'
    description: 'Generated model/deployment catalog chunk 3 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-3.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_4_32'
    description: 'Generated model/deployment catalog chunk 4 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-4.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_5_32'
    description: 'Generated model/deployment catalog chunk 5 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-5.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_6_32'
    description: 'Generated model/deployment catalog chunk 6 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-6.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_7_32'
    description: 'Generated model/deployment catalog chunk 7 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-7.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_8_32'
    description: 'Generated model/deployment catalog chunk 8 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-8.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_9_32'
    description: 'Generated model/deployment catalog chunk 9 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-9.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_10_32'
    description: 'Generated model/deployment catalog chunk 10 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-10.xml')
  }
  {
    baseName: 'endpoint_selection_catalog_11_32'
    description: 'Generated model/deployment catalog chunk 11 for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints-catalog-11.xml')
  }
  {
    baseName: 'endpoint_selection_setup_32'
    description: 'Generated model routing setup for SimpleL7Proxy.'
    value: loadTextContent('../policies/simplel7proxy-endpoints.xml')
  }
]

var priorityPolicyFragmentDefinitions = [
  {
    baseName: 'simplel7proxy_inbound_pre_32'
    description: 'SimpleL7Proxy inbound policies before model catalog initialization.'
    value: loadTextContent('../policies/simplel7proxy_inbound_pre_32.xml')
  }
  {
    baseName: 'simplel7proxy_inbound_post_32'
    description: 'SimpleL7Proxy inbound policies after model catalog initialization.'
    value: loadTextContent('../policies/simplel7proxy_inbound_post_32.xml')
  }
  {
    baseName: 'simplel7proxy_backend_32'
    description: 'SimpleL7Proxy backend retry and routing policies.'
    value: loadTextContent('../policies/simplel7proxy_backend_32.xml')
  }
  {
    baseName: 'simplel7proxy_outbound_32'
    description: 'SimpleL7Proxy outbound policies.'
    value: loadTextContent('../policies/simplel7proxy_outbound_32.xml')
  }
  {
    baseName: 'simplel7proxy_on_error_32'
    description: 'SimpleL7Proxy error handling policies.'
    value: loadTextContent('../policies/simplel7proxy_on_error_32.xml')
  }
]

var modelPolicyFragmentDefinitions = concat(
  endpointSelectionFragmentDefinitions,
  priorityPolicyFragmentDefinitions,
  [
    {
      baseName: 'claude_auth_v1'
      description: 'Default-off external Claude authentication; ordinary routes retain system identity.'
      value: claudeEnabled && claudeGatewayEnabled && !claudeExternalEnabled
        ? loadTextContent('../policies/claude-gateway-auth.xml')
        : (claudeEnabled && claudeExternalEnabled && !claudeGatewayEnabled ? loadTextContent('../policies/claude-federated-auth.xml') : loadTextContent('../policies/claude-disabled.xml'))
    }
  ]
)

// Normalize checkout-specific CRLF before content-addressing and deployment.
// LF inputs are unchanged, so existing Linux/GitHub fragment names stay stable.
var normalizedModelPolicyFragmentDefinitions = [for definition in modelPolicyFragmentDefinitions: {
  baseName: definition.baseName
  description: definition.description
  value: replace(definition.value, '\r\n', '\n')
}]

// Content-addressed names prevent mixed generations during incremental deploys.
// Superseded generations are retained for rollback and cleaned up only through
// the explicit post-stabilization procedure in docs/runbooks/deployment.md.
var modelApiPolicyTemplate = loadTextContent('../policies/simplel7proxy-priority-policy.xml')
#disable-next-line no-unused-vars
var modelApiPolicyValue = reduce(
  normalizedModelPolicyFragmentDefinitions,
  modelApiPolicyTemplate,
  (policy, definition) => replace(
    policy,
    definition.baseName,
    '${definition.baseName}-${uniqueString(definition.value)}'
  )
)

#disable-next-line no-unused-vars
var attemptsApiPolicyValue = reduce(
  normalizedModelPolicyFragmentDefinitions,
  replace(loadTextContent('../policies/attempts-v1-policy.xml'), '__AI4IA_ATTEMPTS_SUBSCRIPTION_ID__', proxyAttemptsSubscriptionName),
  (policy, definition) => replace(
    policy,
    definition.baseName,
    '${definition.baseName}-${uniqueString(definition.value)}'
  )
)

var attemptsOperations = [
  { name: 'responses', path: '/openai/responses', deployment: false }
  { name: 'chat-completions', path: '/openai/deployments/{deployment}/chat/completions', deployment: true }
  { name: 'embeddings', path: '/openai/deployments/{deployment}/embeddings', deployment: true }
]

var modelMethods = [
  'POST'
  'GET'
  'PUT'
  'PATCH'
  'DELETE'
]

// APIM is the only identity granted normal model access by this module.
var openAiUserRoleId = '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
var cognitiveUserRoleId = 'a97b65f3-24c7-4388-baec-2e87135dc908'
var foundryUserRoleId = '53ca6127-db72-4b80-b1b0-d745d6d5456d'

resource foundryAccounts 'Microsoft.CognitiveServices/accounts@2025-04-01-preview' existing = [for backend in foundryBackends: {
  scope: resourceGroup(foundryResourceGroupName)
  name: backend.accountName
}]

// ---------------- Basic v2 APIM model + realtime plane ----------------
// These resources attach the active HTTP/SSE and realtime configuration to the
// shared Basic v2 APIM adopted by apimcore.bicep.
#disable-next-line no-unused-existing-resources
resource sharedFoundryEndpointValues 'Microsoft.ApiManagement/service/namedValues@2024-05-01' existing = [for backend in foundryBackends: {
  parent: sharedApim
  name: 'foundry-${backend.region}-endpoint'
}]

// Foundry Models sold directly by Azure use the account's services.ai host
// rather than its Azure OpenAI-compatible cognitiveservices endpoint.
#disable-next-line no-unused-existing-resources
resource sharedFoundryServicesEndpointValues 'Microsoft.ApiManagement/service/namedValues@2024-05-01' existing = [for backend in foundryBackends: {
  parent: sharedApim
  name: 'foundry-${backend.region}-services-endpoint'
}]

// Disabled routes fail before authentication. These inert endpoint values satisfy
// the catalog fragment references without introducing a reachable fallback.
var claudeNamedValues = {
  'claude-target-endpoint': claudeGatewayEnabled ? claudeGatewayUrl : (claudeExternalEnabled ? 'https://${claudeBinding.targetAccountName}.services.ai.azure.com' : 'https://disabled.invalid')
  'claude-gateway-url': claudeGatewayEnabled ? claudeGatewayUrl : 'https://disabled.invalid'
  'claude-target-tenant': claudeExternalEnabled ? claudeBinding.targetTenantId : 'disabled'
  'claude-app-client': claudeExternalEnabled ? claudeBinding.applicationClientId : 'disabled'
  'claude-uami-client': claudeExternalEnabled ? claudeBinding.sourceIdentityClientId : 'disabled'
  'claude-proxy-subscription': proxyModelSubscriptionName
}
#disable-next-line no-unused-existing-resources
resource claudeBindingValues 'Microsoft.ApiManagement/service/namedValues@2024-05-01' existing = [for item in items(claudeNamedValues): {
  parent: sharedApim
  name: item.key
}]

// Common backend policy references must resolve even while this mode is off.
#disable-next-line no-unused-existing-resources
resource claudeGatewayKey 'Microsoft.ApiManagement/service/namedValues@2024-05-01' existing = {
  parent: sharedApim
  name: 'claude-gateway-key'
}

// WebSocket APIs require a WSS backend. The catalog policy references only these
// named values, so account endpoints stay catalog-derived and never hard-coded.
#disable-next-line no-unused-existing-resources
resource sharedRealtimeWssEndpointValues 'Microsoft.ApiManagement/service/namedValues@2024-05-01' existing = [for backend in foundryBackends: {
  parent: sharedApim
  name: 'foundry-${backend.region}-realtime-wss-endpoint'
}]

#disable-next-line no-unused-existing-resources
resource sharedModelPolicyFragments 'Microsoft.ApiManagement/service/policyFragments@2024-05-01' existing = [for definition in normalizedModelPolicyFragmentDefinitions: {
  parent: sharedApim
  name: '${definition.baseName}-${uniqueString(definition.value)}'
}]

resource sharedModelsApi 'Microsoft.ApiManagement/service/apis@2024-05-01' existing = {
  parent: sharedApim
  name: 'openai'
}

#disable-next-line no-unused-existing-resources
resource sharedModelOperations 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' existing = [for method in modelMethods: {
  parent: sharedModelsApi
  name: 'proxy-${toLower(method)}'
}]

#disable-next-line no-unused-existing-resources
resource sharedModelsApiPolicy 'Microsoft.ApiManagement/service/apis/policies@2024-05-01' existing = {
  parent: sharedModelsApi
  name: 'policy'
}

// This scoped key is injected only into SimpleL7Proxy's Host1 configuration.
resource sharedProxyModelSubscription 'Microsoft.ApiManagement/service/subscriptions@2024-05-01' existing = {
  parent: sharedApim
  name: proxyModelSubscriptionName
}

// No wildcard or legacy product membership. A pre-v1 APIM has no route here;
// this subscription cannot authenticate a prefix-stripped legacy /openai call.
resource sharedAttemptsApi 'Microsoft.ApiManagement/service/apis@2024-05-01' existing = if (gatewayAttemptsV1Staged) {
  parent: sharedApim
  name: 'ai4ia-attempts-v1'
}

#disable-next-line no-unused-existing-resources
resource sharedAttemptsOperations 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' existing = [for operation in attemptsOperations: if (gatewayAttemptsV1Staged) {
  parent: sharedAttemptsApi
  name: operation.name
}]

#disable-next-line no-unused-existing-resources
resource sharedAttemptsApiPolicy 'Microsoft.ApiManagement/service/apis/policies@2024-05-01' existing = if (gatewayAttemptsV1Staged) {
  parent: sharedAttemptsApi
  name: 'policy'
}

resource sharedProxyAttemptsSubscription 'Microsoft.ApiManagement/service/subscriptions@2024-05-01' existing = if (gatewayAttemptsV1Staged) {
  parent: sharedApim
  name: proxyAttemptsSubscriptionName
}

// The API-to-proxy credential is deliberately an APIM subscription to a product
// with no APIs. It authenticates only at SimpleL7Proxy and cannot invoke models.
#disable-next-line no-unused-existing-resources
resource sharedProxyIngressProduct 'Microsoft.ApiManagement/service/products@2024-05-01' existing = {
  parent: sharedApim
  name: proxyIngressProductName
}

resource sharedProxyIngressSubscription 'Microsoft.ApiManagement/service/subscriptions@2024-05-01' existing = {
  parent: sharedApim
  name: proxyIngressSubscriptionName
}

// A WebSocket API has APIM's generated onHandshake operation; no HTTP GET
// operation is declared here. serviceUrl and the routing policy use WSS exactly.
resource sharedRealtimeApi 'Microsoft.ApiManagement/service/apis@2024-05-01' existing = {
  parent: sharedApim
  name: 'openai-realtime'
}

// APIM does not allow policies at API scope for WebSocket APIs. It creates the
// immutable onHandshake operation with the API; attach supported policies there.
resource sharedRealtimeHandshake 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' existing = {
  parent: sharedRealtimeApi
  name: 'onHandshake'
}

#disable-next-line no-unused-existing-resources
resource sharedRealtimeApiPolicy 'Microsoft.ApiManagement/service/apis/operations/policies@2024-05-01' existing = {
  parent: sharedRealtimeHandshake
  name: 'policy'
}

resource sharedApiRealtimeSubscription 'Microsoft.ApiManagement/service/subscriptions@2024-05-01' existing = {
  parent: sharedApim
  name: realtimeSubscriptionName
}

// Each WebSocket API has one immutable, generated onHandshake operation:
// https://learn.microsoft.com/azure/api-management/websocket-api#onhandshake-operation
// A second URL needs a second API, not an HTTP operation or a widened legacy key.
resource sharedRealtimeGaApi 'Microsoft.ApiManagement/service/apis@2024-05-01' existing = if (realtimeGaEnabled) {
  parent: sharedApim
  name: 'openai-realtime-ga'
}

resource sharedRealtimeGaHandshake 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' existing = if (realtimeGaEnabled) {
  parent: sharedRealtimeGaApi
  name: 'onHandshake'
}

#disable-next-line no-unused-existing-resources
resource sharedRealtimeGaApiPolicy 'Microsoft.ApiManagement/service/apis/operations/policies@2024-05-01' existing = if (realtimeGaEnabled) {
  parent: sharedRealtimeGaHandshake
  name: 'policy'
}

resource sharedApiRealtimeGaSubscription 'Microsoft.ApiManagement/service/subscriptions@2024-05-01' existing = if (realtimeGaEnabled) {
  parent: sharedApim
  name: realtimeGaSubscriptionName
}

// ---------------- Code Interpreter (additive, isolated) ----------------
// Responses and Files stay stateful Foundry surfaces, so they bypass
// SimpleL7Proxy but no longer bypass APIM. FastAPI holds only this API-scoped key;
// APIM strips it, fixes the backend/model contract, and authenticates with MI.
#disable-next-line no-unused-existing-resources
resource codeInterpreterFoundryEndpointValue 'Microsoft.ApiManagement/service/namedValues@2024-05-01' existing = if (codeInterpreterEnabled) {
  parent: sharedApim
  name: 'code-interpreter-foundry-endpoint'
}

#disable-next-line no-unused-existing-resources
resource codeInterpreterModelValue 'Microsoft.ApiManagement/service/namedValues@2024-05-01' existing = if (codeInterpreterEnabled) {
  parent: sharedApim
  name: 'code-interpreter-model'
}

resource sharedCodeInterpreterApi 'Microsoft.ApiManagement/service/apis@2024-05-01' existing = if (codeInterpreterEnabled) {
  parent: sharedApim
  name: 'code-interpreter'
}

#disable-next-line no-unused-existing-resources
resource sharedCodeInterpreterResponsesOperation 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' existing = if (codeInterpreterEnabled) {
  parent: sharedCodeInterpreterApi
  name: 'code-interpreter-responses'
}

#disable-next-line no-unused-existing-resources
resource sharedCodeInterpreterFilesOperation 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' existing = if (codeInterpreterEnabled) {
  parent: sharedCodeInterpreterApi
  name: 'code-interpreter-files-create'
}

#disable-next-line no-unused-existing-resources
resource sharedCodeInterpreterFileDeleteOperation 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' existing = if (codeInterpreterEnabled) {
  parent: sharedCodeInterpreterApi
  name: 'code-interpreter-file-delete'
}

#disable-next-line no-unused-existing-resources
resource sharedCodeInterpreterApiPolicy 'Microsoft.ApiManagement/service/apis/policies@2024-05-01' existing = if (codeInterpreterEnabled) {
  parent: sharedCodeInterpreterApi
  name: 'policy'
}

resource sharedCodeInterpreterSubscription 'Microsoft.ApiManagement/service/subscriptions@2024-05-01' existing = if (codeInterpreterEnabled) {
  parent: sharedApim
  name: codeInterpreterSubscriptionName
}

// ---------------- Custom photo avatars (default OFF, isolated) ----------------
// Exact operations only: no wildcard, no list, no inherited base policies. The
// generated policy (scripts/gen-voice-provider-catalog.py) binds this API-scoped
// subscription, admits only AI4IA-issued avatar ids, owns the avatar project
// body and provider paths, authenticates with the APIM system identity (whose
// Cognitive Services User role on every regional account comes from
// sharedApimCognitiveUsers) and forwards exactly once. Only SimpleL7Proxy holds
// the key; FastAPI reaches it through its existing proxy-ingress credential.
var photoAvatarOperations = [
  { name: 'photo-avatar-features', method: 'GET', path: '/features', avatar: false }
  { name: 'photo-avatar-project-read', method: 'GET', path: '/project', avatar: false }
  { name: 'photo-avatar-project-create', method: 'PUT', path: '/project', avatar: false }
  { name: 'photo-avatar-create', method: 'PUT', path: '/photoavatars/{avatarId}', avatar: true }
  { name: 'photo-avatar-read', method: 'GET', path: '/photoavatars/{avatarId}', avatar: true }
  { name: 'photo-avatar-delete', method: 'DELETE', path: '/photoavatars/{avatarId}', avatar: true }
]

#disable-next-line no-unused-existing-resources
resource photoAvatarProjectValue 'Microsoft.ApiManagement/service/namedValues@2024-05-01' existing = if (photoAvatarsEnabled) {
  parent: sharedApim
  name: 'photo-avatar-project'
}

resource sharedPhotoAvatarApi 'Microsoft.ApiManagement/service/apis@2024-05-01' existing = if (photoAvatarsEnabled) {
  parent: sharedApim
  name: 'ai4ia-photo-avatars-v1'
}

#disable-next-line no-unused-existing-resources
resource sharedPhotoAvatarOperations 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' existing = [for operation in photoAvatarOperations: if (photoAvatarsEnabled) {
  parent: sharedPhotoAvatarApi
  name: operation.name
}]

#disable-next-line no-unused-existing-resources
resource sharedPhotoAvatarApiPolicy 'Microsoft.ApiManagement/service/apis/policies@2024-05-01' existing = if (photoAvatarsEnabled) {
  parent: sharedPhotoAvatarApi
  name: 'policy'
}

resource sharedProxyPhotoAvatarSubscription 'Microsoft.ApiManagement/service/subscriptions@2024-05-01' existing = if (photoAvatarsEnabled) {
  parent: sharedApim
  name: proxyPhotoAvatarSubscriptionName
}

// ---------------- Speech Voice Live (additive, isolated) ----------------
// A second, separately scoped realtime provider on the SAME Basic v2 APIM. It is
// entirely additive: it adds one new WebSocket API/path, one new subscription, and
// one new named-scoped role assignment; it does not modify, reparent, or share
// credentials with /openai/realtime, the model/MCP/proxy APIs, or their
// subscriptions above.
#disable-next-line no-unused-existing-resources
resource speechVoiceLiveWssEndpointValue 'Microsoft.ApiManagement/service/namedValues@2024-05-01' existing = if (speechVoiceLiveEnabled) {
  parent: sharedApim
  name: 'speech-voice-live-wss-endpoint'
}

#disable-next-line no-unused-existing-resources
resource speechVoiceLiveAudienceValue 'Microsoft.ApiManagement/service/namedValues@2024-05-01' existing = if (speechVoiceLiveEnabled) {
  parent: sharedApim
  name: 'speech-voice-live-mi-audience'
}

// A WebSocket API has APIM's generated onHandshake operation; no HTTP GET
// operation is declared here, matching the /openai/realtime pattern above.
resource sharedSpeechVoiceLiveApi 'Microsoft.ApiManagement/service/apis@2024-05-01' existing = if (speechVoiceLiveEnabled) {
  parent: sharedApim
  name: 'speech-voice-live-realtime'
}

// APIM does not allow policies at API scope for WebSocket APIs; it creates the
// immutable onHandshake operation with the API, as with sharedRealtimeHandshake.
resource sharedSpeechVoiceLiveHandshake 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' existing = if (speechVoiceLiveEnabled) {
  parent: sharedSpeechVoiceLiveApi
  name: 'onHandshake'
}

#disable-next-line no-unused-existing-resources
resource sharedSpeechVoiceLiveApiPolicy 'Microsoft.ApiManagement/service/apis/operations/policies@2024-05-01' existing = if (speechVoiceLiveEnabled) {
  parent: sharedSpeechVoiceLiveHandshake
  name: 'policy'
}

// Distinct, API-scoped subscription for FastAPI only. Its key cannot invoke
// /openai/realtime, the normal model API, MCP, or the proxy ingress product --
// each of those is a different subscription scope declared above.
resource sharedSpeechVoiceLiveSubscription 'Microsoft.ApiManagement/service/subscriptions@2024-05-01' existing = if (speechVoiceLiveEnabled) {
  parent: sharedApim
  name: speechVoiceLiveSubscriptionName
}

// Least privilege: Foundry data-plane roles are granted to the APIM system identity
// only, per Foundry account, so no other principal inherits model access.
#disable-next-line no-unused-existing-resources
resource sharedApimOpenAiUsers 'Microsoft.Authorization/roleAssignments@2022-04-01' existing = [for (backend, i) in foundryBackends: {
  name: guid(foundryAccounts[i].id, sharedApimResourceId, openAiUserRoleId)
  scope: foundryAccounts[i]
}]

#disable-next-line no-unused-existing-resources
resource sharedApimCognitiveUsers 'Microsoft.Authorization/roleAssignments@2022-04-01' existing = [for (backend, i) in foundryBackends: {
  name: guid(foundryAccounts[i].id, sharedApimResourceId, cognitiveUserRoleId)
  scope: foundryAccounts[i]
}]

// Speech Voice Live's own existing AIServices account reference. Declared
// separately from foundryAccounts[] (which is indexed by foundryBackends) so
// this grant is scoped ONLY to the one account Speech Voice Live is approved
// to reach, never broadened to every regional backend.
resource speechVoiceLiveAccount 'Microsoft.CognitiveServices/accounts@2025-04-01-preview' existing = if (speechVoiceLiveEnabled) {
  scope: resourceGroup(foundryResourceGroupName)
  name: speechVoiceLiveAccountName
}

// Voice Live 2026-04-10 requires both Cognitive Services User and Foundry User
// (formerly Azure AI User). sharedApimCognitiveUsers already grants the first
// role to every account in foundryBackends, including this selected account.
// Add only the second role here to avoid a duplicate role assignment tuple.
#disable-next-line no-unused-existing-resources
resource sharedApimSpeechVoiceLiveFoundryUser 'Microsoft.Authorization/roleAssignments@2022-04-01' existing = if (speechVoiceLiveEnabled) {
  name: guid(speechVoiceLiveAccount.id, sharedApimResourceId, foundryUserRoleId, 'speech-voice-live')
  scope: speechVoiceLiveAccount
}

// ---------------- SimpleL7Proxy Container App ----------------
// retryafter=false on every host keeps one tracked 5xx that carries APIM's
// retry-after-ms from blocking the single catch-all host, and with it every model,
// until that deadline. The flag was inert before the b0066b0e refresh.
#disable-next-line no-unused-vars
var hostEnv = concat([
  {
    name: 'Host1'
    value: 'host=${sharedApimGatewayUrl};mode=apim;probe=/openai/status;processor=OpenAI;api-key-header=Ocp-Apim-Subscription-Key;retryafter=false'
  }
  {
    name: 'Host1-api-key'
    secretRef: 'proxy-apim-subscription-key'
  }
], gatewayAttemptsV1Staged ? [
  {
    name: 'Host2'
    value: 'host=${sharedApimGatewayUrl};path=/ai4ia-attempts-v1;stripprefix=false;mode=apim;probe=/;processor=OpenAI;api-key-header=Ocp-Apim-Subscription-Key;retryafter=false'
  }
  {
    name: 'Host2-api-key'
    secretRef: 'proxy-apim-attempts-v1-key'
  }
] : [], photoAvatarsEnabled ? [
  // A named host, not Host3: the proxy stops reading numbered hosts at the first
  // gap, so Host3 would vanish whenever the conditional Host2 is absent. The exact
  // non-stripping path makes this the only candidate for avatar requests (the
  // catch-all Host1 is never tried) and probe=/ keeps the proxy from probing it.
  {
    name: 'Host-photoavatars'
    value: 'host=${sharedApimGatewayUrl};path=/ai4ia-photo-avatars-v1;stripprefix=false;mode=apim;probe=/;processor=OpenAI;api-key-header=Ocp-Apim-Subscription-Key;retryafter=false'
  }
  {
    name: 'Host-photoavatars-api-key'
    secretRef: 'proxy-apim-photo-avatars-key'
  }
] : [])

#disable-next-line no-unused-vars
var staticEnv = [
  { name: 'Port', value: '8080' }
  { name: 'Workers', value: string(proxyWorkers) }
  { name: 'MaxAttempts', value: '1' }
  { name: 'UseProfiles', value: 'false' }
  { name: 'AsyncModeEnabled', value: 'false' }
  { name: 'EVENT_LOGGERS', value: 'none' }
  // MUST be `PriorityWorkers` (plural). ConfigParser.ApplyEnv builds
  // PriorityWorkerDict -- the dictionary WorkerFactory actually reserves from --
  // by reading the plural key only. ProxyConfig also declares a SINGULAR
  // `PriorityWorker` string property, but nothing converts it into that
  // dictionary (it is absent from the ApplyDerivedSettingsFromConfigNames list),
  // so the singular name parses cleanly, validates, and is then silently
  // discarded. Verified against the vendored parser: with the singular name the
  // dict stays at its `2:1,3:1` default, which reserves NOTHING for band 1 --
  // the high band this deployment routes admins into. Empty is safe either way
  // (both names fall back to the default), so the disabled path is unchanged.
  { name: 'PriorityWorkers', value: proxyPrioritiesEnabled ? proxyPriorityWorkers : '' }
  { name: 'DefaultPriority', value: '2' }
  { name: 'ValidateAuthConfig', value: 'enabled=true;mode=key;header=S7P-KEY' }
  { name: 'ValidateAuthKey1', secretRef: 'api-proxy-inbound-key' }
  {
    name: 'StripRequestHeaders'
    value: string([
      'Authorization'
      'S7P-KEY'
      'X-AI4IA-App-Id'
      'X-AI4IA-User-Id'
      'X-UserProfile'
    ])
  }
  {
    name: 'StripResponseHeaders'
    value: string([
      'backendLog'
      'X-Policy-LastError'
    ])
  }
  // Removed after authentication and before the worker reads them: a caller must not
  // rewrite the admitted model or make the proxy log the request body or response lines.
  {
    name: 'DisallowedHeaders'
    value: string([
      'S7P-Model-Override'
      'S7PDEBUGBODY'
      'S7PDEBUGSTREAM'
    ])
  }
  { name: 'LogAllRequestHeaders', value: 'false' }
  { name: 'LogAllResponseHeaders', value: 'false' }
  { name: 'LogHeaders', value: '[]' }
  // ACA calls startup/readiness/liveness every 5/10/30 seconds. SimpleL7Proxy
  // classifies every successful hit as EventType.Probe, so its defaults fan each
  // healthy hit to console, App Insights, and the event logger. The event type
  // does not distinguish success from failure, so suppress it at all three
  // destinations rather than patching the vendored event path. ACA platform
  // health/restart metrics remain enabled below; circuit-breaker, exception, and
  // recovery warning logs remain routed.
  { name: 'LogToConsole', value: string(proxyContainerConfig.logging.logToConsole) }
  { name: 'LogToAI', value: string(proxyContainerConfig.logging.logToAI) }
  {
    name: 'LogToEvents'
    value: string(proxyContainerConfig.logging.logToEvents)
  }
  { name: 'AppInsightsConnectionString', value: appInsightsConnectionString }
  { name: 'AZURE_CLIENT_ID', value: proxyIdentityClientId }
  { name: 'CONTAINER_APP_NAME', value: proxyAppName }
]

#disable-next-line no-unused-vars
var appConfigEnv = empty(appConfigEndpoint) ? [] : concat([
  { name: 'AZURE_APPCONFIG_ENDPOINT', value: appConfigEndpoint }
  { name: 'AZURE_APPCONFIG_REFRESH_INTERVAL_SECONDS', value: string(appConfigRefreshIntervalSeconds) }
], empty(appConfigLabel) ? [] : [
  { name: 'AZURE_APPCONFIG_LABEL', value: appConfigLabel }
])

#disable-next-line no-unused-vars
var priorityEnv = proxyPrioritiesEnabled ? [
  { name: 'PriorityKeys', value: string(['high', 'standard', 'batch']) }
  { name: 'PriorityValues', value: string([1, 2, 3]) }
] : []

#disable-next-line no-unused-vars
var proxySecrets = concat([
  {
    name: 'proxy-apim-subscription-key'
    value: sharedProxyModelSubscription.listSecrets().primaryKey
  }
  {
    name: 'api-proxy-inbound-key'
    value: sharedProxyIngressSubscription.listSecrets().primaryKey
  }
], gatewayAttemptsV1Staged ? [
  {
    name: 'proxy-apim-attempts-v1-key'
    value: sharedProxyAttemptsSubscription!.listSecrets().primaryKey
  }
] : [], photoAvatarsEnabled ? [
  {
    name: 'proxy-apim-photo-avatars-key'
    value: sharedProxyPhotoAvatarSubscription!.listSecrets().primaryKey
  }
] : [])

var proxyManagedCertName = !empty(managedCertificateName) ? managedCertificateName : 'mc-${replace(customDomain, '.', '-')}'

resource managedEnv 'Microsoft.App/managedEnvironments@2024-10-02-preview' existing = {
  name: containerEnvName
}

resource proxyCert 'Microsoft.App/managedEnvironments/managedCertificates@2024-10-02-preview' existing = if (!empty(customDomain)) {
  parent: managedEnv
  name: proxyManagedCertName
}

#disable-next-line no-unused-vars
var proxyCustomDomains = empty(customDomain) ? [] : [
  {
    name: customDomain
    bindingType: 'SniEnabled'
    certificateId: proxyCert.id
  }
]

resource proxyApp 'Microsoft.App/containerApps@2024-10-02-preview' existing = {
  name: proxyAppName
}

// ---------------- Observability ----------------
#disable-next-line no-unused-existing-resources
resource proxyDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' existing = {
  name: 'to-log-analytics'
  scope: proxyApp
}

var proxyFqdn = toLower(proxyApp.properties.configuration.ingress.fqdn)
var proxyUrl = 'https://${proxyFqdn}'
var effectiveProxyIngressHosts = union(
  [ proxyFqdn ],
  empty(trim(customDomain)) ? [] : [ toLower(trim(customDomain)) ]
)

output proxyAppName string = proxyApp.name
output proxyUrl string = proxyUrl
output apimGatewayUrl string = sharedApimGatewayUrl
output proxyIngressUrl string = '${proxyUrl}/openai'
output proxyIngressHosts string = join(effectiveProxyIngressHosts, ',')
@secure()
output proxyIngressKey string = sharedProxyIngressSubscription.listSecrets().primaryKey
output realtimeGatewayUrl string = '${sharedApimGatewayUrl}/openai'
@secure()
output realtimeGatewayKey string = sharedApiRealtimeSubscription.listSecrets().primaryKey
output realtimeGaGatewayUrl string = realtimeGaEnabled ? '${sharedApimGatewayUrl}/openai/v1' : ''
@secure()
#disable-next-line BCP422
output realtimeGaGatewayKey string = realtimeGaEnabled ? sharedApiRealtimeGaSubscription.listSecrets().primaryKey : ''
output codeInterpreterGatewayUrl string = codeInterpreterEnabled ? '${sharedApimGatewayUrl}/code-interpreter' : ''
@secure()
#disable-next-line BCP422
output codeInterpreterGatewayKey string = codeInterpreterEnabled ? sharedCodeInterpreterSubscription.listSecrets().primaryKey : ''
// Speech Voice Live base URL intentionally omits /realtime (the relay appends
// it), matching the realtimeGatewayUrl convention above exactly.
output speechVoiceLiveGatewayUrl string = speechVoiceLiveEnabled ? '${sharedApimGatewayUrl}/speech/voice-live' : ''
@secure()
#disable-next-line BCP422
output speechVoiceLiveGatewayKey string = speechVoiceLiveEnabled ? sharedSpeechVoiceLiveSubscription.listSecrets().primaryKey : ''
