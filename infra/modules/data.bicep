// Application data stores: Cosmos DB (NoSQL) — the canonical store for app data
// and per-user vector memory. Identity-based auth only (no keys/passwords).
//
// PostgreSQL Flexible Server was retired here after the memory migration to
// Cosmos completed. Do not reintroduce it: `scripts/tests/test_postgres_retired.py`
// fails if provisioning comes back.
@description('Region for Cosmos DB and Blob storage.')
param location string

@description('Tags for resources created by this module.')
param tags object

@description('Workload identifier used in resource names.')
param workload string

@description('Environment name used in resource names.')
param environmentName string

@description('Stable suffix for globally unique resource names.')
param uniqueSuffix string

@description('Object ID of the API managed identity for data access.')
param apiPrincipalId string

@description('Resource ID of the Log Analytics workspace for diagnostics.')
param logAnalyticsWorkspaceId string

@description('Create the library storage account and document container.')
param deployDocumentStorage bool = false

@description('Disable public network access to document storage after private cutover.')
param documentStoragePrivate bool = false

@description('Container for library originals, parsed content and chunks.')
param documentBlobContainer string = 'documents'

@description('Add a temporary attachment container and lifecycle policy to document storage. main.bicep does not enable this.')
param deployInlineAttachmentStorage bool = false

@description('Container name used only when both document and inline attachment storage are enabled.')
param inlineAttachmentBlobContainer string = 'ephemeral-attachments'

@description('Create the private container for generated images, video job records and clips.')
param deployImageStorage bool = false

@description('Disable public network access to media storage. Deploy its private endpoint and DNS separately.')
param mediaStoragePrivate bool = false

@description('Container for owner-private generated images and related media.')
param imageBlobContainer string = 'images'

@description('Create Cosmos avatar records and Blob preview containers. main.bicep does not enable this; signed avatar profiles require existing storage.')
param deployPhotoAvatarStorage bool = false

@description('Container for owner-private copies of avatar previews.')
param photoAvatarBlobContainer string = 'avatars'

// ---------------- Cosmos DB (NoSQL) ----------------
var cosmosAccountName = take('cosmos-${workload}-${environmentName}-${uniqueSuffix}', 44)

resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-11-15' = {
  name: cosmosAccountName
  location: location
  tags: tags
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    consistencyPolicy: {
      defaultConsistencyLevel: 'Session'
    }
    locations: [
      {
        locationName: location
        failoverPriority: 0
        isZoneRedundant: false
      }
    ]
    capabilities: [
      {
        name: 'EnableServerless'
      }
      {
        name: 'EnableNoSQLVectorSearch'
      }
    ]
    disableLocalAuth: true
    // Pinned rather than left to Azure's default, because this account holds the
    // canonical store (sessions, messages, usage, memory, user agents).
    //
    // Continuous, not Periodic: self-service point-in-time restore to any second
    // in the last 7 days, versus the two 4-hourly snapshots (an ~8 hour window,
    // recoverable only by raising a support ticket) this account carried before.
    // An earlier revision of this comment asserted that serverless could not use
    // continuous backup and could not be a restore target. That was wrong, and
    // wrong in the costly direction -- it documented the better posture as
    // impossible. Disproved on a throwaway serverless account: continuous mode
    // enabled cleanly, and a restore of it produced a *serverless* account
    // (createMode=Restore) with the container and partition key intact.
    //
    // Continuous7Days is deliberate: it is the only continuous tier with no
    // backup-storage charge (30/35-day tiers bill for it), so this buys a ~21x
    // larger recovery window for no recurring cost.
    //
    // Two constraints before editing this block:
    //   1. Enabling continuous mode is IRREVERSIBLE. Azure offers no path back to
    //      periodic once an account is migrated.
    //   2. Azure rejects a backup-MODE change bundled with any other property
    //      change ("Cannot update continuous backup mode and other properties at
    //      the same time"). The live account was therefore migrated by a
    //      standalone `az cosmosdb update --backup-policy-type Continuous
    //      --continuous-tier Continuous7Days`, and this block only restates the
    //      result so the IaC stays honest and redeploys are a no-op. A future
    //      mode change must be made the same way -- editing this block alone
    //      would fail the deploy.
    // See "Data recovery posture" in docs/runbooks/deployment.md.
    backupPolicy: {
      type: 'Continuous'
      continuousModeProperties: {
        tier: 'Continuous7Days'
      }
    }
    minimalTlsVersion: 'Tls12'
    // Recovery must supply an actual VNet/DNS/private-endpoint path from the API.
    // A routine reconciliation must never reopen this policy-restricted account.
    publicNetworkAccess: 'Disabled'
  }
}

