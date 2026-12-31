// Existing gateway-owned APIM with app-owned MCP-only product/subscription.
// Legacy service provisioning inputs remain accepted. Prior adoption is required.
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


// Always narrow the pre-existing MCP credential before model/realtime APIs are
// attached to this shared service. This must not depend on enableOfficialMcp:
// otherwise an older all-APIs subscription could authorize the new model APIs.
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
// The shared apps route uses managed identity instead.
@secure()
output mcpSubscriptionKey string = mcpSubscription.listSecrets().primaryKey
