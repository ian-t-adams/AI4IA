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
- Exit status: `0` ready, `1` not ready (including `shared-identity-not-pinned`
  on a per-check result), `2` refused before validation (for example an
  unreadable file, an unpinned binding or `placement-not-pinned`).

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
constants. `derive_bindings` recomputes every value from the bytes and refuses
if anything differs from the pin. The R-pin manifest keeps the C3 path prefix
`/ai4ia-prod/v1`, audience `api://1fbab12a-6526-44b5-ac43-b8dd54a25256` and
caller managed identity client ID; only the host changes.

### Placement pin

The shared candidate proxy runs in a new, dedicated internal Container Apps
environment in `vnet-pegw-eus2`, with its own private DNS zone linked to the
gateway VNet and to AI4IA's caller VNet (`10.241.0.0/25`). The dedicated proxy
`ca-ai4ia-prod-s7p` and its environment are unchanged.

The expected gateway host and private DNS zone come from exactly one reviewed
source pin, `PLACEMENT` in `scripts/c2_shared_readiness.py`. Both the
`validate` CLI and lane admission read it. The artifact can never supply or
override these expected values: a binding for any other host, zone or path is
refused with `placement-binding-mismatch`.

`PLACEMENT` is **pinned and confirmed** by c2's Slice 2 readback
(2026-12-02). It names the environment c2 created, `cae-pegw-eus2-shared`
(subnet `10.250.3.64/26`):

