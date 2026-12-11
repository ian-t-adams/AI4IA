# Gateway ownership and source-only writer transition

The model-gateway repository owns SimpleL7Proxy, APIM parents, service-wide
settings and diagnostics, model-serving APIs, Foundry/Cognitive Services account
and project lifecycle, model deployments, model access, routing, limits, budgets,
reporting and Content Understanding model bindings/access. This includes resources
in the AI4IA subscription. AI4IA owns the web/API applications, app identities,
app network, Search, Cosmos, storage and app Key Vault, user/data/tool
authorization, agents, tools, data connections, MCP children, Content Understanding
custom analyzers, endpoint integration and app acceptance.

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

### Source-ready receipt pairs

The app mappings below follow gateway commit
[`6f68a14`](https://github.com/ian-t-adams/planetexpress-gateway/commit/6f68a145122d127ceacdf538ef26d0eb38683a37),
its generated fleet operations,
[combined receipt script](https://github.com/ian-t-adams/planetexpress-gateway/blob/6f68a145122d127ceacdf538ef26d0eb38683a37/scripts/ai4ia_combined_receipts.py)
and [fleet routing contract](https://github.com/ian-t-adams/planetexpress-gateway/blob/6f68a145122d127ceacdf538ef26d0eb38683a37/docs/fleet-routing-and-budgets.md).
The gateway's workload-origin receipt is
not qualification of an AI4IA user feature. These changes have **offline
unit/integration evidence only**; no release, flag change or live call is implied.
The entries remain open in the requirements inventory with explicit
`source-ready-awaiting-app-qualification` status.

| Catalog model -> canonical name | Existing app feature | Before | Source-ready behavior / evidence |
| --- | --- | --- | --- |
| `MAI-Thinking-1` -> `mai-thinking-1` | `POST /api/chat` (`routers/chat.py`) | Unmapped; strict routing refused it. | `/mai/chat/completions`, text-only JSON; actual chat router and gateway tests. |
| `gpt-4o-mini-tts` -> `gpt-4o-mini-tts` | Read message aloud, `POST /api/voice/speech` (`routers/voice.py`) | Unmapped; no thin speech operation. | `/audio/speech`, unchanged binary audio; actual speech router and gateway tests. |
| `FLUX.2-pro` -> `flux-2-pro` | Image generation, `POST /api/images/generations` (`images/service.py`) | Unmapped; no thin BFL operation. | `/images/generations`, gateway-owned BFL translation; actual image router and gateway tests. |
| `FLUX.2-flex` -> `flux-2-flex` | Same image feature | Same refusal | Same path and evidence as pro; tested independently. |
| `embed-v-4-0` -> `embed-v-4-0` | Configurable memory/library embedding backend (`memory/factory.py`, `library/ingest_factory.py`) | Unmapped despite an existing configurable consumer. | `/embeddings`, float vectors; embedder/gateway tests. Default selection remains `text-embedding-3-large`. |
| `gpt-audio-1.5` (gateway `gpt-audio-1-5`) | No audio-chat user feature: neither conversational chat nor speech synthesis/transcription admits this category. | Unmapped and refused | Intentionally unsupported; no dead mapping, audio modalities or new feature added. Catalog/route refusal controls remain. |

MAI supports string-content `system`, `user` and `assistant` messages plus
optional positive-integer `max_tokens`; the native body carries
`model: "mai-thinking-1"` and **`stream: false`**. Tools, tool history,
multimodal content, sampling/effort controls, structured output and native SSE
are unsupported and rejected at the thin dispatch boundary. The projected
catalog advertises no MAI tools or sampling. A browser stream request uses
**buffered non-streaming adaptation**: exactly one gateway call, then one
complete text delta and done. It is not provider streaming qualification.
The actual model span records `gen_ai.request.stream=false`; request-local
response metadata records `x-ai4ia-gateway-delivery: buffered-nonstreaming`
when available after dispatch. SSE headers may already have been sent, so a
missing header does not prove native streaming.

FLUX uses the gateway's OpenAI-shaped `model`, `prompt`, `n`, `size` body,
not the retired BFL-native width/height/safety fields; translation and the fixed
safety posture belong to the gateway. Speech retains `input`, `voice`,
`response_format` and its configured audio timeout. Embeddings explicitly ask for
`encoding_format: "float"`; changing the configured embedding model/dimension
would require separate review of existing vectors/indexes and is not part of
this source change.

The shared **1 MiB request limit** and existing HTTPX timeout profiles remain:
chat 120 seconds, image 180 seconds, audio 120 seconds by default. These phase/read
timeouts are not a total wall-clock deadline; the gateway's published 240-second
backend timeout is per attempt, not an app SLA. No app retry, redirect following,
model substitution, physical deployment selection or legacy/direct fallback is
introduced. HTTP status plus `apim-request-id` still classifies gateway errors.

Remaining consumer-contract requirements are real-app qualification of these
shapes, application-owner acceptance and rollback evidence; native MAI streaming,
MAI tools/other shapes, audio-chat, exhausted-quota enforcement and complete
monetary accounting are not qualified. The gateway's live MAI price remains
unknown; preserve native usage and mismatched totals as unknown cost rather
than treating them as free.

After separate release approval, the minimal MAI qualification is **one bounded,
owner-authenticated AI4IA `/api/chat` call on a 0%-traffic preview** (browser
`stream=true`, text, `max_tokens=256`, tools and automatic memory denied).
Bind the exact image/head and preview to gateway correlation and native usage
plus central `MissingCostAccounting`/unpriced evidence, then obtain app-owner
acceptance and retain the prior producer receipt/rollback disposition. The
gateway workload receipt alone does not satisfy this. Separately approve one
real speech feature call and one image feature call per FLUX model. An
`embed-v-4-0` feature call is needed only if selecting that backend is approved
with compatible dimensions and data handling. `gpt-audio-1.5` first needs a
separately designed feature, not a qualification call against nonexistent UI.
Keep gateway issue
[`ian-t-adams/planetexpress-gateway#43`](https://github.com/ian-t-adams/planetexpress-gateway/issues/43)
open until its rollout, owner acceptance and rollback criteria are evidenced.

### Whisper transcription thin adapter (default off)

`AI4IA_APPS_GATEWAY_TRANSCRIPTION_ENABLED` (API-only `Settings`, default
`false`, not wired into IaC, azd or repository variables) admits a thin adapter
for the existing `POST /api/voice/transcriptions` feature (`routers/voice.py`).
It follows the gateway's **draft, disabled, unpublished and unqualified** audio
candidate at commit
[`b9c026d`](https://github.com/ian-t-adams/planetexpress-gateway/commit/b9c026d170052a737d6b71979b1b99242f1c6b52),
policy SHA-256
`6161feeafaad63017c997599f0ecb512d7f991e5a75b84852ef2d2ba8e3143b9`. That
policy currently returns an unconditional 503 before any other check.

Off is today's behavior, guaranteed in four places: the packaged
`apps_gateway.json` is unchanged and has no `whisper` binding; the binding is
injected only when the flag is on; the manifest loader refuses the transcription
path unless the flag allows it; and the generic provider-native route still
refuses transcription. Strict routing therefore keeps returning 400 for
`whisper`. On requires `AI4IA_APPS_GATEWAY_ENABLED=true`, and a manifest that
already declares `whisper` refuses startup.

| Contract item | Adapter behavior |
| --- | --- |
| Route | One POST to `{baseUrl}/deployments/whisper/audio/transcriptions` (canonical key `whisper`), no query string, existing UAMI bearer only. |
| Form | `response_format` (`json` or `text`), optional UTF-8 `language` of at most 8 characters, one `file` part. No `model` field: the model is fixed in the path. |
| File | `audio/*`, `video/webm` or `video/mp4`; nonempty and at most 25,000,000 bytes (the router's unchanged cap). The filename is reduced to printable ASCII without `"` or `\`, at most 255 characters. |
| Body | Built deterministically before token acquisition, with an explicit `Content-Length` equal to the body and no `Content-Encoding`. A body above 25,016,384 bytes including framing returns 413 before any dispatch. |
| Attempts | Exactly one attempt; no retry, redirect following, legacy/direct fallback or model substitution. Transport failure keeps the existing 502 semantics, and response handling (JSON object with `text`) is unchanged. |

The gateway owner states that transcription and TTS share AI4IA's existing
gateway speech limit of **60 requests per minute**, with no separate
transcription allowance. That is the gateway's source design, not evidence that
the limit is enforced at runtime. The app adds no throttling for it; gateway 429
responses keep their existing handling.

This is offline unit/integration evidence only. Activation needs, in order: the
gateway owner qualifies and publishes the `whisper` operation and removes the
503; a separately approved release sets the flag on a 0%-traffic preview; one
bounded, owner-authenticated `/api/voice/transcriptions` call is bound to
gateway correlation; and the application owner accepts it with a retained
rollback disposition. No flag change, release or live call is implied here.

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
`AI4IA_DEPLOYMENT_ENABLED=false` must remain unchanged.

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
`deploy.yml` and Bicep; postprovision defaults, model-capacity and other named helpers have gateway control
plane mutations. The Bicep guard does not authorize or retire them. Do not run
them to validate this PR. Before enabling releases, the coordinated gateway
review must assign/retire each writer and verify the existing-resource outputs.
The AI4IA toolbox/skill reconciler and its Foundry asset workflow stay app-owned,
with their independent admission controls unchanged. Manual producer/Foundry
gates are independent of the ordinary deployment flag; that flag alone is not
a production-wide freeze.
