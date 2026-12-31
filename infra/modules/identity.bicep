// User-assigned managed identities for the application services.
@description('Region for the user-assigned managed identities.')
param location string

@description('Tags for resources created by this module.')
param tags object

@description('Environment name used in resource names.')
param environmentName string

@description('Create one managed identity for each service name.')
param services array = [
  'api'
  'web'
]

resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for s in services: {
  name: 'id-${s}-${environmentName}'
  location: location
  tags: tags
}]

@description('Array of service names and their identity names, resource IDs, client IDs and principal IDs.')
output identities array = [for (s, i) in services: {
  service: s
  name: identities[i].name
  resourceId: identities[i].id
  clientId: identities[i].properties.clientId
  principalId: identities[i].properties.principalId
}]
