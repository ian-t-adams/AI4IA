# Foundry Agent Service toolbox through the apps gateway

> **Status: ACTIVATED in this repo, public preview.** The `ai4ia-toolbox` toolbox is live in the
> primary Foundry project, registered in `infra/mcp-servers.json`, and `enableOfficialMcp` +
> `enableFoundryToolbox` + `enablePrivateToolCatalog` are `true` in `infra/main.parameters.json`. The
> raw Bicep parameter defaults remain `false`; the checked-in azd showcase
> profile opts in. Consumers of that profile do not start with these features
> off unless they override it. This integration uses preview toolbox/skill
> contracts; individual SDK tools have their own GA or preview status below.
> In September 2026 Foundry made toolboxes GA for hosted agents, tool search and
> the A2A tool GA, and routines GA. AI4IA is not a Foundry prompt or hosted
> agent, so those milestones do not change this bridge; the
> [Foundry platform updates evaluation](foundry-platform-evaluation.md) records
> each decision.
>
> **Portability (1:1 standup):** the toolbox is a data-plane resource, so `azd up`
> alone cannot create it. Run the access check and ensure commands below. Automatic
> reconciliation consumes the exact deploy artifact; manual dispatch supplies the
> explicit `project_endpoint` input shown below. The
> `mcp-servers.json` entry stays portable — it omits `upstreamUrl`, which `main.bicep` computes
> per environment. `foundry/toolbox.manifest.json` is the canonical toolbox definition.

## TL;DR — the bridge

An Azure AI Foundry **toolbox is itself an MCP endpoint**:

```
{project_endpoint}/toolboxes/{toolbox_name}/mcp?api-version=v1
```

It requires an AAD bearer for `https://ai.azure.com` and the combined header
`Foundry-Features: Toolboxes=V1Preview,Skills=V1Preview`. So instead of rewriting the app onto the Foundry
managed agent runtime, AI4IA registers that one endpoint as a **single "official MCP server"**
in `infra/mcp-servers.json`. The gateway sets the Foundry-scoped bearer, the
static feature header, and the `api-version=v1` query; the app consumes toolbox
tools (web/AI search, code interpreter, and tool search)
through the existing `OfficialMcpService` + agent tool picker. Toolbox skills use
the same endpoint's MCP resources: AI4IA advertises bounded skill metadata and
loads the full `SKILL.md` only when the model selects `load_skill`.

On the apps lane, AI4IA posts to the existing apps `baseUrl` plus
`/foundry/toolboxes/ai4ia-toolbox/mcp` from `apps_gateway.json`. It uses the
apps managed identity and token scope, refreshing the bearer before expiry.
The legacy URL and subscription-key env vars are ignored; an `apps-rollout`
can reuse the serving template unchanged. Outside the apps lane the legacy
MCP APIM settings remain required; they are not a fallback.

The route accepts one JSON-RPC request or notification per POST (up to 1 MiB,
no duplicate keys or query string). AI4IA sends `MCP-Protocol-Version: 2025-11-25`,
retains `Mcp-Session-Id`, and accepts JSON and SSE. It sends no APIM subscription
key, `Mcp-Method`, `Mcp-Name`, `Mcp-Param-*`, or `x-ms-user-identity`. Gateway
rejections fail closed, with safe error messages, a valid `Retry-After` on 429,
and `x-gw-request-id` for operator correlation when available. There is no retry,
timeout cancellation POST, or direct/legacy fallback for a failed dispatch.
The gateway admits up to 300 requests/minute and has a 230-second APIM and
240-second ingress limit; the API's existing MCP timeout still applies.

The packaged toolbox explicitly selects stateful MCP **2025-11-25**. A bounded
read-only observation on 2026-09-09 through the deployed public APIM path found
an initialize result with that version, `resources` and `tools` capabilities,
and no stateless protocol metadata. The previous implicit June selection
correctly rejected this mismatch before discovery. This selects the observed
contract rather than accepting arbitrary negotiated dates.

Both **2025-06-18** and **2025-11-25** retain initialize/session behavior, including
exact version/session headers on follow-up requests and notifications. Omitted
versions on other catalog entries and existing/BYO records still default to June.
AI4IA's explicit **2026-07-28** stateless support remains **unverified for this
live Foundry endpoint and APIM's preview MCP API**; November support does not
enable it or add client capabilities.

