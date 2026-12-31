// Observability baseline: Log Analytics + workspace-based Application Insights.
@description('Region for Log Analytics and Application Insights.')
param location string

@description('Tags for resources created by this module.')
param tags object

@description('Workload identifier used in resource names.')
param workload string

@description('Environment name used in resource names.')
param environmentName string

@description('Number of days to retain Log Analytics data.')
param retentionInDays int = 30

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${workload}-${environmentName}'
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: retentionInDays
    features: {
      enableLogAccessUsingOnlyResourcePermissions: true
    }
  }
}

// Application Insights routes generative AI prompts/responses to AppGenAIContent.
// Protected makes reads deny-by-default (preview); protectionLevel exists only from
// api-version 2026-03-01. Plan and retention pin the live values; no schema is declared.
// The pinned CI Bicep CLI has no 2026-03-01 type yet; the compiled-ARM test pins the body.
#disable-next-line BCP081
resource genAIContentTable 'Microsoft.OperationalInsights/workspaces/tables@2026-03-01' = {
  parent: logAnalytics
  name: 'AppGenAIContent'
  properties: {
    protectionLevel: 'Protected'
    plan: 'Analytics'
    retentionInDays: 90
    totalRetentionInDays: 90
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-${workload}-${environmentName}'
  location: location
  tags: tags
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logAnalytics.id
    IngestionMode: 'LogAnalytics'
    publicNetworkAccessForIngestion: 'Enabled'
    publicNetworkAccessForQuery: 'Enabled'
  }
}

output logAnalyticsId string = logAnalytics.id
output logAnalyticsName string = logAnalytics.name
output logAnalyticsCustomerId string = logAnalytics.properties.customerId
@description('Application Insights connection string for application telemetry.')
output appInsightsConnectionString string = appInsights.properties.ConnectionString
