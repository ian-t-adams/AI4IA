# Document & Multimodal Understanding

AI4IA has two document paths:

1. **Per-session attachments** (`/api/sessions/{id}/documents`) extract capped
   local text and inject it into that session as untrusted context.
2. **The cross-session library** (`/api/library`) stores user-owned documents,
   enriches them with Content Understanding, indexes chunks for retrieval, and
   exposes governed tools over ready documents.

The library is feature-gated by `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED` /
`documentUnderstandingEnabled`. When disabled, the API refuses library routes and
the web app hides the library.

The chat composer's **Attach** uses the library when enabled, including for
text, images, audio and video. Otherwise it uses session attachments.
The app uses `pending` internally while saving the bytes. It persists a new
manifest as `stored`. Analysis changes the status to `analyzing`, then
`ready` or `failed`. Re-uploading the same file with the same analyzer can
retry failed analysis.
Removing a selection from a chat does not delete the library document.

Selection is distinct from readiness: a fresh upload is associated while it is
stored/analyzing, remains visible if processing fails, and automatically becomes
effective context when it reaches `ready`. Missing/null selection on a legacy
session means all accessible ready documents; explicit `[]` means none; a non-empty
list limits retrieval and document tools to those sources.

## Pipeline

```mermaid
flowchart LR
  U[Upload] --> API[/POST /api/library/documents/]
  API -->|sha256 + analyzer| DEDUPE{cached?}
  DEDUPE -->|yes| COS[(Cosmos manifest)]
  DEDUPE -->|no| BLOB[(Blob original)]
  API --> QUICK[Local quick text summary]
  BLOB --> CU[Content Understanding or selected Mistral OCR]
  CU --> PARSED[parsed.md + grounded fields]
  PARSED --> CHUNKS[chunk + embed]
  PARSED --> MEDIA[media timeline for audio/video]
  CHUNKS --> VECTOR[(Azure AI Search)]
  COS --> CHAT[summary cards + RAG context]
  VECTOR --> CHAT
  PARSED --> TOOLS[fetch_document / process_document]
```

Most uploads return a manifest before enrichment finishes. Synchronous preview
waits for analysis. Only `ready` documents contribute to chat, retrieval, tools, media
playback, memory save, or sharing.

`GET /api/attachments/capabilities` reports the configured generic limit
(`AI4IA_DOCUMENT_MAX_UPLOAD_BYTES`, default 50,000,000 bytes). Session uploads
accept **10 MB** (10,000,000 bytes). Only library uploads on the apps gateway's
Content Understanding route take the smaller of the configured limit and
**42 MiB** (44,040,192 bytes). Check `GET /api/library/summary` for that limit.
Exceeding a route's limit returns HTTP 413. Some analyzer labels and errors
use MB for MiB.
Individual analyzers can impose smaller limits. The default retention limit
is 200 documents per user (`AI4IA_DOCUMENT_MAX_PER_USER`); zero means unlimited.
An unrestricted admin has no per-user document cap.

## Storage model

- **Cosmos `userDocuments`**: canonical manifest, partitioned by `/userId`.
  Includes filename, modality, size, content hash, status, analyzer id, summary,
  sources, chunk count, versions, annotations, `visibility`, and email ACL.
- **Cosmos `analyzers`**: built-in analyzer descriptors and user analyzer records.
  Built-ins are not persisted as user records and cannot be shadowed.
- **Blob Storage**: raw bytes, `parsed.md`, `chunks.jsonl`, media timeline
  sidecars, and versioned/exported artifacts under a user/document prefix.
- **Azure AI Search**: derived document chunks, required for enabled libraries
  outside local. Provides hybrid vector + BM25 retrieval with optional semantic
  reranking.
- **Memory store**: explicit save-to-memory promotes a ready document's summary
  and bounded excerpts into the user's memory backend; forget/delete cascades
  remove those derived memories.

Only `AI4IA_ENV=local` may select an in-memory chunk store when the Search
endpoint is omitted. Enabled libraries in both `dev` and `prod` require a
configured HTTPS `AI4IA_SEARCH_ENDPOINT` and a catalog-resolved embedding
deployment selected by `AI4IA_MEMORY_EMBEDDING_MODEL`, in addition to Cosmos,
Blob and Content Understanding. Invalid configuration refuses API startup.
The normal azd preprovision hook rejects `documentUnderstandingEnabled=true`
with `searchEnabled=false` before ARM can change resources.

Shared/per-user Search index mode remains configurable; owner and accessible
ready-document filters apply in either mode. There is no runtime switch to an
in-memory store, other tenant index, or different embedding model.

## Retrieval and tools

