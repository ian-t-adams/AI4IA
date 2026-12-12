# Gateway source contracts

> **Superseded in part.** The app-local SimpleL7Proxy, its identity, the APIM
> `openai` model API, the realtime/Voice Live/Code Interpreter/photo-avatar
> APIs, the Claude target units and the former gateway module are no longer
> in source; their rows were removed. Model traffic uses only the gateway-owned
> shared apps lane. Remaining file/line citations predate that removal and are
> historical; re-derive them before relying on a line number.

This is a **source-only contract inventory**, not an Azure inventory, adoption
receipt, deployment instruction, role readback, or runtime acceptance result.
It records names and expressions, never credential values. The legacy writer
baseline is Git commit `68aabaca`; current file/line citations describe the
reference conversion and app-owned MCP-child restoration in this PR.

Gateway owns the APIM parent, service-wide settings/diagnostics, model-serving
APIs, Foundry account/project lifecycle, CU model bindings/access, and proxy
resources. AI4IA owns its MCP children, agents/tools/data connections, custom
analyzer records, and application infrastructure. An `existing` declaration
neither adopts a resource physically nor validates its complete configuration.
Previously granted roles and deployed resources are not deleted by this change.

## Identity and legacy naming

Names below are expressions, not resolved production identities. In particular,
the supplied first-access gateway resource names do **not** replace these
defaults. Scope/name overrides require separately verified prior adoption.

| Resource or contract | Name/ID expression | Source |
| --- | --- | --- |
| Legacy gateway resource group | `gatewayResourceGroupName = 'rg-${workload}-${environmentName}'` | `infra/main.bicep:19` |
| Legacy APIM name | `take('apim-mcp-${workload}-${environmentName}-${uniqueString(subscription().id, environmentName)}', 50)` | `infra/main.bicep:22` |
| APIM reference and scope | `apim.name = empty(existingApimName) ? take('apim-mcp-${workload}-${environmentName}-${uniqueSuffix}', 50) : existingApimName`; module scope `resourceGroup(gatewayResourceGroupName)` | `infra/modules/apimcore.bicep:46`; `infra/main.bicep:759` |
| APIM resource ID | `apim.id`, exported as `apimId`; resolved in the module's selected resource-group scope | `infra/modules/apimcore.bicep:81` |
| Foundry resource group | `foundryResourceGroupName = 'rg-${workload}-${environmentName}'` | `infra/main.bicep:31` |
| Foundry account names | `foundryAccountNameOverrides[?r.name] ?? take('mf-${foundryToken}-${environmentName}-${r.name}-${uniqueSuffix}', 60)` | `infra/main.bicep:862` |
| Naming inputs | `foundryToken = models.naming.foundryToken`; `subscriptionToken = models.naming.subscriptionToken`; `uniqueSuffix = uniqueString(subscription().id, environmentName)` | `infra/main.bicep:488`; `infra/main.bicep:489`; `infra/main.bicep:521` |
| Foundry project names | `take('proj-default-${foundryToken}-${environmentName}-${r.name}', 60)` | `infra/main.bicep:863` |
| Account/project references | Account `name: accountName`; project `parent: account`, `name: projectName`; module scope `resourceGroup(foundryResourceGroupName)` | `infra/modules/foundry.bicep:49`; `infra/modules/foundry.bicep:53`; `infra/main.bicep:1212` |
| Account/project outputs | `accountId = account.id`, `accountName = account.name`, `endpoint = account.properties.endpoint`, `projectName = project.name`, `principalId = account.identity.principalId` | `infra/modules/foundry.bicep:64`–`76` |
| Project endpoint | `https://${toLower(accountName)}.services.ai.azure.com/api/projects/${project.name}` | `infra/modules/foundry.bicep:74` |
| Toolbox upstream | `${primaryFoundryProjectEndpoint}/toolboxes/${s.name}/mcp`, derived from the same account/project name arrays | `infra/main.bicep:864`–`870` |
| Model deployment name | `${deploymentNameBase(m)}-${subscriptionToken}-${r.name}-${skuShort[d.sku]}`; catalog-selected rows, not a new fixed model list | `infra/main.bicep:499`; `infra/main.bicep:513`; `infra/modules/models.bicep:30` |

`AZURE_EXPECTED_MODEL_DEPLOYMENTS.accountId` derives from the selected existing
account's `foundry[i].outputs.accountId` (`infra/main.bicep:1295`), not the app
resource group. This keeps the legacy default identity unchanged and preserves
the exact account scope when a separately adopted Foundry group is selected.
The compiled-output control checks the actual module reference.

## Speech and Content Understanding home bindings

