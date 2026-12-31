# Bicep modules

Start with the [module map](../README.md#modules) and
[root wiring](../main.bicep). Check which resources a module writes before
changing it. A reference to an existing resource does not transfer ownership.

| Module | What AI4IA manages |
| --- | --- |
| `apimcore.bicep` | MCP product and subscription on the gateway-owned APIM service, not the service, identity or diagnostics |
| `mcpgateway.bicep` | Enabled MCP backends, APIs, policies and product associations, not inference routes |
| `foundry.bicep`, `models.bicep` | References and outputs only; the gateway owns accounts, projects, policy and model deployments |
| `api-private-network.bicep` | API network and environment, Cosmos private endpoint and DNS, plus the document Blob module when requested |
| `blob-private-network.bicep` | Document Blob private path; also used for a separately approved repair |
| `media-blob` recovery packet | Selects the standalone media endpoint and DNS zone group; never part of the root deployment |

Use the [private network runbook](../../docs/runbooks/deployment.md#api-only-private-cosmos-recovery)
for phase changes. Gateway peering and caller DNS links belong to the gateway
connectivity owner. The app hosts no model proxy. The proxy's asynchronous
processing, Event Hub export and hosted console modules are retired.
Durable workflows use `durabletask.bicep`.
