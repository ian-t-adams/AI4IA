// Next.js frontend (app/web) running on Container Apps.
// azd builds app/web/Dockerfile, pushes to ACR, and deploys into this app
// (matched by the `azd-service-name: web` tag). The web server proxies
// browser calls to the api same-origin (see app/web/src/app/api/[...path]),
// so the api base URL is a server-side env var, never exposed to the client.
@description('Region for the web Container App.')
param location string

@description('Tags for resources created by this module.')
param tags object

@description('Resource ID of the Container Apps environment.')
param containerEnvId string

@description('Resource ID of the Log Analytics workspace for diagnostics.')
param logAnalyticsWorkspaceId string

@description('Resource ID of the user-assigned identity attached to the web app.')
param webIdentityResourceId string

@description('Registry hostname for pulling the application image.')
param acrLoginServer string

@description('Web container image. The quickstart default is a placeholder, not a release.')
param webImage string = 'mcr.microsoft.com/k8se/quickstart:latest'

@description('Origin of the API behind the web proxy. Omit the trailing /api.')
param apiBaseUrl string

@description('Runtime environment for the application.')
@allowed([
  'dev'
  'prod'
])
param appEnvironment string = 'dev'

@description('X-Dev-User value for dev authentication. Ignored in production and with Entra.')
param devUser string = ''

@description('Web ingress hostname. An empty value removes the custom binding.')
param customDomain string = ''

// main.bicep owns the name. Private API cutover changes the backend,
// not the web app that serves the existing hostname.
@description('''
Name of the web Container App, not its custom domain.
''')
param appName string

@description('Existing managed certificate name. Leave empty to derive it from the hostname.')
param managedCertificateName string = ''

@description('Name of the Container Apps environment that owns the managed certificate.')
param containerEnvName string

@description('Switch the web backend during private recovery without replacing certificate or diagnostic resources.')
param recoveryCutover bool = false

@description('Use entra for deployments. In dev mode all visitors share the configured DEV_USER. Outside local the API rejects dev auth unless explicitly allowed.')
@allowed([
  'dev'
  'entra'
])
param authProvider string = 'dev'

@description('Client ID of the Entra single-page application for browser sign-in.')
param entraClientId string = ''

@description('Tenant ID for Microsoft Entra authentication.')
param entraTenantId string = ''

@description('Scope the browser requests for API access when using Entra.')
param entraApiScope string = ''

@description('Show the document library. The API checks access separately.')
param documentLibraryEnabled bool = false

@description('Show the custom MCP connection editor. The API checks access separately.')
param customToolsEnabled bool = false

@description('Show the text-only pilot interface. This does not select the API target.')
param chatPilotUiEnabled bool = false

@description('Show Activity and trace links. The API checks access separately.')
param activityEnabled bool = false

@description('Required for the pilot. Match the HTTPS API_BASE_URL hostname exactly: it must contain .internal. and end in .azurecontainerapps.io. Invalid targets return 503.')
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

// The bare module hides the library. The checked-in profile enables it
// through documentUnderstandingEnabled. Requests use the same-origin proxy.
// The API checks access independently.
var documentLibraryEnv = documentLibraryEnabled ? [
  {
    name: 'DOCUMENT_LIBRARY_ENABLED'
    value: 'true'
  }
] : []

// The checked-in profile enables custom tools; the bare module hides them.
// The root passes the same flag to the API and web app.
// The browser uses the same-origin proxy to manage MCP servers.
// Hiding the editor does not replace the API's access checks.
// When disabled, the module omits the flag rather than emitting false.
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