| Binding | Declaration and consumer | Delivery / boundary |
| --- | --- | --- |
| Speech managed-model home | Managed-model `initialRegion` is catalog-owned (`eastus2` for the current first model); the Bicep selection uses `speechVoiceLiveRegionName`, `speechVoiceLiveIndex`, then `foundry[index].outputs.accountName/endpoint` | `infra/voice-providers.json:93`; `infra/main.bicep:722`–`725` |
| Photo-avatar home account/project | Catalog `photoAvatars.homeRegion` selects `photoAvatarIndex`; gateway gets `foundry[index].outputs.endpoint/projectName` | `infra/voice-providers.json:458`; `infra/main.bicep:729`–`730`; `infra/main.bicep:833`–`834` |
| CU primary account | `primaryFoundryIndex` matches primary `location`; `primaryFoundryEndpoint = foundry[index].outputs.endpoint`; the existing account/project module receives `foundryAccountNames[i]` in the selected Foundry resource group | `infra/main.bicep:699`–`707`; `infra/main.bicep:1212`–`1217`; `infra/modules/foundry.bicep:49`–`56` |
| CU runtime endpoint | `effectiveCuBaseUrl = !empty(cuBaseUrl) ? cuBaseUrl : primaryFoundryEndpoint`; passed to `cuBaseUrl`; emitted as `AI4IA_CU_BASE_URL` only in the enabled document configuration; on the apps lane the API ignores it for the packaged `contentUnderstandingPath` route | `infra/main.bicep:731`; `infra/main.bicep:1053`; `infra/modules/api.bicep:745`; client consumer `app/api/src/ai4ia_api/content_understanding/client.py` |
| CU completion/embedding bindings | Primary catalog records determine `primaryCuCompletionDeployment` / `primaryCuEmbeddingDeployment`; API receives their exact `deploymentName` fields | `infra/main.bicep:710`–`712`; `infra/main.bicep:1057`–`1060`; plain env `AI4IA_CU_COMPLETION_DEPLOYMENT` / `AI4IA_CU_EMBEDDING_DEPLOYMENT` at `infra/modules/api.bicep:757` and `765` |
| CU access is gateway-owned | The unused `contentUnderstandingPrincipalIds` compatibility input and its main-template intent were removed; no Foundry role assignment is authored and existing grants are not managed by AI4IA IaC | `infra/modules/foundry.bicep` (existing account/project only) |
| CU operational model-default consumer | `AZURE_PRIMARY_FOUNDRY_*` and `AZURE_CONTENT_UNDERSTANDING_*` are read by `Register-ContentUnderstandingDefault`; endpoint drives the read-only defaults and analyzer GETs | `scripts/postprovision.ps1`, `Register-ContentUnderstandingDefault` |
| CU custom analyzer selection | `cuAgenticAnalyzerId` is an input/output and conditional plain env, not a Cognitive Services analyzer resource declaration | `infra/main.bicep:252`; `infra/main.bicep:1055`; `infra/main.bicep:1303`; `infra/modules/api.bicep:776`; `scripts/postprovision.ps1:918` |
| App analyzer records | The authenticated library route creates owner-scoped analyzer records through the repository; this is app ownership, not CU account/model-binding ownership | `app/api/src/ai4ia_api/routers/library.py:1666`–`1684`; `app/api/src/ai4ia_api/library/cosmos_repo.py:300` |

The runtime `cuBaseUrl` override and the operational primary-account endpoint
are distinct inputs. Source preservation does not establish their equality,
endpoint readiness, managed-model availability, or current grants.
No Bicep custom-analyzer resource is created or removed by this conversion.
APIM home named-value declarations now retain names only, not their values.
The Speech endpoint-derived variables and photo-avatar account/project inputs
do not establish the adopted service's actual backend binding. The retained
photo-avatar policy consumes the region endpoint/project named-value names;
those values need separate gateway-owner readback.

## APIM children, subscriptions, and credential names

All child names below are scoped to the selected existing APIM service.
`listSecrets().primaryKey` is retained **as source**, never executed for this
inventory. It reads an APIM subscription credential, not a Foundry account key.

| Child/credential | Exact name expression or API name | Current source |
| --- | --- | --- |
| App MCP product and subscription | Both `mcpProductName = '${workload}-mcp'`; subscription scope `/products/${mcpProductName}` | Writable `infra/modules/apimcore.bicep:44`, `54`, `66`, `72` |
| App MCP backend/API | `${s.name}-backend`; `${s.name}-mcp`; route `${s.name}/mcp` | Writable `infra/modules/mcpgateway.bicep:22`–`56` |
| App MCP policy/link | Policy `policy`, parent `mcpApis[i]`; product/API link `mcpApis[i].name`, parent existing `mcpProduct` | Writable `infra/modules/mcpgateway.bicep:105`–`129` |
| MCP credential header/query | `Ocp-Apim-Subscription-Key` / `subscription-key`; both scrubbed before provider policies | `infra/modules/mcpgateway.bicep:59`–`62`; `infra/modules/mcpgateway.bicep:111` |

