// Next.js frontend (app/web) running on Container Apps.
// azd builds app/web/Dockerfile, pushes to ACR, and deploys into this app
// (matched by the `azd-service-name: web` tag). The web server proxies
// browser calls to the api same-origin (see app/web/src/app/api/[...path]),
// so the api base URL is a server-side env var, never exposed to the client.
@description('Location for the web container app.')
param location string

@description('Tags applied to all resources.')
param tags object

@description('Container Apps managed environment resource ID.')
param containerEnvId string

@description('Central Log Analytics workspace resource ID for diagnostic settings.')
param logAnalyticsWorkspaceId string

@description('Resource ID of the web user-assigned identity.')
param webIdentityResourceId string

@description('ACR login server the web image is pulled from.')
param acrLoginServer string

@description('Container image for the web app; azd replaces the default with the built app/web image.')
param webImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Base URL of the api the web server proxies to (no trailing /api).')
param apiBaseUrl string

@description('Application runtime environment (dev|prod).')
@allowed([
  'dev'
  'prod'
])
param appEnvironment string = 'dev'

@description('Dev user identity the web proxy injects as X-Dev-User (dev/demo only; ignored in prod).')
param devUser string = ''

@description('Custom domain bound to the web ingress (empty disables custom-domain binding).')
param customDomain string = ''

@description('''Container App resource name. Supplied by main.bicep rather than derived here
because the caller must know this name *before* this module is deployed: the deployed web
origin (https://<appName>.<containerEnvDefaultDomain>) is folded into the api's realtime
Origin allowlist, and the api module is deployed first. Keeping the name in one place means
that derivation can never drift from the resource it describes.''')
param appName string

@description('Existing Azure-managed certificate name to adopt (empty derives a stable name).')
param managedCertificateName string = ''

@description('Container Apps managed environment name (parent of the managed certificate).')
param containerEnvName string

@description('Default-off exact backend-URL cutover; retain existing certificate and diagnostic settings without redeploying them.')
param recoveryCutover bool = false

@description('Frontend auth provider (dev|entra). entra turns on MSAL sign-in in the browser.')
@allowed([
  'dev'
  'entra'
])
param authProvider string = 'dev'

@description('Entra SPA app registration client ID (required when authProvider == entra).')
param entraClientId string = ''

@description('Entra tenant ID for the SPA authority (required when authProvider == entra).')
param entraTenantId string = ''

@description('API scope the SPA requests (e.g. api://<api-app-id>/.default; required when authProvider == entra).')
param entraApiScope string = ''

@description('Enable the document-library browser UI. Default OFF (no library control is surfaced).')
param documentLibraryEnabled bool = false

@description('Enable the custom-tools / BYO remote-MCP browser UI. Default OFF (no custom-tools control is surfaced).')
param customToolsEnabled bool = false

@description('Enable the text-only chat-pilot UI compatibility path. Default OFF; the API target is configured separately.')
param chatPilotUiEnabled bool = false

@description('Show the Activity page and trace links; API independently enforces the same gate.')
param activityEnabled bool = false

@description('Exact API hostname allowed for the pilot web proxy.')
param chatPilotApiAllowedHost string = ''

// Always tell the web runtime when Entra was requested. It validates the three
// values and renders an explicit configuration error when any are missing;
// silently omitting the provider here would incorrectly fall back to dev auth.
var entraRequested = authProvider == 'entra'
var entraEnv = entraRequested ? [
  {
    name: 'WEB_AUTH_PROVIDER'
    value: 'entra'
  }
  {
    name: 'ENTRA_CLIENT_ID'
    value: entraClientId
  }
  {
    name: 'ENTRA_TENANT_ID'
    value: entraTenantId
  }
  {
    name: 'ENTRA_API_SCOPE'
    value: entraApiScope
  }
] : []

// In dev/demo (no Entra) the web proxy stamps a fixed user so the dev-auth api
// has a stable identity. Never inject a dev user in prod or when Entra was
// requested, even if that Entra configuration is incomplete.
var injectDevUser = appEnvironment != 'prod' && !empty(devUser) && !entraRequested
var devUserEnv = injectDevUser ? [
  {
    name: 'DEV_USER'
    value: devUser
  }
] : []

