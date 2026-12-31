# Runbook: Rotate the proxy-ingress key (retired)

**There is no AI4IA model gateway key to rotate.** The API authenticates to the
shared apps route with managed identity. The former `S7P-KEY`, app-local proxy
and APIM ingress subscription are not part of the current release. For service
ownership, see [gateway ownership](gateway-ownership.md).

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