The default `workload` remains unchanged (`infra/main.bicep:11`).
`mcpgateway.mcpProduct` is an existing reference, not a second product writer
(`infra/modules/mcpgateway.bicep:117`). The MCP module is conditional on
`enableOfficialMcp` (`infra/main.bicep:872`); the MCP-only product/subscription
narrowing in apimcore remains unconditional. Model-serving APIM resources
remain references, not app-owned writes.

## Output delivery: exports are not runtime environment variables

There are three distinct mechanisms:

1. Root deployment outputs become azd settings under their exact output names.
   Operators/workflows consume selected names through azd or environment reads,
   for example `scripts/postprovision.ps1:896` and
   `.github/workflows/deploy.yml:1086`. This is not automatic injection of those
   names into API containers.
2. Sibling Bicep module outputs pass directly as API/web module parameters.
   Container templates then emit the runtime env names listed below.
3. Secure module outputs pass as secure parameters into Container App
   `configuration.secrets`; runtime env uses `secretRef`. Their values are not
   root deployment outputs. Key Vault recovery descriptors are a separate
   conditional mechanism, not the default source of APIM keys.

### Every gateway module output and downstream delivery

| Output and source | Binding/export consumer | Runtime env or destination; mode |
| --- | --- | --- |

`apimcore.gatewayUrl` additionally supplies `AI4IA_OFFICIAL_MCP_GATEWAY_URL`
(plain env), and its secure `mcpSubscriptionKey` supplies secret
`official-mcp-subscription-key` → `AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY`
(`infra/modules/apimcore.bicep:82`, `96`;
`infra/main.bicep:1136`–`1137`;
`infra/modules/api.bicep:1034`–`1051`).
Its `apimName`, `apimId`, `principalId`, and `mcpProductName` feed resource,
identity-intent, and MCP-child bindings, not credential env
(`infra/main.bicep:791`–`794`, `877`–`887`).
The mcpgateway outputs `mcpApimName` / `mcpGatewayBaseUrl` remain compatibility
outputs; main uses apimcore's corresponding outputs instead
(`infra/modules/mcpgateway.bicep:130`–`131`).

The HTTP gateway credential header is `AI4IA_MODEL_GATEWAY_API_KEY_HEADER`
(`infra/modules/api.bicep:502`, default parameter `infra/modules/api.bicep:95`).
The source does not pass the proxy's model-serving credential into FastAPI.

### Every root main output

Every row is an **azd setting with the same name**. Runtime names below describe
separate sibling-module bindings of the same source, not reads of the root
output. “Export only” means no literal operational consumer was found in the
current repository's scripts/workflows; it does not imply an external caller
cannot consume the public output contract.

