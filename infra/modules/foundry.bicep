// Existing gateway-owned Foundry account/project. Adoption must precede use.
// This module grants no roles: the gateway owns CU, toolbox and inference grants.
@description('Compatibility input. The existing account supplies its actual region.')
#disable-next-line no-unused-params
param location string

@description('Compatibility input. The gateway owner manages account tags.')
#disable-next-line no-unused-params
param tags object

@description('Existing gateway-owned Foundry account to reference.')
param accountName string

@description('Existing project in the selected account.')
param projectName string

// Keep the input contract for callers of this module. The resource below
// must remain an existing reference, not an account update.
//
// The deployment reads the account endpoint and identity. Those values
// do not attest to its authentication policy or to any project grant.
// The gateway owner verifies both before the app uses the account.

@description('''
Compatibility input only. The gateway owner controls local authentication.
This module references the account without changing or verifying its settings.

Changing this value cannot fix an authorization failure.
''')
#disable-next-line no-unused-params
param disableLocalAuth bool = true

@description('Unused compatibility input. The gateway owner manages diagnostics; this module creates none.')
#disable-next-line no-unused-params
param logAnalyticsWorkspaceId string

resource account 'Microsoft.CognitiveServices/accounts@2025-04-01-preview' existing = {
  name: accountName
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-04-01-preview' existing = {
  parent: account
  name: projectName
}

// Preserve the legacy policy identity without managing or inferring its posture.
resource annotateOnlyRaiPolicy 'Microsoft.CognitiveServices/accounts/raiPolicies@2024-10-01' existing = {
  parent: account
  name: 'ai4ia-annotate-only'
}

output accountId string = account.id
output accountName string = account.name
output accountLocation string = account.location
output endpoint string = account.properties.endpoint
output projectName string = project.name
// Foundry Agent Service project (data-plane) endpoint. The Agent Service host is
// `<subdomain>.services.ai.azure.com` (distinct from the account's
// `.cognitiveservices.azure.com` inference endpoint), and the subdomain is
// deterministically `toLower(accountName)` (customSubDomainName above), so this is
// composed rather than read from an ARM property. Consumed by the Foundry-toolbox
// bridge: the toolbox MCP URL is `<projectEndpoint>/toolboxes/<name>/mcp`.
output projectEndpoint string = 'https://${toLower(accountName)}.services.ai.azure.com/api/projects/${project.name}'
output principalId string = account.identity.principalId
output raiPolicyName string = annotateOnlyRaiPolicy.name
