// Existing gateway-owned model names, driven by infra/models.json.
// Legacy policy/attestation inputs remain accepted but perform no model writes.
@description('Existing Foundry account name to deploy models into.')
param accountName string

@description('''Flat list of deployments for this account. Each item:
{ deploymentName: string, modelName: string, format: string, version: string, sku: string, capacity: int }''')
param deployments array

@description('Name of the Responsible AI policy applied to every deployment (annotate-only).')
#disable-next-line no-unused-params
param raiPolicyName string = ''

@description('Legal entity name used for Anthropic Marketplace attestation.')
#disable-next-line no-unused-params
param claudeOrganizationName string

@description('ISO-2 country code used for Anthropic Marketplace attestation.')
#disable-next-line no-unused-params
param claudeCountryCode string

@description('Lowercase industry value used for Anthropic Marketplace attestation.')
#disable-next-line no-unused-params
param claudeIndustry string

resource account 'Microsoft.CognitiveServices/accounts@2025-04-01-preview' existing = {
  name: accountName
}

#disable-next-line no-unused-existing-resources
resource modelDeployments 'Microsoft.CognitiveServices/accounts/deployments@2025-10-01-preview' existing = [for d in deployments: {
  parent: account
  name: d.deploymentName
}]

output deploymentNames array = [for (d, i) in deployments: d.deploymentName]
