targetScope = 'resourceGroup'

@description('Legacy SOURCE-tenant gate for referencing the previously adopted dedicated UAMI. Creates nothing.')
param createIdentity bool = false

@minLength(3)
@maxLength(20)
param environmentName string

#disable-next-line no-unused-params
param location string = resourceGroup().location

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = if (createIdentity) {
  name: 'id-claude-${environmentName}'
}

output resourceId string = createIdentity ? identity!.id : ''
output clientId string = createIdentity ? identity!.properties.clientId : ''
output principalId string = createIdentity ? identity!.properties.principalId : ''