The official public APIM path was also observed returning **204 No Content** for
`notifications/initialized`; the evidence does not identify whether Foundry or
APIM generated that response. The
[November transport specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#sending-messages-to-the-server)
requires **202 Accepted** with no body. AI4IA additionally tolerates strictly
empty 204 acknowledgements only in explicit November mode, retaining version and
session checks and rejecting content-bearing headers/body bytes under the existing
timeout. This notification-only compatibility rule does not rewrite APIM responses,
accept an empty RPC result, retry a request or change tool/resource authorization.

The API catalog and the gateway must agree on the exact stateful version.
After rollout, confirm authenticated official tool/resource
discovery independently; an initialize observation or offline fixture is not
end-to-end production evidence. Protocol errors never trigger fallback, dropped
authentication or tool replay. See
[MCP compatibility](architecture.md#staged-mcp-protocol-compatibility).

### Foundry web search is not WebIQ

The Toolbox `web_search` tool and AI4IA's WebIQ integration are independent
capabilities. WebIQ is built directly into the FastAPI agent runtime as eleven
feature-gated tools: web/news/video/image search, classic structured answers,
finance, places, sports, Sonic blended search, autosuggest, and browsing.
It uses `AI4IA_WEB_SEARCH_ENABLED` plus API-key or managed-identity auth and the
official SDK's public auth/transport for fixed v3 REST contracts. Its bounded
results retain nested source/timestamp metadata and are fenced as untrusted model
context. See the [complete tool inventory](user-guide.md#custom-tools-and-web-search).
Enabling the
Foundry Toolbox does not enable WebIQ, and disabling WebIQ does not remove the
Toolbox's own `web_search`.
SDK 2.6.0 also introduces a separate Foundry-hosted `web_iq_preview` toolbox type.
AI4IA deliberately rejects that type; it is not a shortcut around the runtime
WebIQ integration's feature gate or governance.

## Why this approach

- **Reuse, don't rebuild.** The app is a custom in-process agent runtime; tools are the
  abstraction. The official MCP plane already knows how to discover, gate, budget, and call an
  governed MCP server. A toolbox drops into that seam.
- **One governance path.** Every tool inside the toolbox stays behind the
  gateway, curated catalog, and existing per-turn call budget and approvals.
- **No runtime dependency creep.** `azure-ai-projects` is a *provisioning-time* extra
  (`app/api[foundry]`), never pulled into the runtime container. The app talks only MCP-over-HTTP.

## Architecture

```mermaid
flowchart LR
    subgraph app["AI4IA API (Container App)"]
        picker["Agent tool picker"]
        skills["Progressive skill loader"]
        mcpsvc["OfficialMcpService"]
    end
    lane["Apps gateway: AI4IA caller partition"]
    subgraph apim["Gateway-owned APIM"]
        pol["Inbound policy:\n+ MI bearer (ai.azure.com)\n+ Foundry-Features header\n+ api-version=v1 query"]
    end
    subgraph foundry["Foundry project (default)"]
        tb["Toolbox /mcp endpoint"]
        t1["web_search / azure_ai_search"]
        t2["code_interpreter"]
        t3["tool search (toolbox_search_preview)"]
        s1["evidence-review skill"]
    end
    picker --> mcpsvc
    picker --> skills --> mcpsvc
    mcpsvc -->|"Apps managed identity\n/ai4ia/v1/foundry/toolboxes/ai4ia-toolbox/mcp"| lane
    lane --> pol
    pol -->|"bearer + header + query"| tb
    tb --- t1 & t2 & t3 & s1
```

The app never sees the upstream Foundry endpoint, its Foundry-scoped token, or the preview header — APIM owns all
three. From the app's perspective this is the official MCP server catalogued as
`ai4ia-toolbox`.

### Regional dial host for APIM v2

This section describes the legacy official-MCP APIM outside the apps lane.

`infra/main.parameters.json` explicitly sets `foundryToolboxUseRegionalHost` to the
literal Boolean `true` (no azd token), so production provisioning does not rely on
the matching `infra/main.bicep` default. For toolbox
entries only, APIM dials
`https://<account-location>.api.cognitive.microsoft.com/api/projects/<project>/toolboxes/<name>/mcp`
and overrides `Host` with the account's lowercase
`<account>.services.ai.azure.com` hostname. The region is read from the existing
gateway-owned Foundry account, not inferred from the resource group's location.
Existing static headers and query parameters remain intact, as does the managed
identity audience `https://ai.azure.com`. TLS certificate chain and name validation
remain enabled.

This default preserves the working public MCP path when the gateway's private
endpoint makes the account's public names CNAME through private-link DNS. The
non-VNet APIM Basic v2 service can then fail account-host resolution with NXDOMAIN
(`11001`, "No such host is known"). The regional dial hostname avoids that lookup;
the account Host header still selects the correct project. It is not a private
network path or a change to model routing, authentication, or tool authorization.
The gateway private endpoint stays in place.

To roll back this routing change, change `foundryToolboxUseRegionalHost` to the
literal `false` in `infra/main.parameters.json`, merge that change, and then
reprovision through the approved deployment path. Off restores
`<project_endpoint>/toolboxes/<name>/mcp` and the catalog's original headers;
it does not repair public DNS, remove the private endpoint, or trigger automatic
fallback/replay. Source compilation and offline tests do not prove live rollout.

## The one seam gap and its fix (shipped: `upstreamHeaders` / `upstreamQueryParams`)

The original official-MCP policy could inject the MI bearer and the subscription key, but not a
**static header** or a **query-string parameter** — both of which the toolbox endpoint
requires. The general, reusable fix (already in the schema and the gateway module):

- `infra/mcp-servers.schema.json` gains optional `upstreamHeaders` and `upstreamQueryParams`
  string maps.
- `infra/modules/mcpgateway.bicep` emits a `set-header` / `set-query-parameter` policy fragment
  for each pair, after the bearer and before the backend route.
- `scripts/gen-mcp-catalog.py` and the packaged runtime catalog are unaffected — these are
  infra-only fields that never leak into the app image (pinned by
  `app/api/tests/test_official_mcp_catalog_gen.py`).

## RBAC and Bicep wiring

| Concern | How it's wired |
| --- | --- |
| **Who can call the toolbox** | The MCP APIM system-assigned managed identity. |
| **Who reconciles canonical assets** | The OIDC deployment/foundry-assets identity supplied as `deploymentPrincipalId`; this is provisioning-only and is not an app runtime identity. |
| **What grant they need** | The **"Foundry User"** role (`53ca6127-db72-4b80-b1b0-d745d6d5456d`, formerly "Azure AI User") at **project** scope — data-plane, not the account-scope Cognitive Services roles. |
| **Where it's granted** | Gateway-owned. AI4IA IaC authors no Foundry role assignment and passes no principal list to `infra/modules/foundry.bicep`, which only references the existing account and project. |
| **How each identity is gated** | `main.bicep` adds the APIM MI only under `enableOfficialMcp && enableFoundryToolbox`; it separately adds the nonempty deployment **principal/object ID** under `enableFoundryToolbox` so the asset workflow can reconcile the manifest. |
| **Project endpoint for scripts** | `main.bicep` output `AZURE_FOUNDRY_PROJECT_ENDPOINT`, composed by `foundry.bicep` as `https://{toLower(accountName)}.services.ai.azure.com/api/projects/{project.name}`. |

The Agent Service host (`*.services.ai.azure.com`) is deliberately **not** the account's
inference host (`*.cognitiveservices.azure.com`); the endpoint output composes the former from
the deterministic custom subdomain rather than reading the ARM property (which returns the
latter).

## The manifest

`foundry/toolbox.manifest.json` is the declarative, operator-owned, **canonical** definition of the
single toolbox — it captures the live `ai4ia-toolbox` composition (web_search, code_interpreter,
toolbox_search_preview) that a new tenant reproduces 1:1 via `provision-foundry-toolbox.py --create`.
It is validated in CI against `foundry/toolbox.manifest.schema.json` (`infra-validate` workflow).
`name` uses the same slug pattern as `infra/mcp-servers.schema.json`, so the projected catalog entry is always
valid.

| Field | Meaning |
| --- | --- |
| `name` | Toolbox name; also the `{toolbox_name}` path segment and the mcp-servers.json entry name. |
| `description` | Human-readable scope (helps agents and operators). |
| `raiPolicyName` | Optional Responsible AI policy already on the project (`foundry.bicep` references the existing gateway-owned `ai4ia-annotate-only`; its live filters may be blocking, see the [RAI decision record](rai-decision-record.md)). |
| `connections` | Project connections referenced by name (credentials live in the connection, never here). |
| `tools` | Built-in and MCP tools (see per-tool table below). At most one tool may be unnamed across the entire toolbox, regardless of `type`. |
| `skills` | Foundry skill references. Unpinned active references must have a repository-owned `foundry/skills/<name>/SKILL.md`; reconciliation creates or reuses an immutable version and advances its default before reconciling the toolbox. |

**Consent identity.** `scripts/gen-mcp-catalog.py` records a SHA-256 of the
manifest's executable content as `toolboxManifestSha256` in the API's generated
official catalog. The digest covers every key except `$schema`, `_comment`,
`manifestVersion`, `lifecycle`, `owner` and `sdkContract`. It is part of the
toolbox server's configuration revision. After a deploy, any reviewed change to
tools, skills, connections or descriptions therefore invalidates existing tool
consents and pending approvals for the toolbox, and the execution-time contract
check refuses the old ones. This matters because tool search exposes a generic
`call_tool` dispatcher whose own name and schema never change: a 2026-07-30 live
`tools/list` returned exactly `tool_search` and `call_tool`. After editing the
manifest, run `python scripts/gen-mcp-catalog.py`; the app-ci `--check` fails
until you do. The digest binds the reviewed source, not out-of-band edits to the
live toolbox; the next reconciliation replaces such edits with the manifest.

`camelCase` keys in the manifest (e.g. `serverLabel`, `projectConnectionId`) are translated to
the API's `snake_case` by `scripts/provision-foundry-toolbox.py`.

## Per-tool configuration

These are the tool types AI4IA supports **in a toolbox** via `azure-ai-projects` (2.12.0),
mapped one-to-one to the SDK's discriminated `*ToolboxTool` models by
`scripts/provision-foundry-toolbox.py`:

| `type` | Purpose | Key manifest fields | Notes |
| --- | --- | --- | --- |
| `web_search` | Grounded web search | `name`, `description`, `filters`/`userLocation`/`searchContextSize` (optional), `customSearchConfiguration` (optional) | Connectionless by default. `filters.allowedDomains` scopes results to specific domains; `userLocation` (`country`/`region`/`city`/`timezone`, all optional strings -- the SDK auto-sets its own internal `type` discriminator, so do not set one) biases results toward a locale; `searchContextSize` is one of `low`/`medium`/`high`. `customSearchConfiguration` (SDK 2.7.0's `WebSearchConfiguration`) independently scopes search to a Bing Custom Search instance instead of the general web; its `projectConnectionId` and `instanceName` are **both required together** when present (the SDK model has no default for either). |
| `azure_ai_search` | RAG over an AI Search index | `azureAiSearch.indexes[]`: either `indexAssetId` alone, or `indexName` + `projectConnectionId` together | Nested shape (SDK 2.7.0's `AzureAISearchToolResource`); do **not** put these fields at the tool root -- they belong on the nested index resource and are schema-rejected at the tool root. Exactly one index per tool. `indexName` + `projectConnectionId` (Microsoft's documented "Configure tool parameters" form) and `indexAssetId` (a direct reference to an already-registered index asset -- also a real SDK 2.7.0 `AISearchIndexResource` field, though no current Microsoft Learn doc for this tool shows it as an alternative) are **mutually exclusive**: the schema rejects an index entry that sets both, or neither. |
| `code_interpreter` | Sandboxed Python | `container`, `allowedCallers` (optional) | Foundry-managed sandbox (distinct from AI4IA's APIM-fronted Responses-API Code Interpreter). `container`, if set, is either an **existing container ID** (string; a pre-registered container resource) or a nested `{"type": "auto", ...}` object (SDK 2.7.0's `AutoCodeInterpreterToolParam`) for the managed sandbox with custom `fileIds`/`memoryLimit`/`networkPolicy`. `allowedCallers` restricts invocation to `direct` model calls and/or `programmatic` calls from another tool. Omit `container` for the plain default sandbox. `networkPolicy` (SDK 2.7.0's `ContainerNetworkPolicyParam`) restricts sandbox outbound network access: `{"type": "disabled"}` or `{"type": "allowlist", "allowedDomains": [...]}` (non-empty). The SDK's allowlist variant also supports `domainSecrets` (a literal secret **value** injected per allowed domain); AI4IA intentionally does not expose that field here -- this manifest is committed to source control, so a per-domain secret value has no safe home in it (see AGENTS.md's "no secret sprawl" rule). |
| `file_search` | Search uploaded files | `vectorStoreIds`, `maxNumResults`/`rankingOptions`/`filters` (all optional) | Connectionless once files are attached. `vectorStoreIds`, if set, must be non-empty (an empty list is inert). `maxNumResults` is an integer 1-50. `rankingOptions.ranker` is `auto` or `default-2024-11-15`; `.scoreThreshold` is 0-1; `.hybridSearch`, if present, requires both `embeddingWeight` and `textWeight` (0-1 each). `filters` is a comparison (`type`/`key`/`value`, one of `eq`/`ne`/`gt`/`gte`/`lt`/`lte`/`in`/`nin`) or compound (`type`: `and`/`or` plus nested `filters[]`) tree over vector-store file metadata -- a **different shape** from `web_search.filters` above despite the shared name; each type's shape is independently schema-enforced. |
| `browser_automation_preview` | Drive a hosted browser | `browserAutomationPreview.connection.projectConnectionId` | Nested shape (SDK 2.7.0's `BrowserAutomationToolParameters`). The connection must be a **Playwright Workspace** connection, not a plain API connection. Preview; heavier isolation review recommended. |
| `openapi` | Call an OpenAPI-described API | `openapi` (nested `name`, `spec`, `auth`) | Wraps a REST API as a tool; `auth.type` is `anonymous` (no other field), `project_connection` (ONLY `auth.securityScheme.projectConnectionId`), or `managed_identity` (ONLY `auth.securityScheme.audience`) -- each is a strictly closed shape (schema `oneOf`, `additionalProperties: false` at every level), so e.g. a stray `securityScheme` on `anonymous` or an extra key alongside `projectConnectionId`/`audience` is rejected, not silently ignored. `spec` is passed through **byte-for-byte unmodified** -- its property names describe someone else's API and are never snake_cased, so a JSON-schema property genuinely named e.g. `topK` is never corrupted into `top_k`. There is no `functions` manifest field: the SDK's `OpenApiFunctionDefinition.functions` is read-only (server-populated, presumably extracted from `spec`) and is stripped from the wire request by the SDK's own `exclude_readonly` JSON encoding regardless of what a caller sets, so exposing it here would be a silently-inert no-op, not a real setting. |
| `toolbox_search_preview` | **Tool search** — let the model pick tools from a large set | none | Preview spelling, used by the live canonical toolbox. Like the GA spelling, it lists only the `tool_search` and `call_tool` meta-tools: a 2026-07-30 live `tools/list` returned exactly those. See the [evaluation](foundry-platform-evaluation.md#tool-search) for the consent implications. |
| `toolbox_search` | **Tool search (GA spelling)** — let the model pick tools from a large set | none | SDK 2.4.0's `ToolSearchToolboxTool`, added alongside — not replacing — `toolbox_search_preview`; both discriminators remain live and carry an identical field set (only the common `name`/`description`/`toolConfigs`). GA since September 2026. Microsoft Learn documents that it hides every unpinned toolbox tool behind injected `tool_search` and generic `call_tool` meta-tools, the behavior the preview spelling already shows. Put only one of the two spellings in a real toolbox. |
| `mcp` | Nest another MCP server as a tool | `serverLabel`, one of `serverUrl`/`connectorId`/`tunnelId`, `requireApproval`, `projectConnectionId`, `serverDescription`/`allowedTools`/`allowedCallers`/`deferLoading` (optional) | Lets the toolbox aggregate upstream MCP servers. Identified by `serverLabel`. `tunnelId` selects a Secure MCP Tunnel instead of a direct URL or built-in connector. `allowedCallers` restricts invocation to `direct` and/or `programmatic` callers. Unlike `azure_ai_search`/`browser_automation_preview`, `mcp`'s `projectConnectionId` genuinely is a tool-root field in the SDK. `requireApproval` is the literal `"always"`/`"never"`, or an object with `always`/`never` keys each holding a tool filter (`toolNames`/`readOnly`); an empty object is rejected. `allowedTools` is either a non-empty array of tool-name strings or that same tool-filter shape, restricting which discovered upstream tools are exposed. `serverDescription` is free text surfaced to the model; `deferLoading` (boolean) defers fetching the server's tool list until first use. There is no BYO-container-image tool type; if you need to run genuinely custom execution logic, wrap it in your own server and expose it as an `mcp` tool instead of trying to pass a custom image to `code_interpreter.container`. The SDK's `mcp` model also exposes `authorization` (an OAuth bearer token) and `headers` (which can carry auth material); AI4IA does not expose either for the same secret-sprawl reason as `networkPolicy.domainSecrets` above -- put credentials in the referenced project connection instead. |
| `a2a` | Delegate to a remote Agent-to-Agent (A2A) protocol agent | `a2aVersion` (`"1.0"`, required), at least one of `projectConnectionId`/`baseUrl`, `agentCardPath`/`sendCredentialsForAgentCard` (optional) | SDK 2.7.0's GA `A2AToolboxTool` discriminator. It retains the preview model's endpoint/connection fields and adds the required `a2aVersion`. Prefer this spelling for new manifests. |
| `a2a_preview` | Delegate to a remote Agent-to-Agent (A2A) protocol agent | at least one of `projectConnectionId`/`baseUrl`, `agentCardPath`/`sendCredentialsForAgentCard` (optional) | SDK 2.4.0's `A2APreviewToolboxTool` -- the **outgoing** direction (AI4IA's toolbox *calling out* to someone else's A2A agent), not an inbound endpoint exposing AI4IA for others to call. Use `projectConnectionId` to delegate through a project connection storing the remote agent's endpoint and auth (Microsoft's documented approach), `baseUrl` (+ optional `agentCardPath`, `sendCredentialsForAgentCard`) for a self-contained, connectionless call to an anonymous agent, or both together (e.g. `baseUrl` as the target plus `projectConnectionId` for auth) -- the SDK constructor and schema both accept either or both; neither is client-side exclusive of the other. At least one is required; fields specific to other tool types (e.g. `serverLabel`, `requireApproval`) are rejected. |
| `fabric_iq_preview` | Ground responses in a Microsoft Fabric IQ knowledge source | `projectConnectionId` (required), `serverLabel`/`serverUrl`/`requireApproval` (optional) | SDK 2.7.0's `FabricIQPreviewToolboxTool`. Shares the `serverLabel`/`serverUrl`/`requireApproval` field *names* with `mcp`, but not `allowedTools`/`serverDescription`/`deferLoading` (those are mcp-only and rejected here). |
| `work_iq_preview` | Ground responses in Microsoft 365 Work IQ | `projectConnectionId` (required; the tool's only field) | SDK 2.7.0's `WorkIQPreviewToolboxTool`. Unlike `fabric_iq_preview`, does **not** accept `serverLabel`/`serverUrl`/`requireApproval` or any other field. |
| `reminder_preview` | Let the model schedule reminders for the caller | none | SDK 2.7.0's `ReminderPreviewToolboxTool`. No type-specific fields or connection required -- only the common `name`/`description`/`toolConfigs` below. |

> **`toolConfigs` (every tool type):** an optional map from tool name (or `"*"` for the
> catch-all default) to `{"pin": <bool>, "additionalSearchText": <string>}` (SDK 2.7.0's common
> `ToolConfig`) -- `pin` keeps a tool always loaded/visible; `additionalSearchText` adds extra text
> the model uses when `toolbox_search_preview` picks tools. Unknown keys under a `toolConfigs`
> entry are rejected. The map's own keys (the tool names) are caller-defined and always preserved
> exactly as written -- the provisioner never runs them through its camelCase-to-snake_case table,
> even when a tool name happens to collide with an unrelated manifest keyword (e.g. a tool
> literally named `topK` stays `topK`, it is never coerced to `top_k`).

**`web_search.externalWebAccess` (optional Boolean):** SDK 2.6.0 adds
`WebSearchToolboxTool.external_web_access`. `false` selects offline/cache-only
search; `true` allows live internet access. Omitting it preserves the service's
existing default (`true`). The schema rejects non-Booleans and use on any other
tool type; the adapter preserves explicit `false` on the wire. The canonical
manifest leaves it omitted, so this upgrade changes no active search behavior.

> **Deliberate gaps (not modeled, by design):** **Genuine
> secrets:** `code_interpreter`'s `container.networkPolicy.domainSecrets` (a literal secret
> **value** per allowed domain) and `mcp.authorization`/`mcp.headers` (credential material for the
> upstream MCP server) are real, SDK-constructible fields that AI4IA deliberately never models in
> this committed manifest schema (AGENTS.md "no secret sprawl") -- put credentials in a project
> connection instead. **Client header forwarding:** `MCPToolboxTool.request_header_bindings`
> would forward caller-supplied headers to another server without a reviewed trust
> or egress policy. Both `requestHeaderBindings` and `request_header_bindings`
> are refused, not silently dropped. **Read-only/server-computed:** `openapi.functions`
> (`OpenApiFunctionDefinition.functions`) is declared `rest_field(visibility=["read"])` in the
> locked SDK and is stripped from every request body by `ToolboxesOperations.create_version()`'s
> `exclude_readonly=True` encoding regardless of what a caller sets -- modeling it as a settable
> manifest field would be a silently-inert, success-shaped no-op, so the schema rejects it via
> `additionalProperties: false` instead. Every other field the supported SDK toolbox models accept --
> including `indexAssetId`, `web_search.filters`/`.userLocation`/`.searchContextSize`,
> `file_search.maxNumResults`/`.rankingOptions`/`.filters`,
> `mcp.serverDescription`/`.allowedTools`/`.deferLoading`, and the common `toolConfigs` -- is
> modeled and schema-enforced as of this round. `app/api/tests/test_foundry_toolbox.py`'s
> reflection-driven parity test enumerates every subclass of the SDK's `ToolboxTool` base
> exported by `azure.ai.projects.models`, whatever its name,
> via the real locked SDK (walking `__mro__`-merged `__annotations__`, since
> `inspect.signature`/`typing.get_type_hints` don't resolve on these generated model classes) and
> fails if a future SDK field or type is left uncovered.

> **Available vs. deployed:** this table is every tool type the schema/provisioning script
> support (14 as of azure-ai-projects 2.12.0). The live canonical `ai4ia-toolbox`
> (`foundry/toolbox.manifest.json`) currently uses only three: `web_search`, `code_interpreter`,
> and `toolbox_search_preview`. See `foundry/toolbox.manifest.example.json` for a populated
> reference covering all 14 types (18 tools total, including both the
> `indexName`+`projectConnectionId` and `indexAssetId` forms of `azure_ai_search`) as a starting
> point for adding more.

### Deliberately unsupported SDK toolbox types

The SDK exposes 17 toolbox classes, but AI4IA continues to support 14. The
two 2.6.0 additions and the 2.8.0 GA browser discriminator are accounted for in
`scripts/provision-foundry-toolbox.py`'s `_UNSUPPORTED_TOOL_TYPES`, not enabled:

| SDK class / discriminator | Exact type-specific SDK fields | Reason for exclusion |
| --- | --- | --- |
| `ShellToolboxTool` / `shell` | `allowed_callers`, `environment` | Arbitrary shell execution needs a separate sandbox, egress, approval, and skill-execution review. An SDK update is not approval to add execution capabilities. |
| `WebIQPreviewToolboxTool` / `web_iq_preview` | `project_connection_id`, `server_label`, `require_approval` | The Foundry-hosted connection and approval contract has not been reviewed against AI4IA's existing WebIQ feature gate, fixed endpoints, budgets, and execution-time governance. |
| `BrowserAutomationToolboxTool` / `browser_automation` | `browser_automation` | The GA discriminator and nested connection payload require a separate schema, adapter, egress and approval review. A dependency update must not alias it to `browser_automation_preview` or advertise a new execution surface. |

All three also have the common `type`, `name`, `description`, and `tool_configs`
fields. Their complete field inventories and discriminators remain reflection
checked: a new field on an excluded class still fails parity. The schema,
dependency-free semantic validator, and SDK adapter reject these types; neither
the active manifest nor the populated reference advertises them.

The parity gate requires exact equality between all reflected SDK classes and
the disjoint supported/excluded sets. For supported classes it compares every
field against the actual per-type schema and camelCase adapter mappings, with
only the named secret and header-forwarding exclusions above. Unknown future types, stale exclusions,
and new fields (including single-word fields needing no case conversion) fail.

Sources: the [tagged SDK 2.6.0 release notes](https://github.com/Azure/azure-sdk-for-python/blob/azure-ai-projects_2.6.0/sdk/ai/azure-ai-projects/CHANGELOG.md),
the [ShellToolboxTool reference](https://learn.microsoft.com/python/api/azure-ai-projects/azure.ai.projects.models.shelltoolboxtool?view=azure-python),
and the [WebIQPreviewToolboxTool reference](https://learn.microsoft.com/python/api/azure-ai-projects/azure.ai.projects.models.webiqpreviewtoolboxtool?view=azure-python).

**SDK 2.6.1 patch review:** the [official release](https://github.com/Azure/azure-sdk-for-python/releases/tag/azure-ai-projects_2.6.1)
fixes Agent Insights polling cancellation and preservation of request headers.
The hash-verified 2.6.0 and 2.6.1 wheels differ in only four of 50 Python files:
the version file, sync/async Agent Insights polling adapters, and their model
poller wrappers. The generated models, toolbox/Skills operations, and shared
serialization are byte-identical; all 16 reflected toolbox classes retain the
same discriminators, field names, and annotations. All installed candidate Python
files match its wheel; the changed files, generated models/operations and shared
serializer also match the
[tagged release source](https://github.com/Azure/azure-sdk-for-python/tree/fedc3ab96021c2b0d42496cb4ddf0c476f77b63d/sdk/ai/azure-ai-projects).
No new tool support or exclusion is needed. Exact-pin and reflection tests
require the real SDK rather than skipping when it is absent, and reject
imported-version drift, stale manifest versions, and unreviewed types/fields.
This is source compatibility evidence, not a deployment or live-service claim.
Foundry routines and inbound A2A are not implemented.

**SDK 2.7.0 minor review:** the [official release](https://github.com/Azure/azure-sdk-for-python/releases/tag/azure-ai-projects_2.7.0)
adds preview Voice Agent clients (`.beta.voice_agents` conversations, realtime
and telephony), `.beta.agents.create_from_prompt()`, prompt-agent `harness` and
`skills`, `RaiConfig.invocations_moderation`,
`ToolboxesOperations.invoke_latest_toolbox_mcp()`, and `ToolboxObject.updated_at`
and `.versions`. The hash-verified 2.6.1 and 2.7.0 wheels differ in 11 of 50
Python files and add two realtime modules; 216 models and 53 enums are new, and
none is removed. The surface the provisioner uses is unchanged:

- All 16 `ToolboxTool` subclasses keep their discriminators and field
  inventories, and `ToolboxToolType` is unchanged. The 17th class named
  `*ToolboxTool`, `VoiceAgentToolboxTool`, is a `VoiceAgentTool`
  (discriminator `toolbox`) that attaches a toolbox to a voice agent. Reflection
  follows the `ToolboxTool` hierarchy, so it is not a manifest tool type, and
  paired controls prove that a same-named class outside the hierarchy is ignored
  while a `ToolboxTool` subclass fails parity whatever its name.
- 62 existing models are reachable from the adapter's constructors and from the
  responses reconciliation reads. Only two change: `RaiConfig` gains an optional
  `invocations_moderation`, and `ToolboxObject` gains required `updated_at` and
  `versions` constructor arguments. The manifest sets only `raiPolicyName`, and
  reconciliation reads only `default_version`, which deserializes without the new
  fields.
- The toolbox and Skills operations and request builders it calls, the model
  base and the serializer are byte-identical. The beta header proxy now also
  wraps nested operation groups, and still keeps the explicit `Foundry-Features`
  header the provisioner always sends. Through the real SDK pipeline and a
  recording transport, the provisioner's 14 requests are identical on both
  versions apart from the SDK version in `User-Agent`. They cover the access
  check, skill and toolbox reconciliation, and the 18-tool reference manifest.

`invoke_latest_toolbox_mcp()` is not adopted. It POSTs to
`/toolboxes/{name}:invoke_mcp` and invokes the latest version directly, which
would bypass the APIM official-MCP path, the activated `default_version`,
consent and execution-time checks. The provisioner never calls it. Voice agents
also stay out (see the
[evaluation](foundry-platform-evaluation.md#sdk-270-upgrade-impact)). The new
optional `voice` extra is not selected, so the lock gains no packages, and the
SDK imports without `websockets` or `aiohttp`.

The 2.7.0 `top_level.txt` also names `scripts`, a new upstream directory that
holds only a PowerShell helper; the wheel's RECORD installs nothing there. A
regular top-level `scripts` package would shadow this repository's namespace
`scripts` package in the api job, so a test now confines the installed RECORD to
`azure/ai/projects/` and the SDK's own dist-info. All 55 package files match the
[tagged release source](https://github.com/Azure/azure-sdk-for-python/tree/ec19e1c1183088b9634b2b96553682b3da0dc09a/sdk/ai/azure-ai-projects).
The sdist matches its locked hash, and its package files equal the wheel's apart
from the two namespace `__init__.py` files the wheel omits. No new tool
support or exclusion is needed. This is source compatibility evidence, not a
deployment or live-service claim. Foundry routines and inbound A2A are not
implemented.

**SDK 2.8.0 minor review:** the
[official release](https://github.com/Azure/azure-sdk-for-python/releases/tag/azure-ai-projects_2.8.0)
adds GA optimization, data-generation and evaluator APIs and GA browser
automation. None of the new service APIs is invoked by this update. The new
`BrowserAutomationToolboxTool` is explicitly excluded with the exact five-field
inventory above, while the existing preview class stays supported. Paired tests
reject the GA type in the schema, semantic validator and actual SDK adapter,
then remove only the exclusion to prove the identical constructor payload can
dispatch. A new field on the excluded class still fails reflection parity.
The existing concrete toolbox constructors retain their fields in the verified
2.7.0/2.8.0 wheels. All manifest/schema SDK versions, install hints and portal
requirements move with the exact `2.8.0` pin. Regeneration confirms the official
MCP catalog stays unchanged: `sdkContract` is non-executable metadata and the
active three-tool surface is unchanged. The wheel installs only its own package
and dist-info; no top-level `scripts` package is admitted. Retired routine and
inbound A2A designs are not restored by this SDK update.

**SDK 2.9.0 minor review:** the
[official release](https://github.com/Azure/azure-sdk-for-python/releases/tag/azure-ai-projects_2.9.0)
adds experimental Voice Agents tracing, a realtime transport selector and preview
managed-harness APIs, and normalizes terminal cancellation statuses in SDK
long-running operations. None is adopted by this provisioning-only dependency
update. AI4IA's existing voice relay, WebSocket-only avatar transport, telemetry
ownership and content-recording controls are unchanged. All 17 toolbox classes
retain the existing reflected contract: 14 supported and three explicitly
excluded, with no new tools or permissions. The public-lock wheel hash and
installed package inventory are verified, and the real constructor, wire and
parity controls pass without weakening their assertions. Manifest/schema
metadata, both install hints and documentation use the exact `2.9.0` pin;
non-executable SDK metadata does not change the active MCP catalog identity.

**SDK 2.10.0 through 2.12.0 review:** the
[tagged release notes](https://github.com/Azure/azure-sdk-for-python/blob/azure-ai-projects_2.12.0/sdk/ai/azure-ai-projects/CHANGELOG.md)
and public wheels retain the same 17 toolbox classes. 2.10.0 changes no used
toolbox or Skills API. 2.11.0 adds the excluded MCP header bindings above
and explicitly types recursive `CompoundFilter` entries; the existing nested
file-search schema and wire format still apply. No new agent, voice, evaluation
or optimization APIs are used.

2.12.0 removes `project.beta.skills`. Only direct skill reconciliation moves
to GA `project.skills` without the Skills preview header. The six operations
retain the v1 paths, multipart `SKILL.md` upload and explicit default-version
activation. AI4IA does not use inline skill content or its former `allowed_tools`
field. Toolbox calls and the separate MCP bridge retain their existing combined
preview header. No executable manifest content or consent identity changes;
offline SDK compatibility does not establish live project access.

> **Not toolbox tools:** `computer_use` and `bing_custom_search` exist only as *agent-level* tools
> in the SDK (`ComputerUsePreviewTool` / `BingCustomSearchPreviewTool`) with no `*ToolboxTool`
> counterpart, so they cannot be added to a toolbox. Attach them directly to an agent instead.

> **Identifier rule:** the service allows at most **one tool total** without an identifier. Every
> other tool needs a unique `name` (or `serverLabel` for `mcp`). The provisioning script and schema
> both enforce this.

> **Nested shapes are enforced, not just documented:** `foundry/toolbox.manifest.schema.json` sets
> `additionalProperties: false` on every tool and has a strict per-`type` branch (required nested
> fields, cardinality, and which fields are legal for that type) for **all fourteen** tool types --
> not just `azure_ai_search`/`browser_automation_preview`. For example: `azure_ai_search` requires
> exactly one `azureAiSearch.indexes[]` entry with either `indexAssetId` alone or `indexName` AND
> `projectConnectionId` together (mutually exclusive) and rejects root-level `indexName`/
> `projectConnectionId`; `code_interpreter.container.networkPolicy` requires `allowedDomains`
> (non-empty) when `type` is `allowlist`; `browser_automation_preview` requires
> `browserAutomationPreview.connection`; `mcp` requires `serverLabel` plus one of
> `serverUrl`/`connectorId`/`tunnelId`; `openapi` requires `openapi.name`/`.spec`/`.auth` and enforces `auth`'s
> per-type nested fields; `a2a` requires `a2aVersion` plus one of
> `projectConnectionId`/`baseUrl`, while `a2a_preview` requires only the latter pair;
> `fabric_iq_preview`/`work_iq_preview` require `projectConnectionId`.
> `scripts/provision-foundry-toolbox.py` **applies this schema itself** (via the optional
> `jsonschema` dependency, which ships with the `foundry` extra)
> before constructing any SDK model -- not just via CI's separate `check-jsonschema` lint step. `--create`
> refuses to run at all if `jsonschema` isn't installed; the dependency-free dry run best-effort
> validates when it happens to be available and otherwise only runs the hand-written structural checks.
> `scripts/provision-foundry-toolbox.py` also recursively snake_cases nested manifest keys before
> constructing SDK models (so nested camelCase config, not just top-level, is translated correctly)
> -- **except** `openapi.spec`, which is copied through untouched because it is an externally-authored
> OpenAPI document whose own property names are not AI4IA manifest keys.

Add a `description` to every tool — the model uses it for tool selection, which matters most
when `toolbox_search` (or its preview spelling) is present.

**Copy-paste starting point:** `foundry/toolbox.manifest.example.json` is a populated reference
manifest covering all 14 toolbox tool types (18 tools total -- `web_search`, `azure_ai_search`,
and `mcp` each appear twice, to show both of their alternative shapes, and tool search appears as
both its GA `toolbox_search` and preview `toolbox_search_preview` spellings -- plus seven
connections: Search, MCP-upstream, Playwright Workspace for browser automation, Bing Custom
Search, and one each for the A2A/Fabric IQ/Work IQ examples), all uniquely
identified (by `name`, or `serverLabel` for `mcp` tools).
The shipped `foundry/toolbox.manifest.json` is the canonical `ai4ia-toolbox`
definition. To start from the example, copy it to an operator-owned manifest,
prune/review it, and change `lifecycle` from `reference` to `active`; the
provisioner rejects `--create`/`--emit-yaml` for reference manifests. Create any
referenced connections, then run `provision-foundry-toolbox.py`. The script creates the toolbox via
`project.toolboxes.create_version(name, tools=[...], description=..., skills=[...], policies=...)`,
then activates that new version (see the idempotency note below).

## Progressive skill disclosure

The canonical toolbox includes `evidence-review`, sourced from
`foundry/skills/evidence-review/SKILL.md`. Foundry exposes attached skills as MCP
resources rather than tools. `OfficialMcpService` calls `resources/list` only for
generated catalog entries explicitly marked `resourcesEnabled`; phase one sets
that bit only for the repository-curated Foundry Toolbox. Generic official and
user-added MCP servers cannot become instruction sources.

At turn construction, AI4IA advertises only each validated `skill://` resource's
name and bounded description through one safe `load_skill` function. A model that
needs the skill selects its exact enum name; the handler rechecks that the URI was
advertised by that server, then calls `resources/read`. The result includes the
source server/URI, resolved version when the URI supplies one (otherwise
`default`), content SHA-256, truncation status, and the bounded instructions.
These fields are retained by the execution receipt. Because descriptions are
remote MCP metadata, merely advertising a skill taints the turn before the first
model call; loading its full body keeps that taint latched. Any
injection-sensitive or external/destructive call therefore retains the normal
exact-argument approval. Skill instructions never override system
policy, scopes, egress checks, or approvals.

This first implementation supports instruction-only `SKILL.md` resources.
Supplementary skill scripts/assets and user-authored skill CRUD remain out of
scope. The GA Skills SDK surface does not establish support for private-network-only
projects or promote the toolbox MCP bridge out of preview. See Microsoft's
[Foundry skills guidance](https://learn.microsoft.com/azure/foundry/agents/how-to/tools/skills).

## Operator runbook (end to end)

1. **Install the provisioning extra.** It pins `azure-ai-projects==2.12.0` exactly, not a
   floating floor, because the toolbox model classes this script constructs have already
   changed shape once between 2.x releases; every install path should land on the one version
   the manifest schema, provisioner, and tests were reviewed against:

   ```bash
   uv pip install -e "app/api[foundry]"
   ```

   CI installs this same extra (`pip install -e ".[dev,foundry]"`, see `.github/workflows/app-ci.yml`)
   so `tests/test_foundry_toolbox.py`'s real-SDK-construction cases run for real instead of
   skipping — but it is never part of the deployed runtime container image; the app talks only
   MCP-over-HTTP at runtime (see "No runtime dependency creep" above).

2. **Resolve the project endpoint.** With `enableFoundryToolbox=true` deployed, read it from
   `azd env get-values` (`AZURE_FOUNDRY_PROJECT_ENDPOINT`), or pass `--project-endpoint`.

3. **Verify data-plane access.** Azure OIDC login is authentication, not authorization.
   The workflow identity must hold the project-scoped **Foundry User** role on the primary
   Foundry project. Check it before any write:

   ```bash
   python scripts/provision-foundry-toolbox.py --check-access
   ```

4. **Populate `foundry/toolbox.manifest.json`** with tools, then ensure the
   toolbox. The dry run prints the plan, the consumer MCP URL, and a ready-to-paste
   `infra/mcp-servers.json` entry:

   ```bash
   python scripts/provision-foundry-toolbox.py            # dry run
   python scripts/provision-foundry-toolbox.py --create
   # optional: emit the `azd ai toolbox create --from-file` YAML instead
   python scripts/provision-foundry-toolbox.py --emit-yaml foundry/toolbox.azd.yaml
   ```

   > **Idempotency note:** `--create` first compares every unpinned local
   > `SKILL.md` with the active Foundry skill version, then compares the desired
   > toolbox with its served default. Changed content creates exactly one
   > immutable version and explicitly advances `default_version`. Read, create,
   > and activation errors propagate. If creation succeeded but activation
   > failed, the next run scans immutable versions, reuses the matching content,
   > and retries activation without creating a duplicate.

5. **Automated reconciliation.** Foundry asset and provisioner changes trigger
   `.github/workflows/deploy.yml` first. After that named workflow completes successfully for a
   push to `main`, `.github/workflows/foundry-assets.yml` checks out the exact deployed
   `workflow_run.head_sha` and reconciles assets. It has no direct push trigger, so it cannot race
   ahead of project creation or Foundry User role propagation. Manual dispatch remains available.
   Both paths authenticate with OIDC. The deploy workflow uploads its
   azd-produced endpoint as a 30-day `foundry-assets-context` artifact. An
   unprivileged gate verifies the triggering deploy job really ran, downloads the
   exact-run artifact, validates the endpoint, and carries it as a job output
   before production approval or reconciliation concurrency can wait. Manual
   dispatch requires an explicit `project_endpoint` input. The protected job
   receives the validated endpoint as `AZURE_FOUNDRY_PROJECT_ENDPOINT`, first
   verifies project-scoped Foundry User, then ensures the manifest's skills and
   `ai4ia-toolbox`. `main.bicep` includes `deploymentPrincipalId` in the primary project's
   assignments; the preflight still fails with remediation if that grant has not reconciled.
   No merged GitHub `vars` endpoint can redirect the automatic path. Unchanged
   runs are no-ops.

6. **Register the entry.** Paste the printed object into `infra/mcp-servers.json` (`servers[]`)
   and regenerate the packaged runtime catalog:

   ```bash
   python scripts/gen-mcp-catalog.py
   ```

7. **Flip the flags and deploy:** `enableOfficialMcp=true` **and** `enableFoundryToolbox=true`,
   then `azd up`. The toolbox surfaces in the agent tool picker as the `foundry-toolbox`
   official MCP server; the grant lets APIM's MI bearer invoke it.

To stop serving the toolbox, set `enableFoundryToolbox=false` and/or remove the
entry and regenerate the catalog. To stop serving every official MCP endpoint,
set `enableOfficialMcp=false`. These flags stop runtime wiring and stop declaring
the corresponding Bicep resources, but **do not delete** previously deployed
RBAC assignments or APIM children under ARM incremental mode. Full removal is a
separately approved, scope-by-scope teardown; verify the literal resource and
principal IDs afterward.

## Private tool catalog (Azure API Center)

`enablePrivateToolCatalog=true` provisions an **Azure API Center** (`infra/modules/apicenter.bicep`,
`Microsoft.ApiCenter/*@2024-06-01-preview`, Free plan, single `default`
workspace) as a private, governed inventory. The Bicep parameter defaults off and requires
`enableOfficialMcp=true`; the repository's deployed profile enables both. Its region is set by
`apiCenterLocation` (default `eastus`) because API Center is unavailable in some regions, including
`eastus2`.

The complete registration graph is IaC-owned. For every entry in `infra/mcp-servers.json`, Bicep
creates or updates an MCP-kind API, preview version, Streamable HTTP definition, shared production
APIM environment, and active deployment. Deployment `environmentId` and `definitionId` values are
API-Center-scoped (`/workspaces/default/...`), as required by the API Center contract rather than
full ARM IDs. Each deployment carries the **APIM consumer URL**
(`https://<shared-apim>/<name>/mcp`), never the raw upstream, so discovery and governance stay on the
same authenticated front door the app consumes. The MCP inventory and registry integration remain
public preview. When the catalog is enabled and `deploymentPrincipalId` is nonempty, that
provisioning/operator identity receives only **Azure API Center Data Reader** at the API Center
service scope; no app runtime identity or subscription-wide reader is granted. Existing
portal-created samples such as `swagger-petstore` are retained by ARM incremental deployments and
must be removed separately with `scripts/cleanup-lean-azure-retained.ps1` after verifying the exact
asset; they are not created or advertised by this repo.

## Routines and inbound Agent-to-Agent (A2A)

AI4IA does not implement Foundry routines or expose a Foundry agent as an inbound
A2A endpoint. The former design-only manifests, validators and tests were
removed because they did not create or serve either capability.

The working toolbox's outgoing `a2a` and `a2a_preview` adapters remain supported.
They delegate to a remote agent; they do not expose AI4IA as an A2A service.
AI4IA's governed scheduling remains its default-off
[workflow automation](workflow-automation.md) path. Any future Foundry routine
or inbound A2A implementation needs an actual authenticated integration with
the application's routing, ownership, admission, consent and receipt contracts,
not a new schema-only placeholder.

## Testing and CI

- `app/api/tests/test_foundry_toolbox.py` exercises offline manifest
  validation (checked-in manifest matches the live toolbox, bad name / too many unnamed tools /
  non-toolbox tool types flagged), camelCase→snake_case tool projection, the consumer URL, the
  portable mcp-servers.json entry shape (`foundryToolbox: true`, no hardcoded URL), and the azd
  YAML. `jsonschema`-guarded tests assert the projected entry validates
  against `infra/mcp-servers.schema.json` (the load-bearing cross-seam guarantee) and that the
  manifests match `toolbox.manifest.schema.json`, including strict per-type positive/negative
  cases for every one of the 14 supported tool types (required fields, cardinality, and cross-type field
  pollution -- a field belonging to one type showing up on another).
- `azure.ai.projects`-gated tests (`pytest.importorskip`, skipped if the optional dependency isn't
  installed) go one step further than schema shape: they construct REAL SDK
  `azure.ai.projects.models.*ToolboxTool` instances from the example manifest and from targeted
  per-field cases, so a manifest the schema accepts is also proven to reach the SDK constructor's
  actual kwargs (this is what silently broke before -- an unrecognized kwarg the SDK just dropped,
  producing `None` fields with no exception). A reflection-driven parity test in the same file
  enumerates every `ToolboxTool` subclass the installed SDK actually exposes, whatever its name (merging
  `__annotations__` across each class's `__mro__`, since `inspect.signature`/
  `typing.get_type_hints` don't resolve on these generated model classes) and fails the build if a
  future SDK type or field has no exact schema/adapter coverage or explicit,
  documented exclusion. In-memory mutation controls prove unknown types and fields
  still fail, and that excluded SDK payloads can construct but cannot dispatch
  unless their deliberate exclusion gate is removed.
- `infra-validate` runs `check-jsonschema` on `foundry/toolbox.manifest.json`, the populated
  `foundry/toolbox.manifest.example.json` and their shared toolbox schema.
- `app-ci` runs the pytest suite whenever `app/**`, `foundry/**`, or the provisioning scripts
  change.
- `scripts/tests/test_lean_azure_iac.py` pins the API Center ARM graph: every curated server is
  passed from `main.bicep`, registered as MCP, versioned, and deployed through its **APIM consumer
  URL**; it also guards removal of the retired Event Hubs and App Configuration planes.