| Field | Pinned value |
|---|---|
| `host` | `ca-pegw-eus2-s7p-candidate.thankfulbay-dd5d4573.eastus2.azurecontainerapps.io` |
| `private_dns_zone` | `thankfulbay-dd5d4573.eastus2.azurecontainerapps.io` |
| `gateway_subnet` | `10.250.3.64/26` |
| `private_address` | `10.250.3.113` (the zone's wildcard A record) |

The readback confirmed the host, the zone with its wildcard A record to
`10.250.3.113`, and the zone's links to AI4IA's caller VNet and to the gateway
VNet, both `Completed`. Candidate ingress is deny-all until AI4IA's own
activation. This is c2's readback, not AI4IA-origin evidence: the stage's
caller-origin probe must still resolve the host privately to `10.250.3.113`
from an AI4IA replica, and `callerDnsLink` alone never makes readiness.
Confirmation admits nothing by itself. `RPIN`, the `C3_DERIVED_SHARED_*`
digests and the readiness pin stay unset until the protected-lane derivation
and a c2 readiness artifact are reviewed, so every R admission still refuses (`rpin-not-pinned`, `manifest-not-pinned` or
`readiness-not-pinned`). If the pin is set back to `None`, `validate`, `scope`,
binding derivation, lane admission, manifest regeneration and the caller-origin
probe all refuse with `placement-not-pinned`.

The pin validates itself at import: the host must be exactly one label under
the zone, the subnet must be a canonical private IPv4 network, and the address
must be a usable host inside it. The address is not just a record: the
caller-origin probe requires every resolved address to equal it exactly
(`origin-address-mismatch`). The abandoned external `redground` environment is
not the placement; its zone and host are refused like any other.

Changing the placement is a single edit, followed by a fresh derivation for it:

1. regenerate the manifest and sidecar with
   `scripts/regenerate-c3-shared-proxy.py`;
2. record the new `C3_DERIVED_SHARED_*` digests and the `RPIN` binding;
3. recompute the frozen qualified-scope hash and the stream-probe `base`;
4. obtain a new c2 readiness artifact for those bindings.

An earlier derivation for an external environment (manifest `8dac7be4…`,
sidecar `f9b9b541…`, scope hash `8a491933…`, stream-probe base `a5c82e48…`)
is superseded and never admitted. `RPIN` is also unset until step 2.

## Checks

Every check has `passed` (Boolean), `observedAt` (UTC timestamp),
`evidenceSource` and `evidenceRef` (a bounded reference to c2's evidence).
`passed: true` is rejected when the check's own fields contradict it. A Boolean
derived only from metadata is never accepted as proof.

| Check | Allowed `evidenceSource` | Fields and rules |
|---|---|---|
| `routeForwarding` | `arm-get` | `pathPrefix` equals the binding; `stripPrefix` is `false`; `apimApiName` is `ai4ia-prod-openai`; `apimApiPath` is `ai4ia-prod`; `s7pRouteConfigSha256` is 64-hex. |
| `callerBinding` | `arm-get` | `callerClientId` is a full GUID equal to the binding; `comparedAgainst` is `shared-s7p-caller-allowlist`; `bound` is `true`. |
| `apimPolicy` | `arm-get` | `sharedS7pClientId` equals the pinned client ID and `sharedS7pClientIdComparedAgainst` is `apim-policy-token-appid-azp`. `sharedS7pPrincipalId` equals the pinned principal ID and `sharedS7pPrincipalIdComparedAgainst` is `managed-identity-principal-id`. Plus `apimApiName`, `apimApiPath` and a 64-hex `policySha256`. The pinned client/principal IDs are currently unset (see [Identities](#identities)), so this check cannot pass yet. |
| `sharedIdentityAdmission` | `c2-test-run` | `sharedS7pClientId` equals the pinned client; `apimApiName`; `gatewayHost` equals the binding; `positiveCalls` is an integer from 1 to 1000 and `positiveCallsSucceeded` equals it. The pinned client ID is currently unset (see [Identities](#identities)), so this check cannot pass yet. |
| `crossAppIsolation` | `c2-test-run` | `negativeCases` is an integer from 1 to 1000, and `negativeCasesRefused` equals it. |
| `peerings` | `arm-get` | `items` holds 1–8 unique peerings, each `Connected` and `FullyInSync`, with a valid ARM peering ID and remote VNet ID. |
| `callerDnsLink` | `arm-get` | Valid zone, link and VNet IDs; the link belongs to the zone. The zone name must equal the pinned placement's zone, which contains the bound host; any other zone is refused (`dns-zone-not-gateway-domain`). The linked VNet must be AI4IA's caller VNet (`10.241.0.0/25`), compared case-insensitively against its exact pinned ARM ID (`dns-link-not-caller-vnet`). Also requires `Completed` and `Succeeded`. Never sufficient alone. |

### Identities

Shared S7P identity values are compared as full lowercase GUIDs. Prefixes are
never accepted. The parser pins:

| Field | Meaning |
|---|---|
| `sharedS7pClientId` | Entra application (client) ID, which appears as the token's `appid`/`azp`. |
| `sharedS7pPrincipalId` | The managed identity's object ID, used in RBAC and policy. |

The old general-purpose shared UAMI (client `71d4b74e-729a-4de0-9b7e-a5ff51c6f75a`,
principal `ff1eb682-bd69-48a1-96d0-14fa667a1f94`) was rejected for AI4IA trust
because the serving proxy holds it with no per-route caller binding. Both
values are permanently denylisted in source as a single forbidden set
(`REJECTED_SHARED_S7P_IDENTITIES`, built from
`REJECTED_SHARED_S7P_CLIENT_ID` / `REJECTED_SHARED_S7P_PRINCIPAL_ID`): either
retired GUID, named in *any* shared proxy identity field -- `sharedS7pClientId`
or `sharedS7pPrincipalId`, in either `apimPolicy` or
`sharedIdentityAdmission` -- is refused
(`<prefix>-is-rejected-shared-identity`), unconditionally and regardless of
whether a real identity is pinned. This applies only to those shared proxy
identity fields. `callerBinding` is a different identity (AI4IA's own caller
client ID) and this denylist does not apply to it.

AI4IA instead trusts a new UAMI belonging exclusively to the candidate
workload, used across all of that workload's routes -- it is not scoped to
this one route or caller. Caller-to-route binding is a separate concern,
enforced by S7P itself and verified independently by the `callerBinding`
check above; it is not part of the shared identity. Its client and principal
IDs (`SHARED_S7P_CLIENT_ID` / `SHARED_S7P_PRINCIPAL_ID`) are **pinned** to the
candidate-exclusive UAMI c2 created and verified read-only below. Until pinned,
every check that needs the shared identity refuses `shared-identity-not-pinned`
— a passing readiness result is impossible, mirroring `placement-not-pinned`
above. This pin is a one-time, reviewed update to source constants, never a
runtime default or an automatic fallback to the old shared identity.

| Field | Value | Provenance |
|---|---|---|
| `SHARED_S7P_CLIENT_ID` | `c1334fad-5f85-4c88-916a-72fff3cb113d` | c2 readback: `id-pegw-eus2-s7p-candidate` (`rg-planetexpress-gateway-eastus2`) |
| `SHARED_S7P_PRINCIPAL_ID` | `2405fdc8-bc19-422f-8bea-41c97515c3cb` | c2 readback: `id-pegw-eus2-s7p-candidate` (`rg-planetexpress-gateway-eastus2`) |
| Readback timestamp | `2026-12-03T13:27:54.055753Z` | c2's read-only verification of the candidate-exclusive UAMI |

Both values were read-only verified by c2 against the candidate-exclusive UAMI
`id-pegw-eus2-s7p-candidate` in `rg-planetexpress-gateway-eastus2`, sourced
from deployment `uami-candidate-20261203-7d6f4a91` (Succeeded).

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
  (`origin-not-private` or `origin-probe-addresses`). Every address must also
  equal the pinned `private_address` exactly; any other private answer, such as
  another environment or a stale record, refuses (`origin-address-mismatch`).
- `fqdnSha256` and `addressCount`. Addresses are never recorded.

If exec is unavailable or the probe fails, the stage deactivates the canary and
stops before the worker-bearing revision is created. The
release identity's exec permission is lane practice (the stream probe uses the
same transport); no role grants it in a reviewed document. If exec is refused,
the stage fails closed and no role is added.

The probe makes no unauthenticated request. Refusal of unadmitted callers is
proved only by c2's `crossAppIsolation` negatives, not by AI4IA.

The probe's FQDN is the pinned placement host, and it refuses
(`origin-probe-fqdn`) any other name.

### Closed ingress until activation

The candidate environment's ingress starts closed to AI4IA. AI4IA is admitted
only at its own activation step, and neither this lane nor these documents
open it earlier. Readiness evidence therefore never assumes pre-activation
reachability from AI4IA: the artifact covers c2-owned configuration, and c2's
positive `sharedIdentityAdmission` and `crossAppIsolation` negatives are
captured at that activation step, not before. The private-resolution probe
needs only DNS, not reachability.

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

The hash includes `manifestSha256`, so it is recomputed when the placement is
pinned and the manifest re-derived; `scope` prints it.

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

Reason codes are fixed kebab-case strings such as `placement-not-pinned`,
`placement-binding-mismatch`, `binding-gateway-host`,
`apim-principal-is-apim-principal`, `dns-zone-not-gateway-domain`,
`dns-link-not-caller-vnet`, `origin-not-private`, `origin-address-mismatch`,
`rpin-not-pinned`, `observed-stale` and
`generated-future`. The code says
which rule failed and never includes the value that failed it. The full set is
defined in `scripts/c2_shared_readiness.py`, and its tests exercise each
refusal.
