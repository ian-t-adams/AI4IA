# Runbook: Rotate the proxy-ingress key (retired)

This procedure rotated the `S7P-KEY` credential the API presented to the
app-local SimpleL7Proxy. That proxy, its APIM ingress subscription and the
API's `model-gateway-api-key` secret are no longer declared by AI4IA source:
model traffic uses only the gateway-owned shared apps lane, authenticated with
the API managed identity. There is no AI4IA-owned model gateway key to rotate.

Retained Azure resources from the retired path (the proxy Container App, its
identity and secrets) are deleted only through a separately approved, exact
resource cleanup; this repository no longer writes them. The vendored
proxy source and its dual-key accept tests have been removed.

The apps lane also uses managed identity for official toolbox MCP. It ignores
the legacy `AI4IA_OFFICIAL_MCP_GATEWAY_URL` and `AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY`;
the key is only used outside the apps lane.

## Related

- [Deployment runbook](./deployment.md)
- [Gateway ownership](./gateway-ownership.md)
