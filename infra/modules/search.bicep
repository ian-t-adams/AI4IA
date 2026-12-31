// Azure AI Search service for indexing/retrieval (owner-requested: "make an AI
// Search resource as we are going to ingest some items into a search index for
// ourselves"). Provisioned only when search is enabled; AAD-only (local/key auth
// disabled) so the api reaches the data plane via its managed identity + RBAC —
// no account keys, mirroring the keyless posture of Cosmos and the document
// storage account. Semantic ranker plan is a parameter (see semanticSearch).
@description('Region for Azure AI Search.')
param location string

@description('Tags for resources created by this module.')
param tags object

@description('Workload identifier used in resource names.')
param workload string

@description('Stable suffix for globally unique resource names.')
param uniqueSuffix string

@description('Object ID of the API managed identity for data access.')
param apiPrincipalId string

@description('Create the search service and grant the API access.')
param deploySearch bool = false

@description('Resource ID of the Log Analytics workspace for diagnostics.')
param logAnalyticsWorkspaceId string

@description('Azure AI Search pricing tier for a new service.')
@allowed([
  'free'
  'basic'
  'standard'
  'standard2'
  'standard3'
])
param sku string = 'standard'

@description('Semantic ranking plan: free has a monthly limit; standard charges per query.')
@allowed([
  'disabled'
  'free'
  'standard'
])
param semanticSearch string = 'standard'

@description('Number of replicas for query throughput and availability.')
param replicaCount int = 1

@description('Number of partitions for index storage and write throughput.')
param partitionCount int = 1

// Globally-unique, lowercase, 2-60 chars, alphanumeric + single dashes, no
// leading/trailing dash. uniqueString() returns a stable 13-char alphanumeric
// hash, so 'srch-ai4ia-<hash>' is well within bounds.
var searchName = toLower('srch-${workload}-${uniqueSuffix}')

// Data-plane RBAC role IDs. Index Data Contributor lets the api read/write
// documents in an index; Service Contributor lets it create/manage the index +
// indexers (needed to bootstrap an index from code).
var searchIndexDataContributorRoleId = '8ebe5a00-799e-43f5-93ac-243d3dce84a7' // Search Index Data Contributor
var searchServiceContributorRoleId = '7ca78c08-252a-4471-8644-bb5ff32d4ba0' // Search Service Contributor

resource search 'Microsoft.Search/searchServices@2023-11-01' = if (deploySearch) {
  name: searchName
  location: location
  tags: tags
  sku: {
    name: sku
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    replicaCount: replicaCount
    partitionCount: partitionCount
    hostingMode: 'default'
    publicNetworkAccess: 'enabled'
    // AAD-only: disable api keys so RBAC is the sole data-plane path.
    disableLocalAuth: true
    semanticSearch: semanticSearch
  }
}

resource apiSearchIndexDataRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deploySearch) {
  name: guid(search.id, apiPrincipalId, searchIndexDataContributorRoleId)
  scope: search
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', searchIndexDataContributorRoleId)
    principalId: apiPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource apiSearchServiceRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deploySearch) {
  name: guid(search.id, apiPrincipalId, searchServiceContributorRoleId)
  scope: search
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', searchServiceContributorRoleId)
    principalId: apiPrincipalId
    principalType: 'ServicePrincipal'
  }
}

// Stream the service operation logs (query/index admin activity) + all platform
// metrics (latency, throttled/total queries) to the central Log Analytics
// workspace. Only created with the service. Retention follows the workspace.
resource searchDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (deploySearch) {
  name: 'to-log-analytics'
  scope: search
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logs: [
      { category: 'OperationLogs', enabled: true }
    ]
    metrics: [
      { category: 'AllMetrics', enabled: true }
    ]
  }
}

output searchServiceName string = deploySearch ? searchName : ''
output searchEndpoint string = deploySearch ? 'https://${searchName}.search.windows.net' : ''
output searchId string = deploySearch ? search.id : ''
