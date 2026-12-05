// User-assigned managed identities for the application services.
@description('Location for the identities.')
param location string

@description('Tags applied to all resources.')
param tags object

@description('Environment name (e.g. ai4ia-dev).')
param environmentName string

@description('Existing gateway proxy identity resource group; app identities remain local.')
param proxyIdentityResourceGroupName string = resourceGroup().name

@description('Existing gateway proxy identity. Empty preserves the legacy name.')
param proxyIdentityName string = ''

@description('Service names that each get a dedicated user-assigned identity.')
param services array = [
  'api'
  'web'
  'proxy'
]

resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for s in services: if (s != 'proxy') {
  name: 'id-${s}-${environmentName}'
  location: location
  tags: tags
}]

resource proxyIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = if (contains(services, 'proxy')) {
  scope: resourceGroup(proxyIdentityResourceGroupName)
  name: empty(proxyIdentityName) ? 'id-proxy-${environmentName}' : proxyIdentityName
}

@description('Identity metadata keyed by service, consumed by app/role modules.')
output identities array = [for (s, i) in services: {
  service: s
  name: s == 'proxy' ? proxyIdentity!.name : identities[i]!.name
  resourceId: s == 'proxy' ? proxyIdentity!.id : identities[i]!.id
  clientId: s == 'proxy' ? proxyIdentity!.properties.clientId : identities[i]!.properties.clientId
  principalId: s == 'proxy' ? proxyIdentity!.properties.principalId : identities[i]!.properties.principalId
}]