| Root output / source | Source-backed downstream consumer or runtime mapping |
| --- | --- |
| `AZURE_RESOURCE_GROUP` — `infra/main.bicep:1240` | Operator setting `scripts/postprovision.ps1:327`; workflow environment lookup `.github/workflows/deploy.yml:1086` |
| `AZURE_LOCATION` — `infra/main.bicep:1241` | Operator setting `scripts/postprovision.ps1:880`; workflow setting `.github/workflows/deploy.yml:1086` |
| `AZURE_TAGS` — `infra/main.bicep:1242` | Export only; module resource tags, not runtime env |
| `AZURE_KEY_VAULT_NAME` — `infra/main.bicep:1243` | Export only; no API credential env |
| `AZURE_KEY_VAULT_URI` — `infra/main.bicep:1244` | Equivalent sibling output → `AI4IA_CUSTOM_TOOLS_SECRET_VAULT_URI`, plain URI env when custom tools enabled, `infra/main.bicep:1115`; `infra/modules/api.bicep:1015`; runtime secrets remain in Key Vault |
| `AZURE_COSMOS_ENDPOINT` — `infra/main.bicep:1247` | Equivalent sibling output → `AI4IA_COSMOS_ENDPOINT`, plain env `infra/modules/api.bicep:1158` |
| `AZURE_COSMOS_DATABASE` — `infra/main.bicep:1248` | Equivalent sibling output → `AI4IA_COSMOS_DATABASE`, plain env `infra/modules/api.bicep:1162` |
| `AZURE_CONTAINER_REGISTRY_ENDPOINT` — `infra/main.bicep:1249` | Workflow setting `.github/workflows/deploy.yml:1086`; image/registry template input, not API env |
| `AZURE_CONTAINER_REGISTRY_NAME` — `infra/main.bicep:1250` | Export only |
| `AZURE_CONTAINER_APPS_ENVIRONMENT_NAME` — `infra/main.bicep:1251` | Export only; equivalent sibling value is a resource/certificate binding, `infra/main.bicep:1162` |
| `AZURE_CONTAINER_APPS_ENVIRONMENT_ID` — `infra/main.bicep:1252` | Export only; equivalent sibling value is `containerEnvId`, not env, `infra/main.bicep:972`, `1149` |
| `AZURE_MODEL_GATEWAY_URL` — `infra/main.bicep:1253` | Operator setting `scripts/postprovision.ps1:697`; runtime `AI4IA_MODEL_GATEWAY_URL`, plain env |
| `AZURE_APIM_GATEWAY_URL` — `infra/main.bicep:1254` | Operator setting `scripts/postprovision.ps1:698`; shared APIM/MCP parameter |
| `AZURE_APIM_NAME` — `infra/main.bicep:1255` | Export only; underlying name also binds the gateway and app MCP modules |
| `AZURE_APIM_RESOURCE_ID` — `infra/main.bicep:1256` | Operator setting `scripts/postprovision.ps1:730`; workflow readback `.github/workflows/deploy.yml:1133`; no API env |
| `AZURE_OFFICIAL_MCP_GATEWAY_URL` — `infra/main.bicep:1263` | Runtime equivalent `AI4IA_OFFICIAL_MCP_GATEWAY_URL`, conditional plain env `infra/modules/api.bicep:1044` |
| `AZURE_FOUNDRY_PROJECT_ENDPOINT` — `infra/main.bicep:1268` | Operator setting `scripts/provision-foundry-toolbox.py:583`; workflow `AZURE_FOUNDRY_PROJECT_ENDPOINT` env `.github/workflows/foundry-assets.yml:166`; not a new API endpoint env |
| `AZURE_API_CENTER_NAME` — `infra/main.bicep:1272` | Export only; app catalog resource identity |
| `AZURE_API_URL` — `infra/main.bicep:1273` | Operator/observer setting `scripts/postprovision.ps1:659`; sibling `servingApiUrl` → web `API_BASE_URL` and conditional `API_PUBLIC_URL`, plain env `infra/main.bicep:1153`, `1177`; `infra/modules/web.bicep:141`, `199` |
| `AZURE_API_TARGET_URL` — `infra/main.bicep:1274` | Export only; target and serving origins remain distinct |
| `AZURE_API_APP_NAME` — `infra/main.bicep:1275` | Scoped operational setting `scripts/check-api-private-network.py:235`; workflow `.github/workflows/deploy.yml:1087` |
| `AZURE_API_NETWORK_PHASE` — `infra/main.bicep:1276` | Workflow setting `.github/workflows/deploy.yml:1104`, `1124`; not a runtime permission |
| `AZURE_SERVING_API_URL` — `infra/main.bicep:1277` | Export only; same sibling web mapping as `AZURE_API_URL` |
| `AZURE_WEB_URL` — `infra/main.bicep:1278` | Observer setting `scripts/status-snapshot.ps1:134`; derived allowed origins use the environment default domain separately, `infra/main.bicep:747` |
| `AZURE_WEB_APP_NAME` — `infra/main.bicep:1279` | Workflow setting `.github/workflows/deploy.yml:1087` |
| `AZURE_FOUNDRY_ENDPOINTS` — `infra/main.bicep:1281` | Structured azd setting consumed by `scripts/check-model-availability.py:251`; not an API env model list |
| `AZURE_EXPECTED_MODEL_DEPLOYMENTS` — `infra/main.bicep:1290` | Structured azd setting consumed by `scripts/postprovision.ps1:325`; includes exact inventory/capacity evidence, not runtime admission |
| `AZURE_CONTENT_UNDERSTANDING_ENABLED` — `infra/main.bicep:1301` | Operator setting `scripts/postprovision.ps1:882`; same root flag → `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED`, conditional plain env `infra/modules/api.bicep:782` |
| `AZURE_CONTENT_UNDERSTANDING_PREVIEW_ENABLED` — `infra/main.bicep:1302` | Operator setting `scripts/postprovision.ps1:902`; runtime equivalent `AI4IA_CU_PREVIEW_ENABLED`, conditional plain env `infra/modules/api.bicep:771` |
| `AZURE_CONTENT_UNDERSTANDING_AGENTIC_ANALYZER_ID` — `infra/main.bicep:1303` | Operator setting `scripts/postprovision.ps1:918`; runtime equivalent `AI4IA_CU_AGENTIC_ANALYZER_ID`, conditional plain env `infra/modules/api.bicep:776` |
| `AZURE_PRIMARY_FOUNDRY_REGION` — `infra/main.bicep:1304` | Operator setting `scripts/postprovision.ps1:898`; no CU region env is separately emitted |
| `AZURE_PRIMARY_FOUNDRY_ACCOUNT_NAME` — `infra/main.bicep:1305` | Operator setting `scripts/postprovision.ps1:897`; no direct account-name credential env |
| `AZURE_PRIMARY_FOUNDRY_ENDPOINT` — `infra/main.bicep:1306` | Operator setting `scripts/postprovision.ps1:899`; default source for runtime `AI4IA_CU_BASE_URL`, plain env |
| `AZURE_CONTENT_UNDERSTANDING_COMPLETION_DEPLOYMENT` — `infra/main.bicep:1307` | Operator setting `scripts/postprovision.ps1:900`; runtime `AI4IA_CU_COMPLETION_DEPLOYMENT`, plain env |
| `AZURE_CONTENT_UNDERSTANDING_COMPLETION_CAPACITY` — `infra/main.bicep:1308` | Operator setting `scripts/postprovision.ps1:903`; not an API runtime capacity env |
| `AZURE_CONTENT_UNDERSTANDING_EMBEDDING_DEPLOYMENT` — `infra/main.bicep:1309` | Operator setting `scripts/postprovision.ps1:901`; runtime `AI4IA_CU_EMBEDDING_DEPLOYMENT`, plain env |
| `AZURE_APP_IDENTITIES` — `infra/main.bicep:1310` | Structured export only; API sibling identity client ID → `AZURE_CLIENT_ID`, plain env `infra/main.bicep:979`; `infra/modules/api.bicep:1166`; resource IDs bind ACA identities |
| `AZURE_SEARCH_ENDPOINT` — `infra/main.bicep:1311` | Equivalent sibling output → `AI4IA_SEARCH_ENDPOINT`, conditional plain env `infra/main.bicep:1101`; `infra/modules/api.bicep:948` |
| `AZURE_SEARCH_SERVICE_NAME` — `infra/main.bicep:1312` | Export only |

