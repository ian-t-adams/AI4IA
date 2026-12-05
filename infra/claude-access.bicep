targetScope = 'resourceGroup'

@description('Legacy TARGET-tenant gate for referencing the previously adopted inference role. No access is created.')
param grantInferenceAccess bool = false

@minLength(3)
param accountName string

@minLength(36)
@maxLength(36)
@description('Observed target-tenant SERVICE PRINCIPAL object ID for the source multitenant application. Never its client ID or the source UAMI principal ID.')
#disable-next-line no-unused-params
param targetPrincipalId string

resource account 'Microsoft.CognitiveServices/accounts@2025-04-01-preview' existing = {
  name: accountName
}

// Claude Messages inference on Hosted-on-Azure deployments is authorized by the
// AIServices data-plane namespace. The documented MaaS-only role
// (accounts/MaaS/*) did not authorize it in a 2026-09-25 live check, and
// AIServices/endpoints/invoke/action alone was not enough. Provider metadata
// alone does not prove live Claude authorization; the approved governed canary
// remains a rollout gate.
resource inferenceRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' existing = if (grantInferenceAccess) {
  name: guid(resourceGroup().id, account.id, 'ai4ia-claude-maas')
}

output roleDefinitionId string = grantInferenceAccess ? inferenceRole!.id : ''