resource cosmosDb 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-11-15' = {
  parent: cosmos
  name: 'ai4ia'
  properties: {
    resource: {
      id: 'ai4ia'
    }
  }
}

// Existing canonical app data: partition by user where possible; messages by session.
var containers = [
  {
    name: 'users'
    partitionKey: '/id'
  }
  {
    name: 'sessions'
    partitionKey: '/userId'
  }
  {
    name: 'messages'
    partitionKey: '/sessionId'
  }
  {
    name: 'agents'
    partitionKey: '/userId'
  }
  {
    name: 'workflows'
    partitionKey: '/userId'
  }
  {
    name: 'mcpServers'
    partitionKey: '/userId'
  }
  {
    name: 'usage'
    partitionKey: '/userId'
  }
  {
    name: 'entitlements'
    partitionKey: '/userId'
  }
  {
    // Admin-only directory mapping the hashed internal userId -> display name +
    // email, captured from token claims going forward (no historical backfill).
    name: 'userDirectory'
    partitionKey: '/userId'
  }
  {
    name: 'documents'
    partitionKey: '/sessionId'
  }
  {
    name: 'userDocuments'
    partitionKey: '/userId'
  }
  {
    name: 'analyzers'
    partitionKey: '/userId'
  }
]

resource cosmosContainers 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-11-15' = [for c in containers: {
  parent: cosmosDb
  name: c.name
  properties: {
    resource: union({
      id: c.name
      partitionKey: {
        paths: [
          c.partitionKey
        ]
        kind: 'Hash'
        version: 2
      }
    }, contains(['messages', 'userDocuments', 'usage'], c.name) ? {
        indexingPolicy: {
          automatic: true
          indexingMode: 'consistent'
          includedPaths: [{ path: '/*' }]
          excludedPaths: [{ path: '/"_etag"/?' }]
          compositeIndexes: [
            [
              { path: '/createdAt', order: 'descending' }
              { path: '/id', order: 'descending' }
            ]
          ]
        }
    } : {})
  }
}]

// Canonical semantic memory shares each user logical partition. The embedding is
// excluded from the normal range index and indexed only by the vector policy.
resource cosmosMemoriesContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-11-15' = {
  parent: cosmosDb
  name: 'memories'
  properties: {
    resource: {
      id: 'memories'
      partitionKey: {
        paths: [
          '/userId'
        ]
        kind: 'Hash'
        version: 2
      }
      indexingPolicy: {
        indexingMode: 'consistent'
        automatic: true
        includedPaths: [
          {
            path: '/*'
          }
        ]
        excludedPaths: [
          {
            path: '/embedding/*'
          }
        ]
        vectorIndexes: [
          {
            path: '/embedding'
            type: 'quantizedFlat'
          }
        ]
      }
      vectorEmbeddingPolicy: {
        vectorEmbeddings: [
          {
            path: '/embedding'
            dataType: 'float32'
            distanceFunction: 'cosine'
            dimensions: 3072
          }
        ]
      }
      defaultTtl: -1
    }
  }
}

// Photo avatar records, the per-user limit ledger and user reports share each
// owner's dedicated partition in their own container, created only with the
// feature flag. It sits apart from the shared canonical containers above, whose
// retention must stay unchanged: defaultTtl -1 enables per-item TTL without
// expiring anything by default, and only report documents carry a ttl.
resource cosmosPhotoAvatarsContainer 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-11-15' = if (deployPhotoAvatarStorage) {
  parent: cosmosDb
  name: 'photoAvatars'
  properties: {
    resource: {
      id: 'photoAvatars'
      partitionKey: {
        paths: [
          '/userId'
        ]
        kind: 'Hash'
        version: 2
      }
      defaultTtl: -1
    }
  }
}

