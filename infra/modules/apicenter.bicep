// Private tool catalog: an Azure API Center that inventories the "official" MCP
// servers already fronted by the MCP APIM (infra/modules/mcpgateway.bicep) so they
// are discoverable and governable as a private organizational tool catalog. Azure
// API Center MCP-server registrations integrate with Microsoft Foundry's private
// tool catalogs, so Foundry agents can discover the same APIM-fronted MCP URLs the
// app consumes -- one governed inventory, no second auth path.
//
// The MCP inventory remains preview, but its supported ARM children are provisioned
// here so every catalog entry is repeatable and points at the governed APIM route.
//
// Provisioned only when enablePrivateToolCatalog is true. The param DEFAULT is
// false (a fresh consumer of this template provisions no API Center); this repo
// enables it in main.parameters.json.
@description('Supported region for the API Center service.')
param location string

@description('Tags for resources created by this module.')
param tags object

@description('Workload identifier used in resource names.')
param workload string

@description('Environment name used in resource names.')
param environmentName string

@description('Stable suffix for globally unique resource names.')
param uniqueSuffix string

@description('Official MCP servers to register in the private catalog.')
param servers array

@description('APIM base URL for catalog deployments. Each route appends /<server>/mcp.')
param gatewayBaseUrl string

@description('Object IDs to grant API Center Data Reader on this service.')
param dataReaderPrincipalIds array = []

var normalizedGatewayBaseUrl = endsWith(gatewayBaseUrl, '/') ? substring(gatewayBaseUrl, 0, max(length(gatewayBaseUrl) - 1, 0)) : gatewayBaseUrl
var apiCenterDataReaderRoleId = 'c7244dfb-f447-457d-b2ba-3999044d1706'

// ---------------- API Center (private tool catalog) ----------------
// Free plan. The `sku` MUST be declared explicitly: Azure defaults it to Free on
// CREATE, but a later UPDATE (any redeploy) sends a null sku and fails validation
// ("A valid Sku is required to create or update an API Catalog") unless it is set
// here. Catalog readers receive only the built-in API Center data-plane reader
// role at this service scope; no subscription-wide grant or app identity is used.
resource apiCenter 'Microsoft.ApiCenter/services@2024-06-01-preview' = {
  name: take('apic-${workload}-${environmentName}-${uniqueSuffix}', 90)
  location: location
  tags: tags
  #disable-next-line BCP187
  sku: {
    name: 'Free'
  }
}

// API Center currently supports a single, default workspace for all child assets.
resource apiCenterDataReaders 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for principalId in dataReaderPrincipalIds: {
  name: guid(apiCenter.id, principalId, apiCenterDataReaderRoleId)
  scope: apiCenter
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', apiCenterDataReaderRoleId)
    principalId: principalId
    principalType: 'ServicePrincipal'
  }
}]

resource defaultWorkspace 'Microsoft.ApiCenter/services/workspaces@2024-06-01-preview' = {
  parent: apiCenter
  name: 'default'
  properties: {
    title: 'Default workspace'
    description: 'Default workspace holding the AI4IA private MCP tool catalog.'
  }
}

resource apimEnvironment 'Microsoft.ApiCenter/services/workspaces/environments@2024-06-01-preview' = {
  parent: defaultWorkspace
  name: 'official-mcp-apim'
  properties: {
    title: 'Official MCP APIM gateway'
    description: 'Managed production environment for the APIM-fronted official MCP servers.'
    kind: 'production'
  }
}

@batchSize(1)
resource mcpApis 'Microsoft.ApiCenter/services/workspaces/apis@2024-06-01-preview' = [for server in servers: {
  parent: defaultWorkspace
  name: server.name
  properties: {
    title: server.displayName
    kind: 'mcp'
    description: empty(server.?description ?? '') ? 'Official MCP server fronted by the shared APIM gateway.' : server.description
  }
}]

@batchSize(1)
resource mcpApiVersions 'Microsoft.ApiCenter/services/workspaces/apis/versions@2024-06-01-preview' = [for (server, i) in servers: {
  parent: mcpApis[i]
  name: 'v1-preview'
  properties: {
    title: 'v1'
    lifecycleStage: 'preview'
  }
}]

@batchSize(1)
resource mcpApiDefinitions 'Microsoft.ApiCenter/services/workspaces/apis/versions/definitions@2024-06-01-preview' = [for (server, i) in servers: {
  parent: mcpApiVersions[i]
  name: 'streamable'
  properties: {
    title: 'Streamable HTTP'
    description: 'Streamable HTTP definition for the governed APIM consumer endpoint.'
  }
}]

@batchSize(1)
resource mcpDeployments 'Microsoft.ApiCenter/services/workspaces/apis/deployments@2024-06-01-preview' = [for (server, i) in servers: {
  parent: mcpApis[i]
  name: 'apim'
  properties: {
    title: 'APIM consumer endpoint'
    description: 'Governed Streamable HTTP endpoint exposed by the shared APIM gateway.'
    // API Center deployments use API-Center-scoped IDs, not ARM resource IDs.
    environmentId: '/workspaces/default/environments/official-mcp-apim'
    definitionId: '/workspaces/default/apis/${server.name}/versions/v1-preview/definitions/streamable'
    server: {
      runtimeUri: [
        '${normalizedGatewayBaseUrl}/${server.name}/mcp'
      ]
    }
    state: 'active'
  }
  dependsOn: [
    mcpApiDefinitions[i]
    // environmentId is API-Center-scoped, so it does not create an ARM dependency.
    apimEnvironment
  ]
}]

@description('Name of the private API Center catalog.')
output apiCenterName string = apiCenter.name

@description('Resource ID of the private API Center catalog.')
output apiCenterId string = apiCenter.id