### Consumed app infrastructure outputs without root exports

These are also part of the source consumer contract; they must not be confused
with gateway resource ownership.

| Producer output / binding source | Destination; mode and template source |
| --- | --- |
| `data.documentBlobAccountUrl/documentBlobContainerName`, `infra/main.bicep:1051`–`1052` | `AI4IA_DOCUMENT_BLOB_ACCOUNT_URL` / `AI4IA_DOCUMENT_BLOB_CONTAINER`, conditional plain env `infra/modules/api.bicep:733`–`741` |
| `data.inlineAttachmentBlobContainerName`, `infra/main.bicep:1070` | `AI4IA_INLINE_ATTACHMENT_BLOB_CONTAINER`, conditional plain env `infra/modules/api.bicep:880` |
| `data.imageBlobAccountUrl/imageBlobContainerName`, `infra/main.bicep:1089`–`1090` | `AI4IA_IMAGE_BLOB_ACCOUNT_URL` / `AI4IA_IMAGE_BLOB_CONTAINER`, conditional plain env `infra/modules/api.bicep:900`–`906` |
| `data.photoAvatarBlobAccountUrl/photoAvatarBlobContainerName`, `infra/main.bicep:1092`–`1093` | `AI4IA_PHOTO_AVATAR_BLOB_ACCOUNT_URL` / `AI4IA_PHOTO_AVATAR_BLOB_CONTAINER`, conditional plain env `infra/modules/api.bicep:918`–`924` |
| `data.cosmosId`, `infra/main.bicep:1110` | `AI4IA_METRICS_COSMOS_RESOURCE_ID`, plain env `infra/modules/api.bicep:982` |
| `search.searchId`, `infra/main.bicep:1107` | `AI4IA_METRICS_SEARCH_RESOURCE_ID`, conditional plain env `infra/modules/api.bicep:988` |
| `monitoring.logAnalyticsCustomerId`, `infra/main.bicep:1109` | `AI4IA_LOG_ANALYTICS_WORKSPACE_ID`, plain env `infra/modules/api.bicep:1000` |
| `monitoring.logAnalyticsId`, `infra/main.bicep:977` | `AI4IA_LOG_ANALYTICS_WORKSPACE_RESOURCE_ID`, plain env `infra/modules/api.bicep:1004`; also diagnostic resource inputs |
| `durabletask.endpoint/taskHubName`, `infra/main.bicep:1079`–`1080` | `AI4IA_DURABLE_TASK_ENDPOINT` / `AI4IA_DURABLE_TASK_HUB_NAME`, conditional plain env `infra/modules/api.bicep:858`–`864` |
| `platform.containerEnvDefaultDomain`, `infra/main.bicep:747`, `953` | Derived `AI4IA_REALTIME_ALLOWED_ORIGINS` and serving URLs, plain env `infra/modules/api.bicep:626`; not a secret |
| API identity `resourceId/clientId`, `infra/main.bicep:978`–`979` | ACA user-assigned identity attachment / `AZURE_CLIENT_ID`, not a role grant; `infra/modules/api.bicep:1166` |
| Web identity `resourceId`, `infra/main.bicep:1151` | ACA user-assigned identity attachment, `infra/modules/web.bicep:244`; no frontend credential env |

