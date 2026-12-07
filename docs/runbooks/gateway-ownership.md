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

**As built (December 7):** with `AI4IA_APPS_GATEWAY_ENABLED=true`, HTTP model
inference uses the gateway-owned apps SimpleL7Proxy route `/ai4ia/v1`. Only
the operations in `apps_gateway.json` are served; every other model surface
fails closed and is tracked in
[`apps-gateway-requirements.json`](../apps-gateway-requirements.json).
In apps mode, realtime/Voice Live, photo avatars, Code Interpreter, Claude and
image edits are disabled. The routes below describe source paths that are still
used by the retained C3 rollback revision and by non-inference exceptions such
as Official MCP and Content Understanding.

These are routes known from repository source, not claims of current live
readiness or deployed configuration. This transition does not change any route,
model list, flag, secret or app tool semantics.

| Surface | Source-known route | Infrastructure future owner / AI4IA responsibility |
| --- | --- | --- |
| HTTP/SSE chat, Responses, agents, embeddings | FastAPI -> SimpleL7Proxy -> APIM -> catalog Foundry deployment | Gateway owns proxy, APIM catalog/policies and model accounts/deployments; AI4IA adapts requests and enforces user policy. |
| OCR/document OCR, Decision, MAI chat/images, image generation/edits and REST speech/transcription | FastAPI -> SimpleL7Proxy -> exact catalog APIM provider operation -> Foundry | Gateway owns routing and provider resources; AI4IA keeps protocol adaptation, ownership, feature gates, storage and receipts. |
| Realtime preview/GA | FastAPI WebSocket relay -> separately scoped APIM WebSocket API -> Foundry | Gateway owns APIM APIs/subscriptions/backend accounts and deployment inventory; AI4IA owns relay admission and browser lifecycle. Preview/GA selection is unchanged. |
| Speech Voice Live, live photo avatars | FastAPI relay -> Speech Voice Live APIM WebSocket API -> AIServices home account | Gateway owns the API, subscriptions/named values and account model access; AI4IA owns avatar records, consent, video handling and relay rules. |
| Photo avatar REST | FastAPI -> proxy -> exact photo-avatar APIM API -> Foundry project | Gateway owns API/project/account; the bounded provider preview fetch and app Blob remain AI4IA-owned. |
| Code Interpreter files/stateful sandbox | FastAPI -> dedicated Code Interpreter APIM API -> Foundry | Gateway owns the API/key scope/model access; AI4IA owns sandbox authorization and no-replay handling. |
| Content Understanding | FastAPI -> AIServices Content Understanding data plane; postprovision config uses the primary account | Gateway owns account, default model bindings and model access; AI4IA owns custom analyzers, document processing and authorization. No new proxy exception is introduced. |
| Official MCP | FastAPI MCP client -> APIM MCP APIs declared in `mcpgateway.bicep` -> configured official upstream servers | AI4IA owns its MCP APIs, tool-specific backends, products, subscriptions, policies and product associations on the existing gateway-owned APIM parent; it also keeps the catalog, protocol, approval and SSRF checks. |
| Foundry toolbox and agent tools | Official MCP client -> AI4IA Foundry toolbox endpoint/project connection; manifests/skills reconciled by the toolbox provisioner | AI4IA owns agents, toolbox, tools, skills and data/tool connections on the existing gateway-owned account/project. These app children are not transferred by default; no tool content is removed. |
| BYO MCP and app Search | FastAPI -> approved user MCP endpoint or app Azure AI Search | App-owned; no gateway ownership inference from an external tool name or embedding dependency. Gateway owns only the embedding model endpoint. |
| Claude | FastAPI provider adapter -> proxy -> source APIM -> externally bound Claude account, or existing upstream APIM | Gateway owns both APIM routing and Claude target/account/inference role resources; mode/tenant binding, disabled transitions and app admission stay unchanged. |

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

The supplied first-slice readbacks identify `apim-pegw-eus2` and
`ca-pegw-eus2-s7p-candidate` in `rg-planetexpress-gateway-eastus2`, and the
`mf-aiforia-slurmfactory-eastus2-vypvgrncoed2o` account in
`rg-ai4ia-slurmfactory`, all in subscription
`e852113b-6cb5-441c-ac68-26cff884e479`. Those observations do not replace the
legacy name defaults or select the configured first-access endpoint. The
preserved APIM principal grant to that account is not transfer approval.

Operational writer retirement remains a **separate adoption blocker**:
`azure.yaml`/`deploy.yml` still contain proxy build/deploy operations;
postprovision defaults, model-capacity and other named helpers have gateway control
plane mutations. The Bicep guard does not authorize or retire them. Do not run
them to validate this PR. Before enabling releases, the coordinated gateway
review must assign/retire each writer and verify the existing-resource outputs.
The AI4IA toolbox/skill reconciler and its Foundry asset workflow stay app-owned,
with their independent admission controls unchanged. Manual producer/Foundry
gates are independent of the ordinary deployment flag; that flag alone is not
a production-wide freeze.