// Cosmos data-plane RBAC: api identity gets the built-in Data Contributor role.
var cosmosDataContributorRoleId = '00000000-0000-0000-0000-000000000002'

resource cosmosDataRole 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-11-15' = {
  parent: cosmos
  name: guid(cosmos.id, apiPrincipalId, cosmosDataContributorRoleId)
  properties: {
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/${cosmosDataContributorRoleId}'
    principalId: apiPrincipalId
    scope: cosmos.id
  }
}

// Stream Cosmos control-plane operations (config/RBAC/firewall changes — the
// security audit trail) and all platform metrics (RU consumption, latency,
// availability) to the central Log Analytics workspace. The very-high-volume
// `DataPlaneRequests` category is deliberately excluded to keep ingestion
// cost-aware; per-request signal is already carried by the api's own structured
// usage telemetry. Retention follows the workspace (30 days).
resource cosmosDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: cosmos
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logs: [
      { category: 'ControlPlaneRequests', enabled: true }
    ]
    metrics: [
      { category: 'AllMetrics', enabled: true }
    ]
  }
}

// ---------------- Document library blob storage ----------------
// Provisioned only when document understanding is enabled (deployDocumentStorage).
// AAD-only (no account keys), private container, TLS 1.2+. Raw uploads and the
// parsed/chunk artifacts live under {userId}/{documentId}/... — the userId prefix
// is the per-user isolation boundary mirroring the Cosmos partition key.
// uniqueString() returns a stable 13-char alphanumeric hash; 'st' + it is a valid
// (15-char, lowercase) globally-unique storage account name, no take() needed.
var documentStorageName = 'st${uniqueString(resourceGroup().id)}'
var storageBlobDataContributorRoleId = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'

resource documentStorage 'Microsoft.Storage/storageAccounts@2023-05-01' = if (deployDocumentStorage) {
  name: documentStorageName
  location: location
  tags: tags
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: documentStoragePrivate ? 'Disabled' : 'Enabled'
    networkAcls: {
      defaultAction: 'Allow'
      bypass: 'AzureServices'
    }
  }
}

resource documentBlobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = if (deployDocumentStorage) {
  parent: documentStorage
  name: 'default'
  properties: {}
}

resource documentContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = if (deployDocumentStorage) {
  parent: documentBlobService
  name: documentBlobContainer
  properties: {
    publicAccess: 'None'
  }
}

// Dedicated EPHEMERAL container for inline-attachment original bytes (inline code
// interpreter; default OFF). Kept clearly apart from the durable
// library container so the short-lived originals never mingle with the corpus, and
// a blob lifecycle rule (below) is the durable TTL backstop in addition to the
// app's own delete-on-document-delete / purge-on-session-delete cleanup.
resource inlineAttachmentContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = if (deployDocumentStorage && deployInlineAttachmentStorage) {
  parent: documentBlobService
  name: inlineAttachmentBlobContainer
  properties: {
    publicAccess: 'None'
  }
}

// Lifecycle TTL: hard-expire anything left in the ephemeral container after 1 day.
// Belt-and-suspenders behind the app's explicit cleanup — guarantees no inline
// original lingers even if a delete is missed. Scoped by the container-name prefix
// so it never touches the durable library container on the same account.
resource documentBlobLifecycle 'Microsoft.Storage/storageAccounts/managementPolicies@2023-05-01' = if (deployDocumentStorage && deployInlineAttachmentStorage) {
  parent: documentStorage
  name: 'default'
  properties: {
    policy: {
      rules: [
        {
          name: 'expire-ephemeral-attachments'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: {
              blobTypes: [
                'blockBlob'
              ]
              prefixMatch: [
                inlineAttachmentBlobContainer
              ]
            }
            actions: {
              baseBlob: {
                delete: {
                  daysAfterCreationGreaterThan: 1
                }
              }
            }
          }
        }
      ]
    }
  }
}

// Blob data-plane RBAC: the api identity gets Storage Blob Data Contributor on the
// account (read/write/delete the user library artifacts via AAD; no account keys).
resource documentStorageRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployDocumentStorage) {
  name: guid(documentStorage.id, apiPrincipalId, storageBlobDataContributorRoleId)
  scope: documentStorage
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', storageBlobDataContributorRoleId)
    principalId: apiPrincipalId
    principalType: 'ServicePrincipal'
  }
}

