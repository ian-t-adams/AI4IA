# Telemetry and admin diagnostics

AI4IA's admin dashboard is read-only over existing usage, Application Insights,
Log Analytics, and Azure Monitor data. It provisions no monitoring resource and
never exposes prompts, document bodies, tool arguments/results, audio, or
transcripts.

## Sources

| View | Source | Freshness and unknown behavior |
|---|---|---|
| Requests, errors, dependencies | FastAPI/OpenTelemetry and instrumented `httpx` | Depends on Application Insights export; unavailable is not zero |
| GenAI text-model calls | Content-free gateway model spans | Actual adapted Chat Completions, Responses and Claude calls; missing usage/response identity stays unknown |
| Tokens and known cost | Per-user Cosmos usage ledger | Missing provider usage or price is counted as unknown |
| Voice Live | `voice_live_completion` metadata event and usage ledger | Provider/model/outcome/close/frame metadata, allowlisted flow counts, response outcomes and optional avatar playback flags |
| MCP tools | Redacted structured MCP events | Process/log export availability controls freshness |
| Document ingest | `document_ingest` receipt plus `document_ingest_terminal` enrichment events | Terminal ready/failed/cancelled, modality, bounded stage, persistence outcome, and duration only |
| Memory | `memory_operation` events for list/delete/recall/save | Operation/status/backend/count/latency only; no memory text or id |
| Security blocks | `security_block` custom events in `AppEvents` | Bounded category/reason/source for HTTP/admin auth, tool authorization, SSRF, and realtime denial |
| Platform resources | Azure Monitor Metrics | One-hour window; `—` means no datapoint |

## Gateway tracing and receipt summaries (opt-in)

`AI4IA_GATEWAY_TRACING_ENABLED` defaults to `false`. With the existing Application
Insights connection configured, enabling it adds W3C `traceparent` and optional
`tracestate` to governed outbound calls. It does not forward baggage, user,
session, or feature headers. It neither enables payload capture nor changes
Azure Monitor's sampler (the pinned SDK defaults to a rate-limited 5 traces/s).

Alongside the existing `chat`, Responses `generate_content`, and Claude `chat`
spans, the app records `embeddings`, `generate_image`, `edit_image`,
`text_to_speech`, `speech_to_text`, `analyze_document` (gateway OCR), and
`realtime_inference` (the separately routed APIM relay). Content Understanding
uses `analyze` with `content_understanding.poll` children; the Foundry toolbox
uses the JSON-RPC method name. AI4IA-specific operations follow the
[GenAI client conventions](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/gen-ai-spans.md);
toolbox calls use the [MCP conventions](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/mcp.md)
with correlation in HTTP headers, leaving the gateway JSON-RPC contract unchanged.
Attributes include the provider, operation, catalog-verified model, host/port,
HTTP status, known native counts, and bounded error classes. Governance events
contain only decision type/outcome; no prompt, response, tool data, credentials,
identity, or exception text is captured.

The optional [`gwtrace.summary/v1`](../schemas/trace-summary.v1.schema.json)
projection is collected in-process **at the same instrumentation hooks**, even
when OTel drops those spans. Its W3C trace ID may have no exported match. It is
written with the existing assistant execution receipt or top-level library
document, never via a separate write or container. If Cosmos rejects a document
patch on size, the same conditional patch is retried without the summary.
Durable workflow step receipts retain their own trace IDs; the run receipt
references the latest observed activity rather than combining unrelated traces.
Summaries retain at most 32
spans and may be trimmed further to preserve the receipt byte budget. Unknown
counts and gateway metadata stay `null`. The adapter uses the unmodified
`ai4ia_api/_vendor/gwtrace.py` v1.0.0 collector and exchange helpers, pinned to
`partyninja/dootz-n-mittenz@0961df8b25a64142c5cd269c1622c503a44b010f`
by its adjacent provenance manifest and a byte-level SHA-256 test. AI4IA retains
its stricter catalog, identifier, numeric, decision and receipt projections.
Only metadata reaches the shared helpers; body/stream buffers and attribution
headers remain unused. The shared `new_traceparent` formatter preserves the
active OTel IDs while the standard propagator retains sampling flags/tracestate.

