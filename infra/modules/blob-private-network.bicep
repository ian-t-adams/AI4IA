@description('Region of the API virtual network and document Blob private endpoint.')
param location string
param tags object
param workload string
param environmentName string
param documentStorageAccountId string

var name = '${workload}-${environmentName}-api-private'

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' existing = {
  name: 'vnet-${name}'
}

resource zone 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: 'privatelink.blob.${environment().suffixes.storage}'
  location: 'global'
  tags: tags
}

resource link 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = {
  parent: zone
  name: name
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: { id: vnet.id }
  }
}

resource endpoint 'Microsoft.Network/privateEndpoints@2024-05-01' = {
  name: 'pe-${name}-blob'
  location: location
  tags: tags
  properties: {
    // Reuse the non-delegated endpoint subnet without rewriting the VNet.
    subnet: { id: '${vnet.id}/subnets/cosmos' }
    privateLinkServiceConnections: [
      {
        name: 'document-blob'
        properties: {
          privateLinkServiceId: documentStorageAccountId
          groupIds: ['blob']
        }
      }
    ]
  }
}

resource zoneGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2024-05-01' = {
  parent: endpoint
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      { name: 'document-blob', properties: { privateDnsZoneId: zone.id } }
    ]
  }
}