- **Tier 1:** summary cards for ready accessible documents.
- **Tier 2:** top-k RAG chunks, nonce-fenced as untrusted context.
- **Tier 3:** `fetch_document` for full/partial parsed Markdown.
- **Compute:** The apps gateway does not serve `run_code`, `export_document`
  or `analyze_attachment`. The API forces library and inline compute off.
  In a separately configured non-strict profile, library compute sends parsed
  text by default. `AI4IA_CODE_INTERPRETER_RAW_FILES_ENABLED=true` sends
  supported originals instead; unsupported, oversized or failed uploads fall
  back to text. Inline compute uses the original short-lived attachment.
- **Processing:** `process_document` produces bounded inline output or a durable
  markdown artifact.
- **Media:** audio/video timelines and span-id citations (`[[cite:S1]]`) open the
  web media player at the cited timestamp. The id resolves to the span's own
  `documentId` and start offset, so two ready documents sharing a filename no
  longer collide; rows written before that change still carry the older
  `[[cite:FILENAME@MM:SS]]` token and still resolve by name.

All tool paths re-check ownership/access, require `ready` status, apply caps, and
sanitize untrusted strings before returning them to the model.

### Retrieval availability is not configuration validity

Startup validates configuration without querying Search. A later Search query
failure produces `library_retrieval_unavailable`, not a successful zero-result
search. When searches for some accessible owners succeed and others fail, their
successful excerpts survive with `library_retrieval_partial`. An embedding
failure is also unavailable. A successfully queried empty result carries neither
failure code.

The model receives a bounded, server-authored availability notice alongside any
usable summary cards and excerpts. The existing execution receipt retains the
safe code in `notes` and marks coverage `partial`, even if the prompt budget
drops the library block. Chat displays that warning without requiring the user
to expand the receipt. This records the retrieval outcome at that turn, not
current service health or a complete inventory of library contents.

Plain chat and authentication continue when their own dependencies are healthy.
Canonical manifests, summaries, the Conversation Inspector's document inventory,
and ownership-gated `fetch_document` / parsed-source reads do not query Search.
The inspector's indexed chunk counts describe stored ingest metadata, not a
live Search health result. A semantic-reranker failure still falls back to hybrid
on the **same** Search backend under the existing bounded circuit breaker; a
failure of that query is reported unavailable rather than silently ignored.
Application outage logs contain fixed reason codes, never provider exception
bodies containing query or source payloads.

### Adopting the stricter nonlocal contract

Before deploying this version to an environment relying on nonlocal in-memory
retrieval, obtain approval to enable/provision Search and confirm the embedding
model resolves, **or disable the document library** (and dependent compute/preview
flags) before upgrading. Existing Search-enabled environments should retain their
endpoint, tenancy mode and embedding configuration. This change performs no
provisioning, resource/SKU/RBAC changes, migration, index deletion or reindex.
If derived chunks must be rebuilt after provisioning Search, that is a separate
approved operation, not automatic failover. Record configuration compatibility
and an approved rollout's retrieval/source-access evidence before closing rollout
work; a passing local test or an already-configured production endpoint is not
rollout evidence.

## Alternate parsers: Mistral Document AI / OCR

`mistral-document-ai-2512` and `mistral-ocr-4-0` are catalog deployments and
explicit built-in Analyzer choices. They are image-to-text models, not
conversational models: the API accepts PDF and supported image input, enforces
at most **30 pages and 30 MiB** (31,457,280 bytes), and calls the gateway's
`/deployments/{deployment}/document/ocr` operation (GR-1). With
`AI4IA_APPS_GATEWAY_DOCUMENT_OCR_LARGE_BODY_ENABLED=false`, the 1 MiB request
limit leaves just under 768 KiB for the source after base64 and JSON overhead.

Per the gateway's 2026-12-14 retirement decision, `mistral-document-ai-2512`
retires 2027-02-15 and `mistral-ocr-4-0` becomes the default/selected OCR
target: `resolve_deployment()` prefers its US Data Zone deployment (SKU
`DataZoneStandard`, catalog-reported residency `us`), whose gateway-confirmed
physical deployment name — sent verbatim as the request body's `model` field,
since the gateway resolves the deployment purely from the operation's path
segment — is `mistral-ocr-4-0-dz`. `mistral-document-ai-2512` remains a
selectable fallback parser only while the gateway keeps it issued.

Mistral is a selectable parser, not a second canonical store. Its synchronous
`pages[].markdown` response is normalized into the existing `CUResult` and then
uses the identical `parsed.md` / manifest / chunk / embed / search path as Content
Understanding. The manifest persists the analyzer id plus provider, model/version,
deployment, region, SKU, data zone, residency, and returned page count. Analyzer
selection remains part of the content-dedupe key and ownership, retry, deletion,
and rebuild semantics do not change.

