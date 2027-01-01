# Gateway ownership and source-only writer transition

The model-gateway repository owns SimpleL7Proxy, APIM parents, service-wide
settings and diagnostics, model-serving APIs, Foundry/Cognitive Services account
and project lifecycle, model deployments, model access, routing, limits, budgets,
reporting and Content Understanding model bindings/access. This includes resources
in the AI4IA subscription. AI4IA owns the web/API applications, app identities,
app network, Search, Cosmos, storage and app Key Vault, user/data/tool
authorization, agents, tools, data connections, MCP children, Content Understanding
custom analyzers, endpoint integration and app acceptance.

## Apps-lane transcription contract

The gateway confirmed Whisper live on **2026-12-11T21:58:13Z** and published
`gpt-transcribe` for `ai4ia` on **2026-12-15 12:42:20-12:42:39Z**, reported in
workstream C's 12:47Z live notice. Both remain **candidate-not-qualified** until
app-origin acceptance. AI4IA's two packaged files issue the exact transcription
operation for both aliases. When eligible, `gpt-transcribe` version `2026-07-28`
in East US 2 (`DataZoneStandard`, US) is the default. Whisper stays selectable
and is a fallback only during model selection, never after dispatch.

**No production environment change is required.** Unset API-only
`AI4IA_APPS_GATEWAY_TRANSCRIPTION_ENABLED` follows issuance; explicit `false`
disables both models without legacy fallback. `true` still requires the exact
manifest and snapshot grants. To roll back the default, revert the successor's
two bindings or restage a prior known-good producer receipt. Whisper retires
**2027-02-26**, with the migration target **2027-02-19**. Remove the Whisper grant
only after separate successor acceptance; source removal does not delete Azure
deployments.