Private recovery preserves optional Key Vault secret metadata through
`RecoverySecretDescriptor.keyVaultUrl/identity` and `inheritedSecrets`
(`infra/modules/api.bicep:29`–`56`). Non-Key-Vault inherited secrets use the
existing source app's `listSecrets()` only in that separate approved path.
Neither URI env settings nor this inventory disclose secret values or authorize
recovery. Proxy env/secret arrays remain retained inputs only; the existing proxy
app declaration does not apply those arrays.

## Principal, role, and scope inventory

### Gateway references and removed grant intents

Reference assignment IDs are not proof of their stored principal/role tuple.
The retained `sharedApimPrincipalId` input comes from
`apimcore.outputs.principalId` (`infra/main.bicep:794`), but current reference
declarations contain no assignment properties.

| Contract / status | Principal expression | Role and assignment-name expression | Scope / source |
| --- | --- | --- | --- |
| Removed direct OpenAI account grant loop | Historical `pid in dataPlanePrincipalIds`; the input and `nativeFoundryPrincipalIds` are now removed | Historical `guid(account.id, pid, openAiUserRoleId)`; OpenAI User role | Historical account scope `68aabaca:infra/modules/foundry.bicep:126`–`132` |
| Removed CU grant loop and compatibility input | Historical `pid in contentUnderstandingPrincipalIds`; input and intent now removed | CU Contributor `59a2dba3-6303-4fd8-9a2e-8cbb4bdda972`; historical `guid(account.id, pid, contentUnderstandingRoleId)` | Historical account scope `68aabaca:infra/modules/foundry.bicep:123`, `136`–`142` |
| Removed project asset/toolbox grant loop | APIM principal when official MCP + toolbox enabled; deployment principal when toolbox enabled and nonempty | Foundry User; historical `guid(project.id, pid, foundryUserRoleId)` | Historical project scope `68aabaca:infra/modules/foundry.bicep:151`–`157`; current principal union `infra/main.bicep:887`–`889`, `1221` |
| Removed proxy App Configuration reader grant and compatibility input | Historical `[proxyIdentity.principalId]`; no current input | Data Reader `516239f1-63e1-4d78-a4de-a74fb236a071`; historical `guid(appConfig.id, pid, appConfigDataReaderRoleId)` | Historical `appConfig`; `68aabaca:infra/modules/keyvault.bicep:75`, `98`–`104` |
| Removed App Configuration deployment-owner grant and compatibility input | Historical nonempty `[deploymentPrincipalId]`; no current input | Data Owner `5ae67dd6-50cb-40e7-96ff-dc2bfa4b606b`; historical `guid(appConfig.id, pid, appConfigDataOwnerRoleId)` | Historical `appConfig`; `68aabaca:infra/modules/keyvault.bicep:76`, `108`–`114` |

The shared identity loop is now app-only (`s != 'proxy'`), with a distinct
existing `proxyIdentity`; ACR pull principals also filter out proxy
(`infra/modules/identity.bicep:24`; `infra/main.bicep:555`).
App Configuration store/diagnostics, compatibility inputs/outputs and the sentinel
writer are removed from source. Incremental deployment does not delete the live
`appcs-ai4ia-slurmfactory-vypvgrncoed2o` store or its grants/diagnostics. Deletion
is a separate, held, gateway- and user-approved live step. Monitoring resources
remain app-owned.

### Current app-owned Bicep role writers

Built-in Azure role IDs below are public source constants, not credentials.
For Azure Authorization assignments, the role definition expression is
`subscriptionResourceId('Microsoft.Authorization/roleDefinitions', <role variable>)`.

