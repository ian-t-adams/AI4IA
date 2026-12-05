targetScope = 'resourceGroup'

import { deploymentTarget, deploymentProvisioningEnabled, deploymentRuntimeEnabled } from './model-targets.bicep'

@description('Legacy account/model selection gate. Default OFF; references require gateway adoption and perform no account/model writes. Never called by main.bicep or the deploy workflow.')
param provisionClaude bool = false

@allowed(['public-keyless'])
@description('Explicit operator network choice; no default. This source unit does not implement Private Link. An unresolved/private requirement must not select public-keyless.')
#disable-next-line no-unused-params
param networkMode string

@minLength(3)
@maxLength(20)
param environmentName string

@minLength(3)
@description('Approved legal entity accepting Anthropic Marketplace terms in THIS subscription.')
param claudeOrganizationName string

@minLength(2)
@maxLength(2)
param claudeCountryCode string

@minLength(2)
param claudeIndustry string

var models = loadJsonContent('models.json')
var external = filter(models.catalog, model => deploymentTarget(model) == 'external-claude' && [deploymentProvisioningEnabled(model), deploymentRuntimeEnabled(model)][0])
var deploymentRows = flatten(map(external, model => map(model.deployments, deployment => {
  deploymentName: '${model.name}-${models.naming.subscriptionToken}-${deployment.region}-${models.naming.skuShort[deployment.sku]}'
  modelName: model.name
  format: model.format
  version: deployment.version
  sku: deployment.sku
  capacity: deployment.capacity
})))
var accountName = 'mf-claude-${environmentName}-${uniqueString(subscription().id, resourceGroup().id, environmentName)}'

resource account 'Microsoft.CognitiveServices/accounts@2025-04-01-preview' existing = if (provisionClaude && !empty(deploymentRows)) {
  name: accountName
}

module deployments 'modules/models.bicep' = if (provisionClaude && !empty(deploymentRows)) {
  name: 'claude-models'
  params: {
    accountName: account.name
    deployments: deploymentRows
    claudeOrganizationName: claudeOrganizationName
    claudeCountryCode: claudeCountryCode
    claudeIndustry: claudeIndustry
  }
}

output plannedAccountName string = empty(deploymentRows) ? '' : accountName
output expectedDeployments array = deploymentRows
output targetEndpoint string = empty(deploymentRows) ? '' : 'https://${accountName}.services.ai.azure.com'
