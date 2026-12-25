// Standalone private Blob endpoint for the generated-media storage account
// (images, videos and photo avatar previews). It is NOT referenced by main.bicep
// or any workflow: an authorized operator deploys it by itself, as an incremental
// resource-group deployment, only after a reviewed what-if shows exactly two
// Create rows. See docs/runbooks/deployment.md#media-blob-private-path-standalone.
//
// It reuses what the document Blob repair already provisioned (the private-link
// Blob DNS zone, its link to the API VNet and the non-delegated endpoint subnet)
// as `existing` references, so it can neither rewrite them nor the storage
// account, containers, RBAC, networking, identity or app settings.
@description('Region shared by the API private VNet and the media Blob endpoint.')
param location string

@description('Tags for the endpoint; use the document Blob endpoint\'s tags and never a policy exemption.')
param tags object
param workload string
param environmentName string

var name = '${workload}-${environmentName}-api-private'
// Same derivation as data.bicep's imageStorageName; test_media_blob_private_endpoint
// pins the pair, so this can only ever name the generated-media account.
var mediaStorageName = 'sti${uniqueString(resourceGroup().id)}'

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' existing = {
  name: 'vnet-${name}'
}

resource subnet 'Microsoft.Network/virtualNetworks/subnets@2024-05-01' existing = {
  parent: vnet
  name: 'cosmos'
}

resource media 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: mediaStorageName
}

resource zone 'Microsoft.Network/privateDnsZones@2024-06-01' existing = {
  name: 'privatelink.blob.${environment().suffixes.storage}'
}

resource endpoint 'Microsoft.Network/privateEndpoints@2024-05-01' = {
  name: 'pe-${name}-media-blob'
  location: location
  tags: tags
  properties: {
    subnet: { id: subnet.id }
    privateLinkServiceConnections: [
      {
        name: 'media-blob'
        properties: {
          privateLinkServiceId: media.id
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
      { name: 'media-blob', properties: { privateDnsZoneId: zone.id } }
    ]
  }
}
