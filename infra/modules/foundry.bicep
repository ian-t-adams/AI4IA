// Existing gateway-owned Foundry account/project. Adoption must precede use.
// Writer-only parameters remain compatible inputs; this module grants no roles.
@description('Azure region for this Foundry account.')
#disable-next-line no-unused-params
param location string

@description('Tags applied to all resources.')
#disable-next-line no-unused-params
param tags object

@description('Foundry (Cognitive Services AIServices) account name.')
param accountName string

@description('Default project name.')
param projectName string

@description('''Disable local (key) auth on the Foundry accounts in favour of
Entra/managed identity. Default TRUE: gateway-only routing is only a real
boundary when an account key cannot bypass it.

Verified before flipping (2026-08-06) that nothing reaches a Foundry account with
an account key. APIM authenticates with managed identity for compatible models,
realtime, Speech Voice Live, and the dedicated Responses-API Code Interpreter
API. Content Understanding uses its narrow contributor role directly. Every
key-bearing env var on `ca-api-*` is a scoped gateway/service credential, never a
Cognitive Services account key.

Set false only if a live deploy proves an unforeseen key dependency. Doing so
re-opens the bypass, so record why.''')
#disable-next-line no-unused-params
param disableLocalAuth bool = true

@description('Principal IDs granted the Cognitive Services OpenAI User role (direct OpenAI data-plane access).')
#disable-next-line no-unused-params
param dataPlanePrincipalIds array = []

@description('Principal IDs granted the narrowly scoped Cognitive Services Content Understanding Contributor role. Populate only on the account that hosts the configured CU endpoint.')
#disable-next-line no-unused-params
param contentUnderstandingPrincipalIds array = []

@description('Principal IDs granted the "Foundry User" role on the PROJECT (Agent Service data plane). Includes APIM for toolbox invocation and, when enabled, the deployment identity for asset reconciliation. Default empty; populated only for the primary project.')
#disable-next-line no-unused-params
param toolboxPrincipalIds array = []

@description('Central Log Analytics workspace resource id. Diagnostic settings stream account logs/metrics there for the admin observability plane.')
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