| Writer | Principal expression / binding | Role / assignment name | Exact scope / source |
| --- | --- | --- | --- |
| `acrPullAssignments` | `pid in acrPullPrincipalIds`; app-only `allPrincipalIds` at `infra/main.bicep:555`, `675` | AcrPull `7f951dda-4ed3-4680-a7ca-43fe172d538d`; `guid(acr.id, pid, acrPullRoleId)` | `acr`; `infra/modules/containerapps.bicep:45`–`53` |
| `apiMonitoringReaderRg` | `principalId = apiIdentity.principalId`, `infra/main.bicep` | Monitoring Reader `43d0d8ad-25c7-4714-9337-8ba259a9fe05`; `guid(resourceGroup().id, principalId, monitoringReaderRoleId)` | App RG module target; `infra/modules/monitoring-reader-rg.bicep`; no gateway-owned resource writes. Live subscription grant retirement is a separate phase. |
| `cosmosDataRole` | `apiPrincipalId = apiIdentity.principalId`, `infra/main.bicep:627` | Cosmos SQL Data Contributor `00000000-0000-0000-0000-000000000002`; `${cosmos.id}/sqlRoleDefinitions/${cosmosDataContributorRoleId}`; `guid(cosmos.id, apiPrincipalId, cosmosDataContributorRoleId)` | `cosmos.id`, parent `cosmos`; `infra/modules/data.bicep:278`–`287` |
| `documentStorageRole` | `apiPrincipalId`; `deployDocumentStorage` gate | Blob Data Contributor `ba92f5b4-2d11-453d-a403-e96b0029c9fe`; `guid(documentStorage.id, apiPrincipalId, storageBlobDataContributorRoleId)` | `documentStorage`; `infra/modules/data.bicep:318`, `407`–`414` |
| `imageStorageRole` | `apiPrincipalId`; `deployMediaStorage` gate | Same Blob Data Contributor; `guid(imageStorage.id, apiPrincipalId, storageBlobDataContributorRoleId)` | `imageStorage`; `infra/modules/data.bicep:489`–`496` |
| `kvRoleAssignments` | `pid in keyVaultReaderPrincipalIds`; main supplies `[]`, `infra/main.bicep:603` | Secrets User `4633458b-17de-408a-b874-0445c86b69e6`; `guid(keyVault.id, pid, kvSecretsUserRoleId)` | `keyVault`; `infra/modules/keyvault.bicep:75`, `78`–`85` |
| `kvSecretsOfficerAssignments` | `pid in secretsOfficerPrincipalIds`; API principal only when custom tools enabled, `infra/main.bicep:614` | Secrets Officer `b86a8fe4-44ce-4948-aee5-eccb2c155cd7`; `guid(keyVault.id, pid, kvSecretsOfficerRoleId)` | `keyVault`; `infra/modules/keyvault.bicep:76`, `88`–`95` |
| `apiSearchIndexDataRole` | `apiPrincipalId = apiIdentity.principalId`, `infra/main.bicep:658`; `deploySearch` gate | Search Index Data Contributor `8ebe5a00-799e-43f5-93ac-243d3dce84a7`; `guid(search.id, apiPrincipalId, searchIndexDataContributorRoleId)` | `search`; `infra/modules/search.bicep:60`, `84`–`91` |
| `apiSearchServiceRole` | Same API principal and gate | Search Service Contributor `7ca78c08-252a-4471-8644-bb5ff32d4ba0`; `guid(search.id, apiPrincipalId, searchServiceContributorRoleId)` | `search`; `infra/modules/search.bicep:61`, `94`–`101` |
| `apiCenterDataReaders` | `principalId in dataReaderPrincipalIds`; nonempty deployment principal when private catalog enabled, `infra/main.bicep:892`, `909` | API Center Data Reader `c7244dfb-f447-457d-b2ba-3999044d1706`; `guid(apiCenter.id, principalId, apiCenterDataReaderRoleId)` | `apiCenter`; `infra/modules/apicenter.bicep:39`, `58`–`65` |
| `dataContributorAssignments` | `pid in dataContributorPrincipalIds`; API principal only, `infra/main.bicep:929`–`931` | Durable Task Data Contributor `0ad04412-c4d5-4796-b79c-f76d14c8d402`; `guid(taskHub.id, pid, durableTaskDataContributorRoleId)` | `taskHub`; `infra/modules/durabletask.bicep:56`, `91`–`98` |

### Pipeline and operational identity/grant contracts