// The document-library browser control is surfaced only when its flag is on. The
// library API goes through the same-origin Next proxy. Default OFF -> no env, no
// control, no change to the chat UI.
var documentLibraryEnv = documentLibraryEnabled ? [
  {
    name: 'DOCUMENT_LIBRARY_ENABLED'
    value: 'true'
  }
] : []

// The custom-tools / BYO remote-MCP UI is only surfaced to the browser
// when the flag is on. The MCP-server API goes through the same-origin Next proxy
// (no public URL needed, like the library). Default OFF -> no env, no control, no
// change to the chat UI. Driven by the same infra flag as the API's
// AI4IA_CUSTOM_TOOLS_ENABLED.
var customToolsEnv = customToolsEnabled ? [
  {
    name: 'CUSTOM_TOOLS_ENABLED'
    value: 'true'
  }
] : []

var chatPilotUiEnv = chatPilotUiEnabled ? [
  {
    name: 'CHAT_PILOT_UI_ENABLED'
    value: 'true'
  }
  {
    name: 'CHAT_PILOT_API_ALLOWED_HOST'
    value: chatPilotApiAllowedHost
  }
] : []

var webEnv = concat([
  {
    name: 'AI4IA_ACTIVITY_ENABLED'
    value: string(activityEnabled)
  }
  {
    name: 'PORT'
    value: '8080'
  }
  {
    name: 'NODE_ENV'
    value: 'production'
  }
  {
    name: 'API_BASE_URL'
    value: apiBaseUrl
  }
], entraEnv, devUserEnv, documentLibraryEnv, customToolsEnv, chatPilotUiEnv)

// Custom-domain binding. The Azure-managed cert lives at the environment scope and
// is referenced from the app ingress so `azd provision` keeps the binding durable
// instead of wiping an imperatively-added hostname on every deploy. The cert name is
// parameterized so the current environment adopts its existing managed cert (no
// re-issue / duplicate subject) while greenfield derives a stable name.
var webManagedCertName = !empty(managedCertificateName) ? managedCertificateName : 'mc-${replace(customDomain, '.', '-')}'

resource managedEnv 'Microsoft.App/managedEnvironments@2024-10-02-preview' existing = {
  name: containerEnvName
}

resource webCert 'Microsoft.App/managedEnvironments/managedCertificates@2024-10-02-preview' = if (!empty(customDomain) && !recoveryCutover) {
  parent: managedEnv
  name: webManagedCertName
  location: location
  properties: {
    subjectName: customDomain
    domainControlValidation: 'CNAME'
  }
}

var webCustomDomains = empty(customDomain) ? [] : [
  {
    name: customDomain
    bindingType: 'SniEnabled'
    certificateId: recoveryCutover
      ? resourceId('Microsoft.App/managedEnvironments/managedCertificates', containerEnvName, webManagedCertName)
      : webCert.id
  }
]

resource webApp 'Microsoft.App/containerApps@2024-10-02-preview' = {
  name: appName
  location: location
  tags: union(tags, {
    'azd-service-name': 'web'
  })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${webIdentityResourceId}': {}
    }
  }
  properties: {
    managedEnvironmentId: containerEnvId
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        // Public frontend for the application.
        external: true
        targetPort: 8080
        transport: 'auto'
        allowInsecure: false
        customDomains: webCustomDomains
      }
      registries: [
        {
          server: acrLoginServer
          identity: webIdentityResourceId
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'web'
          image: webImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: webEnv
          // Preserve the explicit no-custom-probe shape of verified serving templates.
          probes: []
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 3
      }
    }
  }
}

// Per-app metrics for the web container app. Console/system logs already stream to
// LA via the managed environment's appLogsConfiguration (container-app logs are
// env-scoped only); this adds the per-app metric signal (HTTP 5xx, replica restarts,
// CPU/memory) into the same workspace for correlation.
resource webDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (!recoveryCutover) {
  name: 'to-log-analytics'
  scope: webApp
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    metrics: [
      { category: 'AllMetrics', enabled: true }
    ]
  }
}

output webAppName string = webApp.name
output webUrl string = 'https://${webApp.properties.configuration.ingress.fqdn}'
