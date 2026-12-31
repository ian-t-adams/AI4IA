# infra — Azure infrastructure

[`main.bicep`](./main.bicep) provisions the app at subscription scope: its
resource group, identities, monitoring, data services, web and API Container
Apps, and selected features. The gateway owner supplies the proxy, APIM
service, Foundry accounts, projects and model deployments. An `existing`
reference neither creates nor updates them.

## Files

- `main.bicep` — root deployment and module wiring.
- `main.parameters.json` — azd parameter bindings from `AZURE_*` and `AI4IA_*`
  environment values.
- `models.json` — app catalog and expected model deployment contracts, not capacity writes.
- `models.schema.json` — schema for `models.json`.
- `mcp-servers.json` / `mcp-servers.schema.json` — official MCP inventory.
- `voice-providers.json` / `voice-providers.schema.json` — realtime provider catalog.
- `abbreviations.json` — reference shorthand; actual names come from Bicep expressions.
- `modules/` — [root modules and standalone private network templates](modules/README.md).

## Modules

| Module | Purpose |
|---|---|
| `identity.bicep` | User-assigned managed identities |
| `monitoring.bicep` | Log Analytics and workspace-based Application Insights |
| `monitoring-reader-rg.bicep` | App resource-group-scoped Monitoring Reader for API metrics and existing workspace reads |
| `keyvault.bicep` | RBAC-mode Key Vault and its audit diagnostics |
| `foundry.bicep` / `models.bicep` | Foundry account/project references and `existing` (non-writing) catalog deployment references |
| `data.bicep` | Cosmos records, document and generated-media storage. The root does not enable inline attachment or avatar containers. |
| `api-private-network.bicep` | API environment, network and Cosmos private endpoint in the candidate and private phases |
| `blob-private-network.bicep` | Document Blob private endpoint when the API network module receives a storage ID; also available as a separate repair |
| [`media-blob` recovery packet](../docs/runbooks/deployment.md#media-blob-private-path-standalone) | Standalone media endpoint and DNS zone group, outside root provisioning |
| `search.bicep` | Azure AI Search service and RBAC |
| `containerapps.bicep` | Container Apps environment and ACR |
| `api.bicep` / `web.bicep` | API and web Container Apps |
| `apimcore.bicep` | Existing APIM reference plus the app-owned MCP product/subscription |
| `mcpgateway.bicep` / `apicenter.bicep` | Official MCP APIM plane and optional API Center inventory |
| `durabletask.bicep` | Optional Durable Task Scheduler and task hub |
| `alerts.bicep` / `cost.bicep` | Monitor alerting and budget tracking |

Model traffic uses the gateway-owned shared apps route
(`AI4IA_APPS_GATEWAY_ENABLED=true`). AI4IA declares neither a model proxy nor
an APIM model API. The apps route also serves the Foundry toolbox and Content
Understanding. It disables Azure OpenAI Realtime and Code Interpreter.
[Member video](../docs/runbooks/deployment.md#signed-member-video-profile)
uses `video-member-v1`. The signed [avatar profiles](../docs/runbooks/deployment.md#signed-avatar-profiles)
`avatar-use-v1` and `avatar-text-v1` enable avatar-only Speech Voice Live and
avatar management. Root provisioning activates none of these profiles.

### Shared APIM cutover posture

`apimcore.bicep` references the existing APIM service and declares the MCP
product and subscription. `mcpgateway.bicep` adds the enabled MCP children.
The product key cannot call model APIs. On the apps route, the official
toolbox uses managed identity. Preserve the unique suffix on globally named
resources. See [gateway ownership](../docs/runbooks/gateway-ownership.md).

Production runs the API in the private network phase. Cosmos has no public
access, and that phase disables public access to document and media Blob
storage. Other services, including Search, still use public endpoints. Use the
[private API procedure](../docs/runbooks/deployment.md#api-only-private-cosmos-recovery)
for Cosmos and document Blob connectivity. The [media Blob endpoint](../docs/runbooks/deployment.md#media-blob-private-path-standalone)
requires separate approval. Neither procedure restores retired proxy options
or authorizes [cleanup](../docs/runbooks/feature-enablement.md#retired-scaffolding-and-operational-add-ons).

## Deployment prerequisites

Use the [greenfield standup guide](../docs/runbooks/greenfield-standup.md) for a
new subscription or tenant. It is the deployment procedure; this README is the
module map. A deployer needs:

- Azure CLI, Python 3.12, PowerShell 7, and azd 1.29.0;
- subscription-scope Contributor plus Role Based Access Control Administrator
  (or Owner), because the template creates the resource group and role assignments;
- registered resource providers and approved model/Marketplace access with quota
  in East US 2, Sweden Central, and the targeted West US catalog region;
- lowercase 3-20 character workload/environment tokens, at most 22 characters
  combined, plus a Foundry token that preserves the complete account-name suffix;
- deployment-owned Entra/OIDC, owner, cost-center, publisher, budget date, and
  alert-recipient values.

Review the [configuration reference](../docs/configuration-reference.md)
before provisioning. The checked-in profile enables paid features. Distinguish
overridable azd bindings from literal parameters and API-only release settings.

The azd `preprovision` hook runs catalog/feature validation and the live model
availability, lifecycle, and quota check before submitting ARM. Azure CLI must be
logged into the same `AZURE_SUBSCRIPTION_ID`; an absent or mismatched credential
fails precisely rather than allowing a partial paid/shared-resource deployment.
Lifecycle checks inventory the target Foundry deployments: an exact existing
`Succeeded` deployment warns and reconciles, while greenfield/absent/drifted records block.
Postprovision then hard-gates model state and
enabled Content Understanding defaults with read-only GETs. The gateway alone
sets those defaults through receipt-backed manual REST until a gateway module
exists. Mismatches fail immediately with affected key names; only transient/auth
GET errors retry.

The first release must use the repository deploy workflow after its GitHub
variables and OIDC trust are configured. Do not run standalone `azd provision`
against a healthy environment: Bicep carries placeholder images for greenfield
creation, while the release workflow captures the current revisions and promotes
the exact built digests afterward.

Validate in a separate subscription for full catalog fidelity, or use the
runbook's explicitly reduced validation profile when subscription-wide model
quota prevents a duplicate catalog; see
[`../docs/runbooks/teardown.md`](../docs/runbooks/teardown.md).

## Checking a deployed environment

Compare **resolved intent**, not raw defaults, with dated read-only evidence:

1. Record the source commit, target subscription/environment, and effective
   deployment overrides. A reviewed `production` capacity policy and an enabled Speech
   provider can legitimately differ from the portable defaults.
2. Use a subscription/resource-group-scoped Resource Graph inventory, checking
   pagination and total counts. Query child resources and important settings
   through their native ARM contracts; a successful top-level list is not proof
   that every child was returned.
3. Compare catalog-derived deployment names, `deployments[].version`, SKU,
   effective capacity, region, and upgrade policy. Exclude providers disabled
   by the resolved posture, not models that happen to be missing live.
4. Compare Container App runtime gates, image digests, scaling/ingress, storage
   schemas, authentication posture, and literal role-assignment scopes. Inspect
   secret references and credential scopes, never secret values.
5. Classify differences: approved override, release-owned image, provider-created
   supporting resource, retained legacy resource, or genuine drift. Do not
   automatically copy a live deviation into Bicep or delete it.

**APIM inventory trap:** the older Azure CLI API-list contract can omit native
MCP APIs. Use the module's `2024-06-01-preview` contract and the catalog-derived
`<server>-mcp` resource name, and verify product membership. An omitted row from
the older list is not evidence that the MCP route is absent.

**History:** the [2026-09-06 observation](../docs/runbooks/feature-enablement.md#last-observed-deployment-posture)
used an older capacity profile and three Container Apps. It is not a baseline
for today's web and API release.
