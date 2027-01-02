# AGENTS.md

Machine-facing contributor guide for AI4IA. Keep it accurate when CI,
architecture, or governance invariants change. There is no
`.github/copilot-instructions.md` or `CLAUDE.md`; if one is added, make it a short
pointer here.

**Deploying** the app is a different job with different rules — see
[`docs/deploy-with-an-agent.md`](docs/deploy-with-an-agent.md).

## What this repo is

AI4IA is a governed, multi-model, multi-region agentic chat app on Azure Container
Apps. The browser uses the Next.js web app; FastAPI owns auth, sessions, tools,
memory, document/library access, usage, and model routing. Model traffic flows
only through the gateway-owned shared apps route (`AI4IA_APPS_GATEWAY_ENABLED`).
Azure OpenAI realtime, legacy Speech routes and Code Interpreter are not served
(refused under apps-lane strict mode). Speech Voice Live with or without an owned avatar and
photo avatar management are default off on the existing apps lane. Claude uses only the separately issued
nonstreaming apps Messages bridge, not the legacy Claude transports.

## Monorepo map

- `app/web` — Next.js/TypeScript UI for chat, agents, workflows, voice,
  documents/media, custom MCP server management, auth, and admin dashboards.
- `app/api` — Python FastAPI backend (`ai4ia_api`) for auth, chat, agent/tool
  execution, sessions, documents, memory, usage, metrics, and gateway calls.
- `infra` — Bicep plus azd parameters and catalogs, including the authoritative
  `infra/models.json` model catalog.
- `scripts` — catalog generators, validators, provisioning helpers, status
  snapshots, teardown/purge scripts, and azd hooks. `scripts/azure-cli.ps1` is a
  shared dot-sourced safety library, not a standalone entry point.
- `docs` and `site` — architecture, runbooks, user/operator docs, and the GitHub
  Pages portal.
- `foundry` — active/reference toolbox manifests and repository-owned skills.

## Non-negotiable rules

**Infrastructure ownership:** AI4IA's Bicep templates reference, but do not write,
gateway-owned APIM/Cognitive Services/proxy resources. The source-only boundary,
complete declaration inventory and adoption blockers are in
[`docs/runbooks/gateway-ownership.md`](docs/runbooks/gateway-ownership.md).
`python scripts/check-infra-ownership.py` and
`python -m unittest scripts.tests.test_infra_ownership` run in infra CI.
Existing references are not live handoff evidence; gateway adoption and separate
operational-writer retirement must precede release enablement.
AI4IA-owned MCP, agent/tool and data-connection children remain app-declared on
existing gateway parents; exact MCP child bindings allow one writer per child.

1. **Gateway-first model traffic.** Every model call goes through the
   gateway-owned shared apps route; FastAPI translates provider schemas but never
   turns that into direct provider egress. The app-local SimpleL7Proxy, its APIM
   `openai` model API and their generated policies are removed from source.
   Azure OpenAI realtime, legacy Speech routes and Code Interpreter are **not
   served (refused under apps-lane strict mode)**. The optional apps Speech
   transport is restricted to catalog-bound Voice Live and photo avatar management.
   The accepted non-model exceptions
   are direct non-model control/data planes
   such as WebIQ grounding, Azure Monitor, Key Vault,
   Blob, Cosmos, and Azure AI Search (Content Understanding is direct only off
   the apps lane). Startup refuses
   `AI4IA_APPS_GATEWAY_ENABLED=false` without a legacy model gateway URL, so a
   deleted path is never silently revived; flag-off is not a rollback.
   The shared-gateway v2 selector is API-only and default-off. Enabling it
   requires a resolved v2 manifest validated before provisioning and at API
   startup, including exact operation/deployment/alias/SKU allowlists and a
   caller client ID matching `AZURE_CLIENT_ID`. By default an opted-in deployment
   moves only the ordinary chat router's stateless chat-completions/Responses
   final dispatch (no tool loop ran). Every other caller stays legacy unless the
   API-only, startup-validated `AI4IA_SHARED_GATEWAY_SCOPES` names its scope:
   `tool_loop` (agent/workflow loops, streaming loops and the post-tool-loop
   plain answer), `summarization`, `memory_planner`, `document_processing`,
   `embeddings`, `images`, `document_ocr`, `decision`, `speech`,
   `image_edits` or `transcription`. The last six are nonstreaming
   provider-native paths (JSON requests, except multipart edits/transcription
   forwarded unparsed; speech returns the unchanged binary audio), accepted only on a 2.2.0
   lane manifest with a `deployment-name` key. They keep the legacy body and
   query and get no legacy glbl failover.
   Unknown scopes, or any scope with the selector off or pilot
   isolation on, refuse startup; each callsite names its scope in
   `shared_gateway_options_for`, and opted-in callers share exact catalog SKU
   binding. JSON embeddings additionally require an explicit nonstreaming
   `/embeddings` operation on both the manifest and model key; older manifests
   keep their legacy path. The isolated pilot stays chat-only with no scopes.
   Responses require `store=false` and no stateful fields. The factory base URL remains
   unchanged; no automatic fallback or app retry is permitted, and the gateway
   owns retries. Stateful/background Responses, realtime/Voice Live, Agent Service,
   CU/Search, multipart/binary media, Claude, video and other endpoints stay
   on their current paths.
   The apps lane can admit synchronous document OCR only through an explicitly
   issued per-model `/deployments/{deployment}/document/ocr` operation and
   manifest-owned canonical name in both path and body. The API-only
   `AI4IA_APPS_GATEWAY_DOCUMENT_OCR_LARGE_BODY_ENABLED` defaults unset and follows
   manifest OCR issuance on the apps lane (packaged OCR: 44,040,192 bytes inclusive).
   Explicit false retains the OCR 1 MiB cap; true raises only that scope.
   It neither issues a route nor authorizes activation; all other scopes remain
   at 1 MiB. The packaged manifest maps both issued Mistral OCR models; snapshot
   enablement remains an independent dispatch gate. It also maps
   `gpt-4o-mini-tts` to `/audio/speech` only: the body is exactly model, input,
   voice and optional response_format within the closed voice/format allowlists;
   every other field is refused before egress. `tts-hd` is retired and a saved
   tts-hd choice is served by gpt-4o-mini-tts.
   The offline Decision preview requires a strict apps `adminPending` binding,
   an exclusive `/deployments/{deployment}/systemone` operation, a matching
   snapshot grant, a verified admin and active authenticated group policy.
   Use only the issued name in path and body. The packaged manifest issues none.
   Activation still requires the resolved owner manifest, synthetic hub proof,
   reviewed canary plan and operator approval. Review capture and general user
   attribution remain unavailable; never reuse memory/tool consent, invent
   headers or add a speculative sink. See the configuration reference's
   shared-gateway canary boundary before changing it.
2. **Catalog-driven models.** Do not hardcode deployment names or model lists.
   `AI4IA_APPS_GATEWAY_ENABLED` is the single apps-lane selector; as built it
   defaults ON in IaC and the repository variable, and production serves on it.
   Its packaged `apps_gateway.json` binds catalog IDs to gateway-issued opaque
   names and exact JSON operations; it contains no provider targets or budgets.
   It selects strict thin routing for all chat/tool/agent/memory/library/image
   callers and denies unsupported model surfaces, including image edits. The
   browser SSE facade uses one nonstreaming model request and retains tool
   continuation/usage. Off is not a rollback (its proxy is removed); roll back
   by restaging a prior known-good producer receipt. Unmapped models and operations
   are open requirements in `docs/apps-gateway-requirements.json`: fail closed,
   never add a hidden direct path.
   Offline transcription uses only the apps manifest's exact
   `/deployments/{deployment}/audio/transcriptions` operation and the
   owner-published gateway snapshot delta. Unset
   `AI4IA_APPS_GATEWAY_TRANSCRIPTION_ENABLED` follows issuance; explicit false
   disables it with no fallback. The packaged manifest and snapshot issue
   `gpt-transcribe` in the US Data Zone as the preferred choice when eligible;
   Whisper remains selectable and a pre-dispatch fallback only while issued.
   Gateway-only placement metadata adds no desired deployment or capacity.
   Issuance is not app-origin qualification. Build bounded multipart with
   Content-Length, no model form field/query, and one attempt only. The apps-lane
   read timeout must be at least 240 seconds. Bounded reported audio seconds
   are evidence, not tokens, runtime cost or a billing cap.
   On the apps lane, Content Understanding uses only the packaged exact
   `contentUnderstandingPath` on the apps base with the lane identity/scope; the
   retained direct `AI4IA_CU_BASE_URL` and key are ignored, never a fallback.
   Issued operations are raw-body `:analyzeBinary`/`:analyzeBinaryInline`, the
   exact rewritten `analyzerResults` poll and analyzer GET. Submit once (502/504/
   timeout is outcome unknown), refuse foreign poll URLs before sending a token,
   and cap library uploads at 44,040,192 bytes inclusive (GR-6) before egress.
   Candidate-not-qualified until the one-attempt app-origin proof.
   The packaged `claudeMessages` capability is a separate exact model/placement
   allowlist. Only qualified placements are callable by default (Sonnet 5
   Global); the API's unqualified-placement opt-in remains off. A placement
   value of `"admin-pending"` (Sonnet 5.5, Opus 5.5 and Haiku 5.5 Global; Opus 5
   US Data Zone), like the manifest's exact-name `adminPending` GPT-6 list, is
   pending proof: visible and callable only for a verified app admin (the
   `/api/admin` check), enforced in the catalog's eligible options, discovery
   and gateway dispatch, and refused to anyone else exactly like an unknown
   model. Never flip it to qualified from source alone; promotion is a per-name
   data change in a later release with recorded evidence. Each is bound to
   exactly its placement with no fallback. Route only
   `POST /messages` on the apps base using the same managed identity, one
   explicit placement header and nonstreaming Anthropic JSON. Keep the 1 MiB
   framing/JSON bounds and 1,024-token default cap; do not retry an uncertain
   outcome. Logical choices carry no provider deployment, region, version or
   tariff. See the [apps gateway configuration](docs/configuration-reference.md).
   The default-off `AI4IA_SHARED_GATEWAY_STRICT` thin consumer exposes only
   manifest-issued chat/Responses/embedding models and forbids every legacy
   model route, including separately configured Azure OpenAI realtime, legacy
   Speech, Claude and Code Interpreter transports. Legacy credentials are ignored,
   not fallback authority; see the deployment runbook's strict-mode boundary.
   `infra/models.json` is the source of truth; generated runtime catalog data must
   match it. `runtimeEnabled` is a strict optional Boolean, default true: false
   retains the row's desired deployments, capacity and retirement inventory but
   leaves it with no eligible options, so listings, deployment resolution and
   capability availability exclude it. `get()` and `for_deployment()` retain
   historical metadata; a lookup is not runtime admission. New selections must
   use `available`, `eligible_options` or `resolve_deployment`, whose shared
   eligibility gate refuses disabled rows even without actor filtering.
   Generated HTTP, preview/GA realtime routes, default realtime selection and
   voice-provider projections all honor disablement.
   `provisioningEnabled` independently defaults true and gates desired deployment
   construction, not runtime or deletion. A staged default-off row needs both
   flags explicitly false. Source Bicep resource and verification projections
   eagerly validate both typed flags; Boolean short-circuiting must not admit a
   malformed peer flag. The separate default-off Claude target validates both
   flags too, while only provisioning controls its deployment selection.
   The source postprovision output retains legacy names
   and adds versioned identity/capacity evidence: only dual-disabled rows
   may be absent after complete inventory; retained rows still verify their
   account/ID, model format/name, SKU, capacity and state exactly.
   Model versions roll: per the owner's 2026-12-09 decision the gateway writes
   every deployment with `versionUpgradeOption=OnceNewDefaultVersionAvailable`
   and AI4IA issues no deployment PUT/PATCH. Catalog versions are creation
   baselines, so an upgraded version of the same format/name is current, never
   drift, and checks must not substitute another model family or name. The shared
   `scripts/_model_upgrade_policy.py` accepts only that policy as the target;
   observed `OnceCurrentVersionExpired`/null is legacy drift, and `NoAutoUpgrade`
   or any other value is refused. Exact-version exceptions stay deliberate: the
   model-router routing subset, external fleet rows below and production pools'
   operator-reviewed version lists.
   `scripts/external-model-deployments.json` is a separate, exact-identity
   declaration for fleet-owned deployments only. The postprovision hard gate
   requires the full account ARM ID, literal
   deployment name, model format/name/version and SKU to match; wildcard,
   prefix and extra-field declarations refuse. Matching rows are informational
   only, never Bicep/catalog inventory or AI4IA allocation. Undeclared, missing
   or mismatched rows still fail; do not add retired Sora or restore video
   generation through this list.
   Every declared account in the exact current subscription/resource-group scope
   must be completely inventoried, even when catalog target selection omits it.
   Unknown optional production capacity stays null and refuses a present row,
   never baseline/zero/free quota. Production preflight requires terminal
   inventory before optional absence and keeps provisioning-disabled retained
   allocation at its verified actual capacity, with exact scoped identity,
   reviewed bounds, outside allocation and reserves. All profiles also refuse
   present provisioning-disabled capacity that cannot match exact selected
   postprovision evidence; accounting is not a capacity reconciliation.
   Baseline preflight omits only proven dual-disabled
   absence. Recommendations
   hold such pools without a proposed budget. Evidence preserves optional
   absence separately from unknown inventory and unknown usage, retaining actual
   allocation and outside usage. See the configuration reference before adding
   candidates; this source contract does not enable video routes or activation.
   Never interpret runtime disablement as physical deletion or free quota. Every
   seam offering a capability backed by such a model shares one availability
   predicate and still re-checks at execution.
   Parameter profiles are catalog-owned too: `maxTokensParameter` selects the
   Chat Completions output-limit spelling; `defaultMaxOutputTokens` can leave
   input room below a shared context/output ceiling without falsifying that
   ceiling. `samplingRequiresNoReasoning` admits Temperature/Top P only with an
   explicit supported `none` effort, never an assumed provider default. Keep
   generated/development catalogs, gateway adaptation and browser controls aligned.
3. **Server-authoritative feature gates.** The web app may hide UI, but the API
   and startup validation must enforce feature posture. Never gate only in React.
4. **Cosmos is canonical.** Sessions, messages, usage, user agents/workflows, MCP
   server records, document manifests, and memory text/vectors are canonical and
   scoped per user. Document chunks, search indexes, and parsed artifacts must be
   rebuildable. Enabled document libraries outside `local` require configured
   Search and a catalog-resolved embedding deployment; only local may use
   in-memory chunks. A transient Search failure is unavailable/partial, never a
   successful empty search or an automatic store/tenancy switch. Keep healthy
   canonical source reads and unrelated chat available.
   Opt-in protocol-v1 conversation deletion retains minimal owner tombstones and
   closed sentinels in both child partitions. Every child mutation must CAS the
   active sentinel in the same Cosmos batch; a parent read is not a write fence.
   Copy each operation's options for every batch attempt: the Cosmos SDK consumes
   conditional options during serialization, so reusing them drops child CAS.
   Never expire unresolved Blob upload intents or infer completion from an empty
   scan. New deletion work is default-off and owner-initiated: an owner's Delete
   runs at most six bounded passes for that conversation in that page, never an
   automatic sweep or a resumption after reload. An unmarked pre-rollout record
   takes its owner's 204 best-effort delete, never enrollment; any marker fails
   closed and v1 never falls back. Existing-record enrollment and rollout need
   separate approval. See
   `docs/runbooks/conversation-deletion.md` before changing this contract.