// Stream blob-service mutation logs (write/delete — the audit-worthy operations)
// + all blob metrics (transactions, latency, availability, capacity) to the
// central Log Analytics workspace. Storage data-plane logs live on the blob
// service sub-resource, not the account. The very-high-volume `StorageRead`
// category is deliberately excluded for cost. Only created with the account.
resource documentStorageDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (deployDocumentStorage) {
  name: 'to-log-analytics'
  scope: documentBlobService
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logs: [
      { category: 'StorageWrite', enabled: true }
      { category: 'StorageDelete', enabled: true }
    ]
    metrics: [
      { category: 'AllMetrics', enabled: true }
    ]
  }
}

// ---------------- Generated-media blob storage ----------------
// Generated images ({userId}/generated/) and video jobs and clips
// ({owner}/video-jobs/) share one private container. Avatar previews use
// a separate container in this account only with deployPhotoAvatarStorage.
// Authenticated routes enforce ownership. Incremental deployment retains
// old Sora containers; the app no longer reads or provisions them.
var imageStorageName = 'sti${uniqueString(resourceGroup().id)}'
var deployMediaStorage = deployImageStorage || deployPhotoAvatarStorage

resource imageStorage 'Microsoft.Storage/storageAccounts@2023-05-01' = if (deployMediaStorage) {
  name: imageStorageName
  location: location
  tags: tags
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: mediaStoragePrivate ? 'Disabled' : 'Enabled'
    networkAcls: {
      defaultAction: 'Allow'
      bypass: 'AzureServices'
    }
  }
}

resource imageBlobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = if (deployMediaStorage) {
  parent: imageStorage
  name: 'default'
  properties: {}
}

resource imageContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = if (deployImageStorage) {
  parent: imageBlobService
  name: imageBlobContainer
  properties: {
    publicAccess: 'None'
  }
}

resource photoAvatarContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = if (deployPhotoAvatarStorage) {
  parent: imageBlobService
  name: photoAvatarBlobContainer
  properties: {
    publicAccess: 'None'
  }
}

resource imageStorageRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployMediaStorage) {
  name: guid(imageStorage.id, apiPrincipalId, storageBlobDataContributorRoleId)
  scope: imageStorage
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', storageBlobDataContributorRoleId)
    principalId: apiPrincipalId
    principalType: 'ServicePrincipal'
  }
}

// Same cost-aware blob diagnostics as the document account, for the shared
// generated-media account. Created with image or photo avatar storage.
resource imageStorageDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (deployMediaStorage) {
  name: 'to-log-analytics'
  scope: imageBlobService
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logs: [
      { category: 'StorageWrite', enabled: true }
      { category: 'StorageDelete', enabled: true }
    ]
    metrics: [
      { category: 'AllMetrics', enabled: true }
    ]
  }
}

output cosmosAccountName string = cosmos.name
output cosmosEndpoint string = cosmos.properties.documentEndpoint
output cosmosDatabaseName string = cosmosDb.name
output documentBlobAccountUrl string = documentStorage.?properties.primaryEndpoints.blob ?? ''
output documentBlobContainerName string = documentBlobContainer
output inlineAttachmentBlobContainerName string = inlineAttachmentBlobContainer
output imageBlobAccountUrl string = imageStorage.?properties.primaryEndpoints.blob ?? ''
output imageBlobContainerName string = imageBlobContainer
output photoAvatarBlobAccountUrl string = deployPhotoAvatarStorage ? (imageStorage.?properties.primaryEndpoints.blob ?? '') : ''
output photoAvatarBlobContainerName string = photoAvatarBlobContainer

// Resource IDs consumed by the private-endpoint module (network-isolation pass).
// Conditional storage accounts return '' when not deployed; main.bicep filters
// empty IDs before building the PE target array.
output cosmosId string = cosmos.id
output documentStorageId string = deployDocumentStorage ? documentStorage.id : ''
output imageStorageId string = deployMediaStorage ? imageStorage.id : ''