Platform panels use [Metrics - List (2023-10-01)](https://learn.microsoft.com/en-us/rest/api/monitor/metrics/list?view=rest-monitor-2023-10-01):
`GET https://management.azure.com/{resourceId}/providers/Microsoft.Insights/metrics`.
The API identity inherits Monitoring Reader from the app resource group; it does
not require subscription scope. Search, Cosmos and the API Container App must all
be in that RG (`rg-ai4ia-slurmfactory` in the current environment). Gateway and
Foundry resources are not platform panel targets. Cross-RG targets require an
explicit ownership review, not additional grants in this template.

The maintainer's serving API env readback at **2026-12-12 15:39Z**
(`gwon-f0db185`) confirmed these metric targets in subscription
`e852113b-6cb5-441c-ac68-26cff884e479`:

| Panel | Resource name | Resource group |
|---|---|---|
| Search | `srch-ai4ia-vypvgrncoed2o` (East US) | `rg-ai4ia-slurmfactory` |
| Cosmos | `cosmos-ai4ia-slurmfactory-vypvgrncoed2o` | `rg-ai4ia-slurmfactory` |
| API | `ca-api-private-slurmfactory` | `rg-ai4ia-slurmfactory` |

The maintainer also confirmed both effective `gatewayResourceGroupName` and
`foundryResourceGroupName` resolve to that RG. The existing Log Analytics
workspace `log-ai4ia-slurmfactory` is in the same RG but is not a metrics target.

One pooled client serves all regions, with at most four in-flight resource GETs.
Legacy `AI4IA_METRICS_ENDPOINT` and `AI4IA_METRICS_SEARCH_ENDPOINT` remain accepted
but are ignored. The one-hour window, per-panel time grains, aggregation grouping,
latest non-null bucket and response shape are unchanged. A failed aggregation or
metric remains unknown with an error; healthy siblings remain available. No
datapoint is never converted to zero. ARM GETs retry transient 408/429/500/502/503/504
and connection/timeout failures, with at most three attempts total, exponential
full jitter and `Retry-After` capped at five seconds. Connect/read timeouts retain
the former SDK's 300-second default; each aggregation group also has a 300-second
wall-clock deadline covering credential acquisition, concurrency wait and retries.

This is a source-only narrowing: the existing live subscription role assignment
`033aa08d...` must remain until the separately approved retirement phase. Neither
the runtime nor incremental Bicep provisioning removes it.

## Querying it by hand (incident response)

The deployed Application Insights component is workspace-based. Query the
Log Analytics workspace and its table names directly; do not interpret an empty
query against a different API/schema as a clean bill of health.

| Classic name | Workspace table |
| --- | --- |
| `customEvents` | `AppEvents` |
| `traces` | `AppTraces` |
| `requests` | `AppRequests` |
| `dependencies` | `AppDependencies` |
| `exceptions` | `AppExceptions` |

```powershell
$cid = az monitor log-analytics workspace show -g <rg> -n <workspace> --query customerId -o tsv
az monitor log-analytics query -w $cid --analytics-query "AppEvents | where TimeGenerated > ago(24h) | summarize count() by Name"
```

**Check source coverage before interpreting absence.** Count rows from the same
producer and time window before applying an incident predicate. Zero matches in
a table receiving no events proves nothing. Verify the proxy's configured
exporters rather than assuming its events reach Application Insights.
Container stdout is queried separately in `ContainerAppConsoleLogs_CL`, filtered
by `ContainerAppName_s` for the target proxy.

### Voice Live stalls and keepalive timeouts

Close code 1011 with `keepalive ping timeout` means the WebSocket heartbeat did
not receive its Pong in time. It does not identify a model failure by itself:
network loss, a paused transport or slow application frame consumption can all
produce it. First check resource health, then same-resource/time-window producer
coverage and content-free completion/frame/error summaries. A zero-row query or
an unauthorized diagnostic read is unknown coverage, not a healthy result.

The relay authorizes every protected send. Voice and avatar checks for one frame
use one fresh owner read; the next frame re-reads and rechecks. Do not replace
this with a long-lived grant, disable the watchdog, relax heartbeat timeouts or
replay possibly accepted audio as a latency fix. Native loopback controls in
`app/api/tests/test_realtime_policy_frames.py` exercise the real transport,
paced audio, slow owner storage and revocation without live models.

The browser bounds outgoing microphone audio and stops on overflow. While
connected, the composer's **Send to** control distinguishes two paths: the live
session (the default) receives typed input over its governed WebSocket and speaks
the reply; **Text chat** sends a separate HTTP/SSE request whose reply is not
spoken. A typed reply alone is therefore not proof of microphone input. Use the
selected target and content-free flow counts below to distinguish the paths,
not audio, video, transcripts, browser tokens or raw provider payloads. See
[typed input in the user guide](../user-guide.md#voice).

### Voice Live conversation flow

For a silent avatar, check `avatar.clientPlayback` in the completion JSON or
the `avatarClient*` custom event fields. `Path` is the last observed `pending`,
`aac`, `video_only` (no separate audio selected) or `pcm`. `AudioTrack` is
absent until the init is accepted. The remaining flags record whether the
browser ever reported `Muted`, `ZeroVolume`, `Blocked` (autoplay), `PcmReceived`,
`Speaking`, `Decoded` or `Playing` (playback while speaking). Decode uses the
browser audio byte counter where available, otherwise advancing muxed media;
PCM uses scheduled audio. These are client hints, not proof of speaker output,
provider delivery, consent or charges. Missing observations are unknown.

The relay advertises `playback_diagnostics` on `ai4ia.avatar.session`. It
consumes `ai4ia.avatar.playback` locally, accepting at most 12 fixed-shape
reports of up to 384 characters. No media, transcript or device details are
included. Reports neither count as activity nor reach Speech.

Each `voice_live_completion` custom event carries `flowVersion` (currently `2`),
`deliveryGuidance` (the voice delivery guidance version bound to the session) and
non-zero integer counts for a fixed allowlist of turn-taking events: browser
events as `client*` (for example `clientAudioAppend`, `clientResponseCreate`,
`clientResponseCancel`, `clientOutputAudioClear`, `clientItemTruncate`) and
provider events as `up*` (for example `upSpeechStarted`, `upSpeechStopped`,
`upTranscriptionCompleted`, `upTranscriptionFailed`, `upResponseCreated`,
`upResponseDone`, `upAvatarSpeaking`, `upAvatarIdle`, `upError`). How each
`response.done` ended is counted only for the documented status and reason
values: `responseCompleted`, `responseCancelledTurnDetected` (a barge-in),
`responseCancelledClientCancelled`, `responseIncompleteMaxOutputTokens`,
`responseIncompleteContentFilter`, `responseFailed` and the `*Other` buckets.
The allowlists live in `app/api/src/ai4ia_api/realtime_flow.py`.

Version 2 adds why a session's replies failed and what the relay itself chose:

- `responseFailedType`, `responseFailedCode` and `responseFailedParam` come from
  `response.status_details.error` of the session's **first** `response.done`
  whose status is `failed`. Each is present only when that field was, and only
  as a short lowercase identifier matching `^[a-z][a-z0-9_.]{0,63}$`; any other
  value is the literal `other`. The error message, and everything else in the
  error, is never read. A count of `responseFailed` with no identifiers means the
  first failure carried none.
- `reasoningEffort` is the server-owned reasoning effort the relay set on the
  session's `session.update` from the Speech Voice Live catalog (`none` for
  `gpt-5.2`, `gpt-5.4` and the GPT-5.6 models), absent when it set none.
- `clientTemperatureOmitted` counts the browser `session.update` frames whose
  temperature the relay dropped because the managed model has no sampling (the
  GPT-5.x models).

On an event that carries `flowVersion`, an absent count normally means zero.
Exception: older apps avatar sessions ending at `max_duration_timeout` could
lose both directions' counts during WebSocket close. Treat empty stats on
those records as unknown, especially with a confirmed avatar or positive
`avatarVideoFrames`. The relay now retains the partial counts across the
deadline. Video frames include idle animation; they do not prove a spoken
response or audible playback. Check `upSpeechStarted`, `upResponseDone`,
`responseCompleted` and `upAvatarSpeaking` alongside the user's observations.
Older events
have no `flowVersion`, and their counts are unknown, not zero; version 1 events
carry none of the fields above. The relay parses
only `response.done` payloads for their status and error identifiers, below a
size bound, and never records transcripts, item or response ids, tokens,
provider avatar ids, URLs, error messages or other free text. In an avatar
session it reads them only after the provider avatar id is scrubbed out. The
same counts appear in the container's `voice_live_completion`
JSON line under `stats.*.eventCounts`, `stats.responseOutcomes`,
`stats.responseFailure` and `deliveryGuidance`, with `reasoningEffort` and
`clientTemperatureOmitted` as top-level keys.

One session's flow, by its correlation id:

```kusto
AppEvents
| where TimeGenerated > ago(24h) and Name == "voice_live_completion"
| where tostring(Properties["correlationId"]) == "<correlation id>"
| where isnotnull(Properties["flowVersion"])
| project TimeGenerated, provider=tostring(Properties["provider"]),
    model=tostring(Properties["model"]), outcome=tostring(Properties["outcome"]),
    deliveryGuidance=tostring(Properties["deliveryGuidance"]),
    speechStarted=coalesce(toint(Properties["upSpeechStarted"]), 0),
    transcriptionFailed=coalesce(toint(Properties["upTranscriptionFailed"]), 0),
    responses=coalesce(toint(Properties["upResponseDone"]), 0),
    completed=coalesce(toint(Properties["responseCompleted"]), 0),
    bargeIns=coalesce(toint(Properties["responseCancelledTurnDetected"]), 0),
    clientCancels=coalesce(toint(Properties["clientResponseCancel"]), 0),
    avatarClears=coalesce(toint(Properties["clientOutputAudioClear"]), 0)
```

Barge-ins per model across sessions:

```kusto
AppEvents
| where TimeGenerated > ago(7d) and Name == "voice_live_completion"
| where isnotnull(Properties["flowVersion"])
| summarize sessions=count(),
    responses=sum(coalesce(toint(Properties["upResponseDone"]), 0)),
    bargeIns=sum(coalesce(toint(Properties["responseCancelledTurnDetected"]), 0))
  by provider=tostring(Properties["provider"]), model=tostring(Properties["model"])
| extend bargeInShare=iff(responses == 0, real(null), todouble(bargeIns) / responses)
```

Why replies failed, and what the relay sent, per model (version 2 events). A
fixed GPT-5.x Speech session shows `reasoningEffort` `none` and
`responseCompleted` rather than `responseFailed`:

```kusto
AppEvents
| where TimeGenerated > ago(7d) and Name == "voice_live_completion"
| where toint(Properties["flowVersion"]) >= 2
| extend failed=coalesce(toint(Properties["responseFailed"]), 0)
| summarize sessions=count(), failedSessions=countif(failed > 0),
    responses=sum(coalesce(toint(Properties["upResponseDone"]), 0)),
    completed=sum(coalesce(toint(Properties["responseCompleted"]), 0)),
    failedResponses=sum(failed),
    temperatureOmitted=countif(coalesce(toint(Properties["clientTemperatureOmitted"]), 0) > 0)
  by provider=tostring(Properties["provider"]), model=tostring(Properties["model"]),
    reasoningEffort=tostring(Properties["reasoningEffort"]),
    failedType=tostring(Properties["responseFailedType"]),
    failedCode=tostring(Properties["responseFailedCode"]),
    failedParam=tostring(Properties["responseFailedParam"])
```

A session with replies but no `upSpeechStarted` never detected the user's speech;
many `responseCancelledTurnDetected` on an avatar session point at the avatar
hearing itself (see the echo guidance in the user guide). Counts describe turn
taking, not what was said, and are unknown, not zero, when the source is absent.

## Admin API contract

- `GET /api/admin/metrics/operations?minutes=15..1440`
- `GET /api/admin/metrics/security?minutes=15..1440`

Both routes require application admin authorization. The server chooses every KQL
query; callers can only choose the bounded time window.

Each panel returns `source`, `generatedAt`, `sourceTimestamp`, `lagSeconds`,
`status` (`ok`, `partial`, `stale`, or `unavailable`), `reason`, and bounded rows.
No rows is rendered as no matching telemetry, never as a numeric zero.
Document panels query terminal enrichment events rather than upload receipts. Memory
and security panels become `partial` when expected producer categories are absent;
they do not infer successful zero-failure operation from missing events. Security
queries use the deployed custom-event `AppEvents` table, not general trace-message
search.
`ready` is emitted only after an atomic ingest-owned manifest patch commits and the
stored status is confirmed. ACLs, visibility, annotations, versions, and other
owner-controlled fields are never part of that patch; CAS retries merge only the
ingest-owned status/output fields.
Startup recovery uses the same conditional patch and applies only while the stored
status is still `analyzing`; a concurrent completion or owner metadata/access change
is preserved rather than overwritten by the recovery snapshot.

## Privacy and cardinality

- Keep event names and dimensions stable and low-cardinality.
- Do not add user message, prompt, transcript, document text, tool payload, URL
  or host, memory text/id, document filename/id, user identity, secrets, credentials,
  or raw exception bodies.
- Usage ledger keys never enter logs or custom events. `chat_completion` custom
  events use stable, domain-separated SHA-256 prefixes (`userHash` /
  `sessionHash`) for correlation. The usage service emits no model-usage payload
  to general container stdout. Raw internal ids remain in the owner-scoped Cosmos
  ledger only. Admin directory enrichment is a separate, explicitly enabled
  admin-plane lookup.
- Correlation ids may cross API, SimpleL7Proxy, APIM, and Foundry; they are not
  credentials.

## Request spans and application factory wiring

The API explicitly instruments the **actual application instance** with
`FastAPIInstrumentor.instrument_app` after registering its routes and middleware.
The Azure distro's global FastAPI-class replacement is disabled. Replacing
`fastapi.FastAPI` cannot instrument a constructor that `main.py` already imported;
calling the distro before constructing that prebound class is not sufficient.
The factory uses the canonical `fastapi.applications.FastAPI` class so an ambient
class replacement cannot silently double-instrument or bypass the per-app gate.

Azure Monitor 1.8.11 also enables both `httpx` and `httpx2` instrumentor
entrypoints by default. Both are explicitly disabled in the distro options:
`logging_setup` retains the existing manual HTTPX owner, and HTTPX2 is not
opted in. Otherwise the distro takes ownership first and the application's
second attempt is rejected as already instrumented. Keeping a single owner
does not disable the existing outbound dependency spans or their metrics.

Request instrumentation requires both this app's nonempty Application Insights
connection setting and successful existing exporter configuration. Repeated
factory calls reuse that exporter; each enabled app is instrumented once.
An app without the setting remains uninstrumented even if another app in the
process has configured the exporter. The instrumentor's process-wide
`BackgroundTask` hook cannot create non-request spans through this facade;
otherwise the first enabled app's tracer would leak into a disabled app's
background responses. Tasks still execute in their existing context.
Health/auth responses, middleware order,
correlation-header echo and asynchronous lifespan cleanup retain their existing
application behavior.

The shipping FastAPI instrumentor records raw request metadata and explicit
exception events by default, which would broaden the app's no-content posture.
A narrowly scoped public OTel tracer/span facade therefore projects this
instrumentor's writes **before** they reach the existing SDK. It delegates to the
already-configured provider; it does not register another SDK provider, sampler,
processor or exporter. Captured fields are registered route templates, bounded
method/protocol/scheme/status values and a fixed error category. Unknown routes
use a method-only name. Raw path/query strings, host/peer addresses, user agents,
headers, incoming correlation strings, bodies, identities, links, events and
exception descriptions are not exported by this producer. Numeric W3C trace
correlation and flags remain; caller-written remote tracestate/baggage is not
copied into request or model span metadata. The existing correlation header still
reaches the application/response; it is not treated as trusted span content.

ASGI receive/send spans are excluded. This request instrumentation uses a local
no-op meter rather than start an additional request-metrics feed whose raw
host/path dimensions bypass the span projection. Other existing metric and event
producers keep their previous configuration and allowlists.

**Sampling is unchanged.** Azure Monitor 1.8.11 selects its rate-limited sampler
by default when no explicit sampling setting is supplied. The request facade
retains the actual SDK parent context and sampling attributes used by
exporter 1.0.0b58 / SDK 1.45.1. Its local-parent rules include dropping children
of a dropped parent and inheriting an explicitly recorded sample rate; a recorded
100%-rate parent with no explicit rate attribute may be sampled again by b58.
No always-on override, sample-rate increase or ingestion-limit change is made.
Missing request spans can affect parentage, but a bounded observation with zero
GenAI records does not establish an all-time exporter failure or prove sampling
as the cause.

`app/api/tests/test_fastapi_telemetry.py` executes the real `create_app`, Azure
configuration, shipping instrumentor and SDK in clean subprocesses, substituting
only the network exporter with an in-memory exporter and provider HTTP with
synthetic transports. It checks whole request/GenAI spans and the installed Azure
envelope conversion, one-time configuration, per-app gates, preserved auth/errors/
cleanup, real gateway child-parent links, poisoned fields and actual sampler
controls. Imported distro, exporter, sampler, SDK and instrumentor source files
must match their installed wheel RECORD hashes, not just package metadata or
paths. The shipping train is 1.8.11 / b58 / 1.45.1 / 0.66b1. The public lock
records its artifact hashes; the real SDK controls enforce imported-source
RECORD parity. The official 1.8.11 tag and wheel agree on b58, SDK `~=1.45.0`
and HTTPX `>=0.66b0,<0.67b0`. Both application dependency floors move together
and Dependabot still reviews the pair as one group, without suppressing the
now-compatible instrumentation update. The distro ownership/configuration code
and exporter sampler match their prior reviewed tags.

Exporter b58 adds `session.id` mapping to Azure's session context. This does not
permit an application session identifier on request or GenAI spans. The
whole-span/envelope privacy control injects that field with the other poisoned
caller metadata and requires it to remain absent.

Paired controls remove only the HTTPX ownership opt-outs and prove that the
real distro then loads both entrypoints and attempts HTTPX instrumentation
before the application. With the fix, it loads neither and the application
instruments once. Sync and async HTTPX transports still emit their ordinary
dependency spans and metrics, while actual gateway calls through that same
global wrapper emit only the content-free GenAI span, with no raw HTTP metrics.
The HTTPX2 control proves entrypoint selection, not execution of an uninstalled
HTTPX2 client.

Offline SDK tests explicitly disable its control-plane worker and deny the
`requests` transport as well as substituting provider HTTP: the distro can
start a background configuration worker even with an in-memory exporter.
These are offline controls, not production request/GenAI export evidence.

After an approved deployment, verify the exact serving API image first. The
parent/operator can then compare bounded, content-free request/dependency and
GenAI coverage in the **same** known Application Insights resource and time
window, under unchanged sampling, without collecting bodies or enabling a live
evaluation actor. A missing source or zero records remains incomplete evidence,
not a reason to activate a paid probe or force sampling.

## Content-free GenAI model spans

`ai4ia_api.genai` contract 1.0.0 uses the existing connection-gated Azure Monitor
exporter. No separate exporter, SDK integration, telemetry resource or permission
is introduced. The current official GenAI conventions have moved to the
[OpenTelemetry GenAI repository](https://github.com/open-telemetry/semantic-conventions-genai/blob/0c87594975195608dc91b3f702e250a7b240c151/docs/gen-ai/gen-ai-spans.md).
The exact development revision
`0c87594975195608dc91b3f702e250a7b240c151` is pinned in the span contract. It is
not a stable release or a published schema URL. The compatible Azure Monitor
1.8.11 / HTTPX 0.66b1 dependency upgrade preserves this semantic contract;
dependency updates do not authorize new constants, capture or payload fields.

Each logical text-model call emits one CLIENT span. Its timestamps measure the
operation through response completion, stream end, failure or cancellation.
The existing Chat Completions stream-options retry remains within the same
logical span; repeated cumulative token chunks replace counts, never add them.
Child calls have their own spans, not duplicated parent token totals. The usage
ledger and existing custom events are separate evidence, not extra model calls.

The allowlist is operation/provider name, catalog-owned request/observed response
model identifiers, actual post-admission adapted scalar controls, native enum
finish reasons, validated input/output token counts, HTTP attempt count, coverage,
the convention revision and a fixed error category. Provider name identifies the
wire-adapter family, not a discovered Azure resource or billable publisher.
Responses use their returned completion status or incomplete reason rather than
inventing a model-internal decision. Unknown response model strings are omitted,
not regex-sanitized into identifiers. Failed/truncated streams never turn missing
usage into zero or export stale partial totals.

The installed Azure exporter still classifies GenAI dependencies through the
deprecated `gen_ai.system` attribute. A fixed compatibility alias equals
`gen_ai.provider.name`; the alias does not add a span or content. Capture tests
exercise both complete SDK spans and the installed exporter's actual Azure
envelope conversion, without starting a network exporter.

No prompt/completion/tool/schema/stop-sequence payload, URL/host, conversation id,
user identity, baggage, exception event, exception message or status description
is added. Duplicate automatic HTTPX dependency spans on these calls are
suppressed, so URL/exception capture settings cannot reintroduce their content.
No instrumentation context is kept across generator yields; ASGI disconnect
cleanup may run in a different task. Content-capture environment variables do not
broaden this explicit projection. Media/embeddings/realtime are not claimed as
covered by this text-model span contract.

This is an application-owned projection following the documented
[Azure Monitor custom-telemetry path](https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-add-modify?tabs=python),
not wholesale framework instrumentation. Framework documentation may demonstrate
[opt-in content recording](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/trace-agent-framework);
those examples are not authorization to enable it in AI4IA.

## Protected `AppGenAIContent` table

`infra/modules/monitoring.bicep` declares the workspace's `AppGenAIContent` table
with `protectionLevel: 'Protected'` at `Microsoft.OperationalInsights/workspaces/tables`
api-version `2026-03-01`; earlier versions silently ignore the property. The table is
deny-by-default ([protected tables, preview](https://learn.microsoft.com/azure/azure-monitor/logs/protected-tables-configure)):
standard read and custom roles no longer see its rows. Reads require
**Privileged Monitoring Data Reader** (or an equivalent ABAC-conditioned custom role),
and AI4IA makes no such grant. Plan `Analytics` and 90/90-day retention are pinned to
the live values so provisioning changes nothing else; no schema is declared.
`DataActionsOnly` mode, role assignments, alerts and other tables are unchanged.
Today the table holds only tool definitions; AI4IA content capture stays off, and
protection is not authorization to enable it.

## Behavioral evaluations are not production telemetry

The [offline behavioral evaluator](../behavioral-evaluations.md) exercises real
application seams with synthetic HTTP/provider fixtures. It exports no spans or
production traces. Its local/CI report contains version identifiers, check
outcomes and synthetic counters only, not receipt payloads or identities.
Fixture latency and token prices are not measured live model quality or billing.

The dormant live authored-synthetic client and its schedule are retired; the
API's configured actor denials and owner cleanup remain, as documented in the
[evaluation guide](../behavioral-evaluations.md#retired-live-client-and-retained-identity-safeguards).
A paid judge and
production-content ingestion remain disabled. Apart from the
[protected `AppGenAIContent` table](#protected-appgenaicontent-table), no routing,
RBAC, retention or consent policy is established by source tests or by running
the offline evaluator. Keep the telemetry compatibility pair and no-content
export contract intact.

## Diagnosing unavailable panels

1. Confirm the feature or resource-metrics flag is enabled.
2. Confirm the existing resource id is configured.
3. Confirm the API identity can read the existing metric source.
4. Check the panel detail and generated time before interpreting a blank value.
5. Use the linked Azure diagnostics experience for raw investigation.

## Explicitly unsupported

The current first release does not claim exact SimpleL7Proxy admission queue depth,
profile fairness, requeue, or circuit-breaker panels because the pinned proxy does
not expose stable queryable event dimensions for all of them. Quota forecasting,
shared realtime presence, and Workbooks remain backlog. A baseline **is deployed**:
API Container App `Requests` filtered to 5xx and Cosmos `TotalRequests` filtered
to 429, both severity 2, email the configured alert recipient. Additional APIM,
CU, no-ready-replica, and synthetic-path alerting remains open. Do not infer zero
for any unsupported dimension.

Do not add RBAC, a workspace, alerts, or a workbook during incident response without
separate approval and an infrastructure what-if.