The snapshot records the successor's
[v2 operation manifest](https://github.com/ian-t-adams/planetexpress-gateway/blob/2e02c5e85dc459cbb5be950e1ce91daccb1d78c4/infra/generated/ai4ia-transcription-v2/manifest.json)
and preserves Whisper's
[v1 operation manifest](https://github.com/ian-t-adams/planetexpress-gateway/blob/b3fe67c2a2e08c417bfff2aef747800699079b73/infra/generated/ai4ia-transcription/manifest.json).
Both artifacts retain their historical `source-only-not-applied` status; the live
notices authorize publication, not app-origin qualification.

The transport targets `POST /ai4ia/v1/deployments/gpt-transcribe/audio/transcriptions`
(or the `whisper` alias) using the apps manifest's managed identity and scope.
The model goes only in the path. Do not send the physical deployment name: the
gateway refuses it with `404 model_operation_not_enabled`.

- Boundary-bearing `multipart/form-data`: one `file` and `response_format=json`.
  The gateway also accepts `text` for `gpt-transcribe`, but AI4IA only requests
  JSON. An optional ISO-639-1 `language` hint is forwarded unchanged to
  Azure OpenAI; absent hints are omitted. No `model` form field.
- Build and bound the whole body before acquiring a token. Explicit
  `Content-Length` equals the byte length, at most **26,214,400 bytes inclusive**.
  The existing 25,000,000-byte audio-file cap remains. No chunked upload or
  `Content-Encoding`.
- No client query string. The gateway drops it and pins `api-version=2024-10-21`;
  credential query keys are rejected with 400.
- **6 requests/minute shared by both aliases**, a 240-second backend timeout
  and at least 240 seconds of app read time. One attempt per user action, no retry,
  redirect following, gateway failover or direct-provider fallback. On 429/5xx,
  expose the bounded parsed `Retry-After` for a later user action, without replay
  or a transcript. Accept only JSON with a string `text`.
- Map `x-gw-error` to fixed safe messages: 404 `model_operation_not_enabled`,
  411 `content_length_required`, 413 `request_too_large`,
  415 `multipart_required` / `unsupported_content_encoding`, and
  503 `transcription_disabled`. Unknown errors never expose response bodies.
  Success evidence for the successor is `x-gw-model: gpt-transcribe`, an opaque
  `x-gw-backend`, `x-gw-region: eastus2`, `x-gw-attempts: 1` and
  `x-gw-qualification: candidate-not-qualified`. Existing metadata capture is
  unchanged. The ledger records bounded `usage.seconds` when reported in a small
  uncompressed JSON success; absent duration and billed cost stay unknown.
  The $0.297 per audio hour retail meter is reference-only, not an enforced price.

After the separately approved merge/release, the app owner runs one bounded
`POST /api/voice/transcriptions` acceptance upload using synthetic audio and
no explicit model to exercise default selection. Require HTTP 200, string `text`,
the issued successor alias, and matching gateway request/partition/caller and
placement evidence. No live call is part of source validation.

## Content Understanding contract

The gateway owner (Workstream B) reported the AI4IA Content Understanding hold
**enabled at 2026-12-12T00:02:41Z** (readback `true` at 00:03:17Z). AI4IA source is
**candidate-not-qualified** until the maintainer's single app-origin proof below;
merging is not a release or runtime acceptance.

Provenance: gateway `main`
`e1d2d7c94acbc2825d558dffb0f10872be252121` (#105),
[contract](https://github.com/ian-t-adams/planetexpress-gateway/blob/e1d2d7c94acbc2825d558dffb0f10872be252121/infra/generated/ai4ia-content-understanding/contract.json)
SHA-256 `f2b8e2da0c99c7d2c26b27c314ff053d59ee076c24e5aae7381d5264fa48cf42`,
package `SHA256SUMS.json` SHA-256
`d3a488e0f952f24ec500df394a6b454aa113ea6590dc5dde0038bde4e9bb5091`, and
[design](https://github.com/ian-t-adams/planetexpress-gateway/blob/e1d2d7c94acbc2825d558dffb0f10872be252121/docs/ai4ia-content-understanding.md).
That document's historical "built, not yet applied" status is superseded only by
the owner's live report, not rewritten as proof. The gateway's Cognitive Services
User grant to its APIM identity is gateway-owned; AI4IA changes no RBAC.

**No production environment change is required.** The packaged
`apps_gateway.json` carries `"contentUnderstandingPath": "/contentunderstanding"`
(exact value; anything else refuses startup). On the apps lane this replaces the
retained direct `AI4IA_CU_BASE_URL` with the manifest `baseUrl`, ignores
`AI4IA_CU_API_KEY`/`AI4IA_CU_AUTH_MODE`, and authenticates with the lane's managed
identity `39f0bdd7-4df0-4862-858c-fd96208d87cc` for
`api://1fbab12a-6526-44b5-ac43-b8dd54a25256/.default` (renewed before expiry), never
the Cognitive Services scope or a key. An apps manifest without the path refuses
startup while document understanding is enabled; there is no direct fallback.
Outside the apps lane the existing direct configuration is unchanged.

Issued calls under `{baseUrl}/contentunderstanding/`:

| AI4IA call | Request | Notes |
| --- | --- | --- |
| Submit | `POST analyzers/{id}:analyzeBinary?api-version=2025-11-01` | 202 with the gateway-rewritten `Operation-Location` |
| Poll | `GET analyzerResults/{id}?api-version=…` | Only that exact gateway origin/path; anything else is refused before a token is sent |
| Inline Read/Layout | `POST analyzers/{id}:analyzeBinaryInline?api-version=2026-06-01-preview[&allowInputTruncation=true\|false]` | Existing 10 MB / 5-page limits |
| Analyzer get | `GET analyzers/{id}?api-version=…` | Client method only |

- Analyzer IDs match `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`; exactly one
  `api-version` from `2025-11-01`/`2026-06-01-preview`. Analyzer creation, list,
  delete and JSON `:analyze` are not issued (404 `operation_not_enabled`); the app
  runtime makes none of them. The gateway is the only Content Understanding
  defaults writer (receipt-backed manual REST until a gateway module exists).
  AI4IA's provision-time `Register-ContentUnderstandingDefault` only GETs the
  primary account defaults and analyzer readiness, outside this runtime route.
  Missing/wrong default keys fail immediately and require gateway correction;
  only transient/auth GET errors retry within the 15-minute budget.
- Raw file body with its own `Content-Type` (no multipart), explicit
  `Content-Length`, no chunked transfer or `Content-Encoding`, no redirects or
  ambient proxy.
- **GR-6:** bodies must be 1–44,040,192 bytes inclusive. The library upload
  route returns 413 "Document analysis through the AI gateway accepts files up to
  44,040,192 bytes (42 MiB)." before storage, and the client refuses again before
  egress (re-analysis of an older, larger upload). On the apps lane the library
  cap is therefore 44,040,192 rather than 50,000,000; every non-Mistral upload is
  analyzed by Content Understanding and Mistral is already capped at 30 MB. The
  library summary advertises this cap; the generic attachments capability, the
  10 MB session-upload path and all other limits are unchanged.
- Submit is sent **once**. 502 `upstream_unavailable`, 504 `upstream_timeout` or a
  client timeout/transport failure after sending is *outcome unknown* and is never
  resent. Polls are idempotent: bounded by `AI4IA_CU_MAX_POLL_SECONDS`, honour
  `Retry-After` (clamped to 30 s), retry transient failures, and fetch a token per
  request.
- `x-gw-error` codes are explicit and never trigger a fallback: 503
  `content_understanding_disabled` (not enabled), 403 `caller_not_authorized`,
  404 `operation_not_enabled`, 400 `unsupported_query`/`unexpected_body`, 411
  `length_required`, 413 `request_too_large`, 415
  `unsupported_media_type`/`unsupported_content_encoding`, 502/504 as above. A
  401 without `x-gw-error` is a lane-token rejection. Provider answers without
  `x-gw-error` keep the existing bounded provider-code detail, never bodies.
- Evidence: the `content_understanding_gateway` log line and custom event record
  only phase, status, bytes, `x-gw-request-id`, `apim-request-id`,
  `x-gw-partition`, `x-gw-model`, `x-gw-operation`, `x-gw-attempts`,
  `x-gw-upstream-content-length`, the `Operation-Location` origin, poll count,
  terminal state and usage presence. The gateway meters usage only for results
  of 1 MiB or less; a missing usage block stays cost-unknown, never zero.

**App-origin proof (maintainer, after release; one attempt):** upload one
synthetic one-page PDF through the real `POST /api/library/documents` route with
no analyzer selection (default `prebuilt-documentSearch`, `analyzeBinary`), then
wait for the document to reach `ready`. Record the submit 202, the
`operationLocationOrigin`, `pollCount`, final `terminalState=Succeeded`,
`usagePresent` and both `gwRequestId` values from the
`content_understanding_gateway` events. This requires a working Blob upload path
and the apps release itself; never bypass storage or user security gates to claim
end-to-end success.

## Inventory and guard

[The complete declaration inventory](infra-resource-inventory.md) records every
Bicep Azure resource declaration, its type, symbol, file and line, ownership,
original writer status and current reference status. The source of this inventory
is `infra/resource-ownership.json`, consumed by
`scripts/check-infra-ownership.py` and the existing infra CI job.
[Source contracts](gateway-source-contracts.md) trace Speech/CU homes, every
consumed output and secret-delivery name, and project/operational role expressions.

The guard rejects gateway-owned APIM and Cognitive Services writes anywhere
under `infra`, gateway-supporting writes in the dedicated reference modules,
gateway-scoped child/extension/role declarations (including aliases and computed
resource IDs), gateway inference role definitions and proxy application writes.
The exact AI4IA MCP children are the explicit exception: their file, symbol, type,
parent and name expression are pinned, with one permitted writer per child key.
The second MCP product declaration is reference-only, not a second writer.
Unlisted or identity-changed children refuse; an existing gateway parent is never
permission for the app to change its settings or a model-serving API.
Unknown type families and declaration inventory drift refuse. Every operational
script/workflow entrypoint is fingerprinted as well: new, changed or removed
entrypoints refuse until reviewed. The named writer allowlist is explicitly
**pending gateway adoption**, not authorization to execute. Its file:line,
operation and required follow-up appear in the generated inventory. It is a lexical
source check, not an ARM authorization engine: Bicep compilation is still
mandatory. Reviewed new app resources must enter the inventory; moving a gateway
write to a new module does not change its owner.

```powershell
python scripts/check-infra-ownership.py
python -m unittest scripts.tests.test_infra_ownership
```

After a deliberate source change, review its ownership before regenerating with
`python scripts/check-infra-ownership.py --refresh`. Never overwrite the original
before-transition inventory as a way to claim physical cleanup.

## Endpoint surfaces and future owner

**As built:** with `AI4IA_APPS_GATEWAY_ENABLED=true`, HTTP model inference uses
the gateway-owned apps SimpleL7Proxy route `/ai4ia/v1`. Only the operations in
`apps_gateway.json` are served; every other model surface fails closed and is
tracked in [`apps-gateway-requirements.json`](../apps-gateway-requirements.json).
Realtime, Voice Live, photo avatars and Code Interpreter are **not served
(refused under apps-lane strict mode)**, as are Claude and image edits. The
app-local SimpleL7Proxy and its APIM `openai`, realtime, Voice Live,
Code Interpreter, photo-avatar and Claude APIs are removed from source.

| Surface | Source route | Infrastructure future owner / AI4IA responsibility |
| --- | --- | --- |
| HTTP chat, Responses, agents, embeddings, image generation | FastAPI -> gateway-owned apps SimpleL7Proxy `/ai4ia/v1` -> gateway APIM -> Foundry | Gateway owns proxy, APIM routing and model accounts/deployments; AI4IA adapts requests and enforces user policy. |
| Content Understanding | FastAPI -> AIServices Content Understanding data plane; postprovision config uses the primary account | Non-model control plane. Gateway owns account, default model bindings and model access; AI4IA owns custom analyzers, document processing and authorization. |
| Official MCP | FastAPI MCP client -> app APIM MCP APIs (including `ai4ia-toolbox-mcp`) declared in `mcpgateway.bicep` -> configured official upstream servers | Not inference. AI4IA owns its MCP APIs, tool-specific backends, products, subscriptions, policies and product associations on the existing gateway-owned APIM parent; it also keeps the catalog, protocol, approval and SSRF checks. |
| Foundry toolbox and agent tools | Official MCP client -> AI4IA Foundry toolbox endpoint/project connection; manifests/skills reconciled by the toolbox provisioner | AI4IA owns agents, toolbox, tools, skills and data/tool connections on the existing gateway-owned account/project. These app children are not transferred by default; no tool content is removed. |
| BYO MCP and app Search | FastAPI -> approved user MCP endpoint or app Azure AI Search | App-owned; no gateway ownership inference from an external tool name or embedding dependency. Gateway owns only the embedding model endpoint. |

## Adoption before physical handoff

This is **source-only app-boundary review**, not live writer handoff. Existing
references preserve current default names, endpoint derivation and consumed
outputs; they require those resources to exist already. Conditional features
still require their corresponding existing APIs/subscriptions/projects. No
existing resource, assignment or data is deleted by removing a declaration.
`AI4IA_DEPLOYMENT_ENABLED=false` must remain unchanged. The direct-module
Document Blob packet requires `workflow_dispatch` on main, `operation` `preview`
or `deploy`, `private_step=blob` and `provision=true`. It writes only the app-owned Blob private
endpoint, `privatelink.blob` zone, VNet link and zone group, and no gateway-owned
resource. See "Document Blob private-path repair" in `deployment.md`. Its
read-only companion, `private_step=blob-verify` (`operation=preview`,
`provision=false`), runs only an ARM what-if of the same packet and applies
nothing; it is the repeatable proof that resource-group-scoped deploy rights
still cover the packet.

The separate [media Blob job](deployment.md#media-blob-private-path-standalone)
admits only `private_step=media-blob` on manual, exact current main with ordinary
deployment and canaries explicitly disabled. It may create one app-owned media
private endpoint and its `default` DNS zone group after a separately reviewed
Provider preview. The existing shared zone, VNet link, subnet, storage account,
workload identity, role assignments and gateway peering are read-only. Do not
use the document packet, a broad provision or gateway permissions for this job.

Before any actual handoff, the gateway owner collects exact subscription/RG,
names/IDs and import/adoption order for the legacy proxy, APIM parent/model APIs,
regional Foundry/model inventories, Speech home account, Claude target/source
identities, account/project parents and model API-scoped key-output contracts
(never secret values in review). AI4IA MCP and toolbox children remain app-owned;
their existing parent/endpoint contracts must stay compatible. Inventory
gateway-scope role assignments, including callers,
APIM identities, proxy identity and inference role definitions, and preserve
their live grants until separately approved disposition. AI4IA still consumes
gateway base URLs, identity IDs, catalog endpoint/account metadata and existing
API-scoped subscription outputs. Existing listSecrets expressions are preserved
source contracts, not permission for a reviewer to fetch their values.

The supplied first-slice readbacks identify `apim-pegw-eus2` in
`rg-planetexpress-gateway-eastus2`, and the
`mf-aiforia-slurmfactory-eastus2-vypvgrncoed2o` account in
`rg-ai4ia-slurmfactory`, all in subscription
`e852113b-6cb5-441c-ac68-26cff884e479`. Those observations do not replace the
legacy name defaults or select the configured first-access endpoint. The
preserved APIM principal grant to that account is not transfer approval.

Operational writer retirement remains a **separate adoption blocker**. The
hosted proxy service, image and APIM model APIs are removed from `azure.yaml`,
`deploy.yml` and Bicep; postprovision is now read-only toward gateway resources
(Content Understanding defaults are verified with GET only), while model-capacity
and other named helpers still have gateway control-plane mutations. The Bicep guard does not authorize or retire them. Do not run
them to validate this PR. Before enabling releases, the coordinated gateway
review must assign/retire each writer and verify the existing-resource outputs.

Purging soft-deleted Cognitive Services (Foundry) accounts is a **gateway-owned
lifecycle operation** (`gatewayOwnedOperations` in
`infra/resource-ownership.json`): manual and coordinator-approved until a gateway
procedure exists. AI4IA's `purge-soft-deleted.ps1` purges only approved AI4IA Key
Vaults and refuses Cognitive Services names; the ownership guard fails if any
operational source contains a Cognitive Services purge. `teardown.ps1` refuses any
resource group holding a gateway-owned resource, from both the policy's
`gatewayOwnedResources`/gateway types and a live read-only listing (a failed
listing refuses), so it never deletes gateway resources. AI4IA therefore has no
remaining Cognitive Services control-plane writer.
The AI4IA toolbox/skill reconciler and its Foundry asset workflow stay app-owned,
with their independent admission controls unchanged. Manual producer/Foundry
gates are independent of the ordinary deployment flag; that flag alone is not
a production-wide freeze.