Usage is metered by returned page count rather than invented token counts. The
best-effort Global Standard list-price estimates are $3/1K pages for Document AI
2512 and $4/1K pages for OCR 4; OCR annotation pricing is not applied because the
app does not request annotations. These are estimates from the Azure Retail Prices
API, not billing records.

Microsoft Learn's Foundry capability table currently lists `en`, while Mistral's
provider material claims broader multilingual coverage. Treat the deployed
language contract as unverified until live fixtures prove it; the app does not
promote the provider marketing number.

Content Understanding remains the automatic default because it handles documents,
images, audio, and video through one durable pathway. Mistral is never a silent
fallback, so a provider outage cannot change a document's parsing semantics.

## August 2026 Content Understanding update

The production default remains the refreshed **CU 1.0 GA** API
(`2025-11-01`). Existing `prebuilt-*Search` ingestion automatically receives the
new grounding efficiency and confidence model, and the resource defaults now map
both the prebuilt aliases and the direct `gpt-5.2` /
`text-embedding-3-large` model names to the exact primary deployments.
Postprovision reads `supportedModels` from `prebuilt-documentSearch` and fails
unless those two models are advertised.

Although CU now supports a broader GPT-5 family, AI4IA deliberately selects
GPT-5.2 `2025-12-11`: it is the only current AI4IA catalog deployment whose
model/version exactly matches the CU supported-model contract. GPT-5.1,
GPT-5.4, mini, nano, and future GPT-5.5 choices are not inferred from similar
names; add them only after the exact CU-supported version is deployed and the
same postprovision contract verifies it.

When `cuPreviewEnabled` is explicitly on, the Library adds:

- **Read (synchronous preview)** — immediate in-memory OCR with no polling.
- **Layout (synchronous preview)** — immediate document structure, tables,
  figures, signatures, and embedded metadata.
- Five preview tax analyzers for 1041, 1120-S, 1065, and 8865 Schedule K-1
  forms plus Minnesota M1.

Read and Layout use `2026-06-01-preview`, carry no SLA, accept at most
**10 MiB** (10,485,760 bytes) and process at most five PDF pages.
Unlike normal enrichment, the upload request waits for their
terminal result. The automatic analyzer never silently switches to preview.

Because the request waits, the synchronous path takes the *same* admission
control as background enrichment — the shared pending cap and the four-way
concurrency semaphore — so concurrent synchronous uploads cannot open unbounded
concurrent CU calls. It waits only briefly for a slot
(`INLINE_ENRICH_ADMISSION_TIMEOUT_S`, because a user is holding the
request open); if none frees up the upload settles as retryable rather than
hanging. Deleting the document while its synchronous analyzer is still running
returns **404**, and turning preview off while a preview-analyzed document is
still awaiting enrichment **fails** that document instead of quietly re-analyzing
it with the default analyzer.

Every CU result now persists a bounded owner-scoped `analysis.json` sidecar with
structured fields, source/confidence evidence, signatures/metadata, warnings,
usage, and content-filter records. The library card surfaces evidence counts and
average confidence; **Evidence** opens the detailed response through an
**owner-only** gate — a shared reader can read and cite the document but cannot
fetch its evidence sidecar. Model tokens and page meters are recorded in the
usage ledger instead of treating CU as an unpriced unknown call. CU page meters
are priced per minimal/basic/standard tier (the synchronous `*Inline` variants
fold into those same three rows), contextualization is billed as two independent
tiers taken from the service's own `contextualizationTokens` and
`advancedContextualizationTokens` usage properties rather than from a locally
authored analyzer label, and GPT-5.2 and embedding token rows use their existing
model prices and exact deployment names.

**Agentic mode remains operator-gated.** It appears only when an existing remote
analyzer id is supplied. The `agentic.*` workflow resolution and the 400K TPM
floor on the primary GPT-5.2 deployment are **provisioning-time** checks
(`scripts/validate-feature-prereqs.py` and `scripts/postprovision.ps1`); the API
does not re-verify them per request, so setting the analyzer id directly on a
running container bypasses them. The portable baseline is 50K TPM and cannot
meet the floor. Gateway-owned live capacity must still be checked, and sufficient capacity
does not make the feature available without an explicitly configured analyzer.

The announcement's semantic chunking feature belongs to the Azure AI Search
Content Understanding **skill** (`2026-05-01-preview`). AI4IA does not use that
indexer skill: it owns canonical Markdown, deterministic chunks, embeddings, and
rebuild semantics in the API. This release therefore does not silently replace
existing chunks or mix a second indexer into the canonical pipeline.

### Analyzer-call guarantees

Four properties hold for every outbound analyzer call, CU or Mistral:

