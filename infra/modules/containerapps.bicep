// Container platform: Azure Container Registry + Container Apps managed environment.
// Hosts the web app and legacy API. The private API uses a separate environment.
@description('Region for the Container Apps environment and registry.')
param location string

@description('Tags for resources created by this module.')
param tags object

@description('Workload identifier used in resource names.')
param workload string

@description('Environment name used in resource names.')
param environmentName string

@description('Stable suffix for globally unique resource names.')
@minLength(8)
param uniqueSuffix string

@description('Existing Log Analytics workspace that receives container logs.')
param logAnalyticsName string

@description('Object IDs of identities allowed to pull images from this registry.')
param acrPullPrincipalIds array = []

var acrName = take('acr${replace(workload, '-', '')}${uniqueSuffix}', 50)
var containerEnvName = 'cae-${workload}-${environmentName}'

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: logAnalyticsName
}

resource acr 'Microsoft.ContainerRegistry/registries@2023-11-01-preview' = {
  name: acrName
  location: location
  tags: tags
  sku: {
    name: 'Basic'
  }
  properties: {
    adminUserEnabled: false
    publicNetworkAccess: 'Enabled'
  }
}

var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d' // AcrPull

resource acrPullAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for pid in acrPullPrincipalIds: {
  name: guid(acr.id, pid, acrPullRoleId)
  scope: acr
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
    principalId: pid
    principalType: 'ServicePrincipal'
  }
}]

resource containerEnv 'Microsoft.App/managedEnvironments@2024-10-02-preview' = {
  name: containerEnvName
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
  }
}

output acrName string = acr.name
output acrLoginServer string = acr.properties.loginServer
output containerEnvName string = containerEnv.name
output containerEnvId string = containerEnv.id
output containerEnvDefaultDomain string = containerEnv.properties.defaultDomain
