# AI4IA Architecture

AI4IA separates three concerns: **the workspace**, **authority to act**, and
**model execution**. Next.js presents the workspace. FastAPI owns identity,
user data, permissions, context, and tools. A governed gateway routes model
requests without giving the browser provider credentials.

The design demonstrates how Azure services compose into an agent application.
It does not claim that using managed services, multiple model regions, or
safety annotations automatically creates a private, highly available, or
production-complete system.

![AI4IA system context and request paths](./assets/architecture-overview.svg)

The [editable diagram](./architecture-overview.excalidraw) is kept locally with
its SVG; rendering does not send the architecture to an external drawing service.

## Architectural invariants

1. Compatible HTTP/SSE model traffic goes through **SimpleL7Proxy -> APIM ->
   Foundry**. Provider adapters do not create direct model egress. As built,
   that proxy is the shared gateway's apps lane (see
   [As-built model path](#as-built-model-path-shared-apps-gateway)).
2. Realtime WebSockets and stateful Code Interpreter operations bypass only
   SimpleL7Proxy, using separately scoped APIM APIs.
3. `infra/models.json` owns the model/deployment contract. Generated runtime
   catalogs and gateway policies must agree with it.
4. Cosmos owns user records and memory text/vectors; Blob owns source documents
   and generated artifacts. Retrieval indexes are derived.
5. The API enforces feature gates, ownership, entitlements, and tool permissions.
   Browser visibility is not authorization.
6. Tools recheck scopes, approvals, ownership, destinations, and SSRF policy
   **at dispatch**, including after discovery or consent.
7. Execution receipts expose bounded application evidence, never hidden model
   reasoning. Credentials do not belong in logs or Cosmos MCP records.

## Components

| Azure feature on display | Role in AI4IA | Design implication |
| --- | --- | --- |
| Container Apps revisions, probes, and scaling | Separate web, API, and SimpleL7Proxy containers | Replicas can be replaced; local state cannot be the durable record |
| API Management policies and managed identity | Scoped model, realtime, sandbox, and official MCP APIs on one gateway | Central authority and less duplication, but a shared gateway failure affects multiple capabilities |
| Foundry model deployments | Catalogued providers, pinned versions, regional/SKU choices | Model availability and processing location are explicit contracts, not assumptions from an endpoint name |
| Cosmos DB for NoSQL | User partitions, transactional coordination, ETags, memory vectors, continuous backup | Consistency and recovery are application concerns as well as storage features |
| Blob Storage | Source files, parsed artifacts, generated media | Bytes stay private and are delivered by authenticated API routes; durable storage is not a complete backup plan |
| Azure AI Search | Hybrid keyword/vector document retrieval and semantic reranking | An index can be rebuilt; authorization must still filter every query |
| Durable Task Scheduler | Persistent orchestration state for opted-in workflows | Work can survive an API restart; scheduling does not make external effects exactly-once |
| Entra ID, managed identities, and Key Vault | User authentication, service permissions, durable MCP secrets | End-user identity and application identity are distinct; RBAC does not replace user-level ownership checks |
| App Configuration | Sentinel-driven refresh of two reviewed proxy request limits | Only `Warm:Sentinel` and the reviewed request timeout and TTL, within reviewed ranges, apply. Every other proxy setting comes from the Container App environment, and the store is not a second authority for application features |
| Application Insights, Log Analytics, Azure Monitor | Correlation, operational signals, fixed admin queries | Metadata-only telemetry is distinct from owner-visible execution receipts |

WebIQ is a separate, feature-gated grounding service. Content Understanding is a
native Azure analysis data plane. Neither is an alternative route for ordinary
chat inference.

## Trust boundaries and request paths

```mermaid
flowchart LR
  B["Browser"] --> W["Next.js"]
  W --> A["FastAPI<br/>user and tool authority"]
  A --> P["SimpleL7Proxy<br/>HTTP/SSE queue"]
  P --> G["Shared APIM"]
  G --> F["Foundry"]
  B -. "Voice WebSocket" .-> A
  A -. "Realtime / sandbox APIs" .-> G
  A --> C[("Cosmos")]
  A --> D[("Blob + AI Search")]
  A --> T["Governed tools"]
  T --> M["Official MCP via APIM"]
  T --> X["BYO MCP / WebIQ"]
```

The browser uses the same-origin HTTP proxy and `apiFetch`. In Entra mode,
MSAL supplies a bearer token that FastAPI validates for signature, issuer,
audience, tenant, and expiry. The API derives an internal user id rather than
using arbitrary request identifiers as ownership.

Local development uses `X-Dev-User`, but the Next.js proxy supplies or removes
that header. A browser-supplied development identity is not trusted in production.

### Credential map

The shared-gateway route is an explicit, default-OFF selector for opted-in
stateless HTTP/SSE chat/Responses callers and explicitly bound JSON embeddings.
A resolved v2
manifest binds the private HTTPS endpoint, managed-identity audience and app
client ID, exact operations, and lowercase deployment/alias plus SKU mapping;
startup also matches the manifest caller ID to `AZURE_CLIENT_ID`. The existing factory base URL is
unchanged, and a selected shared request never silently falls back to it.
Tool loops, workflows/automation, summarization, memory planning and document
processing share exact catalog SKU eligibility outside the isolated chat pilot.
An attempted shared tool call never triggers an empty/error completion retry;
pre-dispatch tool preparation failure can still use the ordinary completion
path. JSON embeddings require the explicit nonstreaming `/embeddings` operation
on both the manifest and model key, in addition to deployment/SKU opt-in. Older
manifests leave embeddings on the existing route. The isolated pilot remains
chat-only, with no background eligibility.
Stateful Responses (`store=true`, prior response, background, or conversation),
images, speech, Anthropic, realtime/Voice Live, Agent Service, CU,
Search, and specialist routes remain on their existing paths.

The gateway owns retries. AI4IA makes one attempt and closes SSE when the caller
disconnects. At `/api/chat`, a shared-gateway throttle becomes HTTP 429 for a
non-streaming request, with a sanitized message and validated `Retry-After`
(0-86,400 seconds) when present. A stream that has emitted metadata remains HTTP
200; its existing SSE error event carries actionable sanitized text, `status: 429`
and optional `retryAfterSeconds`. The UI displays that text without resubmitting.
Other upstream HTTP failures remain sanitized HTTP 502 or generic SSE errors;
provider bodies, endpoints and private headers are not returned. Streaming and
non-streaming calls use the existing gateway timeout profile. The client
refuses every shared HTTP 3xx without following the redirect or reading its body,
even when an injected HTTP client enables redirect following. Redirects become
sanitized HTTP 502 or the existing generic SSE error, never a second dispatch.
This client guard does not establish redirect or retry behavior inside the proxy.
The source prepares a canary selector only; resolved values, synthetic hub proof, a
reviewed deployment plan and approval remain prerequisites to activation.
Additional review/study capture and user attribution are still disabled and
unavailable; ordinary owner conversation persistence, receipts and content-free
telemetry remain separate and unchanged. The upstream foundation is tracked in
[planetexpress-gateway#1](https://github.com/ian-t-adams/planetexpress-gateway/pull/1).
See [the canary configuration and rollback boundary](configuration-reference.md#shared-gateway-canary-default-off).

| Credential | Holder and allowed use |
| --- | --- |
| Proxy-ingress key | FastAPI authenticates to SimpleL7Proxy; its backing APIM product has no APIs |
| Model-APIM key | SimpleL7Proxy alone calls the compatible model API |
| Realtime key | FastAPI relay calls the Azure OpenAI WebSocket API |
| Speech Voice Live key | Optional provider's separate APIM WebSocket API |
| Code Interpreter key | FastAPI calls the constrained Responses/Files sandbox API |
| Official MCP key | FastAPI's official MCP service calls only that product's APIs |

These application credentials are scoped and are not reused across hops.
APIM strips caller credentials before authenticating to Foundry with managed
identity. Foundry local-key authentication is disabled by default. FastAPI has
no direct model-inference role; its native Content Understanding permission is
separate. User MCP credentials live in Key Vault, with opaque references in Cosmos.

### As-built model path (shared apps gateway)

Production serves with `AI4IA_APPS_GATEWAY_ENABLED=true` (the IaC default and
repository variable). FastAPI posts nonstreaming JSON to the gateway-owned
apps SimpleL7Proxy route `/ai4ia/v1` with the API's managed-identity bearer
token. Supported operations are `/chat/completions`, `/responses`
(`store=false`), `/embeddings`, `/images/generations` and
`/mai/images/generations`. Canonical model names come from the packaged
`apps_gateway.json`; the gateway owns provider routing, retries and the `ai4ia`
partition limits. The browser SSE facade is preserved over one nonstreaming
request.

The lane fails closed. Image edits, realtime/Voice Live, Code Interpreter,
Claude, photo avatars and every model without a gateway mapping are
unavailable rather than rerouted. Open model/operation requirements are listed
in [`apps-gateway-requirements.json`](apps-gateway-requirements.json).

Accepted exceptions that do not use the apps lane:

| Path | Why |
| --- | --- |
| Official MCP toolbox via AI4IA APIM | Tool protocol, not model inference |
| Content Understanding, WebIQ, Search, Cosmos, Blob, Key Vault, Monitor | Native control/data planes, not model inference |
| Realtime/Voice Live relay -> AI4IA APIM | WebSockets are not served by the apps lane; disabled while it is on |

The previous app-local SimpleL7Proxy -> APIM path described below remains
only for the retained rollback revision until it is released.

### Compatible HTTP/SSE lifecycle

1. FastAPI loads the owned session, checks entitlement/feature posture, resolves
   the catalog model, and constructs the effective instructions and context.
2. It offers only the permitted tools and sends the request through SimpleL7Proxy.
3. The proxy authenticates the caller, replaces internal/auth headers, queues the
   request, and stamps the catalog deployment identity.
4. APIM selects an eligible backend, enforces provider-specific policy, and uses
   managed identity for the upstream call.
5. FastAPI streams observable activity and output, then persists messages,
   receipts, and usage.

Chat Completions is the agent loop's internal shape. Adapters translate it to
Responses or Anthropic Messages where the catalog requires those protocols.
Provider-native image paths stay catalog-bound through the same gateway.
The default-off `external-claude` target is a separate account/tenant, not a
second application stack. It still uses the existing proxy and APIM. Only those
routes use a source UAMI assertion and fixed target-tenant token exchange;
ordinary routes retain APIM's system identity. External target rows are excluded
from main-stack provisioning, not from coverage accounting. See the
[cross-tenant source contract](runbooks/feature-enablement.md#cross-tenant-claude-source-contract).
Keyless public HTTPS is not private networking; Private Link/tier/DNS changes
require a separate approved design.
An explicitly selected existing-gateway mode can instead forward Claude from
the source APIM to an upstream APIM using a dedicated API-scoped subscription
key held only by the source gateway. The upstream APIM uses its own managed
identity to Foundry. This adds a hop; it does not bypass SimpleL7Proxy/APIM,
enable Foundry account keys, or use an interactive user's credentials.
Responses chat uses `store=false` and resends Cosmos history rather than chaining
provider-stored conversations. Opaque encrypted reasoning items needed within a
tool loop remain transient and are not persisted as messages or receipts.

Retry ownership is deliberately split:

| Layer | Owns | Does not promise |
| --- | --- | --- |
| APIM | Bounded immediate attempts across eligible backends | A complete regional disaster-recovery solution |
| SimpleL7Proxy | Delayed requeue, queue expiry, per-replica circuit breaking | Durable queueing or globally ordered fairness |
| FastAPI | User-visible outcome, governance, and usage accounting | Infinite retries hidden from the caller |

When all eligible backends throttle, APIM returns the `429` / `S7PREQUEUE` /
`retry-after-ms` contract. The proxy makes one attempt per dispatch against its
single catch-all host, so it does not multiply APIM's immediate attempts. See the
[proxy integration](../proxy/README.md).

### Realtime and voice lifecycle

The browser opens `/api/voice/live` directly on FastAPI: neither the Next.js HTTP
proxy nor SimpleL7Proxy carries WebSockets. The relay validates the user, Origin,
session, entitlements, provider, and allowed tools before opening APIM.
Instructions come from the selected agent or saved conversation, not an
independent client-controlled voice prompt.

Azure OpenAI is the server-authoritative default in the shipped profile and
resolves realtime deployments from the model catalog. Speech Voice Live defaults
off in that profile and Bicep; when enabled, it uses its own curated catalog,
APIM API/key, and East US 2 backend. Settings apply on the next connection.
Finalized turns join the same conversation; a persistence failure cannot keep
the microphone running.
Turn-based transcription and text-to-speech remain ordinary gateway HTTP calls.
A live photo avatar (default-off) rides the same Speech socket: the relay injects the
owner's resolved avatar with `output_protocol: websocket`, so its video arrives as
bounded `response.video.delta` frames on that socket, never over WebRTC.

GA Realtime is staged separately from selection: `AI4IA_REALTIME_GA_ENABLED`
defaults off, while `AI4IA_REALTIME_PROTOCOL` stays `preview`. A gated second
APIM WebSocket API/key serves `/openai/v1/realtime`; the backend adapter maps GA
session/audio/content/event shapes to the existing browser contract. No client
setting can select it, no failed call is downgraded/replayed, and Speech remains
independent. The [operator staging procedure](runbooks/feature-enablement.md#staged-ga-realtime)
requires approved live evidence before any default cutover or legacy removal.

### Code Interpreter

Document/attachment compute uses a dedicated APIM API because Files and stateful
Responses sandboxes are not ordinary catalog deployment calls. The policy
requires the configured model, `store=false`, and exactly one
`code_interpreter` tool. Multipart uploads and deletes retain their file contract.
Ownership, entitlement, file-size, approval, and attempt-metering checks still
apply at the caller.

The sandbox is Azure-managed execution, not arbitrary shell access to an API
replica. [ACA Sandboxes research](aca-sandboxes-evaluation.md) is a separate
evaluation, not a deployed replacement or permission to bypass this boundary.

## State, ownership, and consistency

| State | Canonical location | Boundary |
| --- | --- | --- |
| Sessions, messages, usage, entitlements | Cosmos | Normalized user ownership; guarded writes |
| Agents, workflows, MCP metadata | Cosmos | Owned definitions; permissions rechecked when used |
| Document manifests and shares | Cosmos | Owner writes; explicit private/shared/tenant-public reads |
| Memory text and vectors | Cosmos `memories` | Same user partition/item, ETags, write epochs, source tombstones |
| Source files and generated artifacts | Private Blob containers | Authenticated API delivery |
| MCP credentials | Key Vault | Cosmos stores references, not secret values |
| Document chunks and retrieval indexes | Azure AI Search | Derived and rebuildable from manifests and stored artifacts |
| Durable orchestration progress | Durable Task Scheduler | Task-hub-scoped service access; application results remain in Cosmos |

User isolation is not delegated to managed-identity RBAC alone. The API's identity
can access shared services; each repository operation must also bind the
authenticated user's partition, prefix, or access predicate.

Explicit document selection is an allowlist. An empty selection disables library
context; a missing legacy selection permits all accessible sources. Sharing is
rechecked during retrieval and tool execution. Tenant-public is authenticated
sharing, not anonymous access.

Session patches preserve unrelated concurrent fields. Summary versions prevent
stale workers from restoring cleared context. Workflow cancellation/checkpoint
writes compare the caller's message snapshot as well as the storage ETag; a
shared `running` status and lease are not sufficient concurrency evidence.

Shutdown follows the same dependency graph: stop and drain durable workers,
document enrichment, and directory writes before closing their stores and shared
HTTP transport. Otherwise paid work can finish after its usage ledger or receipt
store has already been closed.

Memory forgetting advances an epoch before deleting old records. Writes started
under the previous epoch cannot resurrect forgotten data. Document tombstones
likewise prevent stale memory saves after document deletion. Explicit CRUD failures
surface to users; best-effort recall/planning can fail without failing chat.
See [memory architecture](memory.md).

The admin usage overview is the deliberate cross-user read: one projected,
row-capped scan supplies all its rollups. Truncation is reported as incomplete
coverage, not an exact total. This avoids multiple copies of the same large
ledger window in a replica also serving conversations.

Default entitlements read prior usage rather than atomically reserving capacity.
Parallel admissions and missing provider meters can overshoot a budget.
Ledger-check failures allow work; entitlement-store failures retain a cached
disabled override or use the configured default policy. These are soft checks,
not a hard quota or spending guarantee.

The separate [hard admission source contract](hard-quota-admission.md) is
default-off and activates only for an owner-approved, request-count rollout
record after a drained cutover and create-only operator bootstrap. Its guarded
dispatches never use the soft ledger as an atomic balance, and unsupported
token/dollar meters refuse rather than count as free.
The disabled-user guard remains authoritative even with numeric enforcement off.

## Agent and tool execution

### Group policy and immutable publication

The default-off policy layer consumes only claims already verified by the
existing Entra provider. Operator mappings narrow catalog categories, processing
zones, canonical tools, document features, soft spend and named admin operations;
they cannot exceed existing individual/server ceilings. Denies win and conflicting
constraints remain denied. Group overage is not resolved through Graph.

The existing owner/public/shared access predicate also governs published assets.
Drafts keep their owner/name partition keys. Disjoint typed records in the same
agents/workflows owner partitions hold CAS-controlled heads, immutable versions
and immutable review decisions; definition queries exclude both publication and
automation controls while preserving legacy private rows.

Publication requires owner consent to release a frozen snapshot for independent
review and fresh owner activation of that approved version. A source reference
does not carry the author's permissions. Model bindings include catalog-declared
versions and any declared runtime/protocol restrictions; they are not proof of
the live provider version. Runtime offers must be exact members of the approved
profile, and required members remain authorized and present. Actual subset
digests and explicit narrowing provenance join the bounded execution receipt.

Every consumer rechecks current owner, access, source version, model/tool/resource
contracts and ordinary execution gates. Private MCP secrets, private dependencies
and curated private prompts are not published as a side effect. Model-only
monitor/evaluation actors and the separate realtime-setup actor use the same
policy core with real reduction-only one-shot or setup-only guards, not
alternative authentication systems. Configured actors remain restricted while
policy evaluation is paused. There is no live directory-freshness claim or
implicit unattended grant.

Built-ins, synthetic capabilities, BYO MCP, and official MCP share execution-time
governance. Tool aliases retain plane/server identity so a remote name collision
cannot silently switch the dispatch target.

Official MCP goes through a dedicated product on the shared APIM. Foundry
Toolbox is a curated upstream, not a second agent runtime. Only approved generated
catalog entries may supply instruction resources. Skills advertise bounded
metadata first and load their full instructions through `load_skill`; BYO MCP
resources do not become instructions merely by existing.

Retrieved documents, memories, skills, and tool results are untrusted context.
Nonce fences protect delimiters, but **a text fence is not an information-flow
barrier**: source text can still influence the model's proposed next action.

### Staged MCP protocol compatibility

Official and BYO servers share one HTTPX connector. Each server has an explicit
`protocolVersion`: **`2025-06-18` remains the omitted-field default** for existing
and BYO records and catalog entries. Explicit **`2025-11-25`** uses the same
stateful lifecycle. The packaged Foundry Toolbox selects November based on its
observed live initialize response. Both stateful versions use `initialize`,
validate the exact configured version, send
`notifications/initialized`, and retain any valid negotiated session ID on
subsequent requests and notifications together with the selected version header.
A server returning a different or missing version fails
visibly rather than being called under a contradictory contract.
Paginated stateful lists retain one initialized, DNS-pinned session and use distinct
request IDs; cursors never cross sessions. Reaching a list cap closes that client.
Neither stateful version sends the stateless metadata/routing mirrors or
advertises tasks, sampling, elicitation or other extra client capabilities.

The November HTTP transport normatively requires an empty **202 Accepted**
notification acknowledgement. Only explicit **2025-11-25** also accepts an empty
**204 No Content**, observed on the official APIM path; this is bounded client
interoperability, not protocol fallback or an APIM response rewrite. The 204
exception requires absent or exactly `0` Content-Length, no Transfer-Encoding,
Content-Encoding, Content-Range or Trailer headers, and no raw body bytes.
The existing timeout bounds the emptiness check without buffering or decompressing
a body. Accepted acknowledgements still validate the selected version and session.
This applies to initialized and cancellation notifications, never JSON-RPC
responses; June and July behavior, 202 handling and no-replay rules are unchanged.

Opting one server into **`2026-07-28`** uses self-contained POST requests with
`params._meta` protocol version, client identity and empty client capabilities.
There is no initialize handshake, session ID, GET stream or automatic replay.
Modern management discovery uses `server/discover` to check the configured
version and capabilities; direct tool/resource invocations need no discovery
handshake. Self-reported server identity and discovery instructions grant no
permissions and do not become model instructions. Unsupported versions, header
mismatches, server-initiated requests, unadvertised input requests and unknown
result types surface as errors. Stateful results may omit `resultType`; modern
results must supply `complete` for this client's supported operations.

`Mcp-Method`, `Mcp-Name` and annotated `Mcp-Param-*` headers are derived from the
same RPC payload and consent-bound tool schema used for dispatch. Names/values
use the specification's UTF-8 Base64 sentinel when needed, including escaping
literal sentinels. Parameter annotations must have unique, valid HTTP-token
names and statically reachable `properties` paths of string, Boolean or safe
integer type. Local limits are 16 parameter headers, 64-character suffixes,
4 KiB encoded values and 16 KiB total routing metadata. Sensitive field/header
annotations are rejected from discovery; secret-looking or credential-containing
values fail before dispatch rather than being promoted into routing metadata.
No headers are logged. Changing protocol or routing annotations changes the
tool consent contract; invocation still rechecks ownership, scope, consent and
the live server definition after credential resolution.
Introducing protocol-bound metadata may require renewing an existing consent
after rollout, even when its server remains on legacy. Official configuration
revisions are deterministic across replicas/restarts; they never use discovery
timestamps or process-local randomness.

Only modern `server/discover`, `tools/list` and `resources/list` results can enter
the bounded process-local response cache. Its key includes owner, authorization
context (credential fingerprint, never plaintext), server, endpoint, protocol,
configuration and exact method/parameters, including page cursors. Even `public`
hints remain owner/auth-scoped. TTL is capped at five minutes, with at most
64 entries and 4 MB of escaped JSON; absent/zero/negative hints are immediately
stale. Access checks freshness without polling. Config/auth changes, explicit
refresh and observed list-change notifications invalidate entries, including
in-flight fills; errors never return stale success. Registration and reconnect
refresh the durable BYO attachment snapshot independently of this cache.
Neither approvals nor tool results nor skill contents are cached.
Official discovery readers join an in-flight refresh rather than interpreting
retry backoff as freshness. Cancellation clears the active server's expired
metadata with a visible error, without counting it as an upstream failure.
Refresh results cannot publish across configuration/auth changes or an explicit
invalidation.

All versions use the same no-redirect, bounded-response and DNS-pinned public
HTTPS transport. SSE returns on the matching final response; cancellation closes
the stream and, on either stateful path, also sends a bounded cancellation notification
with the original request ID/auth/session/version. Errors never downgrade protocols,
retry `tools/call`, reauthorize automatically, or fetch advertised auth URLs.
Existing supplied bearer/API-key and official APIM credentials remain the auth
strategy; this change does not implement a new OAuth flow.

The MCP APIM policy selects its boundary from the **catalog**, not a caller's
version header. Stateful routes reject modern mirrors and, when present, require
the exact catalog-selected version header; modern routes require the
configured version and forward mirrors for upstream body validation. Subscription
auth and fixed catalog backends remain authoritative in both cases. Static
upstream headers cannot overwrite protocol metadata. Model egress is unchanged.

The November stateful contract follows the official
[lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle),
[HTTP transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports),
[tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) and
[resources](https://modelcontextprotocol.io/specification/2025-11-25/server/resources).
The stateless contracts follow the official [versioning rules](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning),
[HTTP binding](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http),
[cache rules](https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/caching)
and [release schema at 271ecc9](https://github.com/modelcontextprotocol/specification/blob/271ecc9accafdd9b83a3c869fa67c22953b2af80/schema/2026-07-28/schema.ts).
Offline compatibility coverage is not evidence that a live official server,
APIM's preview MCP surface or Foundry Toolbox supports the stateless revision. Verify
that exact upstream before changing its catalog entry; no default cutover is
implied.

### Per-invocation tool approval

A held call is bound to the authenticated user, session, tool, exact argument
digest, and short expiry. The server consumes its approval with a conditional
write and spends the grant on one dispatch. Another user, session, argument
object, or repeated emission cannot reuse it.

Interactive chat retains a private checkpoint of the original logical turn and
exact executable arguments. **Approve and continue** resumes that operation,
including a depth-one linked agent, before any new model request; it does not
append an artificial user message or ask a model to reconstruct arguments.
The current tool contract, destination, owner permissions and original
request-only restrictions remain authoritative. Native provider call IDs remain
receipt evidence; separate content-free operation IDs correlate activity stages.
Different invocations are never merged merely because their names or arguments
match. Historical unlinked events remain separate. Interactive grant hashes carry
the `chat-v1:` domain tag, so the retired retry-turn verifier cannot redeem a new
continuation grant during a rolling application update. The underlying random
grant still has 256 bits of entropy; the browser never persists it.

The checkpoint is excluded from message, receipt and browser projections. MCP
connection authentication continues to resolve from its existing Key Vault
reference at dispatch; exact connection-credential echoes are removed from tool
results before they become model/checkpoint data. Explicit authentication material is not accepted as
checkpointed tool arguments. Ordinary hashes and resource identifiers are not
treated as credentials merely because the display redactor masks them; this is
not a general-purpose secret or DLP classifier.

The existing messages partition contains an active-turn control record.
Starting a new user turn invalidates pending work in the same transaction;
checkpoint writes CAS that control, the original user message and the full
assistant snapshot. Clear/cancel/delete invalidate continuation authority.
Legacy conversations participate without deletion-v1 enrollment; v1 writes
also retain their existing deletion-sentinel fence. This does not strengthen the
legacy best-effort cascade's guarantees for unrelated writers.

Execution payloads have a 480 KiB escaped-JSON ceiling within a 512 KiB budget,
reserving 32 KiB for state transitions. Exact argument objects are limited to
64 KiB, with bounded nesting and node counts. Each pending call's ten-minute deadline and
one-use grants limit authority, not physical data retention. Successful terminal,
cancelled, expired-decision and unknown-outcome transitions clear executable
payloads while preserving minimal status/fencing evidence. A new user turn,
clear or deletion also removes pending payloads. An idle record that nobody
accesses can remain beyond its deadline: no TTL promise, background sweeper,
new storage service or credential has been introduced. A lost acknowledgement
never makes a dispatched operation replayable.

Browsing and sandbox execution are held even without retrieved context. Some
first-party tools with server-fixed destinations use an injection-only posture:
they prompt when untrusted context can have influenced the request. An
unclassified synthetic capability is refused rather than implicitly trusted.

Optional session/run consent is an alternative to repeated prompts, not
`ApprovalPolicy.off`. The default-off operator gate only permits user opt-in.
Consent snapshots the enabled contracts, including advertised skill-resource
metadata, and is checked for scope, expiry, revocation, and configuration changes
at dispatch. It grants no new tool, destination, or permission.

Direct and durable workflow steps also need authority for gated calls. Without
run consent they fail visibly; the chat workflow bridge remains safe/read-only.
Revocation stops subsequent dispatch but cannot retract an external call already
sent. See the [user controls](user-guide.md#auto-approving-enabled-tools) and
[operator configuration](runbooks/feature-enablement.md).

### Execution receipts, not hidden reasoning

Receipts retain the effective redacted prompt, admitted/displaced context,
source versions and hashes, tool offers/calls, bounded arguments/results,
approval provenance, usage/safety coverage, and correlation metadata. Payload
and whole-receipt limits keep them bounded; step receipts preserve later workflow
evidence beyond the aggregate limit.

`ReceiptRuntime.modelCalls` captures a typed scalar allowlist from the actual
gateway request body after model-capability and provider-adapter normalization.
Each initial, later tool-loop, and final no-tool call has its own posture:
sampling controls, output-token limit and field, effort setting, and tool-choice
controls when supplied. Model selection and request/default provenance are
explicit. Workflows and linked agents record their own defaults, never copied
parent parameters. A setting the application did not send is not a claim about
the provider's internal default.

`ReceiptUsage.cost` is an immutable estimate or known subtotal for model tokens,
including nested executions, not a bill or a hard-budget policy. Per-call rates
and price-book version are frozen before the provider await and use the existing
pricing helper. Completed calls keep their estimates if a later call or delivery
fails; missing, malformed, incomplete, or unpriced usage remains unknown.
Tool, media, search, and other service charges are outside this token estimate.
Receipt reads never reprice against the current book. Historical rows lack these
fields and render as not recorded; no migration or retrospective rewrite runs.
Call details are bounded and keep pre-bound counts, while the complete receipt
still fits 32 KiB, including ASCII-escaped durable-task serialization.

Input/output pricing also checks the reported token total. Contradictory totals
retain their original counts and reporting-completeness semantics, but produce
no scalar cost: the fixed `usage_totals_mismatch` reason accompanies the unknown
per-call estimate and ledger row. `TokenUsage.totalMismatch` survives aggregation
and durable continuation, so opposite discrepancies cannot cancel into a priced
aggregate. Missing native totals retain the existing input-plus-output fallback;
historical per-call totals and mismatch reasons remain unrecorded, never inferred
on receipt reads.

This covers the [Grok observation on #609](https://github.com/ian-t-adams/AI4IA/pull/609#issuecomment-6347777508):
reported totals of 82/80 with input/output counts of 22+5.
[Azure's Grok API documentation](https://learn.microsoft.com/azure/foundry/foundry-models/how-to/use-foundry-models-grok#api-endpoints)
defines completion tokens as including reasoning tokens; it does not explain
that discrepancy. No missing category, billed amount or provider defect is
inferred. Existing cache-read/write coverage rules and frozen prices are
unchanged. Previously stored estimates remain provisional where this discrepancy
applies; there is no retrospective receipt or ledger rewrite.

`ModelCallEvidence.nativeUsage` retains a bounded numeric allowlist from the
original Chat Completions or Responses usage object, before compatibility
adaptation. The API tag identifies the native schema, not a provider's billing
contract; the call's existing model identity supplies catalog context.
`semantics: provider_reported` deliberately makes no inclusive/exclusive
reasoning claim. Counts, cache/modality/prediction details, and reported cost
ticks/nano-USD keep their native paths. Only exact nonnegative integers up to
`2**53 - 1` survive; malformed values retain fixed invalid-field markers.
No arbitrary keys, text, prompts, identifiers, reasoning content or provider
payloads are captured.

`TokenUsage.nativeUsage` and new ledger rows carry the first eight individual
observations, with total-call and truncation metadata and null gaps for
unrecorded calls. They never sum overlapping categories or mixed API schemas.
Gateway-only typed metadata cannot be supplied through a provider JSON key.
Streaming replaces the previous usage snapshot, including an explicitly empty
or malformed final report; ordinary null-usage frames do not erase it.
Checkpoints and legacy durable workflow serialization preserve the same
evidence. Receipt budgeting retains the existing 32 KiB escaped cap and
model-call truncation notes. Optional absent fields stay absent on historical
reads and frozen-ledger delivery.

The native evidence is not a pricing input: the total-mismatch guard, original
rates, cost snapshots and Anthropic cache pricing are unchanged. Anthropic
Messages does not acquire a guessed Chat/Responses schema. A provider-reported
reasoning count or cost field is not proof that it explains a total difference
or is the customer's Azure bill. Numeric diagnostics and billing reconciliation
remain separate.

They are diagnostic evidence, not a complete replay log or a model's private
reasoning. Historical receipts can retain admitted source text after a source is
deleted, just as a past answer can. Active-store deletion is therefore not
retroactive erasure from conversation history or provider backups.

### Durable workflow execution

Ordinary workflows run within the request. An opted-in durable run returns a
run handle and moves onto Durable Task Scheduler, while the worker still runs
inside the API Container App. Both paths use the same step runner and governed
model gateway.

The scheduler persists orchestration state; it does not create a separate
compute fleet or bypass tool approval. The API identity is scoped to the task
hub, and run handles enforce ownership before lookup. The deployment keeps an
API worker available for durable work; a feature flag alone is not a worker.

For the Azure mechanism, see
[durable execution on Container Apps](https://learn.microsoft.com/azure/container-apps/workflows-overview).
For AI4IA's opt-in behavior and prerequisites, use the
[feature runbook](runbooks/feature-enablement.md).

## Failure behavior

| Failure | Application behavior |
| --- | --- |
| Missing enabled-feature prerequisite | Fail closed at startup or report unavailable; no pretend implementation |
| Unknown model or incompatible capability | Reject before provider dispatch; no invented default deployment |
| Backend throttling / proxy saturation | Bounded retry or explicit failure, not unbounded background work |
| Tool denial, changed host, revoked consent | Structured denial/error; no success-shaped fallback |
| Stale edit, forget race, or checkpoint | Conflict/fence protects newer state |
| Canonical write failure | Surface failure or partial completion; do not claim the result was saved |
| Unsupported durable request | Reject rather than silently execute synchronously |
| Voice capture/provider failure | Close safely; preserve the typed conversation and retryable persistence state |
| Missing billing or telemetry dimensions | Unknown, partial, stale, or unavailable; never fabricated zero |

## Observability

Correlation ids connect requests, gateway activity, usage records, and operational
events. General telemetry excludes prompts, replies, raw audio, transcripts,
URLs, credentials, and tool payloads. Browser error events use an allowlisted,
content-free schema. Admin Log Analytics queries are fixed and bounded; the user
cannot submit arbitrary KQL.

Owner-visible receipts are a separate, content-bearing diagnostic surface.
Metadata-only logs cannot answer every question about model output or queue
fairness. Voice audio travels in WebSocket JSON text frames, so zero binary-frame
counts do not mean the microphone was silent.

See [telemetry and diagnostics](runbooks/telemetry.md) for sources, freshness,
coverage, and operational interpretation.

## Availability, regions, and deployment

**Model redundancy is narrower than application redundancy.** Foundry
deployments span East US 2, Sweden Central, and targeted West US capabilities.
The application/gateway/data topology has its own regional dependencies.
The shared Basic v2 APIM is not a Premium multi-region gateway, and a single
Search replica is not a redundant search tier.

Model SKU determines processing geography. A Sweden Central `GlobalStandard`
deployment is not EU-only inference. Choosing a data-zone model also does not
move Cosmos history, Blob documents, telemetry, or third-party tool requests.
The [region map](region-capability-matrix.md) explains these separate boundaries;
Microsoft documents the underlying [deployment-type semantics](https://learn.microsoft.com/azure/ai-services/openai/how-to/deployment-types)
and [APIM multi-region capability](https://learn.microsoft.com/azure/api-management/api-management-howto-deploy-multi-region).

There are several authorities, each for a different concern:

| Concern | Authority |
| --- | --- |
| Topology, identities, role scopes, service settings | Bicep modules |
| Deployable overrides and showcase defaults | `infra/main.parameters.json` plus explicit deployment inputs |
| Model, official MCP, and voice contracts | Their catalogs under `infra` and generated artifacts |
| Running application bytes | Release-built registry image digests, not Bicep's greenfield placeholders |
| Foundry toolbox/skill versions | Validated manifests reconciled on the data plane |
| Tenant registrations, consent, DNS, provider entitlements | Explicit operator setup outside the resource template |
| Current deployed facts | Dated read-only inventory and revision evidence |

The release captures rollback targets **before** provisioning, then builds
and deploys exact digests and checks the served application. It does not promote
the same image built on a PR; the release performs its own build. Infrastructure
reconciliation and application release are different operations.

ARM incremental deployment does not delete retired resources or role assignments.
Disabling a feature can leave retained privilege or cost. Reconcile such drift
with an explicit, reviewed cleanup, not by blindly making the template match
whatever happens to be live.

## Tradeoffs and residual gaps

| Choice or gap | Implication |
| --- | --- |
| Public endpoints with identity-based access | This is not private networking. The incomplete isolation scaffold is removed; any private endpoint/DNS design requires a new reviewed implementation, not a flag flip |
| One shared APIM and an in-memory proxy queue | Lower operational complexity, with shared failure domains and per-replica rather than global fairness |
| Optional paid capabilities | Search, durable orchestration, model capacity, and supporting services need explicit cost/quota review; a budget alert is not a spending cap |
| Library without an Azure Search endpoint | An in-memory chunk store is allowed outside local development, so vector retrieval becomes replica-local/restart-volatile even while manifests and source bytes remain durable |
| Cross-container conversation deletion | A writer authorized before deletion can insert a child after the deletion scan. Transactional co-location or durable orphan reconciliation needs a separate data/retention design |
| Cosmos continuous backup; incomplete Blob recovery | Rebuildable infrastructure is not recoverable user data. Read the [recovery runbook](runbooks/teardown.md#rollback) before deletion |
| Key Vault purge protection defaults off | Rebuild flexibility trades away irreversible-delete protection; enabling it is an irreversible operational decision |
| Non-blocking safety assessment policy | Provider refusals still apply; missing assessments are not safe verdicts. Coverage, disclosure, monitoring, and escalation remain incomplete in the [decision record](rai-decision-record.md) |
| No per-user memory opt-out | Users can manage active records, but cannot switch the capability off for their profile |
| Pinned vendored proxy | Local patches are auditable; upstream upgrades require a dedicated compatibility review |

For implementation work, [AGENTS.md](../AGENTS.md) owns invariants and CI commands.
For operations, use the [configuration reference](configuration-reference.md),
[deployment runbook](runbooks/deployment.md), and [infrastructure guide](../infra/README.md).
