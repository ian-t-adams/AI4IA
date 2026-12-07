// AI4IA requirements data: IaC modules, the RBAC/permissions model, and package
// dependencies. Hand-maintained from infra/modules/*.bicep, the module role
// assignments, and the app/api + app/web manifests. Refresh when infra or deps change.
window.AI4IA_REQUIREMENTS = {
  iac: {
    provider: "Bicep + Azure Developer CLI (azd)",
    entry: "infra/main.bicep (subscription scope) → creates the resource group and wires every module",
    catalog: "infra/models.json is the deployment source of truth for model deployments and also generates the packaged API model catalog",
    modules: [
      { name: "identity.bicep", purpose: "User-assigned managed identities for the web and api services (keyless auth foundation)." },
      { name: "monitoring.bicep", purpose: "Observability baseline: Log Analytics + workspace-based Application Insights." },
      { name: "containerapps.bicep", purpose: "Container platform: Azure Container Registry + Container Apps managed environment." },
      { name: "keyvault.bicep", purpose: "Secrets + configuration baseline: RBAC-mode Key Vault + App Configuration roles; postprovision reconciles the sentinel." },
      { name: "data.bicep", purpose: "Application data store: Cosmos DB (canonical). Identity-only auth." },
      { name: "search.bicep", purpose: "Azure AI Search for indexing/retrieval. AAD-only; provisioned only when search is enabled." },
      { name: "foundry.bicep", purpose: "Azure AI Foundry (Cognitive Services) account + default project for one region." },
      { name: "models.bicep", purpose: "Model deployments for one Foundry account, driven by infra/models.json (sequential @batchSize(1))." },
      { name: "apimcore.bicep", purpose: "Owns/adopts the shared apim-mcp Basic v2 service, system identity, and diagnostic setting." },
      { name: "mcpgateway.bicep", purpose: "Official MCP children on the shared active Basic v2 APIM, isolated by an MCP-only product and subscription key." },
      { name: "apicenter.bicep", purpose: "Private tool catalog with IaC-owned MCP APIs, versions, APIM environment, and deployments." },
      { name: "durabletask.bicep", purpose: "Opt-in Durable Task Scheduler + task hub for workflow runs that must survive replica loss." },
      { name: "web.bicep", purpose: "Next.js frontend container app (azd-service-name: web)." },
      { name: "api.bicep", purpose: "FastAPI backend container app (azd-service-name: api)." },
      { name: "monitoring-reader-sub.bicep", purpose: "Grants a managed identity Monitoring Reader at subscription scope (batch metrics API)." },
      { name: "cost.bicep", purpose: "Cost guardrail: a resource-group-scoped consumption budget with optional alerts." },
      { name: "alerts.bicep", purpose: "Opt-in Azure Monitor alerting baseline (action group + metric alerts). Off by default." },
    ],
  },
  // Azure service data planes use managed identity + RBAC. Gateway hop keys are
  // independently scoped APIM subscriptions stored only as Container App secrets.
  rbac: [
    { assignee: "id-api", role: "Cosmos DB Built-in Data Contributor", scope: "Cosmos account", why: "Read/write canonical app state (sessions, usage, agents, docs).", module: "data.bicep" },
    { assignee: "id-api", role: "Storage Blob Data Contributor", scope: "Both storage accounts", why: "Read/write documents + generated media blobs.", module: "data.bicep" },
    { assignee: "id-api", role: "Search Index Data Contributor + Search Service Contributor", scope: "Search service", why: "Create/manage indexes and read/write documents (when search enabled).", module: "search.bicep" },
    { assignee: "id-api", role: "Key Vault Secrets Officer", scope: "Key Vault", why: "Write per-user (BYO) MCP connection secrets — only when custom tools enabled.", module: "keyvault.bicep" },
    { assignee: "id-api", role: "Monitoring Reader", scope: "Subscription", why: "Read Azure Monitor platform metrics via the batch metrics API for admin resource panels.", module: "monitoring-reader-sub.bicep" },
    { assignee: "id-api", role: "Durable Task Data Contributor", scope: "Durable Task hub", why: "Schedule and resume owner-scoped durable workflow runs when the feature is enabled.", module: "durabletask.bicep" },
    { assignee: "id-web / id-api", role: "AcrPull", scope: "Container Registry", why: "Pull container images to deploy.", module: "containerapps.bicep" },
    { assignee: "OIDC deployment identity", role: "App Configuration Data Owner", scope: "App Configuration store", why: "Provisioning-only postprovision reconciliation of Warm:Sentinel with Entra auth; web/API receive no write role.", module: "main.bicep / keyvault.bicep / postprovision.ps1" },
    { assignee: "Shared apim-mcp APIM (system-assigned)", role: "Foundry User", scope: "Primary Foundry project", why: "Mint the AAD bearer the Foundry toolbox MCP endpoint requires (when toolbox enabled).", module: "apimcore.bicep / foundry.bicep" },
    { assignee: "OIDC deployment / foundry-assets identity", role: "Foundry User", scope: "Primary Foundry project", why: "Provisioning-only reconciliation of canonical toolbox assets when enabled; not app runtime access.", module: "main.bicep / foundry.bicep" },
    { assignee: "OIDC deployment / catalog-reader identity", role: "Azure API Center Data Reader", scope: "API Center service", why: "Read the governed private MCP inventory when enabled; provisioning/operator access only.", module: "main.bicep / apicenter.bicep" },

  ],
  packages: {
    api: {
      runtime: "Python 3.12 (container image pinned to python:3.12-slim by digest)",
      manager: "uv (uv.lock is the lockfile)",
      items: [
        ["fastapi / starlette / uvicorn", "ASGI web framework + server (upper-bounded to keep the type gate stable)"],
        ["pydantic / pydantic-settings", "Models + settings/feature-flag validation"],
        ["httpx", "Outbound HTTP to the model gateway"],
        ["pyjwt[crypto]", "Entra bearer (RS256) validation; replaces python-jose to drop the vulnerable ecdsa dep"],
        ["azure-identity", "Managed-identity token acquisition for every Azure data plane"],
        ["azure-cosmos + aiohttp", "Async Cosmos DB client (canonical state)"],
        ["azure-storage-blob", "Document + media blob storage (async)"],
        ["azure-search-documents", "AI Search data + index plane (keyless)"],
        ["azure-keyvault-secrets", "Durable per-user MCP secrets"],
        ["azure-monitor-querymetrics", "Batch metrics API for the admin resource panels"],
        ["azure-monitor-query", "Read-only Log Analytics KQL for the admin operations/security dashboard"],
        ["azure-monitor-opentelemetry + opentelemetry-instrumentation-httpx", "App Insights traces/metrics/events"],
        ["durabletask + durabletask-azuremanaged", "Opt-in durable workflow orchestration and Azure-managed scheduler transport"],
        ["pypdf / python-multipart", "PDF extraction + multipart uploads"],
        ["webiq", "Official WebIQ auth/transport for eleven fixed v3 search/retrieval routes (Bicep default off; showcase profile on; endpoint entitlements still required)"],
      ],
      dev: ["pytest / pytest-asyncio / anyio", "ruff (lint)", "pyright (type gate, basic mode)"],
      extra: "foundry extra (azure-ai-projects==2.9.0, azure-identity, jsonschema) — provisioning-only; installed by app-ci and foundry-assets, never by the runtime image",
    },
    web: {
      runtime: "Node.js >=22.22.2 <23 (container image pinned to node:22-alpine by digest)",
      manager: "npm (package-lock.json; deterministic npm ci)",
      items: [
        ["next 16", "React framework (App Router, standalone output)"],
        ["react / react-dom 19", "UI runtime"],
        ["@azure/msal-browser 5 + @azure/msal-react 5", "Entra sign-in (SPA)"],
      ],
      dev: ["typescript 6", "eslint 10 + eslint-config-next 16", "vitest 4 + Testing Library + jsdom (chat-path tests)"],
    },
  },
  prerequisites: [
    "Azure subscription + Azure CLI login with subscription Contributor and Role Based Access Control Administrator (or Owner)",
    "Azure Developer CLI 1.29.0, Python 3.12, PowerShell 7 on every OS, GitHub CLI, Docker, and Bicep/Azure CLI",
    "Required resource providers registered, plus model/Marketplace access and quota in every catalog region",
    "For Entra auth: web SPA + API app registrations (client id, tenant id, audience/scope)",
    "For CI deploy: one federated identity with both production-environment and main-branch OIDC subjects",
    "Deployment-owned owner, cost center, APIM publisher, fixed budget start date, amount, and alert recipient",
    "Review the paid showcase feature profile and disable unneeded capabilities before first provision",
  ],
};
