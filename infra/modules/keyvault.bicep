// Secrets baseline: Key Vault (RBAC).
@description('Region for the application vault.')
param location string

@description('Tags for resources created by this module.')
param tags object

@description('Workload identifier used in resource names.')
param workload string

@description('Stable suffix for globally unique resource names.')
param uniqueSuffix string

@description('Object IDs to grant Key Vault Secrets User. Leave empty unless a workload must read secrets.')
param keyVaultReaderPrincipalIds array = []

@description('''
Object IDs to grant Key Vault Secrets Officer. The API needs write access for custom MCP credentials.
''')
param secretsOfficerPrincipalIds array = []

@description('''Block permanent deletion for seven days. Once enabled, protection cannot be turned off.
The deleted vault name stays reserved until recovery or expiry. See the feature enablement runbook.''')
param enablePurgeProtection bool = false

@description('Resource ID of the Log Analytics workspace for diagnostics.')
param logAnalyticsWorkspaceId string

var keyVaultPrefix = toLower('kv${replace(workload, '-', '')}')
var keyVaultName = '${take(keyVaultPrefix, 11)}${uniqueSuffix}'

resource keyVault 'Microsoft.KeyVault/vaults@2024-11-01' = {
  name: keyVaultName
  location: location
  tags: tags
  properties: {
    sku: {
      family: 'A'
      name: 'standard'
    }
    tenantId: subscription().tenantId
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    enablePurgeProtection: enablePurgeProtection ? true : null
    publicNetworkAccess: 'Enabled'
  }
}

// Built-in role IDs
var kvSecretsUserRoleId = '4633458b-17de-408a-b874-0445c86b69e6' // Key Vault Secrets User
var kvSecretsOfficerRoleId = 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7' // Key Vault Secrets Officer (built-in role GUID as defined in this Azure environment)

resource kvRoleAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for pid in keyVaultReaderPrincipalIds: {
  name: guid(keyVault.id, pid, kvSecretsUserRoleId)
  scope: keyVault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', kvSecretsUserRoleId)
    principalId: pid
    principalType: 'ServicePrincipal'
  }
}]

resource kvSecretsOfficerAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for pid in secretsOfficerPrincipalIds: {
  name: guid(keyVault.id, pid, kvSecretsOfficerRoleId)
  scope: keyVault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', kvSecretsOfficerRoleId)
    principalId: pid
    principalType: 'ServicePrincipal'
  }
}]

// Stream the vault audit log (every secret read/write — the security-critical
// trail) and all platform metrics to the central Log Analytics workspace.
// `AzurePolicyEvaluationDetails` is deliberately omitted (noisy, low value here).
// Retention follows the workspace (30 days).
resource keyVaultDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: keyVault
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logs: [
      { category: 'AuditEvent', enabled: true }
    ]
    metrics: [
      { category: 'AllMetrics', enabled: true }
    ]
  }
}

output keyVaultName string = keyVault.name
output keyVaultId string = keyVault.id
output keyVaultUri string = keyVault.properties.vaultUri