5. **Tools re-check at execution time.** Tool execution must re-validate scopes,
   approvals, target hosts, and SSRF/public-HTTPS rules when a call runs, not only
   when a tool/server is registered. User opt-in auto-approval is a bounded
   session/run consent, not `ApprovalPolicy.off`: re-read its validity and tool
   contract scope before dispatch, and never grant new tools or permissions.
   Include automatically injected registry tools such as `load_skill` and their
   meaningful resource metadata in those snapshots.
   Interactive exact-call approval resumes the private original-turn checkpoint,
   never a preview or a model-generated retry. Preserve the active-turn/original
   user-message/assistant-snapshot CAS across new messages, cancellation and
   cleanup, including legacy conversations without deletion-v1 enrollment.
   Connection credentials remain in existing secret resolvers; private execution
   arguments are distinct from redacted display/audit projections. Preserve size
   bounds, original request denials, one-use operation grants and unknown-outcome
   refusal. Expiry limits authority, not guaranteed physical erasure; no sweeper
   or workflow activation is implied. See the architecture's approval contract.
   `ChatRequest.allowTools=false` and `allowAutomaticMemory=false` are
   request-only denials, not grants or durable preference edits. Keep their
   nested-AND context alive through SSE, tool dispatch and automatic memory IO.
   The owner-scoped session `toolsEnabled` Boolean defaults true for legacy rows
   and intersects that request scope for HTTP/SSE chat only. Off retains selections
   and does not edit memory preferences, consent or Voice Live configuration.
   Re-read the session switch and server-owned `toolsRevision` before dispatch.
   Every explicit switch update rotates that revision atomically with the value;
   retain it in durable serialization and continuation bindings so off/on cannot
   resurrect a held operation. Default legacy bindings remain compatible.
   The optional `requireFreshSession` path consumes an API-hidden v1 session
   claim with the existing owner/ETag CAS before constructing its empty-context
   prompt. Preserve `freshTurnClaimed` in durable serialization and every
   patch/clear path; never reset it after errors or lost acknowledgements.
   This is one-shot model admission, not a child-write or deletion fence.
   The factory's canary dispatch guard additionally binds owner, claimed
   generation, actual adapted sentinel-only payload and one dispatch; only
   actor policy can require that guard, and the guard grants no authority.
   The distinct default-absent realtime setup actor is selected only by
   authenticated policy. Its one-open scope guards the shared relay writer and
   receiver, allows one exact setup frame and ordered acknowledgements, and
   refuses audio, response creation, tools and every other metered surface.
   Keep its processing deadline across connection establishment and relay;
   source/accounting/close cleanup must not become a new model permission.
6. **No secret sprawl.** Do not log credentials, commit secrets, or put user MCP
   secrets in Cosmos; durable MCP secrets belong in Key Vault outside local.
7. **Receipts show execution, never hidden reasoning.** Persist bounded,
   credential-redacted prompts/context, source versions, offered/invoked tools,
   arguments/results, approvals, safety coverage and correlation metadata. Never
   label observable traces as chain-of-thought or invent model-internal decisions.
   Auto-approved calls keep the same activity and receipt evidence, including
   their approval provenance; skipping a prompt never means skipping a trace.
   Cancellation/checkpoint CAS writes must bind the caller's message snapshot,
   not just a status/lease shared by successive checkpoints.
   Capture model parameters from the adapted gateway request, not UI/session
   drafts; child runs own their parameter evidence. Snapshot token rates/version
   before the provider await through the shared pricing helper. Missing usage or
   prices remain unknown, and receipt reads never reprice history. New evidence
   must still fit the 32 KiB receipt budget under escaped durable serialization.
   A reported total inconsistent with input plus output is cost-unknown, not
   inferred reasoning or cached usage. Preserve native counts and the mismatch
   through aggregation/continuation, even when opposite differences cancel.
   Per-call receipt and ledger pricing share this guard; historical estimates
   and missing per-call evidence are never rewritten on read.
   Native Chat/Responses usage evidence retains only allowlisted, safe integer
   fields under their original API paths. Categories may overlap; reported
   reasoning or cost fields never normalize tokens or establish Azure charges.
   Invalid values keep fixed field markers, not payloads; absence is not zero.
   Preserve bounded per-call snapshots and their cap through checkpoints and
   ledger delivery, never sum categories or accumulate streaming snapshots.
   Price-document versions must survive the actual receipt identifier/redaction
   path unchanged. Keep them compact and public; never weaken credential
   redaction to preserve an overlong, token-shaped version identifier.
   Tool-description snapshots use the existing bounded redacted payload
   size/digest contract. Compact descriptions before shedding operational
   payloads under the unchanged escaped 32 KiB total. Historical description
   completeness is unknown; never backfill it from today's tool definition.
   Per-call response-model identity comes only from native response metadata
   matched to the requested deployment's catalog identity or its exact router
   subset. Preserve missing, unrecognized, conflicting and historical states;
   neither the route, reply text nor token price identifies a selected model.
   Keep source routing metadata in generated/dev catalogs. Each tool-loop call
   owns its report, the final-call summary must not select an earlier retained
   call, and reporting never grants execution or reprices saved estimates.
8. **Hard admission is a separate, default-off source contract.** Do not turn
   soft ledger checks into a distributed quota or bootstrap an admissible empty
   hard balance for an existing owner. Metered egress goes through the shared owner
   admission seam; unknown/unpriced capped paths refuse. `dispatched` and
   `unknown`-phase reservations are never pruned and never expire. Reject incomplete persisted
   accounting before construction defaults and require a blocked owner when
   retained known charges exceed their frozen token/dollar bounds. Preserve that
   block through pruning without preventing accepted-work accounting, and
   reserve serialization space for all outstanding dispatch/settlement transitions.
   Outside the explicitly seeded local fake, the Cosmos store exists only after
   the exactly selected `hard_quota_rollout_v1` record (usage container control
   partition, id `AI4IA_HARD_QUOTA_ROLLOUT_ID`) and the single-write Session/no-TTL
   layout validate at startup; failures refuse startup, never fall back. That
   request-count scope refuses token/USD caps and bounds (global default token/USD
   caps refuse startup), and treats any capped window reaching before
   `max(document validAfter, coverageStart)` as consumed, which is why a bootstrapped
   document is not an admissible empty balance. Soft rows are never imported as
   counts. Only that scope settles a terminal request-only record at its full frozen
   bound, preserving its outcome; that record then ages with its window. The
   digest-approved operator `resolve` path charges a `dispatched` hold's full bound
   from the resolution time. Owner documents come only from the create-only,
   digest-approved operator `bootstrap`; absent documents refuse. Group-policy
   `spend` and execution-actor `restrictions.spend` limits stay soft policy
   restrictions under the scope; never present them as hard caps. The app never
   authors the rollout record, and a non-enforcing writer after `coverageStart`
   ends the rollout. Neither an acknowledgement flag nor a local fake proves a Cosmos
   cutover or bill cap; see `docs/hard-quota-admission.md` before changing activation.
   `gateway.attempts` is a default-absent, reduction-only one-attempt source
   contract, not activation authority. Only an exact, fresh server-verified
   gateway capability may prepare a request-bound envelope before admission.
   Keep the shipping verifier absent; no header or operator Boolean proves the
   deployed proxy/APIM/ingress transport. Ordinary retries stay unchanged.
   `AI4IA_GATEWAY_ATTEMPTS_V1_STAGED` is a separate default-off infrastructure
   gate, not capability issuance. The isolated `ai4ia-attempts-v1` API has only
   three exact POST operations, mandatory route/HMAC membership, no inherited
   `base` policies and a distinct API-only proxy key. Keep the exact non-stripping
   Host prefix; absent membership or a missing bounded host must never select
   catch-all/legacy work. V1 Claude is unsupported even on a generic chat path.
   Capability readback binds the API revision, operation inventory, key scope and
   transition-fenced evidence epoch; raw hashes and TTL alone prove none of them.
   New physical nonce reuse is not globally deduplicated; workflow owner CAS is
   a distinct operation fence.

## CI build / test / lint commands

These are the commands GitHub Actions runs. Keep local checks aligned.

### Web (`app/web`), Node 22

```powershell
npm ci
npm run lint --if-present
npm test
npm run build --if-present
```

Package scripts resolve to `eslint .`, `vitest run`, and `next build`. Local dev
uses `npm run dev`.

`nativeLockCoverage.test.ts` derives the native SWC packages from the locked
Next.js declarations and requires a matching lock record for every platform,
including platforms absent from the CI runner. A missing optional binary can
otherwise pass Linux CI while leaving Windows without its locked native package.
The guard checks recorded version, public artifact reference and integrity
metadata; it does not prove registry availability or native execution. Repair a
missing record through the package manager with verified metadata, never a
guessed integrity hash or a WASM fallback presented as native validation.

`npm ci` prints benign `ERESOLVE overriding peer dependency` warnings for
`eslint-config-next`'s bundled plugins, whose published peer ranges still cap at
`eslint@^9`. Install exits 0 and everything dedupes to the single installed
`eslint`. Do not downgrade eslint or add overrides to silence it.

### Running the web tests behind a corporate npm mirror