| Source path | Principal / role / scope contract | Write status |
| --- | --- | --- |
| Deployment identity resolution | Workflow resolves `AZURE_CLIENT_ID` to the UAMI/SP **principal object ID** and exports `AZURE_PRINCIPAL_ID`; main receives `deploymentPrincipalId` through parameters | Resolution/export only, `.github/workflows/deploy.yml:785`–`805`; `infra/main.parameters.json:63`; `infra/main.bicep:95` |
| CU defaults operation | Gateway owns and sets defaults via receipt-backed manual REST until a gateway module exists. AI4IA requires gateway-managed read access on the **primary account**, using the Cognitive Services token and selected endpoint | `scripts/postprovision.ps1`, `Register-ContentUnderstandingDefault`: GET-only readiness; mismatches fail immediately with affected keys, transient/auth errors retry; no role or model-binding writes |
| Foundry asset/toolbox reconciliation | Deployment principal needs project-scoped Foundry User; APIM needs it for toolbox invocation; compatibility principal union described above | App-owned asset writer, no role creation: `scripts/provision-foundry-toolbox.py:880`; `.github/workflows/deploy.yml:1148`; `.github/workflows/foundry-assets.yml:166` |
| Legacy API inference-grant refusal | `api_principal` is read from the API UAMI; literal assignment inventory at each account scope checks prohibited legacy inference roles | Read/refuse and print a manual deletion command only; no grant/revoke dispatch: `.github/workflows/deploy.yml:1176`–`1218` |
| Retired App Configuration sentinel operation | No current token, endpoint or label consumer | Removed from postprovision; no live deletion or grant revocation |
| Dedicated retirement-reader RG grant | Observed dedicated identity `identity["properties"]["principalId"]`; source symbol `READER` is built-in Reader `acdd72a7-3385-48ef-bd42-f606fba81ae7`; assignment UUID from `uuid5(NAMESPACE_URL, key + identity + "/group_reader")` | Separate default-read-only operator plan; explicit approved apply only. Scope `target.group`; `scripts/setup-retirement-reader.py:41`, `274`–`288`, `525`–`526`; see correction below |
| Dedicated retirement-reader subscription grant | Same dedicated principal; custom `target.role_id = subscription_scope + ... + uuid5(NAMESPACE_URL, key + "/models")`; role name derived from workload/environment/role ID | Custom role permits only `Microsoft.CognitiveServices/locations/models/read`; no data actions. Scope `target.subscription_scope`; assignment suffix `/model_reader`; `scripts/setup-retirement-reader.py:226`–`265`, `274`–`288` |
| Retirement-reader pipeline trust | Identity FIC `github-main`; issuer/audience constants and subject `repo:{repository}:ref:refs/heads/main` | Separate approved setup operation, not deployment identity reuse; `scripts/setup-retirement-reader.py:267`–`272`; no workflow activation implied |

Pipeline Azure login configuration, OIDC trust, and an exported object ID do not
prove any current Azure role grant. GitHub job-token permissions are not Azure
RBAC. No deployment, role mutation, token acquisition, secret read, or cloud
inventory was performed to produce these tables.

**Retirement-reader role correction:** the retirement setup's `READER`
constant at `scripts/setup-retirement-reader.py:41` previously named the
built-in Contributor role ID `b24988ac-6180-42a0-ab88-20f7382dd24c`. It now
names built-in Reader `acdd72a7-3385-48ef-bd42-f606fba81ae7`, matching the
resource-group grant documented in
[the reporting runbook](deployment.md#read-only-model-retirement-reporting).
The live Contributor assignment `201c36a4` created from the earlier source was
remediated to Reader by the gateway coordinator at 2026-12-05T17:18:46Z; that
remediation was a separate operator action, not something this source change
performs. After that Reader re-create, a `workflow_dispatch` of
`model-retirements` on main ([run 47547116715](https://github.com/ian-t-adams/AI4IA/actions/runs/47547116715),
created 2026-12-05T17:19:04Z) completed with both `activation` and `report`
jobs successful, so built-in Reader is sufficient for the current workflow.
A future role mismatch on this grant follows
[the role-mismatch remediation path](deployment.md#retirement-reader-role-mismatch-remediation).

## Offline contract checks

The source update passed the affected existing 247-test Bicep/gateway suite
(one existing skip), the additional 264-test infrastructure-control selection
(two existing skips), and the following final focused selection (37 tests):

```powershell
python -m unittest scripts.tests.test_postprovision_cu_defaults scripts.tests.test_bicep_naming scripts.tests.test_markdown_tables scripts.tests.test_documented_paths_exist scripts.tests.test_markdown_anchors scripts.tests.test_gateway_policy.GatewayPolicyTests.test_compiled_mcp_subscription_scrubs_precede_provider_policies scripts.tests.test_gateway_policy.GatewayPolicyTests.test_compiled_arm_creates_exactly_one_apim_service
python -m ruff check --config app\api\pyproject.toml scripts\tests\test_bicep_naming.py scripts\tests\test_gateway_policy.py scripts\tests\test_postprovision_cu_defaults.py
az bicep build --file infra\modules\apimcore.bicep --stdout
az bicep build --file infra\modules\mcpgateway.bicep --stdout
az bicep build --file infra\main.bicep --stdout
```

Ruff and all three local compilations passed. Naming discovery retains its
original minimum floors and now follows adopted default identities and APIM
credential references. Removing the APIM suffix, removing the workload prefix
from an existing subscription, and removing the main APIM default's suffix each
failed their intended naming control. Widening CU's principal array to include
proxy failed the narrow-access control. Source bytes were restored after every
mutation; restored controls passed. These are offline source guards, not live
authorization, adoption, or deployment evidence.
