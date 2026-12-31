// Existing gateway-owned model names, driven by infra/models.json.
// Legacy policy/attestation inputs remain accepted but perform no model writes.
@description('Existing gateway-owned Foundry account containing the deployments.')
param accountName string

@description('''Existing deployment records for this account. Only deploymentName is read.
This module neither creates deployments nor changes capacity.''')
param deployments array

@description('Retained policy name. This module does not assign or change policies.')
#disable-next-line no-unused-params
param raiPolicyName string = ''

@description('Retained Marketplace legal entity. This template does not accept terms or deploy models.')
#disable-next-line no-unused-params
param claudeOrganizationName string

@description('Retained Marketplace country code (two uppercase letters). No model writes.')
#disable-next-line no-unused-params
param claudeCountryCode string

@description('Retained lowercase Marketplace industry. No model writes.')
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
