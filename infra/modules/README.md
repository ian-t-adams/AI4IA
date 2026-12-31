# Bicep modules

Composable modules consumed by [`../main.bicep`](../main.bicep). Each module:

- targets `resourceGroup` scope unless it must operate at subscription scope,
- accepts and applies shared `tags`,
- exposes typed outputs consumed by downstream modules,
- uses managed identity, Key Vault, or Container App secrets instead of inline
  secrets,
- wires diagnostic settings to the shared Log Analytics workspace where supported.

Gateway-specific modules:

- `apimcore.bicep` owns the unconditional shared `apim-mcp-*` Basic v2 service,
  its system identity, diagnostic setting, and MCP product/subscription.
- `mcpgateway.bicep` references that service as existing and owns the feature-gated
  official MCP backends, APIs, policies, and associations with that product.
- The former `gateway.bicep` app-local SimpleL7Proxy app and its model/realtime
  APIM children are removed; model traffic uses the gateway-owned shared apps route.

The retired proxy async, Event Hub export, hosted console and private-network modules have
been retired; ordinary durable workflows still use `durabletask.bicep`.