- **Entitlement is re-checked immediately before provider IO, not only at
  upload.** Enrichment is queued work, so the account that was entitled when the
  file was accepted may be disabled by the time the analyzer actually runs. A
  disabled owner (403) aborts the crack before any bytes leave, and the attempt
  is recorded with `provider_completed=false` so nothing is metered as spend.
  Rate/budget limits (429) deliberately do **not** re-apply — they are admission
  concerns, and re-applying them would fail work already accepted.
- **Only pages the service metered are billed as pages.** Content Understanding
  `contents` are timed segments for audio/video, so the display page-count
  fallback is not a billing signal; CU page units come solely from its own
  `documentPages*` meters. Mistral's contents *are* pages, so it keeps the count.
- **`Canceled` is terminal.** A cancelled operation ends the poll loop with the
  real outcome instead of being polled until the budget expires and reported as
  a 408 timeout.
- **`Retry-After` is honoured** when the service sends it, clamped to 30s per
  sleep so one bad header cannot consume the whole poll budget.

Read endpoints are deliberately **not** gated on entitlement. The disabled-account
gate guards spend (upload, memory writes, analyzer creation); a document, its
media timeline, and its evidence sidecar are already-paid output, and gating only
some of them would break the evidence viewer without creating any real boundary.
Ownership and sharing checks still apply to every read.

Outside `local`, the effective CU endpoint must use HTTPS without embedded
credentials, query or fragment. On the apps gateway, the API ignores
`AI4IA_CU_BASE_URL` and uses the issued route and lane token. See the
[Content Understanding contract](runbooks/gateway-ownership.md#content-understanding-contract).

## Sharing and privacy

Documents default to `private`. Owners can set:

- `shared` with an email ACL.
- `public`, which means tenant-authenticated users can open the document; it is
  not an anonymous public link.

Shared documents are searchable/openable by grantees through the same access gate.
Annotations and saved memories remain owner-private and never travel with a share.

## Configuration

Core flags and knobs (these are the **runtime settings** the container receives,
not repo variables — see
[configuration reference](configuration-reference.md#feature-flags-and-prerequisites)
for which of them a repo variable can actually change):

- `AI4IA_DOCUMENT_UNDERSTANDING_ENABLED`
- `AI4IA_CU_BASE_URL`, `AI4IA_CU_API_VERSION`, `AI4IA_CU_AUTH_MODE`
- `AI4IA_CU_PREVIEW_ENABLED`, `AI4IA_CU_AGENTIC_ANALYZER_ID`,
  `AI4IA_CU_COMPLETION_MODEL`
- `AI4IA_DOCUMENT_BLOB_ACCOUNT_URL`, `AI4IA_DOCUMENT_BLOB_CONTAINER`
- `AI4IA_SEARCH_ENDPOINT`, `AI4IA_SEARCH_INDEX_NAME`,
  `AI4IA_SEARCH_INDEX_PER_USER`, `AI4IA_SEARCH_SEMANTIC_RANKING`
- `AI4IA_MEMORY_STORE`, `AI4IA_MEMORY_DOCUMENT_MAX_ITEMS`

Outside local, the library requires Cosmos session storage, a Blob account
URL, Search, an embedding deployment and Content Understanding. On the apps
gateway, check the manifest's `contentUnderstandingPath` and the Blob URL
even if a startup error names `AI4IA_CU_BASE_URL`. Only other lanes use that
setting.

Local or legacy non-strict profiles only (no IaC bindings): both compute
modes require a Responses API endpoint and model. The apps gateway disables
both modes regardless of these settings.

- `AI4IA_DOCUMENT_COMPUTE_ENABLED`
- `AI4IA_CODE_INTERPRETER_BASE_URL`, `AI4IA_CODE_INTERPRETER_MODEL`
- `AI4IA_CODE_INTERPRETER_RAW_FILES_ENABLED`, `AI4IA_CODE_INTERPRETER_MAX_RAW_FILE_BYTES`
- `AI4IA_INLINE_DOCUMENT_COMPUTE_ENABLED`

## Current gaps

- The web UI has no custom analyzer editor, index status, reindex, sweep,
  chunk purge, version browser or dedicated per-recipient revoke action.
- Session create and update limit selections to 20 library documents. The
  individual attach route does not enforce that limit.
- Reindex deletes old chunks first. A failed rebuild can leave a partial
  index with the previous chunk count and document status. The index
  endpoint reads that metadata; it does not check the actual chunks.
- Deleting the source does not delete separate `process_document` artifacts.
- The app does not scan uploads for malware.
- Folder/collection-level sharing is not implemented.
- Anonymous public links are not implemented; `public` remains tenant-walled.
- Optional direct-download SAS for very large files is not implemented.
