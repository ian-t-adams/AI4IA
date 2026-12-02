# c2 shared-host readiness artifact, schema v1

This document specifies the readiness artifact that the shared-gateway owner
(c2) produces before AI4IA's API moves its C3 chat routes from the dedicated
proxy to the shared S7P host. AI4IA's repin stage admits an artifact only if it
passes this schema.

The schema is implemented once, in
[`scripts/c2_shared_readiness.py`](../../scripts/c2_shared_readiness.py). c2's
pre-handoff validation and the lane's admission seam
(`admit_shared_readiness` in
[`scripts/prepare-gateway-cutover.py`](../../scripts/prepare-gateway-cutover.py))
both import that module. There is no second parser. Its tests are
[`scripts/tests/test_c2_shared_readiness.py`](../../scripts/tests/test_c2_shared_readiness.py).

A passing artifact is evidence that the shared host's prerequisites existed
when it was generated. It does not authorize a dispatch, deployment, secret
write or traffic shift. Each of those still requires the separate approvals
described in
[the C3 dedicated-to-shared transition](deployment.md#c3-dedicated-to-shared-proxy-transition-source-only).

## Validating a private copy

c2 validates its private file before handoff:

```powershell
python scripts/c2_shared_readiness.py validate --artifact <path> --manifest-sha256 <hex> --sidecar-sha256 <hex> [--t0 <UTC Z>]
```

- `--manifest-sha256` and `--sidecar-sha256` select a binding pinned in source.
  An unpinned pair is refused. No manifest bytes are needed.
- `--t0` is the planned dispatch time, written as `YYYY-MM-DDTHH:MM:SSZ`. When
  it is omitted, the current UTC time is used.
- The output is JSON containing only the artifact's sha256, byte length, schema
  id, `activationReady`, and one `pass` or `fail:<reason-code>` result for each
  check. It never prints field values, ARM IDs, GUIDs or artifact bytes.
- Exit status: `0` ready, `1` not ready, `2` refused before validation (for
  example an unreadable file or an unpinned binding).

`python scripts/c2_shared_readiness.py scope` prints the frozen qualified-scope
set's hash and counts for the pinned binding.

## Encoding

- UTF-8 JSON object, at most 64 KiB.
- The bytes must be canonical: `json.dumps(sort_keys=True,
  separators=(",", ":"), ensure_ascii=True)` followed by exactly one LF.
  Pretty-printed or reordered bytes are refused (`not-canonical`), so the
  sha256 identifies one document.
- Duplicate keys, `NaN` and `Infinity` are refused.
- Every object has exactly the keys listed below; any missing or extra key is
  refused.

## Top level

| Key | Rule |
|---|---|
| `schema` | Exactly `ai4ia-c2-shared-host-readiness/v1`. |
| `generatedAt` | UTC `YYYY-MM-DDTHH:MM:SSZ`. See [Freshness](#freshness). |
| `producer` | `owner` exactly `c2`; `reviewedCommit` is a 40-hex commit; `runId` is a bounded reference. |
| `bindings` | Exact equality with the pinned binding. See [Bindings](#bindings). |
| `checks` | Exactly the seven checks below. Any other check, including `callerOriginResolution`, is refused. |

## Bindings

Each value must match the pinned binding exactly, including its JSON type.

| Key | Source |
|---|---|
| `manifestSha256`, `manifestBytes` | The R-pin manifest bytes. |
| `sidecarSha256` | The R-pin binding sidecar bytes. |
| `baseUrl`, `gatewayHost`, `pathPrefix` | The manifest's `gateway` block. `gatewayHost` must be the only entry in `allowedHosts`. |
| `callerClientId` | The manifest's `auth.callerClientId`. |
| `audience` | The manifest's `auth.audience`. |
| `qualifiedScopeSha256` | Derived from the manifest bytes. See [Frozen qualified scope](#frozen-qualified-scope). |

The binding values are derived from the manifest bytes, not written as
constants. The R-pin manifest
(`8dac7be40ac245d39390d14fc184c8a994c3fef554aaaa737ca82186aa6f7f41`, 15774
bytes) binds:

- host `ca-pegw-eus2-s7p.redground-a483b716.eastus2.azurecontainerapps.io`;
- path prefix `/ai4ia-prod/v1`;
- audience `api://1fbab12a-6526-44b5-ac43-b8dd54a25256`;
- the unchanged caller managed identity client ID.

Its sidecar is
`f9b9b541ed1d0d2af7a592a5b500190839cc9a6a122b63ce8de2b77ba523e83c`.
`derive_bindings` recomputes every value from the bytes and refuses if anything
differs from the pin.

## Checks

Every check has `passed` (Boolean), `observedAt` (UTC timestamp),
`evidenceSource` and `evidenceRef` (a bounded reference to c2's evidence).
`passed: true` is rejected when the check's own fields contradict it. A Boolean
derived only from metadata is never accepted as proof.

| Check | Allowed `evidenceSource` | Fields and rules |
|---|---|---|
| `routeForwarding` | `arm-get` | `pathPrefix` equals the binding; `stripPrefix` is `false`; `apimApiName` is `ai4ia-prod-openai`; `apimApiPath` is `ai4ia-prod`; `s7pRouteConfigSha256` is 64-hex. |
| `callerBinding` | `arm-get` | `callerClientId` is a full GUID equal to the binding; `comparedAgainst` is `shared-s7p-caller-allowlist`; `bound` is `true`. |
| `apimPolicy` | `arm-get` | `sharedS7pClientId` equals the pinned client ID and `sharedS7pClientIdComparedAgainst` is `apim-policy-token-appid-azp`. `sharedS7pPrincipalId` equals the pinned principal ID and `sharedS7pPrincipalIdComparedAgainst` is `managed-identity-principal-id`. Plus `apimApiName`, `apimApiPath` and a 64-hex `policySha256`. |
| `sharedIdentityAdmission` | `c2-test-run` | `sharedS7pClientId` equals the pinned client; `apimApiName`; `gatewayHost` equals the binding; `positiveCalls` is an integer from 1 to 1000 and `positiveCallsSucceeded` equals it. |
| `crossAppIsolation` | `c2-test-run` | `negativeCases` is an integer from 1 to 1000, and `negativeCasesRefused` equals it. |
| `peerings` | `arm-get` | `items` holds 1–8 unique peerings, each `Connected` and `FullyInSync`, with a valid ARM peering ID and remote VNet ID. |
| `callerDnsLink` | `arm-get` | Valid zone, link and VNet IDs; the link belongs to the zone. The zone name must equal the gateway host's environment domain (`redground-a483b716.eastus2.azurecontainerapps.io`), and any other zone is refused. Also requires `Completed` and `Succeeded`. |

### Identities

Shared S7P identity values are compared as full lowercase GUIDs. Prefixes are
never accepted. The parser pins:

| Field | Meaning | Pinned value |
|---|---|---|
| `sharedS7pClientId` | Entra application (client) ID, which appears as the token's `appid`/`azp`. | `71d4b74e-729a-4de0-9b7e-a5ff51c6f75a` |
| `sharedS7pPrincipalId` | The managed identity's object ID, used in RBAC and policy. | `ff1eb682-bd69-48a1-96d0-14fa667a1f94` |

APIM's own system principal (`1ed32693-276e-486c-87a9-048d0ffa0b74`) is a
different identity and is refused in every identity field. The shared identity
must also differ from AI4IA's caller client ID.

Literal IDs found in policy XML do not prove admission or denial. Admission is
proved only by `sharedIdentityAdmission`, a positive call made with the shared
identity. Isolation is proved only by the `crossAppIsolation` negative cases.

### APIM API name and path

The `/ai4ia-prod/v1` route goes from the shared S7P to APIM API
`ai4ia-prod-openai`, whose URL path is `ai4ia-prod`. The S7P forwards the
request path unchanged, so `stripPrefix` must be `false`. The name and path are
separate fields, and both must match.

### Caller-origin resolution

ARM `Completed`/`Succeeded` on `callerDnsLink` is metadata. It does not show
that the shared host resolves and is reachable from AI4IA's caller, so
`callerDnsLink` can never satisfy readiness by itself.

Caller-origin resolution is therefore not an artifact check. c2 attests only to
c2-owned resources, and it cannot observe AI4IA's caller before the artifact
exists (every `observedAt` must precede `generatedAt`). The repin stage owns the
probe instead, and admission requires both the c2 artifact and this probe.

The probe runs at t0 inside the stage's 0%-traffic canary revision, which has
`AI4IA_PRIVATE_RECOVERY_CANDIDATE=true` and so starts no workers. It execs
through the existing release exec transport into that revision's `api`
container, in AI4IA's environment network. The fixed program only calls
`socket.getaddrinfo` on the exact shared FQDN. It takes no input, uses no token,
sends no request, writes nothing and is bounded by the transport timeout. Its
output is parsed only into the sanitized classification:

- `resolvedPrivate`: every returned address is private unicast. A public,
  loopback, link-local, unspecified or unparsable answer refuses
  (`origin-not-private` or `origin-probe-addresses`).
- `fqdnSha256` and `addressCount`. Addresses are never recorded.

If exec is unavailable or the probe fails, the stage deactivates the canary and
stops before the worker-bearing revision is created. The
release identity's exec permission is lane practice (the stream probe uses the
same transport); no role grants it in a reviewed document. If exec is refused,
the stage fails closed and no role is added.

The probe makes no unauthenticated request. Refusal of unadmitted callers is
proved only by c2's `crossAppIsolation` negatives, not by AI4IA.

The only caller DNS link observed so far is for the dedicated proxy's
environment zone, not the shared host's `redground` zone. Readiness fails
(`callerDnsLink:dns-zone-not-gateway-domain`) until c2 links the shared
environment zone to the caller network.

## Freshness

Let `t0` be the dispatch time and `window` be 24 hours.

- `generatedAt` must lie in `[t0 − window, t0 + 5 minutes]`. The five minutes
  allow only for clock skew.
- Every `observedAt` must lie in `[t0 − window, generatedAt]`. The window is
  symmetric, so no observation can predate it.

The artifact's sha256 is pinned in source (`C3_SHARED_READINESS_SHA256` in
`prepare-gateway-cutover.py`, absent by default). That pin forces this order,
all within 24 hours:

1. c2 run;
2. pin commit;
3. review;
4. merge;
5. dispatch.

A stale artifact cannot be refreshed in place: it needs a new c2 run and a new
pin commit.

The stage's own read-only AI4IA preflight still runs at `t0`. Among other
things, it re-checks that the DTS drain is fresh (no active or pending
orchestrations). That check belongs to AI4IA and is not part of c2's artifact.

## Frozen qualified scope

`bindings.qualifiedScopeSha256` freezes the exact `{models, operations,
scopes}` set that the repin stage enables. `qualified_scope_set` and
`qualified_scope_sha256` in `scripts/c2_shared_readiness.py` derive it, and
both c2's validation and lane admission use that same code.

Derivation from the exact manifest bytes:

1. Parse the manifest strictly. Read the top-level `operations` list (entries
   with exactly `method`, `path` and `stream`; paths unique) and the `models`
   object.
2. For each enabled deployment, find the single `models` entry whose `targets`
   contains that deployment. That entry must have exactly one target with a
   string `sku` and a non-empty, duplicate-free `operations` list naming
   declared operation paths. Emit `{deployment, modelKey, operations
   (sorted), sku}`.
3. Sort the emitted models by `deployment`.
4. `operations` is the declared `{method, path, stream}` entry for each path
   that a selected model uses, sorted by `path`.
5. `scopes` is the sorted list of enabled `AI4IA_SHARED_GATEWAY_SCOPES` values.
   `embeddings` is accepted only if the manifest declares `/embeddings`.
6. The object is `{schema: "ai4ia-qualified-scope/v1", manifestSha256,
   models, operations, scopes}`.
7. Encode with `json.dumps(ensure_ascii=True, sort_keys=True,
   separators=(",", ":"))` as ASCII, with no trailing newline, and take its
   SHA-256.

For the R-pin, the frozen set is:

- the 22 C4 Stage A `gpt-5.x` deployment rows;
- the single operation `POST /chat/completions`;
- the scopes `document_processing`, `memory_planner`, `summarization` and
  `tool_loop`.

Its hash is
`8a491933a3a75532b9374880b949561f7ee32ffbb6d1267b376ea254e004d36e`.

The following are deferred because the manifest declares none of their
operations:

- embeddings;
- images, including multipart edits;
- OCR;
- Decision;
- MAI chat;
- speech and transcription.

Changing the set requires a new manifest, a new sidecar and a new readiness
artifact. Readiness is never reused for a different scope.

## Ingestion and receipt

The lane receives the artifact in the `production` environment secret
`AI4IA_C2_SHARED_READINESS_GZIP_B64`, which holds the canonical bytes gzipped
and then base64-encoded. The secret is passed only to the repin stage and
decoded in memory. No file is written to logs or artifacts.

Setting this secret requires Ian's explicit approval and is done by the
coordinator. The artifact is never committed or printed.

The lane's redacted receipt records only these values:

- `readinessSha256`;
- `readinessBytes`;
- `manifestSha256` and `sidecarSha256`, the bytes actually consumed;
- `qualifiedScopeSha256`;
- `activationReady`;
- `originProbe`: `resolvedPrivate`, `fqdnSha256` and `addressCount` from the
  stage's own caller-origin probe.

## Refusal codes

Reason codes are fixed kebab-case strings such as `binding-gateway-host`,
`apim-principal-is-apim-principal`, `dns-zone-not-gateway-domain`,
`origin-not-private`, `observed-stale` and `generated-future`. The code says
which rule failed and never includes the value that failed it. The full set is
defined in `scripts/c2_shared_readiness.py`, and its tests exercise each
refusal.
