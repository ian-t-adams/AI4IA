// Existing gateway-owned APIM (adopt first). AI4IA keeps the MCP product and
// subscription; the apps lane ignores the key. Legacy inputs are still accepted.
@description('Compatibility input. The existing APIM service keeps its region.')
#disable-next-line no-unused-params
param location string

@description('Compatibility input. This module does not change APIM service tags.')
#disable-next-line no-unused-params
param tags object

@description('Workload identifier used in resource names.')
param workload string

@description('Environment name used in resource names.')
param environmentName string

@description('Compatibility input. The gateway owner manages APIM diagnostics.')
#disable-next-line no-unused-params
param logAnalyticsWorkspaceId string

@description('Operator mailbox retained for compatibility. The gateway owner manages the APIM publisher.')
#disable-next-line no-unused-params
param apimPublisherEmail string

@description('Compatibility input. The gateway owner manages the publisher name.')
#disable-next-line no-unused-params
param apimPublisherName string = 'AI4IA'

@description('Stable suffix for globally unique resource names.')
param uniqueSuffix string

@description('Existing gateway-owned APIM service. Leave empty to use the derived name.')
param existingApimName string = ''

// APIM child entities live in one flat namespace per service. This plane is shared
// across workloads, so every child name must carry the workload token or a second
// workload silently collides with (and overwrites) this one's product/subscription.
// Derived, not hardcoded: for workload 'ai4ia' this still emits 'ai4ia-mcp', so
// existing deployments are unchanged and no subscription key is rotated.
var mcpProductName = '${workload}-mcp'

resource apim 'Microsoft.ApiManagement/service@2024-05-01' existing = {
  name: empty(existingApimName) ? take('apim-mcp-${workload}-${environmentName}-${uniqueSuffix}', 50) : existingApimName
}


// Scope the subscription to the MCP product even when enableOfficialMcp
// is false. Otherwise an older all-APIs subscription could authorize
// unrelated APIs on the shared service.
resource mcpProduct 'Microsoft.ApiManagement/service/products@2024-05-01' = {
  parent: apim
  name: mcpProductName
  properties: {
    displayName: 'AI4IA official MCP'
    description: 'Curated official MCP APIs only.'
    subscriptionRequired: true
    approvalRequired: false
    state: 'published'
  }
}

resource mcpSubscription 'Microsoft.ApiManagement/service/subscriptions@2024-05-01' = {
  parent: apim
  name: mcpProductName
  properties: {
    displayName: 'AI4IA backend MCP gateway'
    scope: '/products/${mcpProductName}'
    state: 'active'
    allowTracing: false
  }
  dependsOn: [
    mcpProduct
  ]
}

output apimName string = apim.name
output apimId string = apim.id
output gatewayUrl string = apim.properties.gatewayUrl
// Exported so mcpgateway.bicep binds to this exact product instead of re-deriving
// the name, keeping one source of truth for the shared plane's child namespace.
output mcpProductName string = mcpProductName
output principalId string = apim.identity.principalId

@description('Secure subscription key scoped to the MCP product, not model APIs.')
// A plain output would expose the key in deployment history to anyone
// with deployment-read access. Suppressing a lint warning cannot redact it.
// Keep both ends secure:
//   - mcpSubscriptionKey here
//   - officialMcpSubscriptionKey in api.bicep
// The shared apps route ignores this key and uses managed identity.
@secure()
output mcpSubscriptionKey string = mcpSubscription.listSecrets().primaryKey