Use the [local mirror procedure](CONTRIBUTING.md#corporate-npm-mirrors) when
the mirror lacks locked versions and public npm is unreachable. Scratch-resolved
dependencies are not lockfile-exact; CI remains authoritative for reproducibility.
Keep Node 22, preserve the committed lockfile and TLS verification, and do not
"fix" tests for a workstation engine mismatch. Turbopack cannot build through a
junction outside the project tree, and a passing type check is not a production
build. The contributor guide covers both limitations and the local commands.

### API (`app/api`), Python 3.12

```powershell
python -m pip install --upgrade pip
pip install -e ".[dev,foundry]"
```

Catalog drift checks run from the repo root:

```powershell
python scripts/gen-model-catalog.py --check
python scripts/gen-mcp-catalog.py --check
python scripts/gen-voice-provider-catalog.py --check
```

Then, in `app/api`:

```powershell
uv lock --check
ruff check .
pyright
pytest -q
```

Plus the Cosmos migration script tests from the repo root:

```powershell
pytest -q scripts/tests/test_memory_cosmos_migration.py
```

The API job also runs the selected-cohort deletion assessment controls using the
existing Azure SDK/dev dependencies:

```powershell
python -m pytest -q scripts/tests/test_conversation_deletion_assessment.py
ruff check --config app/api/pyproject.toml scripts/_deletion_assessment.py scripts/_deletion_assessment_sdk.py scripts/assess-conversation-deletion.py scripts/tests/test_conversation_deletion_assessment.py
pyright --pythonversion 3.12 --level error scripts/_deletion_assessment.py scripts/_deletion_assessment_sdk.py scripts/assess-conversation-deletion.py
```

Only the operator-invoked `collect` subcommand may construct its bounded SDK
worker. Rehearsal/help/report checks stay offline. Preserve explicit owner/session
cohorts, scalar query projections, exact endpoints/partitions, and the no-mutation
transport. Complete inventory is not writer-drain, enrollment approval or absence
proof; unresolved uploads never become clear through age or an empty scan. See
`docs/runbooks/conversation-deletion.md` before changing this source contract.

The same API job runs the development-only behavioral evaluation program from
the repo root, using the already-installed API dev dependencies:

```powershell
python -m scripts.evaluations run --output <new-local-report.json>
ruff check --config app/api/pyproject.toml scripts/evaluations scripts/tests/test_behavioral_evaluations.py
pyright --project scripts/evaluations
python -m pytest -q scripts/tests/test_behavioral_evaluations.py
```

The apps gateway release lane is a separate manual-main API-only steady-state
operation: `apps-preview`, `apps-rollout`, `apps-rollback` or `apps-retire`,
gated by `AI4IA_APPS_GATEWAY_STAGE_ENABLED` and requiring
`AI4IA_APPS_GATEWAY_ENABLED=true`. Preview/rollout consume the existing signed
`private-image` producer receipt through the unchanged cryptographic verifier;
rollback/retire take no receipt. Rollout derives a new `gwon-` revision from the
single unlabeled 100% `gwon-` template, drops the explicit `LEGACY_ENV` rows,
refuses a remaining legacy `secretRef`, and moves traffic only after health.
Rollback swaps 100% to the single other active healthy `gwon-` revision (re-run
rolls forward for ordinary releases). With several eligible, it swaps only to the
exact one named in `apps_rollback_revision`: traffic only, refused if the active
inventory moves. Retire deactivates every other active gw/gwon/c2/c3 revision.
Flag-off is not a rollback: startup refuses it. After retire, roll back by
reverting main, producing a new image and running `apps-rollout`; a prior digest
cannot be reused once API inputs change. The exact production gateway peering is
admitted read-only; other peers refuse.
`apps-stage` (receipt plus owner OID, retired lane, background workers off)
creates the revision at 0% with one weight-0 `proof` label and records a
stage-time baseline digest. It never shifts traffic, and every other operation
refuses while that label exists. The explicit `apps-promote` names the exact
staged revision, image and baseline; `apps-discard` restores that baseline and
deactivates the proof. Revision/label hosts admit only health checks, session
creation and chat for the stage-injected `AI4IA_PROOF_OWNER_OID`
(`proof_host.py`). The label FQDN is public ingress, unreachable through the web
proxy or browser CORS; see the runbook's staged-proof reachability note.
The raw ACA GET currently has no ETag, so identical fresh snapshots and exclusive
dispatch receipts bind writes without claiming a distributed ARM CAS.
Never replay an uncertain write.
`scripts.tests.test_apps_gateway_release` runs in quality with offline ARM state
and paired rollout/rollback/retire refusal controls.

`media_profile=video-qualification-v1` is an explicit, preview-bound API
exception to image-only rollout. It requires separate masked approval, exact
main and signed receipt, the full issued package and one retired lane. It
adds only five API rows. Never inherit or roll forward into a pilot or retire
its rollback. See [signed video qualification](docs/runbooks/deployment.md#signed-video-qualification).
The scoped model and videoModels grants intersect existing policy only for
that admin pilot. Both require the same verified role, group or explicit
release-bound Entra tenant/OID selector. `subject` belongs only to the signed
video window, never to group policy or an implicit admin grant. The masked
approval must include a unique operator-issued `authorizationId`. Its digest
scopes the v2 window marker, gates and paid slots, independent of receipts
and deployments. Never fall back to, reset or migrate spent control data.
A single create-only window, at most five serial default-only
paper-boat attempts and playback/usage-bound operator acceptance do not grant
ordinary generation, change gateway quotas or authorize another attempt.
Keep qualification free of user and item headers. The pinned five-entry
grant leaves generation off and the provider-free CLI refused before any
claim or egress. Never expose provider URLs or media credentials.

`media_profile=video-member-v1` is the separate ordinary-member exception
([signed member video profile](docs/runbooks/deployment.md#signed-member-video-profile)).
It reads no approval secret (admission refuses one) and adds exactly
`MEMBER_ROWS` to an unchanged serving env: paid mode, the five priced IDs,
`AI4IA_APPS_VIDEO_MEMBER_ACCESS=true` and the three video attribution
features. It requires a video-isolated serving template needing no cleanup,
no `models`, `videoModels` or `zones` policy domain, the home tenant allowed,
chat-pilot isolation off, current prices and any serving avatar profile to
re-project exactly. Members send only a prompt for one of the five fixed
default bodies (no option or override), never use the release ledger, and the
app keeps no spend counter; the gateway owns rate. Ordinary rollouts and retirement carry
member rows only as an exact re-projection (prices included); rollback may
keep identical member rows or remove them, never enable or change them.
Do not retire while the member-off revision must remain the rollback.

The separate [signed avatar profiles](docs/runbooks/deployment.md#signed-avatar-profiles)
use the same reviewed API binding with an existing exact role or group, or the
default-absent avatars-only `admins` selector, which names `AI4IA_ADMIN_SUBJECTS`
(never an identity) and matches only those existing verified admin subjects
in the home tenant through `designated_admin_subject`, never admin emails or
the `admin` role. It creates no grant or directory object.
`avatar-use-v1` permits owner reads and live use only; `avatar-text-v1` also
requires separately approved preview copying and text creation. Neither
permits provider deletion. Preserve unrelated domains. Ordinary rollouts and
retirement accept a serving profile only while its rows equal an exact
re-projection under current checks and the configured web domain; rollback may
keep identical avatar settings or turn them off, never enable or change them.
Retirement commits the profile, so later disabling needs a reviewed change.
Never project either with a video window: an avatar candidate refuses any
`AI4IA_APPS_VIDEO_*`, `AI4IA_APPS_MEDIA_*` or `AI4IA_APPS_GATEWAY_CONFIG_PATH`
row and pins the live model to `gpt-realtime`. The sole pairing is a video
window over an already-serving `avatar-text-v1` `admins` 60-second profile:
only Turbo is eligible, once. Acceptance never opens a second gate.
`video_avatar` keeps its rows unchanged only while the serving env needs no
cleanup and still re-projects exactly. Other or markerless avatar rows refuse,
as does any video candidate carrying an `AI4IA_APPS_AVATAR_*`,
`AI4IA_APPS_SPEECH_*` or `AI4IA_SPEECH_APPS_*` name outside `AVATAR_ROWS`.

The separate `AI4IA_WEB_RELEASE_ENABLED` job admits only manual main
`web-preview`, `web-rollout`, `web-rollback` and `web-retire` at the exact
`image_source_sha`, private phase and `provision=false`. Preview/rollout
reverify both signed `private-pair` subjects and original SPDX fingerprints
but use only web. Ordinarily copy the serving template with image and suffix only.
The bound `avatar-web-v1` exception adds only the verified app API relay
origin and requires the API's avatar-only signal. For either path,
preserve raw configuration and pin traffic through candidate health, then
check the configured public domain. Rollback names the sole other active
revision; retire never touches serving. Keep an exclusive receipt before
each write. Require terminal inventory including inactive history within 16
pages and fewer than 256 received rows for web only (API stays below 128).
See the [web release runbook](docs/runbooks/deployment.md#signed-web-release)
and offline `scripts.tests.test_web_release`.

`scripts/evaluations` drives real API, provider-adapter, orchestration, ownership,
approval and receipt seams with committed synthetic fixtures, not live models.
Every declared case stays in the report denominator, including worker failures,
timeouts and unscored results. CI retains only the content-free report for seven
days; it never uploads prompts, replies, tool payloads, grants or identities.
Dataset/config/prompt/model/provider-fixture/evaluator versions must be compatible
before comparison. Do not add production-trace input, a paid judge, live calls or
a schedule under this offline gate. See
[`docs/behavioral-evaluations.md`](docs/behavioral-evaluations.md) for commands,
version rules, limits and the remaining approval boundaries.

The dormant live authored-task client, dataset and scheduled workflow are retired.
The offline evaluator and its isolation remain unchanged. Keep the API's distinct
monitor/evaluation/realtime actor restrictions, one-shot dispatch guards and
owner cleanup controls: removing a client never makes a configured identity an
ordinary caller. `test_policy_execution_profiles.py` exercises these boundaries
without importing a live client.

Content-free GenAI model spans reuse `logging_setup`'s exporter gate and observe
post-admission adapted requests/native responses, including streamed Responses
and Claude. Keep the pinned development-semantic contract and its fixed
`gen_ai.system` exporter-compatibility alias across telemetry dependency upgrades.
No payload, URL, identity, exception message or provider-internal reasoning belongs
on these spans. Only fixed governance decisions may be emitted as events under the
default-off gateway tracing flag. Cumulative usage is recorded once per logical model call,
not added across chunks or copied onto parent spans. The SDK/exporter capture
controls and existing offline no-export controls must stay non-vacuous.
The request-local `TraceSummarySource` projection is independent of export sampling.
Keep `gwtrace.summary/v1` bounded and content-free; save it only inside existing
owner records, never in a new store. Extend its wire shape additively and do not
enable gateway identity headers or raw gateway response enrichment in tracing.
The separate default-empty `AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES` is for
gateway-approved, owner-bound media operations only. Generate correlation at
dispatch, never from browser headers or for probes. Never put app item links,
user labels, provider IDs or content on spans.

Request spans instrument the actual `create_app` instance through the public
FastAPI instrumentor, not the distro's replacement of a prebound constructor.
Keep the per-app connection/exporter gate and exactly-once instrumentation. The
request tracer facade delegates to the same SDK provider/sampler/exporter while
projecting route-template/status metadata before recording; no raw path/query,
credentials, identities, exception payloads or caller-written metadata may reach
it or GenAI children. Do not register a second provider, increase sampling or
enable raw request metrics to make coverage appear healthy. The shipping
1.8.11/b58/1.45.1/0.66b1 integration controls use the actual app and SDK, not only a
constructor-order mock; imported SDK source must match its wheel RECORD hashes.
Disable distro HTTPX and HTTPX2 auto-instrumentation as well as FastAPI: the app
retains its manual HTTPX owner without adding another client family. Real
entrypoint and transport controls prove ownership and model-call suppression.
Offline SDK controls also disable its control-plane worker and deny requests
transport; an in-memory exporter alone does not prevent that worker's egress.
See `docs/runbooks/telemetry.md` for the bounded post-deployment observation
and the distinction between missing coverage and proven exporter failure.

**Any edit to `app/api/pyproject.toml` must be followed by `uv lock` in the same
commit.** `uv.lock` records the declared specifier alongside resolved versions, so
even a change that moves no package desyncs it and fails the `uv lock --check`
gate. The Dockerfile now consumes that lock; CI's dev/foundry environment still
uses `pip install -e ".[dev,foundry]"`. This is also why
`.github/dependabot.yml` uses `package-ecosystem: uv` rather than `pip` for
`/app/api`: the pip ecosystem edits `pyproject.toml` and cannot see `uv.lock`.
`scripts/tests/test_dependabot_config.py` fails if that pairing regresses.

**Run `uv lock` against public PyPI.** Behind a corporate package mirror, `uv lock`
silently rewrites every artifact URL in the lockfile to the internal proxy. Those
URLs break the frozen Docker install for other contributors and CI, and leak
internal feed identifiers into a public repo. Re-run with
`UV_DEFAULT_INDEX=https://pypi.org/simple` and
`uv lock --default-index https://pypi.org/simple`, or off the proxied network.
The deprecated `UV_INDEX_URL` / `--index-url` does not override a configured
`UV_DEFAULT_INDEX`; the command can succeed while still rewriting every URL.
`scripts/tests/test_lockfile_provenance.py` fails on a single non-PyPI URL and
refuses to pass vacuously on a truncated lock.

The same guard checks every non-root npm package record for an HTTPS public
`registry.npmjs.org` artifact and valid SHA-512 integrity. Repair mirrored npm
metadata through the package manager using verified public tarballs; preserve
locked versions, platform constraints and the complete native SWC inventory.
Plain `npm install --package-lock-only` can leave existing mirror URLs untouched
and normalize unrelated platform fields. Do not accept that as provenance repair
or hand-invent artifact hashes.

**On that same network, `uv lock --check` also fails on a pristine checkout**, and
its hint tells you to do the harmful thing. `--check` re-resolves against *your*
configured index, so a mirror-resolved result never matches a PyPI-resolved lock.
CI is the authority: it runs the same command from PyPI. Before "fixing" a local
failure, confirm CI actually fails and that you changed `pyproject.toml` at all.

**A third-party module imported inside a function body still has to be declared in
`pyproject.toml`.** The API imports heavy/optional SDKs lazily on purpose, and
neither `pyright` nor `pytest` notices when such a dependency goes missing — the
break first appears as a production `ImportError`.
`app/api/tests/test_lazy_imports_are_declared.py` re-derives the lazy imports from
source on every run. `docker-build` also runs that file with plain Python against
the installed package in the runtime-only image, so a dependency hidden in a dev
or Foundry extra cannot satisfy the shipping-image check.

### Frozen API runtime dependencies

`app/api/Dockerfile` installs the same exact `UV_VERSION` as the `api` job in
`app-ci.yml`; `test_dependabot_config.py` gates that coupling. Keep both pins in
step. The build copies `pyproject.toml` and `uv.lock` explicitly, runs
`uv lock --check --offline`, then uses
`uv sync --frozen --no-dev --no-default-groups` without optional extras.
**`--frozen` alone does not check freshness.** Do not remove the offline check or
add a fallback that regenerates the lock or installs project ranges. A missing
lock fails `COPY`; a stale lock fails before dependency installation.

The first sync omits the project for layer caching; after copying `src`, the
second installs the project non-editably. Only `/opt/venv` crosses into the final
stage. uv, build caches, source inputs, and local virtual environments do not.
The installed files remain root-owned while the unchanged UID `10001` runs the
API. The build uses the base image's Python with downloads disabled and public
PyPI, not workstation uv configuration. Shared dependencies such as `anyio` and
`azure-identity` remain installed because runtime also needs them.

`app-ci` runs the native, offline lock guard and dependency-selection controls
with its pinned uv and Python 3.12:

```powershell
# From the repository root, with app-ci.yml's UV_VERSION installed:
python -m unittest scripts.tests.test_api_runtime_dependencies
```

This freezes runtime distribution versions, not isolated Hatchling build tooling
or byte-for-byte image output. Release SBOMs/signing and exact-subject verification
are separate gates described below; base-index drift remains read-only.

### Base image pins

`app/web/Dockerfile` and `app/api/Dockerfile` pin their bases as
`FROM node:22-alpine@sha256:...` / `FROM python:3.12-alpine@sha256:...` — the tag for
humans and Dependabot, the digest for enforcement. Without the digest, a PR build
and a later `azd deploy` can resolve the same tag to different images with no diff
anywhere. The MAJOR(.MINOR) must track the CI version deliberately;
`scripts/tests/test_base_image_pins.py` enforces that against `app-ci.yml` and
fails if a pin is dropped or the multi-stage web file's stages desync.
Toolchain versions come from the shipping `web` and `api` jobs, not diagnostic
setup steps. Missing or conflicting primary declarations fail; version precision
is not reduced to make an image tag match.

Refresh with:

```powershell
docker buildx imagetools inspect node:22-alpine --format '{{json .Manifest.Digest}}'
```

That prints the **manifest list / OCI image index** digest, which is the only
correct value. Two ways to grab a platform-specific digest by accident, neither
catchable by CI (which runs on amd64): `docker inspect` on a locally pulled image
returns the amd64 digest because the daemon holds only its own platform's
manifest; and the `Manifests:` block printed by bare `imagetools inspect` lists one
entry per platform. Either makes the image unbuildable on every other
architecture, failing with a platform mismatch that never mentions the pin.

Do not assume Dependabot refreshes the digest — it can suppress a digest-only
update of an unchanged floating tag. Treat it as a manual audit step.

`python scripts/check-base-image-drift.py --format json` observes the current
public Docker Hub/MCR tag indexes without editing a pin or pulling image layers.
Source discovery is shared with `test_base_image_pins.py`; repeated stages are
deduplicated with their file/line evidence retained. It checks raw-body SHA-256
against any registry digest header and rejects platform manifests, contradictory
metadata and incomplete multi-platform coverage. Exit 0 means all pins match,
1 means observed drift, and 2 means coverage is unknown (even if other rows drift).
Each observation runs in a 30-second bounded child process; no Docker/Azure
credentials, new workflow, schedule or registry writes are involved. A drift
report is not approval to refresh a base or deploy.

### Docker image builds

`docker-build` builds (never pushes) the `app/web` and `app/api`
images on every PR, so a broken base reference, bad digest pin, or install failure fails
CI instead of surfacing at deploy. It is separate from `quality`'s `hadolint` job,
which only lints Dockerfile syntax:

```powershell
docker buildx build --file app/web/Dockerfile --load app/web
docker buildx build --file app\api\Dockerfile --tag ai4ia-api:local --load app\api
docker run --rm ai4ia-api:local python -c "import ai4ia_api.main"
Get-Content -Raw app\api\tests\test_lazy_imports_are_declared.py | docker run --rm --interactive ai4ia-api:local python -
```

No proxy image is built: the vendored proxy source has been removed. The job retains SPDX SBOMs and unsigned build metadata. These load-only PR artifacts are
never signed or substituted for the production images built by `deploy.yml`.

The `dockerignore-context` job builds throwaway probe images from each
`.dockerignore` plus synthetic root- and nested-depth dotenv files, proving
secrets are excluded recursively while committed `.env.example` files survive.
Docker's `.dockerignore` matching is **not** recursive by default — a pattern needs
an explicit `**/` prefix. All three files use `**/.env*` / `!**/.env.example` for
that reason:

```powershell
python -m unittest scripts.tests.test_dockerignore_context
```

### Deploying by digest, not by rebuild

`deploy.yml` does not let `azd deploy` build the images. It builds each service
once, pushes to the azd-managed ACR, reads back the digest the registry assigned,
then runs one
`azd deploy <service> --from-package <loginserver>/ai4ia/<service>-<env>@sha256:<digest>`
per service. Digests are written to the job summary, so a running revision traces
back to a commit.

Four properties this depends on, read from the azd source rather than assumed:

- With `--from-package` set, azd injects the supplied artifact and never calls its
  packager, so no `docker build` runs.
- The containerapp target skips ACR login/tag/push and forwards the original
  string whenever the reference parses and carries a registry.
- azd has no first-class digest concept; for `<host>.azurecr.io/repo@sha256:<hex>`
  it sets `Registry` from the leading dot-bearing segment. **A registry-less
  reference silently falls back to azd building and pushing it**, which is why the
  workflow asserts the login server contains a dot.
- `--from-package` is rejected with `--all`, so the deploy is one invocation per service (web, api). A
  service added to `azure.yaml` but not `deploy.yml` would silently stop being
  deployed; `scripts/tests/test_immutable_image_promotion.py` fails on that.

Repository names match azd's own `DefaultImageName` (`<project>/<service>-<env>`,
lowercased) so a local `azd deploy` and CI use the same ACR repositories.

Both the image push step and the custom-domain preflight derive the resource group
in bash as `rg-${AI4IA_WORKLOAD:-ai4ia}-${AZURE_ENV_NAME}`. Neither can ask Bicep,
so `test_immutable_image_promotion.py` *derives* the expected string from
`infra/main.bicep` and `infra/main.parameters.json` and asserts every shell copy
matches. Getting this wrong sends every `az` lookup to a nonexistent resource group
— and the preflight then reads a missing app as "nothing bound", failing silently.

`deploy.yml` passes `--expect-image <service>=<reference>` to
`post-deploy-verify.py verify`, asserting the app runs exactly the digest this run
pushed. A digest is content-addressed, so an identical rebuild yields an identical
reference; the older "new revision, changed image string" heuristic remains only as
a fallback for callers that cannot name the image. Do not drop those flags.

The workflow uses `azd provision --no-prompt --no-state`: the pinned azd's
unchanged-template/parameter shortcut is not a live drift check and can skip
reconciliation after application rollback. Keep the supported `--no-state`
option, not state-file deletion or an unsupported `--force` substitute. The
explicit manual `provision=false` opt-out remains unchanged.

The job's Azure CLI holds one GitHub OIDC assertion from `azure/login`, and Entra
rejects it about 10 minutes later (`AADSTS700024`). From then on the CLI can use
only tokens it already cached, such as ARM. `deploy.yml` therefore repeats the
identical pinned login, with the same inputs and no `if:`, directly after
provisioning. The postprovision data-plane helpers and both canary token steps ask
`azd auth token --scope <resource>/.default` first, because azd's GitHub federated
credential fetches a new assertion for every token. A new late-job step, hook or
script that needs a token for a resource the CLI has not cached must do the same.
`test_gating_workflows.py` and `test_post_deploy_verify.py` guard the workflow half.

Rollback state is captured **before `azd provision`**, not merely before
application deployment: both Bicep app modules use a quickstart placeholder
image for greenfield creation, so an infrastructure reconciliation can create a
placeholder revision before the image build starts. Capturing afterward would make
that placeholder the rollback target once it becomes ready.

Capture, rollout and restore confirmation read the exact scoped serving revision's
identity, template, image and scale between stable app reads. Single mode selects
`latestReadyRevisionName`, never the latest-created fallback; Multiple mode selects
the heaviest positive traffic target. The app's desired template is not serving-image
evidence, and computed revision-list weights alone do not prove a pending
placeholder serves traffic. Missing/contradictory metadata fails closed.
An unchanged ready name cannot skip rollback while a different latest/desired
template could cut over. Validate v1 captured image/scale against the immutable
source revision before copying; never infer an unknown or mismatched saved image.
Single-mode copy confirmation requires the actual new healthy/provisioned serving
template, settled latest/desired state and the previous latest candidate inactive.
Compare writable template intent using only the evidenced ARM projection rules:
exclude the explicitly read-only `resources.ephemeralStorage` in containers and
init containers, and resolve only unset/missing scale `cooldownPeriod` and
`pollingInterval` to their published 300/30-second defaults. Preserve explicit
zero/nondefaults and every other field; malformed types, unknown changes and
bool/int/float equality shortcuts must not become a pass. Same-version raw GETs
also expose these differences, so changing CLI transport alone is not a fix.
Candidate acceptance must exercise actual pending/restoration/rollout predicates;
capture or healthy-image reads alone do not cover writable-template comparison.
Cutover diagnostics retain fixed difference areas and bounded probe-field
presence/type/counts from those same reads, never probe configuration values.
These shapes do not equate missing/null/empty probes or relax a failed comparison.
The web container declares `probes: []` to match its verified no-custom-probe
serving configuration. Preserve that explicit intent rather than ignoring probe
differences; API container health probes are separate.
Multiple mode pins all traffic to the exact captured revision without switching
modes. Preserve min-zero support, per-app failure isolation and no write replay;
see `docs/runbooks/deployment.md#automatic-and-manual-rollback`.

The existing post-deploy canary accepts an empty legacy DELETE 204 only as best
effort. V1 200/202 requires the shared strict public status proof, at most two
owner/session-bound reconciles, and an identical verified status readback, within
four requests/60 seconds and 8 KiB per response. No accepted request, 404, unknown
upload or exhausted budget can pass cleanup. Public responses hide protocol and
generation: keep server fencing and actual API/shared-fixture parity tests, not
invented fields. Creation stays single-attempt and existing chat retries stay
unchanged. Runtime-disabled desired models remain excluded from both post-deploy
and scheduled canary selection; cleanup never adds model calls, enrollment, a sweep
or rollout authority.
Retain actual stdlib framing controls, not only transport-interface fakes:
`HTTPResponse.read1` can close the last socket reference on a complete body.
Content-Length, chunked and EOF completion must still reject truncation/overflow
without another operation on that closed socket or relaxing the deadline.
See `docs/runbooks/conversation-deletion.md#existing-post-deployment-canary-cleanup`.

### Production image proofs

Before the first `azd deploy`, `deploy.yml` scans both exact ACR digests (web, api) with
Trivy 0.71.2 and publishes both SLSA v1 provenance and SPDX 2.3 attestations through
the full-SHA-pinned `actions/attest` v4.2.2 action. Explicit subject names/digests
come from the original build outputs, not automatic artifact discovery or PR
artifacts. GitHub and the existing ACR receive the signed bundles. The deploy job
alone adds `attestations: write`; its existing OIDC and ACR login are reused.
`create-storage-record: false` is mandatory: no organization-only metadata API,
`artifact-metadata` grant, `packages` grant, new key or Azure role is needed.

`scripts/verify-image-provenance.py` runs checksum-pinned `gh` 2.100.0 against
`oci://<exact-reference>` and each current action's local bundle, after successful
publication. It requires cryptographic verification, GitHub's OIDC issuer,
the exact repository/deploy workflow, main ref, source/signer commit, current run
attempt and a GitHub-hosted runner. Certificate fields, not caller-written
predicate claims, establish identity. Each statement must have exactly one
matching image name/digest; both predicates must exist and the signed SPDX must
equal the generated, nonempty image dependency inventory. Unknown/malformed,
oversized, missing or mismatched evidence fails closed without a skip mode.

The helper shares service/argument parsing with the rollout verifier through
`scripts/_image_refs.py`; CI also binds that inventory to `azure.yaml`.
Only complete verification emits a proof hash. Immediately before deployment,
the helper rechecks that hash, the original image outputs, run identity and
retained file hashes. Never replace this with a success-shaped empty result,
mutable tag, unsigned JSON approval, registry-list heuristic or a rebuild.
Same-run bundle selection avoids accepting an older signature for identical image
bytes; it is not a readback of every registry referrer.

The distinct `operation=private-image` producer is default-off behind
`AI4IA_API_IMAGE_PRODUCER_ENABLED`; it requires a manual main dispatch, exact
`GITHUB_SHA` source input, private API phase and `provision=false`, and may run
while `AI4IA_DEPLOYMENT_ENABLED=false`. It builds/scans/attests only the API and
never provisions, deploys or shifts traffic. It still uses the existing deploy
job's Azure/registry identity; do not describe it as a new registry-only role or
as a compatible API+web release. The separate `operation=private-pair` producer
uses `AI4IA_API_WEB_IMAGE_PRODUCER_ENABLED` to build/scan/attest web and API from
the exact same main source; its receipt can feed the web-only release but
is not a deployment, API release authorization or runtime compatibility proof. The
candidate-phase `operation=image` remains separately gated. A complete release
freeze must disable ordinary deployment, both producers and both release lanes, drain already admitted runs,
and separately hold `foundry-assets` manual dispatch;
the ordinary deployment flag does not control that workflow's manual path.
See the release runbook's private image and freeze sections.

The 30-day production evidence artifact contains SPDX documents, Sigstore
bundles, CLI verification results and the small sealed image manifest, not runtime
prompts, secrets or environment dumps. Partial evidence is retained on failure,
but is not deployment authorization. Failures after provision preserve the
pre-provision rollback policy; signing failure on a no-provision run never
dispatches application deployment. See
[the release runbook](docs/runbooks/deployment.md#production-image-attestations).
This is workflow-origin provenance, not a byte-for-byte reproducibility claim or
an isolated SLSA trusted builder. A green PR is not production signing evidence.

The private-network scaffold, multi-application proxy projection, proxy durable
async, Event Hub export, hosted CompanionApp integration and the hosted
app-local proxy itself are removed, not new enablement paths.
Preflight rejects retired parameters and populated legacy configuration without
printing projection contents. Do not restore these paths through App Configuration
or reinterpret client-supplied application headers as verified identity.
Removing source never deletes retained Azure resources, RBAC, sign-in registrations
or user data. Exact inventory, dependency review, what-if and separate owner
approval are required for cleanup; see
[the retained cleanup boundary](docs/runbooks/feature-enablement.md#retired-scaffolding-and-operational-add-ons).

```powershell
python -m unittest scripts.tests.test_base_image_pins
python -m unittest scripts.tests.test_immutable_image_promotion scripts.tests.test_image_provenance
```

### Infra, manifests, and operational quality

API-only private Cosmos recovery uses `AI4IA_API_NETWORK_PHASE`:
`legacy` (default, no private resources), `candidate` (health/authenticated options
only, no directory/document-recovery/DTS writers), `activate` (legacy revisions
inactive and replicas absent), then `private` (approved web/voice cutover).
Cosmos stays public-network Disabled in every phase; legacy is not a healthy
fallback. Preflight pins exact API target/UAMI/Cosmos, private network/DNS,
runtime private-DNS plus canonical readiness and existing serving image digests.
Preserve those images through reconciliation, the old resources and default-off
execution boundary. Readiness alone proves neither worker activation nor owner
options acceptance. Retain signed-image/owner-options evidence before each
approved transition; never add a model call, public restore or automatic drain.
See `docs/runbooks/deployment.md#api-only-private-cosmos-recovery`.
Document Blob repair after completed private cutover uses the direct
`private_step=blob` preview/apply packet (four endpoint/DNS resources only),
never foundation replay or root reconciliation. It binds the serving API's
private, Entra-only account and reuses the endpoint subnet without VNet writes.
Document Blob public access stays Disabled in phase `private`; other phases
retain their previous setting. See the runbook's document Blob repair subsection.
Generated media has a separate `private_step=media-blob` job in `deploy.yml`.
Only a manual first attempt on exact current main, phase `private`, ordinary
deployment and model canaries explicitly off, may preview or apply exactly two
Creates: the media Blob private endpoint and its `default` DNS zone group.
Reuse the document endpoint's tags, zone/link and endpoint subnet; never write
the account, ACLs, role assignments or app. `provision=true` selects this direct
module only, not azd. See the [approval and read-only acceptance limits](docs/runbooks/deployment.md#media-blob-private-path-standalone).
Pending migration pushes are terminal previews on trusted main, not resource
deployment. Every later mutation/canary/rollback step needs the separate
execution gate. Foundation and candidate use direct RG modules,
not the short-circuited full root. Activation and web cutover use the exact template PATCH
below. Every apply uses its frozen packet after fresh source/phase/current-state/
payload binding and strict admission.
API/web modes preserve existing certificate/diagnostic resources; activation
keeps the existing discovery tag and changes only staging/max replicas.
Historical non-secure module inputs require actual current-config parity.
Private location comparisons bind the explicit subscription's unambiguous ARM
name/displayName row. Write canonical packet locations, retain raw labels and
the location ID in evidence, and reject unknown/different/ambiguous regions.
Never use arbitrary punctuation/whitespace stripping or an unscoped CLI fallback.
Only a fully checked new-VNet Create may use omitted DHCP as the documented
Azure-provided DNS default. Keep explicit malformed/custom DNS and existing-VNet
changes refused; retain exact subnet/delegation checks and value-free comparison
evidence. Omitted DNS is not an observed zero-server list.
Shared-gateway B/C peerings and the caller DNS link are separately owned by
c2's `ai4ia-connectivity.bicep`, not `infra/modules/api-private-network.bicep`.
Preserve that ownership: AI4IA preflight is read-only for this connectivity and
must never duplicate, replace, delete, or use complete-mode cleanup on c2-owned
resources. Missing or ambiguous peering/DNS evidence blocks readiness; it does
not authorize repair.
The foundation retains the two corporate-governance NSGs at their exact
`vnet-<workload>-<environment>-api-private-<api|cosmos>-nsg-<location>` names
and subnet associations. Both declare `securityRules: []`: default rules only,
not custom ingress openings. A `NoChange` snapshot omitting properties/rules
requires a fresh exact raw ARM GET proving explicit empty rules, identity,
Region and association. Null/nonempty/unknown never falls back. Bind the GET
digest (including ETag), retain its actual time in the report, and re-read before
apply; changing observation times alone is not configuration drift.
Foundation-only echo admission is exact resource/type/path/before-value policy,
not generic default normalization. Retain the five reviewed Modify rows and raw
digest; only the unchanged-body IPv6=false, VNet Disabled, DNS Default, exact
zone-config metadata and environment false/customer-reference echoes qualify.
Unlisted values, paths, rule changes and subnet detachments still refuse.
External workload-profile public ingress does not traverse the user subnet;
the default AzureLoadBalancer allow already covers its documented probe ports.
Default-off same-group API secret inheritance uses server-side listSecrets and
declared metadata; preserve Key Vault references, never export values.
That inheritance is for candidate creation from the distinct legacy app.
Activation uses only the approved template-only PATCH, never full ARM or a
self-listSecrets read (both symbolic and resourceId self-reads failed ARM
validation). Keep candidate and ordinary Bicep paths unchanged.
The candidate's two flags use explicit lowercase literals, not ARM string(bool),
and inherited WebIQ keys must not also select Entra fallback. Native what-if may
mask secret names and env refs as well as values. Derive the nonsecret descriptor
from the actual bound compiled ARM through `scripts/_private_metadata.py`:
its bounded interpreter gives listSecrets symbolic source/name origins, never
credentials or network access. Compare source to same-version raw live metadata,
then require the native unordered secret/source shape and exact env binding modes.
No positional mask filling or count-only equality. Retain proof digests.
Post-create raw metadata equality and the two true flags precede operator
readiness/options/drain. Failure deactivates only the candidate's scoped active
revisions and stops; containment failure is unknown, not a rollback success.
Retain the execution receipt even for that failure. Never fetch secret values.
Only the captured optional-null fields, Auto/auto spelling and source-proven
empty env values share comparison projections; populated changes still refuse.
Unprotected/unknown secret values and incomplete resource coverage refuse.
Never upload raw parameters/what-if bodies, add an exemption tag,
relax branch/OIDC trust, or turn a preview return code into deployment authority.
Ordinary auto releases resume only on observed completed private cutover.
Keep the private packet's Bicep pin aligned with infra validation.
The explicit registry-only API-image operation builds once, retaining the existing
same-run SLSA/SPDX/local-inventory checks. Cross-run consumption reuses that exact
verification policy and pins repository/main SHA/producer run+attempt/event,
immutable API digest and the producer's original canonical SPDX fingerprint.
An older producer is accepted only when its commit is a proven ancestor of the
current clean main checkout and the complete non-renaming Git diff changes no
API source, Dockerfile, image workflow, lockfile or build-context control.
Verify signatures against the original producer commit, never the consumer's.
Retain `imageReuse: "ancestor, no image inputs changed"` and the changed paths.
Never derive the expected fingerprint from the consumer response, rebuild at
apply, or use API-only as a fallback for missing ordinary web evidence.
Ordinary two-service same-run verification and job permissions stay unchanged.
An existing/unknown binding-derived deployment claim refuses replay; this and
workflow serialization are not a distributed ARM create-only fence.
Scoped command failures may report a bounded sanitized class/ARM code/target/
message through the existing rollout redactor. Raw stderr is opt-in, memory-only
and capped before parsing; oversized, malformed or unknown diagnostics are
withheld, not printed. Image verification keeps stderr discarded by default.
Diagnostics do not change rejection, timeout, stdout bounds or never-replay
rules; a code alone is not proof that no resource write occurred.
Legacy drain evidence uses the pinned raw ARM revisions list, not the CLI's
active-only default. Follow only the same HTTPS ARM app/version/page-size with
one opaque `skipToken`; terminal coverage must stay below 32 pages, 640 rows and
120 seconds. Duplicate identities/cursors, unknown fields and exhausted bounds
refuse. Inactive rows must themselves report Boolean false and integer zero
replicas; at most four exception replica reads never replace missing row proof.
Before the approved drain, require exactly its named active revision; before
activation require every legacy row inactive/zero. Bind page/row counts and the
stable row digest into the packet, recheck before apply, and retain the receipt.
Activation previews a fresh raw-state/template diff, not native ARM what-if.
Only max replicas1->3 (bound to legacy production) and candidate true->false
change; private readiness, exact image, nonsecret values, secretRefs and probes
stay unchanged. The body is only properties.template, with a binding-derived
revisionSuffix and documented read-only fields excluded. Never send configuration,
identity, secrets, ingress, tags or location. Existing suffixes, rerun attempts
and a recorded dispatch refuse replay. Recheck complete legacy drain and exact
raw pre-state immediately before PATCH. Persist the dispatch receipt first,
then require the exact ready revision and unchanged protected/metadata digests.
Owner Decision-options acceptance is a separate mandatory authenticated read;
the deploy actor must not gain model categories to perform it. No cutover before
that succeeds. Post-check failures leave the app as-is for disposition; no
automatic rollback or patch replay.
Web cutover reuses that transport only for API_BASE_URL and the already-present
API_PUBLIC_URL row, targeting the freshly verified activated private origin.
Never add an absent voice URL or change voice flags. Preserve every other raw
template field, including probes, resources, scale and volumes; only the same
read-only field projection and deterministic suffix differ. Require the API
still activated/ready and legacy still drained immediately before sending.
Web configuration may explicitly report secrets:null; configuration_intent
treats only null as[], not arbitrary falsey/unknown values. The raw protected
snapshot remains unchanged. Verify the exact ready web revision, web200 and
authenticated same-origin Decision options before browser acceptance.

`infra-validate` runs:

```powershell
python -m pip install --quiet "check-jsonschema==0.38.0"
check-jsonschema --schemafile infra/models.schema.json infra/models.json
check-jsonschema --schemafile infra/mcp-servers.schema.json infra/mcp-servers.json
check-jsonschema --schemafile infra/voice-providers.schema.json infra/voice-providers.json
check-jsonschema --schemafile foundry/toolbox.manifest.schema.json foundry/toolbox.manifest.json
check-jsonschema --schemafile foundry/toolbox.manifest.schema.json foundry/toolbox.manifest.example.json
python scripts/validate-catalog.py
python scripts/gen-voice-provider-catalog.py --check
python scripts/validate-feature-prereqs.py
python -m unittest scripts.tests.test_gateway_policy  # retired model-gateway surface stays removed
python -m unittest scripts.tests.test_voice_provider_catalog
python -m unittest scripts.tests.test_feature_prereqs
python -m unittest scripts.tests.test_model_capacity_profile
python -m unittest scripts.tests.test_model_provisioning
python -m unittest scripts.tests.test_foundry_local_auth scripts.tests.test_foundry_role_scope scripts.tests.test_web_auth_config scripts.tests.test_postgres_retired scripts.tests.test_runtime_rbac_and_model_pins
python -m unittest scripts.tests.test_rai_policy
python -m unittest scripts.tests.test_bicep_naming
python -m unittest scripts.tests.test_cosmos_backup_policy
python -m unittest scripts.tests.test_lean_azure_iac
python -m unittest scripts.tests.test_api_private_network
python -m unittest scripts.tests.test_bicep_compilation  # fails on diagnostics; inspects compiled ARM
bicep build infra/main.bicep --stdout > /dev/null
```

`infra-validate` installs a pinned standalone Bicep CLI (`BICEP_VERSION` in the
workflow — never `releases/latest`, for reproducibility). Locally,
`az bicep build --file infra/main.bicep --stdout` is equivalent.

The Foundry toolbox schema and provisioner both require an inline A2A `baseUrl` to
be a public HTTPS endpoint without credentials, query, fragment, loopback,
private, link-local, or reserved IP space. Prefer a `projectConnectionId`, which
keeps endpoint and authentication configuration in the Foundry project connection.

Windows model-deployment gate controls run separately on `windows-latest` under
both Windows PowerShell 5.1 and pwsh; skipped or empty execution fails that job.
The existing Linux/pwsh operator suite remains in place.

`quality` runs actionlint + shellcheck over workflows, PSScriptAnalyzer on
`scripts`, hadolint on the two Dockerfiles,
`python3 -m yamllint -c .yamllint .`, a docs-catalog drift gate
(`python scripts/gen-docs-catalog.py --check`), and these contract tests:

```powershell
python3 -m unittest scripts.tests.test_voice_live_canary        # canary URL/redaction rules
python3 -m unittest scripts.tests.test_speech_canary scripts.tests.test_voice_migration_docs
python3 scripts/gen-voice-migration-docs.py --check              # public dates, never live proof
python3 -m unittest scripts.tests.test_uptime                   # anonymous probes, incident transitions and portal freshness
python3 -m unittest scripts.tests.test_http_dependencies        # lock-derived HTTP-only runtime for both portal publishers
python3 -m unittest scripts.tests.test_subscription_preflight   # provider/model preflight logic
python3 -m unittest scripts.tests.test_model_retirement         # dates, read-only reports and activation contracts
python3 -m unittest scripts.tests.test_retirement_reader_setup  # real setup CLI with offline az/gh stubs
python3 -m unittest scripts.tests.test_capacity_evidence scripts.tests.test_capacity_recommendations  # read-only collection and offline policy
python3 -m unittest scripts.tests.test_postprovision_cu_defaults scripts.tests.test_postprovision_hard_gates
python3 -m unittest scripts.tests.test_provision_entra_apps     # Entra app bootstrap
python3 -m unittest scripts.tests.test_custom_domain_preflight  # executes deploy.yml's real block with `az` stubbed
python3 -m unittest scripts.tests.test_pages_status_refresh     # status refresh targets live RG/URLs and fails closed
python3 -m unittest scripts.tests.test_status_snapshot_labels   # live services have portal labels/cards
python3 -m unittest scripts.tests.test_status_endpoints         # bounded anonymous API health probes
python3 -m unittest scripts.tests.test_portal_contrast          # WCAG gate for site/assets/styles.css
python3 -m unittest scripts.tests.test_brand_assets             # committed logos: coverage, palette, size
python3 -m unittest scripts.tests.test_dependabot_config
python3 -m unittest scripts.tests.test_lockfile_provenance      # uv.lock must resolve from public PyPI
python3 -m unittest scripts.tests.test_post_deploy_verify       # capture/verify/rollback with Azure stubbed
python3 -m unittest scripts.tests.test_azure_cli_safety         # az exit/subscription assertions, typed purge approvals
python3 -m unittest scripts.tests.test_teardown_data_loss_gate
python3 -m unittest scripts.tests.test_lean_azure_cleanup       # retained-resource migration is exact-ID and never automatic
python3 -m unittest scripts.tests.test_documented_paths_exist   # repo paths named in docs must resolve
python3 -m unittest scripts.tests.test_markdown_anchors         # Markdown #fragment links must resolve
python3 -m unittest scripts.tests.test_markdown_tables          # tables cannot silently swallow rows/columns
python3 -m unittest scripts.tests.test_gating_workflows         # required checks, checkout and job-token boundaries
python3 -m unittest scripts.tests.test_governance_contracts     # cross-file governance/Foundry/config invariants
python3 -m unittest scripts.tests.test_configuration_reference_reachability  # docs may only name reachable azd vars
python3 -m unittest scripts.tests.test_foundry_assets_workflow  # Foundry handoff stays artifact-scoped
python3 -m unittest scripts.tests.test_dockerignore_context
python3 -m unittest scripts.tests.test_base_image_pins
python3 -m unittest scripts.tests.test_base_image_drift
python3 -m unittest scripts.tests.test_immutable_image_promotion
python3 -m unittest scripts.tests.test_image_provenance
```

`test_custom_domain_preflight`, `test_pages_status_refresh`,
`test_dependabot_config`, `test_post_deploy_verify`, `test_gating_workflows`,
`test_base_image_pins`, `test_subscription_preflight`,
`test_model_retirement`, and `test_immutable_image_promotion` need
`PyYAML` (pinned in the workflow); `test_immutable_image_promotion` also needs
`bash` and skips without it. `test_capacity_evidence` and its reused
`test_capacity_recommendations` fixtures also require
`jmespath==0.9.5`, pinned in quality to the inspected Azure CLI parser version:
the raw ARM projection regressions must execute the real query, not skip it or
test only already-projected data. The reporter itself remains stdlib-only.
`test_uptime` needs aiohttp, PyYAML and Node for the portal renderer; the HTTP
dependency controls need PyYAML and remain offline.
The rest are stdlib-only.

Operational guards must distinguish a failed Azure read from a missing resource.
The custom-domain preflight fails closed on inventory/query errors. Teardown
requires explicit `-Force` plus data-loss acknowledgement, honors `-WhatIf`
through nested purges, and rejects all protected groups before the first Azure
call. It refuses any target group holding a gateway-owned resource (ownership
policy plus a live listing; a failed listing refuses) before deleting anything,
and never purges Cognitive Services accounts, which is gateway-owned.
Its behavioral tests must record stub calls even while preview mode is on.

Runtime media gates must be explicit Booleans, not inferred from artifact-store
construction or Blob URLs. Enabled image generation outside local requires
durable storage. Legacy video generation, clip playback and the Sora desired deployments
are removed; stored `kind: "video"` attachments render as an inert unavailable
notice with no serve route or Blob configuration. Do not delete retained clips,
records or cloud resources without separate approval. The separate apps-lane
Fal jobs path uses owner-private media, reviewed model/option tuples and one
consented submit. The packaged five-ID grant does not activate any caller;
keep the pilot playback permit list empty. Only the default-off member path
plays owner clips, under its live member checks, the fixed-v1 prompt rule and
each profile's fixed default settings.
The pinned v2 display rates are per requested second, keyed by exact resolution
or Kling audio; unknown rates and automatic durations never imply zero. Keep
the five original default wire bodies and qualification fixed. Never store a
prompt or negative prompt in a job or accept raw provider settings.
The signed provider-free CLI is separate: only an exact verified first-step
400 may identify a fixed refusal; status or response size alone never does.
Signed qualification submits have their own eight-code HTTP 400 allowlist.
Require the matching bounded JSON/header pair and request UUID; preserve the
rejection, receipt, unknown charge and consumed claim. The distinct
[one-shot header observation](docs/runbooks/deployment.md#one-shot-video-submit-header-observation)
is workload-only, non-pilot and inert at startup. Keep its singleton marker
separate, its body exactly `{}` and its transport shared with the actual submit.
It does not reopen the proof or authorize a paid attempt. The later
[one-shot cleanup verification](docs/runbooks/deployment.md#one-shot-video-cleanup-verification)
keeps that boundary with its own fixed command and marker and accepts only the
gateway cleanup mode's `{"result":"verified"}`; it never reuses another slot.
Platform metrics use single-resource ARM GETs and Monitoring Reader on the app
resource group, not the subscription batch API. Regional metrics endpoint settings
are retained for compatibility but ignored. Preprovision naming validation
preserves the full uniqueness suffix without renaming existing resources.

The provider preflight derives deployed namespaces from Bicep and also carries the
evidence-backed `Microsoft.ResourceHealth` operational dependency used by the
status snapshot. The snapshot must publish provider/query failure as a source
outage; it must never flatten that failure into zero healthy resources or a
per-resource "no signal" result.

Model retirement uses the typed observations in `scripts/_model_retirement.py`,
not a second model catalog. The full preprovision path always checks the
authoritative desired target: inclusive UTC 90/30/7-day warnings, expired at
`date <= observed_at`, and a seven-day admission block for additions/changes.
Succeeded reconciles of the same model identity (including a rolled version)
still warn, including expired deployments; a safe
target is not blocked by an old deployed version. Date-only means 00:00 UTC;
offset-free/malformed/missing evidence is unknown, not healthy or a guessed date.
Keep SKU, model-inference and advisory public evidence distinct.
`model-retirements.yml` is default-off and requires dedicated approved read-only
configuration, never deployment authority. It retains bounded JSON/Markdown and
a generated region-matrix preview, not source commits or Azure mutations.
Report collection checks ambient CLI context once against the explicit target,
then binds that checked ID to every subsequent Azure request with `--subscription`.
Later CLI-default or `AZURE_SUBSCRIPTION_ID` changes cannot retarget the checked
subscription; scoped read failures remain unavailable without retrying against the
default. The collector never selects a subscription or logs in.
Report exit 2 means incomplete/unknown even if other known findings exist.
`scripts/setup-retirement-reader.py` is a separate default-read-only operator
plan, not an azd hook. Its explicit digest-approved apply creates only a
dedicated UAMI, exact-workload-RG Reader, subscription `locations/models/read`
custom role/assignment, and main-ref OIDC trust. It never selects a subscription,
shares deploy authority, updates/revokes an existing resource, reads quota,
changes GitHub settings, or activates reporting. Reuse the bounded CLI transport,
derive profile/variable contracts from the current main workflow, and reject
unknown, colliding, stale or overprivileged observations. Fresh plans classify
partial setup; do not auto-clean up or replay an uncertain write. The separate
read-only configuration check only prints an activation command after exact
metadata readback; it is not live OIDC/report proof or approval to run it.
Setup may continue only account inventory through the shared
`_capacity_evidence.account_continuation` validator, rebuilding the exact scoped
GET from the approved version and opaque cursor. Keep 64 pages, 4,096 total rows
and the existing shared call/time/byte budgets; reject cross-page duplicates,
repeated cursors and conflicting ownership before accepting terminal coverage.
All expected regions on an early page are still candidates until a terminal
page is validated. Identity/role/assignment/federation continuation remains
unsupported. Keep the shared helper source hash bound into plan approval.
See [the reporting runbook](docs/runbooks/deployment.md#read-only-model-retirement-reporting)
before changing source authority, admission policy or activation.

The status snapshot discovers direct API health targets from `AZURE_API_URL` or
exactly one public inventory row tagged `azd-service-name=api`. Keep anonymous
`/health/live` and `/health/ready` observations distinct from ingress reachability
and authenticated/model-path canaries. Auth challenges, redirects and malformed
JSON cannot pass API health; unresolved targets and historical missing coverage
remain unknown. API probes are bounded to 20 seconds and 4 KiB with no redirects,
cookies or default credentials. Never publish response bodies or exception text.

Public Pages output crosses `scripts/public_status.py`'s allowlisted projection:
only generic service labels/types, fixed outcomes, dates and bounded counts.
Never publish Azure names/IDs/regions, backend URLs or provider free text.
`status-snapshot.ps1 -Public` projects before writing; uptime carry reprojects
legacy snapshots and migrates URL-bearing v1 reports to opaque-target v2.
Both publishers validate the final site before upload. Entry workflows forward
existing variables as explicit `workflow_call` secrets to local publisher jobs,
masking them before runner input/env logging; do not move them to ordinary step
inputs/env or broaden token grants. Private diagnostic output stays outside
`site/` and public artifacts. This does not erase public Git/history/caches.

`uptime.yml` is the normal 15-minute monitor: three anonymous GETs of web and
API live/ready, without model calls, user IO, Azure login, a monitor
identity or a lease. Reuse the bounded DNS-pinned transport and lock-derived
HTTP dependencies. Persist only generic service status/time/latency, opaque target bindings and small
incident counters. Alert once after three non-passing observations, recover on
the next pass, and continue probes when history is unavailable. Unknown coverage
is never healthy. Workflow success means collection/publication, not endpoint
health. The portal marks observations older than 45 minutes unknown; fast Pages
publishes retain the original Azure snapshot timestamps or show unavailable,
never republish a committed seed as current. Keep the shared Pages publisher
lock and separate read-only observer/Pages deployment permissions.

The retired scheduled model-monitor workflow and lease/recovery CLI are removed,
not a hidden prerequisite for uptime. Preserve historical incident evidence and
unresolved owner data; retirement does not prove cleanup or grant broader actor
permissions. Deployment smoke tests and explicit voice diagnostics stay separate.

Both portal publishers install only aiohttp's closure, hash-checked and
binary-only from `app/api/uv.lock` through `python -m scripts.http_dependencies`.
Their shared `scripts/http_transport.py` permits only anonymous public HTTPS
GETs, with no bearer tokens, bodies, cookies, ambient proxies or WebSockets.
The observer must remain independent of API runtime/SDK dependencies.
Dependency-free parsing lives in `scripts/http_contract.py` so the retained
deployment and speech diagnostics need no extra HTTP runtime install.

`security-scan` runs Trivy filesystem/config scans and gitleaks over the
repository. `.trivyignore.yaml` carries no suppressions. `.gitleaksignore` keeps
one exact fingerprint for a historical upstream placeholder in the removed
vendored proxy source, because gitleaks scans full Git history.

The vendored `microsoft/SimpleL7Proxy` source (`proxy/`), its .NET tests,
provenance generator and NuGet/Docker Dependabot entries are removed, as are the
transitional `proxy .NET build + auth tests` and `Analyze (csharp)` reporters and
their required ruleset contexts. Do not reintroduce C#/.NET source or those
contexts.

### Branch protection on `main`

A ruleset requires a pull request, blocks force-pushes and branch deletion,
requires resolved review threads, and requires a fixed list of status checks.
**Required approving reviews is deliberately 0** — this is a solo-maintained repo,
so requiring an approver would self-block every PR. There are **no bypass actors**,
so the rule applies to admins too.

Only checks emitted on **every** PR can be required: GitHub waits indefinitely for
a required check that is never reported, so requiring a path-filtered workflow
deadlocks every PR that misses its filter. `app-ci`, `infra-validate`, and
`docker-build` therefore run on every pull request. Their `push` triggers keep
their path filters, since a push to `main` does not gate a merge.

Always running is deliberate over a `changes` job gating the real jobs: a bug in
custom change detection would be *worse* than the original gap, reporting success
while skipping the tests. The cost is about four minutes of runner time on a
docs-only PR.

`scripts/tests/test_gating_workflows.py` fails if a `paths:` filter returns under
`pull_request:`, or if a job is renamed out from under the ruleset's context list.
Adding a check is a three-step ordering: make it always-reported, prove it on a PR
that would previously have skipped it, then require it. A required context that is
never reported blocks every PR permanently.

CodeQL has a separate matrix-based guard in that file. Its unfiltered PR trigger
must cover `main` and the default PR events; the literal include rows and job name
must emit exactly `Analyze (python)` and `Analyze (javascript-typescript)`, with
no duplicates. Keep `fail-fast: false`, no matrix exclusions or job-level skip
dependencies/conditions, and blocking analysis. CodeQL's
push trigger is also unfiltered: do not add it to `GATING_WORKFLOWS`, whose
separate push-path assertion applies only to app/infra/image builds. These guards
preserve reporting, not live ruleset configuration; require a new context only
after a non-language-changing PR proves it reports.

All current workflow checkouts use `persist-credentials: false`: they need source
fetching, not a repository token left for later steps. GitHub REST calls use the
job's scoped `GITHUB_TOKEN`; same-run artifact uploads/listing and Actions caches
use runner-scoped runtime credentials, not retained Git credentials.
New authenticated Git writes need a separately reviewed, narrowly scoped path.
`scripts/tests/test_gating_workflows.py` discovers both `.yml` and `.yaml`
workflows, their checkouts, and their action/REST/OIDC permission consumers.

Workflow defaults are empty or `contents: read` for checkout-only jobs; all other
grants are job-scoped. A new job without a repository-read consumer must opt out
of a read default with `permissions: {}`. The discovery-based contract rejects
unused/inherited grants, missing consumer grants, and unreviewed actions rather
than pinning a copied workflow/job permission map.

Pages defaults to `permissions: {}`. Its build gets only `contents: read` and
Azure `id-token: write`, with **no environment** so the main-ref federated subject
does not change. Its deploy gets only `pages: write` and `id-token: write`, under
`github-pages`. The pinned `configure-pages` action reads Pages metadata even
without a generator, so it runs in deploy before `deploy-pages`, with enablement
explicitly false. Do not grant Pages access to the status build or add
`actions: write` for its artifact. CodeQL retains job-scoped scanning writes and
workflow-metadata reads; the Foundry handoff gate retains `actions: read` for
exact-run job/artifact reads, without checkout or OIDC. Deployment admission
stays permissionless. These source contracts do not configure live GitHub policy.

## Dependency updates and issue closeout

Before updating an exact action-pin assertion, resolve the official version tag
to its release commit and review the action metadata and shipped code. Keep
`test_foundry_assets_workflow.py`'s exact Azure login pin and complete OIDC input
map; a prefix or SHA-shape check does not approve a release. The reviewed
`azure/login` v3.1.1 defaults retain `api://AzureADTokenExchange`, `azurecloud`,
`SERVICE_PRINCIPAL` and client-ID masking. The CLI now receives the federated
assertion through stdin (`--federated-token=@-`), not argv. Any CLI wrapper
must forward stdin. The action's unmasking and PowerShell context
inputs remain unused. Reuse `test_gating_workflows.py`'s consumer-derived
permission checks rather than copying a workflow/job grant map. A dependency
update does not authorize new inputs, credentials, federated subjects or grants.

Routine API updates stay in `api-deps`. FastAPI and Starlette are a compatibility
pair in `api-framework`; `azure-ai-projects` stays ungrouped so its exact SDK,
manifest, and adapter contract is reviewed independently. Do not weaken a parity
test to make an SDK upgrade green. New SDK toolbox types require complete support
or named exclusions with rationale and exact reflected field inventories; exclusions
must remain rejected by both the manifest and adapter.
The exact-pin and reflected parity gates require the installed SDK, not a skip.
Compare its imported source version as well as distribution metadata, lockfile,
and every shipped manifest/schema; keep the two missing-SDK install hints aligned.
The same gate requires the provisioner hints, `foundry/README.md`, the toolbox
runbook and the portal requirements page to cite the pin as `azure-ai-projects==`,
and confines the installed RECORD to `azure/ai/projects/` and the SDK's
dist-info: a regular top-level `scripts` package would shadow this repository's
namespace `scripts` package in the api job.
Review patch-release wheel/source changes even when reflected fields are unchanged.
The gate installers are pinned by `UV_VERSION`
in `app-ci.yml` (also the API Dockerfile's build-only installer) and
`CHECK_JSONSCHEMA_VERSION` in `infra-validate.yml`; update both uv declarations
and any documented local command when a pin changes.

Azure Monitor's distribution and HTTPX instrumentation are a second compatibility
pair in `api-telemetry`. Raise both declared floors together, with public-PyPI
resolution and real SDK controls; do not force incompatible packages, narrow the
Python range to hide a conflict, or retain an obsolete Dependabot deferral.
The [telemetry runbook](docs/runbooks/telemetry.md#request-spans-and-application-factory-wiring)
records the shipping train and reviewed SDK behavior. Preserve its semantic
contract, instrumentation ownership, sampling, imported-source RECORD parity and
whole-span/envelope privacy checks, including poisoned `session.id`. Never
disable telemetry to make an updater green or admit a new identity field, capture
mode or exporter merely because upstream supports it. A dependency update is not
deployment or live export evidence.

Before closing work, reconcile each linked issue's original acceptance criteria
with shipped evidence. Use `Closes #...` only when the PR completes the full
scope; otherwise use `Refs #...` and record delivered and remaining work on the
issue. If completion requires a deployment, keep the issue open until that
rollout is evidenced. Use N/A when a PR has no related issue; do not invent one
just to satisfy the template.

Use neutral `Refs #...` wording for an open follow-up. A closing keyword next
to an issue number can auto-close it even inside a negated sentence.

Treat implementation, deployment, and issue closure as separate states. Review
independently green dependency updates independently, and close superseded bot
PRs only after their replacement has actually merged. A plan or passing local
run alone is never completion evidence.

## Test discipline: mutate the guard, or you have not written one

A green test says nothing until you have seen it fail for the reason you wrote it.
**Revert your fix and confirm the test fails**, then restore. Failures this has
caught in tests that were already passing: a fake that rejected writes by a
counter rather than by ETag state, so it stayed green with the precondition
removed; a boundary test sitting exactly on the boundary, so nothing overflowed; a
regex that matched neither side of the comparison it claimed to make; a redundant
condition indistinguishable from a load-bearing one until mutated; and a fixture
that made the assertion unreachable, so the test was true for the wrong reason.

Four rules follow:

1. **Prove non-vacuity in both directions.** "Denied when over limit" proves
   nothing unless the identical call is *allowed* when under it. A canary test must
   also demonstrate the egress it prevents actually happens with the gate off.
2. **Pair every "X did not happen" with a control proving X happens when it
   should**, using the *same fixture* with only the condition under test flipped.
   An absence assertion over a code path that never ran is indistinguishable from a
   working guard.
3. **Commit before mutating.** `git checkout -- <file>` also silently discards
   uncommitted work. Back up the bytes and restore from the backup. PowerShell
   rewrites line endings, which has produced false CRLF mutation failures.
4. **A green suite after a rebase is not coverage of the seam the sibling change
   created.** When two branches touch one file and both merge green, CI has covered
   only the union of the tests that already existed. Mutate the new seam, and pair
   it with a control proving your test actually enters the new path.

## How to add things

### Add a chat tool

`generate_image` is a chat-only synthetic capability. Keep the create-only,
owner/session/call-bound image claim before generation, even on ambiguous failure.
`draft_video` is a separate chat-only proposal, never the retired `generate_video`
tool. Accept only prompt and profile ID, recheck ordinary video capability,
and use the profile's fixed default settings and estimate. Never expose a
submit, consent, qualification or paid-claim path to the model. Drafts stay on
owner messages. Only the editable Video composer submits with fresh Fal consent.
Send live media from the same structured sink as saved attachments, never parse
assistant Markdown for results. Keep both tools chat-only: ordinary workflow
steps report them unavailable without rejecting saved runs or building handlers.
Preserve the stricter automation and nested workflow contract checks.

- For safe built-ins, add a `ToolDefinition` in
  `app/api/src/ai4ia_api/agents/tool_exec.py` with a `ToolSpec`, JSON schema, and
  handler; register it through `build_tools`.
- If users may attach it to agents, update the explicit allowlist in
  `attachable_tool_names`; safe registration alone is not enough.
- For service-backed or external tools, integrate through the chat/router execution
  seam, declare risk/scopes/egress/approval accurately, redact logs, and re-run
  `ToolRegistry.authorize` plus SSRF host validation at execution time.
- Add API tests for authorization, validation, failure handling, and redaction.

### Extend WebIQ

- `websearch/contracts.py` is the fixed WebIQ v3 endpoint/parameter contract.
  Verify changes against official SDK/OpenAPI/MCP documentation, not guessed
  routes or only the locally installed SDK's generated methods. The adapter uses
  the SDK's public auth/transport APIs because generated resource methods differ
  across SDK versions.
- Preserve structured answers, source URLs/timestamps, and nested metadata under
  `websearch/rendering.py`'s depth, fan-out, node and output bounds. All eleven
  tools share one per-turn call/output budget; safe search remains strict and
  endpoint/auth/retry controls remain server-owned.
- Add new names to synthetic governance and activity mappings. Exercise the
  actual model-delivery seam as well as handler unit tests: truncating a larger
  WebIQ result at the generic tool limit can cut its JSON and closing nonce fence.
- The normal chat, agent, workflow, `/research`, inspector and consent snapshots
  must describe the same enabled tool surface. Optional endpoint access, including
  beta autosuggest, is an upstream entitlement, not a successful local-test claim.

### Change MCP protocol behavior

- Official and BYO servers share `app/api/src/ai4ia_api/agents/mcp_client.py` and its
  bounded helpers in `app/api/src/ai4ia_api/agents/mcp_protocol.py`.
  Keep `protocolVersion=2025-06-18` as the omitted-field record/catalog default.
  Both `2025-06-18` and explicit `2025-11-25` use the stateful lifecycle; the
  packaged Foundry Toolbox selects November after a live initialize response
  reported that version. `2026-07-28` remains an explicit per-server stateless
  opt-in, never an error-triggered downgrade/upgrade policy.
- On the apps lane, the official toolbox uses only the exact
  `foundryToolboxMcpPath` in the apps manifest, the existing apps-lane managed
  identity, and the trusted gateway HTTP client. Do not consult legacy APIM
  settings, add a direct fallback, or weaken the BYO public-IP/DNS checks.
  Send one JSON-RPC message per POST (1 MiB max) with the stateful version and
  session headers, no query or routing mirrors, and no automatic replay or
  cancellation notification. The toolbox manifest digest and tool governance
  remain independent of the transport.
- Verify wire contracts against the official versioned specification/schema.
  Stateful initialization must confirm the exact selected version; subsequent
  requests and notifications retain that version and session. The APIM stateful
  guard must match the catalog's exact selection, not a list of accepted dates.
  Stateless requests carry per-request metadata and no session. Never infer
  Foundry/APIM preview support from offline fixtures.
- Notification acknowledgements are normatively empty HTTP 202. Only explicit
  November mode also accepts empty HTTP 204, as observed on the official APIM
  path, with the same version/session validation. Require absent/exactly-zero
  Content-Length, no content/transfer encoding, range or trailer headers, and no
  raw bytes under the existing timeout; never buffer/decompress an ack or treat
  it as an RPC result. This includes cancellation without adding replay.
- Derive routing mirrors from the exact RPC and consent-bound schema. Bound and
  encode them, reject sensitive annotations/values, and preserve the catalog-owned
  APIM boundary. Neither caller headers nor server identity/cache hints authorize
  tools.
- Cache only bounded discovery/list responses, scoped by owner/auth/server/
  endpoint/protocol/configuration and request parameters. Invalidate on changes;
  never cache grants, tool results or skill contents, return stale success on an
  error, or replay a tool after a protocol/transport failure.
- Keep `_call_with` and `_read_resource_with` as shared execution seams containing
  handshake plus RPC work under either version. Discovery cache hits do not run
  those seams. Exercise all supported versions through services, consent, SSRF/DNS pinning,
  redaction, cancellation and Streamable HTTP, not just framing helpers.

### Add a Foundry skill

- Author instruction-only skills at `foundry/skills/<name>/SKILL.md` using the
  Agent Skills front matter (`name`, `description`) and add an unpinned reference
  to `foundry/toolbox.manifest.json`.
- Regenerate the official MCP catalog with `python scripts/gen-mcp-catalog.py`.
  Any executable manifest change moves its `toolboxManifestSha256` and therefore
  the toolbox's consent identity; tool search's generic `call_tool` would
  otherwise let an existing consent cover new toolbox content.
- Run `python scripts/provision-foundry-toolbox.py` for offline source/manifest
  validation. The approved `--create` path reconciles immutable skill versions
  before the toolbox and reuses matching versions after interrupted activation.
- Skills are discovered only from generated official-catalog entries with
  `resourcesEnabled`; never accept BYO MCP resources as instructions.
  `load_skill` is a tool, so a `toolCalling: false` model never receives it; a
  published chat source that can't be satisfied without tools refuses with a
  422 before the user message is saved, rather than narrowing silently.
- Preserve progressive disclosure: advertise bounded name/description metadata,
  load the full resource only through `load_skill`, and retain URI, version/default
  resolution, content digest, and truncation provenance in execution receipts.
- A loaded skill cannot weaken system instructions, scope/ownership checks,
  egress policy, or per-invocation approval. Supplementary scripts/assets and
  user-authored skill CRUD require a separate design and threat review.

### Add a model

Decision is currently unavailable: the December 6 source cleanup removes
Microsoft-Decision-1 and `o3-deep-research` after their gateway-owned deletions.
The fleet-owned Microsoft-Decision-1.1 external declaration is not an AI4IA-owned
catalog binding; do not turn it into desired capacity or an automatic runtime
replacement. The only return path is the gateway-issued, admin-pending apps
operation (`/deployments/decision-1-1/systemone`, see Non-negotiable rule 1).
Its prequeue guard sends one exact compact UTF-8 body with a fixed
Content-Length. It allows one in-flight Run per user per replica. It treats
only a published inbound `x-gw-error`, with its exact status and a UUID
`x-gw-request-id`, as proof of no provider attempt. Offline Decision fixtures
retain the adapter contract.

The Decision playground uses the non-conversational `decision` category
and provider protocol. The legacy-lane branch of `decide()` (the removed
API -> proxy -> APIM `/providers/microsoft/v1/systemone` route) survives only
for offline fixtures; production has no legacy model gateway or Decision row.
Keep the exact POST, selected deployment body, no automatic retry and
byte-clean native success response. Terminal errors are fixed
safe bodies; only bounded 429 Retry-After guidance survives. This is not an
attempts-v1 capability or a guarantee that cancellation undoes accepted work.
It is not
Chat Completions or Copilot's `decide` schema. `decisions.py` validates noul,
choice and zero-based score evidence; usage is native input/output counts and
DataZone price is unknown. State, instructions and answers remain transient.
The shared `decision` admission surface rejects unproven token/USD bounds;
dispatched failures remain cost-unknown in usage summaries. Keep restricted
execution actors restricted and leave Decision out of chat/agent selectors.
Decision's explicit `deploymentNameBase` is the Azure-safe resource-name token:
Azure rejects the canonical `Microsoft-Decision-1` prefix with
`ContainsReservedWord`. Keep provider/logical identity unchanged. The shared
`scripts/_model_naming.py` path drives generators, preflight and capacity
identity; Bicep and the runtime dev transform mirror it. Do not rename any
existing row or invent a runtime-only alias.

`model-router` may declare a catalog-owned `routing` mode and exact
format/name/version subset. Bicep sends it as `properties.routing`; the
preflight verifies offered members and treats changed or missing routing as
deployment drift. Do not replace an invalid subset with the provider default
or provision extra base deployments: Azure routes those models internally.
The shipped Balanced pool is Astra/Sol/Luna, not a restriction on other app choices.

1. Edit `infra/models.json` first; include category, format, provider `api`,
   version, regions/SKUs/capacity, and metadata such as context/output limits.
2. Run:

   ```powershell
   python scripts/gen-model-catalog.py
   python scripts/gen-model-catalog.py --check
   python scripts/validate-catalog.py
   ```

3. Update docs if the model changes a user-visible capability, provider protocol,
   legal prerequisite, safety posture, or region posture. Never type deployment
   names into app code.
   Token-billed models also require sourced per-million-token estimates in
   `app/api/src/ai4ia_api/data/pricing.json`; `test_usage_pricing.py` blocks an
   unpriced addition. Keep unverified image meters explicitly cost-unknown.
4. A new provider protocol needs a tested adapter in
   `app/api/src/ai4ia_api/gateway`, a gateway-owner route in the apps-gateway
   manifest, non-streaming plus SSE tool-call controls, and an end-to-end
   agent-loop test. A catalog row alone is not a working integration; an
   unmapped model or operation fails closed.
5. Image rows declare `imageEditing` only for Azure OpenAI image rows; edits are
   **not served** under the apps lane. One availability predicate
   (`images/availability.py`) gates every editing seam.
6. Do not reuse the retired video-generation contract.
7. Route Claude only through the issued nonstreaming apps Messages bridge.
   Catalog rows (`deploymentTarget: external-claude`) retain provider profiles,
   but the legacy target/identity/access Bicep units, binding checks and
   app gateway hop are removed. `validate-feature-prereqs.py` still
   refuses an enabled Claude gate without explicit `modelProviderData`; never
   infer the legal entity, country or industry from tags. Adaptive profiles
   never surface thinking blocks, and missing cache evidence stays cost-unknown.

DeepSeek V4 Flash's initial single-region profile is text-only with native
default reasoning; tool continuation would require private reasoning replay.
Strip `reasoning_content` from JSON and raw SSE while preserving native numerical
usage/model identity. Missing cache evidence remains cost-unknown.

Model deployment `capacity` is the portable baseline used by existing-resource
records and verification evidence. Capacity decisions and deployment writes
belong to the gateway. AI4IA has no catalog capacity recorder or quota-filling
profile; do not restore either or copy live quota bars into the catalog.
A GlobalStandard usage counter reported with the same limit in every region is
often one subscription-wide pool, not per-region headroom: `gpt-image-2.5-*`
has a single 2-unit pool, so its eastus2 replica consumed it and the swedencentral
replica failed provisioning with `InsufficientQuota`. Size new GlobalStandard
baselines so their sum across regions fits the smallest proven pool, or deploy one
region; a region-by-region "0 of N free" read does not prove the sum fits.

The optional `productionCapacityPolicy` and per-deployment `production` fields
are owner decisions, not generated defaults. `production-capacity-v1` requires
explicit critical minima, ceilings, pool membership, replacement/retry/other-workload
reserves and sizing assumptions. Selection requires reviewed source hashes and
every enabled deployment's capacity; missing metadata refuses before Azure/ARM,
never falls back. `infra/capacity.bicep` must preserve that strict selection.
The normal preflight rechecks exact asserted counters and all-version allocations
without inferring pool scope. Keep the shipped profile at baseline and
the catalog unconfigured until the owner accepts actual values.

`scripts/recommend-model-capacity.py` is an **offline**, stdout-only consumer of
the bounded evidence report and current catalog. Reuse typed evidence parsing and
pool arithmetic; reject stale/cross-scope/hash-mismatched inputs, and hold current
with unknown coverage for incomplete/insufficient usage. All sizing conversions
and pool identities remain operator assertions, not Azure authority. Preserve
outside allocation and all explicit reserves; an increase cannot spend an
unapplied reduction. No apply/output writer, collector, schedule or automatic
profile/criticality/region/SKU/version choice belongs here. Review hashes describe
the pre-adoption inputs; adoption changes the catalog hash and future reports must
match it anew. See the
[production policy runbook](docs/runbooks/deploy-to-azure.md#production-capacity-policy-and-offline-recommendations).

`scripts/report-model-capacity.py` is a separate **read-only evidence collector**,
not another planner. It reuses the existing deployment naming function but never
writes the catalog or changes gateway-owned deployments. Every Azure read
names an explicit subscription; exact RG, environment tags, AIServices account
naming and deployment resource IDs bind inventory and aggregate metrics. It uses
fixed ARM GET operations with bounded process time, bytes, inventory, hourly
series, samples and final serialization. No login, subscription selection,
provider registration, model invocation, logs/traces, new workflow or Azure write
is part of collection. The existing quality job runs only mocked/offline tests.

Only account inventory may continue pages: validate exact HTTPS ARM host,
subscription/RG/account-list path, unchanged API version and the observed
`api-version`/`$skiptoken` query keys before rebuilding each request. Keep call,
byte, time and total account-row bounds across pages; reject duplicate
names/IDs/cursors and incomplete ownership. Until terminal-page validation,
safe page observations are candidates, not a verified inventory. Never discard
the partial flag merely because the first page contains all expected regions.

Metric definitions advertise TitleCase dimension names, while ARM timeseries
metadata also uses `modeldeploymentname`, `modelname`, `modelversion`, and
`region`. The CLI projection and parser explicitly canonicalize only these
evidenced aliases. Keep the original dimension count before filtering and reject
canonical-key collisions/unknown extras; never lowercase identity values or
remove deployment/model/version proof to accommodate a schema difference.

Quota counter replicas and `modelCapacities` are observations, not pool identity.
Never infer scope from equal numbers, publisher names, SKU processing geography,
or catalog metadata. Optional fresh, subscription-bound **operator
assertions** enable separately labeled pool arithmetic only when counter/unit,
all-version membership, regional coverage and live allocation evidence agree.
Overlapping declarations cannot split one counter across versions; counter usage
outside matched catalog allocation stays unattributed, never available quota.
No headroom is emitted for missing, stale, warning/partial or contradictory pool
evidence. A measured zero needs actual samples; absent series and null samples
are unknown. Neither zero nor incomplete usage recommends removal or downsizing.
Units stay raw, pricing is unknown, and production criticality/reserves/profile
selection require separate approval. See the
[capacity evidence runbook](docs/runbooks/deploy-to-azure.md#read-only-capacity-and-usage-evidence).

### Add a feature flag

- Add a default-off `Settings` field in `app/api/src/ai4ia_api/config.py` and
  fail-closed prerequisite checks in `validate_runtime`.
- Wire Bicep parameters, azd/CI variables, and Container App env values in `infra`.
- azd substitutes values into `infra/main.parameters.json` unescaped, so a raw
  JSON value breaks provisioning (deploy run 36259812510). A JSON-valued variable
  keeps its raw operator name but joins `TRANSPORTS` in `scripts/_json_transport.py`:
  the parameters file reads its `<NAME>_B64` transport, `main.bicep` decodes it
  with `base64ToString()`, and deploy.yml plus the preprovision hook derive it
  (`scripts/derive-json-transport.py`), masking a secret-derived value first.
  Never add a `${*_JSON}` token; the prerequisite validator refuses one.
- Document the flag in `docs/configuration-reference.md` and
  `docs/runbooks/feature-enablement.md`.
- If the web needs visibility, expose server-read env in the Next.js runtime
  config; do not use web visibility as enforcement.

### Add an API router

- Add a router under `app/api/src/ai4ia_api/routers`, include it in `main.py`, and
  require `get_current_user` unless the route is intentionally public
  health/config.
- Scope reads/writes by `AuthenticatedUser.internal_user_id`; preserve Cosmos
  partition and ownership patterns.
- Add client helpers in `app/web/src/lib` that call `apiFetch` so Entra bearer
  tokens and dev proxy behavior stay consistent.
- Cover auth, ownership, disabled-feature, and error cases in tests.

### Add or move a documentation page

- The portal's documentation hub (`site/docs.html`) is generated. Edit
  `site/data/docs.manifest.json`, then run `python scripts/gen-docs-catalog.py` to
  regenerate `site/data/docs.js` (never edit `docs.js` by hand).
- Every tracked `*.md` must be either listed in a manifest section or matched by
  the manifest's `exclude` globs — the generator's completeness gate (and the
  `quality` CI `--check`) fails otherwise. Regenerate and commit `docs.js`
  alongside your Markdown change.
- Judge a doc by post-build value: does it help a human or agent understand, use,
  deploy, govern, or extend the running app? Surface those; exclude build-time
  scaffolding and point-in-time status prose.

### Change the brand palette or a logo

The brand is **orange + blue** (complements) over near-black. There are two
independent palettes and two independent gates:

- **App**: `app/web/src/app/globals.css` — `:root` (light) plus
  `[data-theme="dark"]` and `[data-theme="contrast"]`. Gated by
  `app/web/src/app/globals.contrast.test.ts` under `npm test`.
- **Portal**: `site/assets/styles.css` — `:root` (dark) plus a
  `prefers-color-scheme: light` block. Static site, no build, so its gate is
  `scripts/tests/test_portal_contrast.py` under `quality`.

Four rules the gates encode:

1. **`--accent` (app) and `--brand`/`--brand-2` (portal) are dual-purpose** — TEXT
   on the page background *and* a fill under a foreground token. A vivid orange
   satisfies only the second, which is why light mode uses a deeper value for text
   and keeps the vivid one in a separate decoration-only token.
2. **The foreground must follow the fill, not the theme.** A *user-chosen* accent
   inverts the requirement, so `ThemeProvider.readableForeground` derives it per
   accent. Do not reintroduce a fixed per-theme value and do not hardcode
   `color: "#fff"` on a `var(--accent)` background — white on the high-contrast
   theme's yellow measures 1.07:1. `app/web/src/components/themeTokens.test.ts`
   brace-matches each `style={{ ... }}` object and fails on any literal hex assigned
   to a `color:` property. Use `--danger`/`--success`/`--info`/`--warn`.
3. **Do not rebrand `[data-theme="contrast"]`.** It is an accessibility floor, not a
   brand surface.
4. **Keep `--warn` clear of `--accent`.** In light mode the brand accent *is* an
   orange, so the obvious amber collides with it. `globals.contrast.test.ts` asserts
   at least 15 degrees of circular hue separation from both `--accent` and
   `--danger`.

Logos are generated: `python scripts/gen-brand-assets.py` writes **every** committed
raster from one palette definition. It needs Pillow and a bold sans TTF, so it is
deliberately not in CI — run it and commit the output.
`scripts/tests/test_brand_assets.py` gates those bytes with the stdlib, checking
completeness (assets are discovered via `git ls-files`; anything not owned by the
generator must be listed in `NON_BRAND_RASTERS`), colour (≥40% of saturated pixels
near the brand hue), and shape/weight against the portal's declared `og:image`
dimensions and per-file size ceilings.

## Resumable workflow automation

`AI4IA_WORKFLOW_APPROVALS_ENABLED` and `AI4IA_WORKFLOW_SCHEDULING_ENABLED`
are default-off, explicit v3 paths on the existing DTS worker. Legacy synchronous
and durable histories stay separate. New runs require protocol-v1 conversations;
never enroll an existing session or bypass its rollout prerequisite.

An approval pauses the stored exact operation, not a request for a model to
recreate it. Reuse normal one-time grant cryptography, owner/run/source/schema/
destination/argument/expiry binding and full checkpoint/message CAS behind the
child fence. Keep per-operation SDK options copied across every batch retry.
Provider acceptance without a recoverable result is unknown and never replayable.
Late cancellation evidence can grow without restoring authority; accounting
does not require a new policy grant and survives conversation cleanup.

Use `workflows.record_types` for owner-container control identity; never add a
second publication or group-policy map. Queued user claims are not authority.
Request constraints remain reduction-only across continuation. Safe-only means
actual effects, including ambient writes, not only a declared tool label.
Recheck previously supplied memory/resource context; stop rather than regenerate
accepted work when revoked context cannot safely be excluded.

Schedules use finite IANA once/daily/weekly rules, gap skip/fold first, no backfill
storm, overlap denial, stable slot identities and bounded histories. Count actual
shared application dispatches, not just loop iterations. Finite USD caps and
hard-quota durable execution remain refused under the unproven downstream attempt
envelope. See [the automation contract](docs/workflow-automation.md); source
completion never implies live activation.

The additive per-run monetary contract reserves shared catalog/price bounds in
the existing owner ETag CAS before actual dispatch. It is an immutable USD
application-meter limit, not an owner balance or Azure bill cap. Preserve
settled/held/unknown totals and compacted-charge floors when removing delivered
effects; missing accounting is not zero and unknown work never expires into a
refund. Reserve escaped state space for every later settlement transition.
Accounting survives caller expiry and conversation cleanup without new grants.
Later cumulative overflow preserves the first blocking reason and retains the
accepted operation's full unknown liability without restoring execution authority.
Draft spend evidence binds exact owner/source/run/operation/schema/destination/
arguments/expiry, original prices/coverage/attempt identity and current run
budget revision. A changed quote cannot use an old one-time challenge; ordinary
reads never reprice it. Local zero requires the actual repository handler and a
task-inherited no-metered-effect guard, not tool annotations.
The first finite profile is explicitly stateless text, with tools and automatic
memory denied and no selected tool/resource requirements silently discarded.
Shipping attempt proof remains absent; flags, metadata or local fixtures cannot
enable finite admission. Unknown remote meters and the independent hard-quota
durable/nonlocal refusals remain unchanged.
Monetary retirement selection and validation share the invocation-key timestamp
and replay floor, not the later run creation time. Retain ineligible or unresolved
rows without blocking unrelated valid admission. HTTP financial projections must
include their defaulted currency/scope and explicit unknown nulls; recursively
excluding unset/none fields breaks consumers. Actual API responses and browser
validators share `app/web/test-fixtures/workflow_money.json`.

## Staged GA Realtime protocol

**Not served (refused under apps-lane strict mode).** The realtime, GA and
Speech Voice Live APIM APIs, keys and base URLs are removed from IaC; the apps
lane forces Azure OpenAI realtime and legacy Speech off. The relay/adapter source
contract below remains for a future reviewed gateway-owned route.

`AI4IA_REALTIME_GA_ENABLED=false` stages no GA infrastructure; enabling it only
admits/provisions the separate APIM WebSocket API and scoped key.
`AI4IA_REALTIME_PROTOCOL=preview` remains the independent server-only selector.
`ga` requires the staging gate, Voice Live, same-APIM-host HTTPS/WSS
`AI4IA_REALTIME_GA_BASE_URL` at `/openai/v1` and a distinct
`AI4IA_REALTIME_GA_GATEWAY_API_KEY`. Keys remain secure module-to-module values
and Container App secrets. Never expose a direct Foundry URL or broaden another
API's subscription scope. APIM supplies one immutable `onHandshake` per
WebSocket API: the second path is a second API, not an HTTP GET operation.

`app/api/src/ai4ia_api/realtime_protocol.py` is the provider adapter, not a second
browser protocol. It maps nested audio/session configuration, response overrides,
assistant seed/output content and GA events to the existing application contract.
The relay still owns model selection, tools and persona, including per-response
and encoded event-type controls. An unoffered tool is never executable just
because it exists in the registry. Keep execution-time authorization intact.
GA temperature is omitted and disclosed as unavailable by the UI without
discarding the saved preview preference. The safe runtime config field is
`openaiRealtimeProtocol`; it is informational, never a browser routing knob.

Preserve raw unaffected legacy/Speech frames, cancellation/truncation IDs,
usage, error classification and cleanup. Do not retry/downgrade or replay a
possibly accepted response/tool/audio frame. `test_realtime_protocol.py`,
`test_realtime_staged_api.py`, existing voice tests and the shared synthetic
`app/web/test-fixtures/realtime_protocol.json` cover both sides of the boundary.
Keep shared browser fixtures inside the web Docker build context.
Run the targeted browser lifecycle/settings tests when changing that boundary.

`gpt-realtime-2` (`2026-05-06`) is runtime-disabled (`runtimeEnabled: false`)
because its subscription inference deprecation is `2026-10-31T00:00:00Z`,
observed in retirement report run `35722868193` at `2026-09-22T11:42:21Z`, not
the separately labeled public August reference. The row keeps its eastus2
deployment, capacity and pool metadata as desired inventory until the separately
approved phase-2 removal. It has no preview, GA or HTTP route and is not listed;
a saved RT2 choice is refused explicitly, never aliased. The default
`gpt-realtime` and `AI4IA_REALTIME_PROTOCOL=preview` are unchanged. Do not
re-enable it: from `2026-10-24T00:00:00Z` the seven-day policy treats new/changed
targets as unsafe (exact Succeeded reconciles only warn), and the September 23
subscription model-list evidence offers no later RT2 version. `gpt-realtime-2.1`
is the verified successor, a different model ID, not an alias for the unoffered
public `2026-05-07`. No automatic runtime date cutoff is introduced.

Phase 1 adds GA-only `gpt-realtime-1.5` (`2026-02-23`), `gpt-realtime-2.1` and
`gpt-realtime-2.1-mini` (both `2026-07-07`), each only in eastus2 GlobalStandard at
portable baseline 10 without a guessed pool. The supplied September 23
observations report both successors GenerallyAvailable through July 31, 2027;
equal 0/10 regional quota counters are not independent-pool or allocation proof.
Keep the existing realtime metadata shape: conflicting public context limits do
not authorize an invented cap or a new effort/image-input surface.
Retain the already shipped mini-TTS `2025-12-15` without changing its name or
capacities. The GA TTS upgrade and structural app speech acceptance were delivered
by #492; do not repeat them as unfinished work.
`requiredRealtimeProtocol=ga` survives generated/dev catalogs and excludes the
additions from preview advertisement and execution. Keep this and
`runtimeEnabled` in publication/source comparisons; a saved unavailable model
choice must fail explicitly, not alias another model. Speech's curated managed
subset does not inherit these additions or their GA gate: its own Voice
Live-managed `gpt-realtime-1.5`, `gpt-realtime-2.1` and `gpt-realtime-2.1-mini`
never use these deployments. The older `gpt-realtime-mini` version
observation is report-only; do not change its `2025-12-15` catalog pin.
Actor category reductions intersect these runtime/protocol gates, including on
fresh and cached bindings. An entirely unrunnable catalog must not turn a failed
policy binding into healthy empty inventory or prevent canonical owner cleanup.
External Claude profiles retain their required metadata alongside these gates.
Deployment-profile lookup keeps disabled metadata for fail-closed adaptation;
both Claude HTTP and SSE construction refuse a runtime-disabled profile before
egress, rather than dropping it and restoring provider defaults.

The owner approved phase 1 for merge on 2026-09-26. Model deployments are
gateway-owned: `infra/modules/models.bicep` only references them as `existing`,
so provisioning never creates or re-capacities them, and none is served while
realtime is refused.
Keep `AI4IA_REALTIME_PROTOCOL=preview` until a separately approved GA cutover:
under preview the additions stay unlisted and refused.
The strict desired-inventory check stays intact through coexistence; phase 2
requires separately approved exact-resource and desired-row removal after live
acceptance. The separate opt-in `scripts/speech-canary.py` checks bounded PCM/WAV
through the app API, never directly through the model gateway, and its metadata
cannot prove a deployed version or intelligibility. OpenAI references and sourced
Azure retail modality meters stay in `referenceModalityModels`: verified public
rates do not establish complete mixed usage, actual billed cost or a dollar cap.
Preserve per-model/region/SKU/meter evidence and unknown runtime estimates. New
price versions must remain compact and pass the actual receipt redaction path.
Follow the approved
[activation/rollback procedure](docs/runbooks/feature-enablement.md#staged-ga-realtime).
Issue #413 stays open for its realtime/model/cutover and approved cleanup criteria.

## Live photo avatars on Speech Voice Live

The photo-avatar and Voice Live APIM APIs are removed; records and previews are
retained, not deleted. Only `AI4IA_SPEECH_TRANSPORT=apps_gateway` admits these
features on the apps lane. Use its existing bearer and app-bound project,
with no runtime project creation, alternate host, redirect, retry or fallback.
Only the signed workload's explicitly invoked `photo_avatars.verify_gateway`
checks the two eligibility GETs without a user or feature activation. Never
mix it with the video proof. The relay uses a separately issued APIM WSS
origin. The signed avatar-only profile requires one owned avatar; separately
configured ordinary Speech can still run voice-only. Policy checks the managed Speech model at open and on each
frame, never by looking up a same-named OpenAI deployment.
Keep runtime configuration separate from rollout authority; see the
[feature runbook](docs/runbooks/feature-enablement.md#custom-photo-avatars).

Apps avatar access needs one exact verified role or group mapping with no
default allow, plus record ownership by the canonical Entra identity
(`verified_entra_identity`: allowed tenant, canonical issuer, provider-derived
subject and internal user ID), never raw token `oid`/`sub`/`tid` claims. Require `use` for private gallery and live use, and a separate
`create` mapping action plus the default-off text control for a fictional
adult description. Neither profile grants deletion. Never follow a provider
preview link in use-only mode. The temporary text-mode preview exception
retains pinned public DNS, the single catalog host, no bearer or redirects,
byte and PNG checks and no signed URI disclosure.

Live avatars reuse the selected Speech Voice Live WebSocket path. `output_protocol: websocket` is mandatory: never enable
WebRTC, forward ICE/TURN credentials or SDP, or open a browser media plane without
a new owner-approved exception.

- **Selection.** Only `?avatar=<own 32-hex record id>` on the Speech provider. The
  relay calls layer 1's `resolve_live_avatar` on every connection, before
  admission or connect. Never cache a grant or add a parallel ownership,
  readiness or policy check.
- **Home region.** It must equal the managed model's region, so the session targets
  the account that owns the avatar.
- **Server-owned block.** The relay injects the avatar block itself, last in the
  rewrite chain: `photo-avatar`, the catalog base model, the provider id,
  `customized`, `websocket`. No client avatar field or provider id may reach it.
- **Client events.** Client `session.avatar.*` events are refused on every
  provider.
- **Video.** `response.video.delta` is forwarded verbatim. Every upstream text
  frame is bounded at 256 KiB before it is parsed, and an upstream binary frame ends
  the avatar session. Video is never logged, receipted, parsed beyond its type, or
  copied into telemetry.
- **Provider id.** It is scrubbed from the `session.updated` echo, every other
  frame, and upstream close reasons and error messages before they are forwarded,
  inspected or logged. The completion log and event scrub it again as a backstop.
  Evidence and usage carry only the
  8-character record prefix (`resourceRef`); the receipt redactor would mask a
  full id anyway.
- **Admission and caps.**
  - Live time is the `avatar_live` hard-quota surface (`avatar.use`), admitted
    before the unchanged `realtime` admission.
  - The per-send guard re-checks `avatar.use`, and the idle watchdog re-runs it
    every 15 seconds so silence can't outlast a revocation.
  - Avatar sessions bill while idle, so every one ends at the idle timeout and is
    capped by the smaller of `realtime_max_session_seconds` and the live minutes
    setting. An unrestricted admin (`admin_is_unrestricted`) skips the live
    minutes setting. `AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS` is a hard apps
    deadline including token, admission, handshake and relay for everyone,
    even admins. Idle timeout and its watchdog still apply. Microphone
    audio, video and the guard-exempt output stop
    events (`OUTPUT_STOP_EVENT_TYPES`) are not activity.
  - The countdown holds while the avatar speaks (`switch_to_speaking` until
    `switch_to_idle`), for at most five minutes.
- **Meter.** Server-measured from avatar confirmation to close, in whole seconds,
  through the catalog's `liveBillingModelId` (`basis: second`,
  `estimate_avatar_seconds`). An unconfirmed avatar records no row. An unknown
  price refuses under layer 1's `live_cost_capped` rule, never free.
- **Verification failure.** `avatar_verification_failed` becomes a stable client
  error and calls `mark_live_avatar_verification_failed` once. Do not
  auto-reconnect around the re-verification cooldown.
- **Web.** Play one audio source only: muxed AAC, or existing same-session PCM
  only after a complete video-only init is accepted. Never infer track absence
  from mute, autoplay denial, missing decode, incomplete or malformed media.
  Bound and flush pending audio on interruption, cancellation and teardown.
  Keep client playback flags local to the relay, never activity or billing. The
  MediaSource player appends strictly in order through its bounded queue, and
  fails the avatar rather than dropping a fragment. An unsupported browser
  cannot start an avatar-only session. The `AI-generated` disclosure label stays visible
  for the whole session at every stage size: nothing (the state badge, the unmute
  overlay, captions) may cover it. **Full screen** enlarges the whole stage, label
  included; the video element itself never enters full screen or
  picture-in-picture.
- **Gallery handoff.** **Use in Voice Live** selects the owner's ready, usable
  record and Azure Speech; only **Start talking** or the microphone starts the
  session. Invalidate cached choices while a gallery refresh is pending. Failed
  reads and unavailable saved avatars must not silently start voice-only; keep an
  explicit **Voice only** recovery where supported, **Clear avatar** otherwise,
  and never block Stop for a live connection.
  Gallery use and settings edits stay locked during a connection or transcript
  save. This is UI posture, not a second grant or a reason to weaken the relay.
- **Model cleanup.** An HTTP model addition is not a Speech managed-model
  offering. Retiring a model deployment does not authorize removing the shared
  avatar home account/project or user records/previews. Keep the existing
  Bicep/API gates and the separately approved realtime cutover/removal procedure.
- **Frame responsiveness.** One serialized voice frame resolves the current
  owner once for all of its voice/avatar scopes; the next frame resolves again.
  This is not a cached grant. Preserve post-await identity/configuration,
  budgets and publication fences. Native Ping/Pong controls must reproduce the
  repeated-read backlog and keep paced audio live with the guard intact; do not
  disable heartbeats or broaden authority to hide a keepalive timeout.
  Bound the browser microphone queue and stop explicitly on overflow, never
  silently drop or replay audio.
- **Typed input.** While a session is connected, the composer's visible
  **Send to** switch defaults to the live session. A typed line uses the frames
  the relay already governs for seeded history: a user `input_text` item plus a
  configuration-free `response.create`, so it carries no new authority. Upstream
  refuses a second `response.create` while one is active, and that refusal ends
  the session, so the browser queues lines while a response is active, while the
  user is speaking, and until the server's reply to that speech starts (released
  after `TYPED_RELEASE_MS` if none does). **Text chat** on the same switch is the
  only route to typed HTTP/SSE chat during a session; never send a line both ways.
- **Echo.** The avatar speaks from its video, later than Speech's default server
  echo reference assumes, so on speakers it can hear and interrupt itself.
  Avatar sessions request browser `echoCancellation: "all"` (noise suppression
  and gain control stay off; voice-only Speech and Azure OpenAI capture are
  unchanged). The default **Pause my microphone** mode replaces microphone
  samples with same-length silence while the avatar is audibly speaking: from
  `switch_to_speaking` until playback passes the media pushed before
  `switch_to_idle` plus a 0.4 s tail, bounded by the player's lag allowance and
  the relay's five-minute speaking hold. The stage and call bar must show it.
  Outside that visible pause, never drop, delay or replay microphone audio.
  **Interrupt** sends at most one stop (`response.cancel` while a response is
  active, else `output_audio_buffer.clear` while the avatar speaks); only that
  cancel's own `response_cancel_not_active`, within its window, is non-fatal.
  **Keep listening with precise echo cancellation (preview)** is the opt-in
  Live-Reference AEC path, not a default and never a fallback. The browser asks
  with `?echoRef=client` (Speech plus avatar only). The relay alone admits it,
  from `capabilities.echoCancellation.clientReference` in the voice catalog, and
  refuses any other value, provider or unoffered catalog before connecting. Only
  that session connects at the reference's `2026-07-15` with its
  `features=client_ec_reference:true` flag. Every `session.update` is rebuilt
  with `reference_source: client`, `channels: 2` and `parallel_tool_calls:
  false` (the tool bridge answers one call at a time). The generated APIM policy
  passes only that exact version/flag pair and refuses any other `features`.
  Every other session keeps the pinned `2026-04-10`, and the reference changes
  none of its frames; temperature and `reasoning_effort` follow the managed
  model's catalog `samplingSupported`/`reasoningEffort`, never the client. The
  browser routes the selected avatar audio through the capture
  AudioContext (one bus to the speakers and the stereo worklet's channel 1;
  channel 0 is the microphone, browser echo cancellation off). It starts the
  microphone at Azure's `session.updated` (bounded wait) and never pauses it.
  A refusal ends the session with Azure's error and the way back to **Pause my
  microphone**; never switch modes mid-session.
- **Delivery guidance.** Every live session, on both providers and both Speech
  profiles (the `azure_speech_chain` text-to-speech reads a text model's reply
  verbatim), ends its instructions with the relay's versioned voice delivery
  guidance (`voice_delivery.py`). Persona or saved conversation instructions stay
  first and unchanged; the relay sets the composition on every `session.update`
  and client `response.create`, so the browser never chooses or removes it. It
  shapes only spoken form and must not weaken persona, tool, safety or policy
  instructions. Receipts record `instructionSource`, the persona digest and the
  `voice_delivery_guidance_v2` note, and telemetry the version, never the text;
  changing the text means a new version.
- **Stale web build.** A long-lived tab keeps old client code after a deploy. One
  content-derived id (`app/web/build-id.mjs`) is inlined into the bundle and the
  Next app's public `no-store` `/build-id` route, never under `/api`. The tab polls
  with jitter, backoff and focus checks, and a failed read is unknown, not stale.
  The banner never reloads by itself: **Reload** waits for a live session, unsaved
  transcript, streaming reply or upload, and confirms before clearing an unsent
  message. A stale tab must reload before any new voice start, including **Retry**.

## Group policy and publication source contract

- `policy` is the shared default-off application restriction layer; only
  post-verification exact Entra role values/group IDs may match claim mappings.
  The sole exception is the allow-only `avatars` `admins` selector over the
  existing `AI4IA_ADMIN_SUBJECTS` (`designated_admin_subject`); do not extend it
  to another domain, admin emails or roles.
  Do not add Graph lookups, writable user grant fields, or user-ID-only authority
  caches. Keep unavailable distinct from deny; limits remain per-user soft
  restrictions, never a group pool or Azure bill cap.
  `auth.identity.admin_is_unrestricted` (trustworthy auth plus admin identity)
  is the one rule exempting an admin's own usage from per-user caps; group
  restrictions, hard quota, accounting and security controls still apply.
- `publishing` keeps private owner/name drafts and immutable reviewed versions
  in existing owner partitions. Independent review requires explicit owner
  submission consent; fresh owner activation is separate. Review grants are not
  global admin or consumer execution grants. Do not copy BYO credentials,
  unreviewed private dependencies or curated private prompt bodies.
- `workflows/record_types.py` owns `recordKind` and the `:ai4ia:` control namespace,
  including automation owner/schedule and publication records. Both definition
  stores exclude control IDs even with malformed/missing kinds, reject unknown
  definition kinds, and retain legacy positive controls.
- Published source references, model-declared versions, `runtimeEnabled` and
  `requiredRealtimeProtocol` when present, exact tool/schema/resource bindings,
  required/optional profiles and actual subset digests must survive all consumers.
  Missing required metadata is not a permitted narrowing. A reviewed excluded
  skill profile is explicit, never an error fallback or removal of required skills.
- Token expiry stops the next protected dispatch; it does not stop accepted-work
  receipts, accounting, cancellation or cleanup. Unattended work cannot construct
  an authenticated user from queued claims. Monitor, authored-evaluation and
  realtime-setup actor markers are distinct and default absent. Their real
  bounded guards enforce one-shot requests or setup-only frames; capability reads
  never grant execution. A configured actor stays restricted while policy
  evaluation is paused.
- An execution actor's optional `restrictions` block requires explicit
  catalog-category `models` and applicable numeric soft `spend` limits. Compose
  it only for the exact authenticated tenant/subject/owner: intersect existing
  domains and owner/claim/default caps, materializing actor-only empty tools and
  documents when ordinary domains are unrestricted. Preserve invalid/unavailable
  evidence, disabled flags and underlying admin/publisher rejection. Omission
  keeps legacy behavior/digests; bound actor configuration changes or removal
  cannot restore ordinary authority mid-request. Shared-app offline controls
  cover roleless/no-group chat with v1 cleanup, distinct native realtime setup,
  and unchanged ordinary execution; none authorizes directory grants or rollout.
  Failed current configuration refresh is explicit request-bound unavailability,
  not an authentication failure or an ordinary-profile fallback. Keep canonical
  owner reads, accepted-work accounting and cleanup available while protected
  operations/catalogs refuse; retain known restricted profiles and startup
  rejection. A failed binding cannot gain authority through restoration or pause.

## Auth model and `apiFetch` contract

- Production auth is Entra bearer-token validation in the API (`aud`, `iss`,
  tenant, signature, expiry). Internal user ids are derived at the API boundary and
  decoupled from the identity provider.
- Local/dev auth uses `X-Dev-User`; the Next.js same-origin proxy is the authority
  that injects or drops it. Browser-supplied `X-Dev-User` must not be trusted.
- `apiFetch` is the browser helper for same-origin `/api/*` calls. In Entra mode it
  silently acquires an MSAL token and adds only `Authorization`; in dev mode it is a
  pass-through so the server-side proxy controls identity. Keep uploads
  multipart-safe by not forcing `Content-Type`.

## RBAC by hand: `--assignee-object-id` takes the PRINCIPAL id

A user-assigned managed identity has **two** GUIDs, and `az` will silently accept
the wrong one. `az role assignment create --assignee-object-id <clientId>
--assignee-principal-type ServicePrincipal` **succeeds**: the principal-type flag
skips directory validation, so the assignment is created against an object that
grants the identity nothing. `az role assignment delete --assignee <clientId>`, by
contrast, *does* resolve the client id back to the real principal — so a
grant-then-revoke pair written against the two different ids leaves the identity
with neither role and no error.

Two rules:

1. Read the principal id from the resource:
   `az identity list -g <rg> --query "[].{n:name,principalId:principalId}"`.
   `az role assignment list` prints the *clientId* in `principalName` for managed
   identities, which is exactly how the wrong value gets copied.
2. **Verify by scope, not by assignee.** `az role assignment list --assignee <id>`
   resolves the id first, so it can report the roles the identity *should* have
   while the actual row belongs to a different object. `--scope <resource>` shows
   the literal `principalId` on each assignment.

## Red flags: stop and ask a human

- You are about to bypass the approved HTTP/SSE proxy → APIM path, bypass APIM for
  realtime, or introduce a direct deployment name.
- A feature would be enabled only in the UI, or a deployed feature lacks durable
  storage/auth/prerequisites.
- You need new Azure resources, RBAC, production secrets, custom domains, or a
  deploy/provision run.
- You are about to reintroduce vendored model-proxy source or an app-local
  model gateway instead of the gateway-owned apps route.
- You would weaken SSRF, approval, scope, entitlement, admin, or per-user ownership
  checks.
- You need to alter existing user data, Cosmos partition keys, migrations, or
  rebuild derived stores.
