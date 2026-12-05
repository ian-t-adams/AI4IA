"""The one parser for c2's shared-host readiness artifact (``ai4ia-c2-shared-host-readiness/v1``).

Both c2's pre-handoff validation (the ``validate`` CLI below) and the protected
release lane's admission import this module. Nothing here performs network,
Azure or GitHub access, and nothing prints field values, resource IDs or bytes:
the CLI reports only the artifact's sha256, byte length, schema id and
per-check pass/fail with fixed reason codes.

``activation_ready`` is computed here from checks that actually passed; it is
never read from a file. See ``docs/runbooks/c2-shared-readiness-v1.md``.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import gzip
import hashlib
import io
import ipaddress
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

SCHEMA_ID = "ai4ia-c2-shared-host-readiness/v1"
SCOPE_SCHEMA_ID = "ai4ia-qualified-scope/v1"
MAX_ARTIFACT_BYTES = 64 * 1024
MAX_SECRET_CHARS = 128 * 1024
FRESHNESS_WINDOW = timedelta(hours=24)
CLOCK_SKEW = timedelta(minutes=5)

# #716 scope names the R-pin stage enables. ``embeddings`` additionally needs the
# manifest's /embeddings operation, which the R-pin manifest does not declare.
QUALIFIABLE_SCOPES = ("document_processing", "memory_planner", "summarization", "tool_loop")
EMBEDDINGS_SCOPE = "embeddings"

# The reviewed C4 Stage A inventory (scripts/hosted_gateway_release.py C4_DEPLOYMENTS).
STAGE_A_DEPLOYMENTS = tuple(sorted(
    f"{model}-slurmfactory-{region}-{sku}"
    for model in ("gpt-5.4-mini", "gpt-5.4", "gpt-5.2", "gpt-5.4-nano", "gpt-5-mini", "model-router")
    for region in ("eastus2", "swedencentral")
    for sku in ("dz", "glbl")
    if not (model in ("gpt-5.2", "gpt-5.4-nano") and region == "swedencentral" and sku == "dz")
))

GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX40 = re.compile(r"[0-9a-f]{40}")
TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
REFERENCE = re.compile(r"[A-Za-z0-9._:/#@+-]{1,256}")
ARM_SEGMENT = r"[A-Za-z0-9._()-]{1,90}"
ARM_PREFIX = rf"/subscriptions/[0-9a-f-]{{36}}/resourceGroups/{ARM_SEGMENT}/providers/"
PEERING_ID = re.compile(
    ARM_PREFIX + rf"Microsoft\.Network/virtualNetworks/{ARM_SEGMENT}/virtualNetworkPeerings/{ARM_SEGMENT}",
    re.IGNORECASE)
VNET_ID = re.compile(ARM_PREFIX + rf"Microsoft\.Network/virtualNetworks/{ARM_SEGMENT}", re.IGNORECASE)
ZONE_ID = re.compile(ARM_PREFIX + r"Microsoft\.Network/privateDnsZones/[A-Za-z0-9.-]{1,253}", re.IGNORECASE)
LINK_ID = re.compile(
    ARM_PREFIX + rf"Microsoft\.Network/privateDnsZones/[A-Za-z0-9.-]{{1,253}}/virtualNetworkLinks/{ARM_SEGMENT}",
    re.IGNORECASE)

# The APIM API that /ai4ia-prod/v1 forwards to: name and path are distinct identities.
APIM_API_NAME = "ai4ia-prod-openai"
APIM_API_PATH = "ai4ia-prod"
# OLD shared S7P UAMI -- REJECTED. The serving proxy holds this general-purpose
# identity with no per-route caller binding, so it can never satisfy AI4IA's
# per-route-bound trust requirement. _shared_identity below refuses it
# unconditionally, independent of whatever is currently pinned below, so it can
# never become trusted again even if some future pin reused it by mistake.
REJECTED_SHARED_S7P_CLIENT_ID = "71d4b74e-729a-4de0-9b7e-a5ff51c6f75a"
REJECTED_SHARED_S7P_PRINCIPAL_ID = "ff1eb682-bd69-48a1-96d0-14fa667a1f94"
# Either retired GUID is refused in *every* shared proxy identity field
# (sharedS7pClientId and sharedS7pPrincipalId, in both apimPolicy and
# sharedIdentityAdmission) -- not just the field it was originally issued for.
# callerBinding is a separate identity (the candidate's own caller client ID)
# and is unaffected by this set.
REJECTED_SHARED_S7P_IDENTITIES = frozenset({REJECTED_SHARED_S7P_CLIENT_ID, REJECTED_SHARED_S7P_PRINCIPAL_ID})

# The single pinned candidate-exclusive shared S7P identity (c2 readback). This
# identity belongs exclusively to the candidate workload and is used across all
# of that workload's routes -- it is not scoped to one route or caller; S7P
# enforces the caller-to-route binding separately (see the callerBinding check).
# Both stay unset (None) until c2 hands back the real client and principal IDs
# for that candidate-exclusive identity; every check that needs one refuses
# `shared-identity-not-pinned` until then. See
# docs/runbooks/c2-shared-readiness-v1.md.
#
# Pinned from c2's read-only verification of id-pegw-eus2-s7p-candidate
# (rg-planetexpress-gateway-eastus2) at 2026-12-03T13:27:54.055753Z. See the
# runbook's Identities table for provenance.
SHARED_S7P_CLIENT_ID: str | None = "c1334fad-5f85-4c88-916a-72fff3cb113d"
SHARED_S7P_PRINCIPAL_ID: str | None = "2405fdc8-bc19-422f-8bea-41c97515c3cb"
APIM_SYSTEM_PRINCIPAL_ID = "1ed32693-276e-486c-87a9-048d0ffa0b74"
COMMON = ("evidenceRef", "evidenceSource", "observedAt", "passed")
CHECKS: dict[str, dict[str, Any]] = {
    "routeForwarding": {
        "sources": ("arm-get",),
        "fields": ("apimApiName", "apimApiPath", "pathPrefix", "s7pRouteConfigSha256", "stripPrefix"),
    },
    "callerBinding": {
        "sources": ("arm-get",),
        "fields": ("bound", "callerClientId", "comparedAgainst"),
    },
    "apimPolicy": {
        "sources": ("arm-get",),
        "fields": ("apimApiName", "apimApiPath", "policySha256",
                   "sharedS7pClientId", "sharedS7pClientIdComparedAgainst",
                   "sharedS7pPrincipalId", "sharedS7pPrincipalIdComparedAgainst"),
    },
    # Policy metadata never proves admission: only a positive call with the shared identity does.
    "sharedIdentityAdmission": {
        "sources": ("c2-test-run",),
        "fields": ("apimApiName", "gatewayHost", "positiveCalls", "positiveCallsSucceeded",
                   "sharedS7pClientId"),
    },
    "crossAppIsolation": {
        "sources": ("c2-test-run",),
        "fields": ("negativeCases", "negativeCasesRefused"),
    },
    "peerings": {
        "sources": ("arm-get",),
        "fields": ("items",),
    },
    "callerDnsLink": {
        "sources": ("arm-get",),
        "fields": ("linkId", "privateDnsZoneId", "provisioningState",
                   "virtualNetworkId", "virtualNetworkLinkState"),
    },
}
# callerOriginResolution is not an artifact check: c2 cannot observe AI4IA's caller
# before the artifact exists. The repin stage owns it (``verify_origin_probe``), and
# admission requires both this artifact and that probe.
ORIGIN_PROBE_MAX_ADDRESSES = 16
TOP_LEVEL = ("bindings", "checks", "generatedAt", "producer", "schema")
PRODUCER = ("owner", "reviewedCommit", "runId")
BINDINGS = ("audience", "baseUrl", "callerClientId", "gatewayHost", "manifestBytes",
            "manifestSha256", "pathPrefix", "qualifiedScopeSha256", "sidecarSha256")
PEERING_ITEM = ("id", "peeringState", "peeringSyncLevel", "remoteVirtualNetworkId")
REPORT_ORDER = ("encoding", "schema", "producer", "bindings", "freshness", *CHECKS)


class ReadinessError(ValueError):
    """A refusal. ``code`` is a fixed reason code, never artifact content."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


HOST_NAME = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
# The AI4IA caller VNet (address space 10.241.0.0/25). It is AI4IA-owned and does
# not move with the shared placement; callerDnsLink must link the pinned zone to it.
AI4IA_CALLER_VNET_ID = (
    "/subscriptions/e852113b-6cb5-441c-ac68-26cff884e479/resourceGroups/rg-ai4ia-slurmfactory"
    "/providers/Microsoft.Network/virtualNetworks/vnet-ai4ia-slurmfactory-api-private"
)


@dataclass(frozen=True)
class GatewayPlacement:
    """The one reviewed shared-gateway placement.

    ``host`` sits directly in ``private_dns_zone``. ``private_address`` is the
    environment's internal static IP (the zone's wildcard A record) and must lie in
    ``gateway_subnet``; the stage's origin probe requires every resolved address to
    equal it exactly.
    """

    host: str
    private_dns_zone: str
    gateway_subnet: str
    private_address: str
    path_prefix: str = "/ai4ia-prod/v1"

    def __post_init__(self) -> None:
        if (HOST_NAME.fullmatch(self.host) is None or HOST_NAME.fullmatch(self.private_dns_zone) is None
                or not self.host.endswith("." + self.private_dns_zone)
                or "." in self.host[: -len(self.private_dns_zone) - 1]):
            raise ValueError("gateway placement is inconsistent")
        try:
            subnet = ipaddress.IPv4Network(self.gateway_subnet, strict=True)
            address = ipaddress.IPv4Address(self.private_address)
        except ValueError:
            raise ValueError("gateway placement is inconsistent") from None
        if (str(subnet) != self.gateway_subnet or str(address) != self.private_address
                or not subnet.is_private or address not in subnet
                or address in (subnet.network_address, subnet.broadcast_address)):
            raise ValueError("gateway placement is inconsistent")

    @property
    def base_url(self) -> str:
        return f"https://{self.host}{self.path_prefix}"


# The single reviewed placement pin, read by both the c2 ``validate`` CLI and lane
# admission; an artifact can never supply or override it. CONFIRMED by c2's Slice 2
# readback (2026-12-02): the dedicated internal environment cae-pegw-eus2-shared
# (vnet-pegw-eus2, subnet 10.250.3.64/26), this host, its private DNS zone with
# wildcard A -> 10.250.3.113, and the zone's AI4IA caller-VNet and gateway-VNet
# links (both Completed). Candidate ingress is deny-all until AI4IA activation.
# Confirmation does not admit anything: RPIN, C3_DERIVED_SHARED_* and the readiness
# pin stay unset until the protected-lane derivation and a c2 readiness artifact are
# reviewed, so every R admission still refuses. Changing this pin requires a new
# regenerate-c3-shared-proxy.py derivation, new RPIN and C3_DERIVED_SHARED_* pins
# and a new c2 readiness artifact.
PLACEMENT: GatewayPlacement | None = GatewayPlacement(
    host="ca-pegw-eus2-s7p-candidate.thankfulbay-dd5d4573.eastus2.azurecontainerapps.io",
    private_dns_zone="thankfulbay-dd5d4573.eastus2.azurecontainerapps.io",
    gateway_subnet="10.250.3.64/26",
    private_address="10.250.3.113",
)


def require_placement() -> GatewayPlacement:
    if PLACEMENT is None:
        raise ReadinessError("placement-not-pinned")
    return PLACEMENT


@dataclass(frozen=True)
class SharedHostBinding:
    manifest_sha256: str
    manifest_bytes: int
    sidecar_sha256: str
    gateway_host: str
    private_dns_zone: str
    base_url: str
    path_prefix: str
    caller_client_id: str
    audience: str
    deployments: tuple[str, ...]
    scopes: tuple[str, ...]
    qualified_scope_sha256: str

    def as_bindings(self) -> dict[str, Any]:
        return {
            "audience": self.audience,
            "baseUrl": self.base_url,
            "callerClientId": self.caller_client_id,
            "gatewayHost": self.gateway_host,
            "manifestBytes": self.manifest_bytes,
            "manifestSha256": self.manifest_sha256,
            "pathPrefix": self.path_prefix,
            "qualifiedScopeSha256": self.qualified_scope_sha256,
            "sidecarSha256": self.sidecar_sha256,
        }


# The R-pin: the shared-host manifest/sidecar derived offline from the pinned C3
# originals by scripts/regenerate-c3-shared-proxy.py for PLACEMENT. Pins only; bytes
# stay private. UNSET until the confirmed placement's derivation is reviewed: the earlier derivation
# (manifest 8dac7be4…, sidecar f9b9b541…) bound an abandoned external host and is
# never admitted.
RPIN: SharedHostBinding | None = None
PINNED_BINDINGS: dict[str, SharedHostBinding] = {} if RPIN is None else {RPIN.manifest_sha256: RPIN}


def _require_placement_binding(record: SharedHostBinding) -> SharedHostBinding:
    """The record must be the binding for the single pinned placement."""
    placement = require_placement()
    if (record.gateway_host != placement.host
            or record.private_dns_zone != placement.private_dns_zone
            or record.base_url != placement.base_url
            or record.path_prefix != placement.path_prefix):
        raise ReadinessError("placement-binding-mismatch")
    return record


# --------------------------------------------------------------------------- encoding


def canonical_json(value: Any) -> bytes:
    """Canonical artifact bytes: sorted keys, compact separators, ASCII, one trailing LF."""
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
            + "\n").encode("ascii")


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ReadinessError("duplicate-key")
        result[key] = value
    return result


def _reject_constant(_name: str) -> Any:
    raise ReadinessError("non-finite-number")


def strict_loads(data: bytes) -> Any:
    try:
        text = data.decode("utf-8")
        return json.loads(text, object_pairs_hook=_strict_object, parse_constant=_reject_constant)
    except ReadinessError:
        raise
    except (UnicodeDecodeError, ValueError):
        raise ReadinessError("invalid-json") from None


def decode_secret(value: str) -> bytes:
    """Decode the ``AI4IA_C2_SHARED_READINESS_GZIP_B64`` secret in memory, bounded."""
    if not value or len(value) > MAX_SECRET_CHARS or not value.isascii():
        raise ReadinessError("secret-shape")
    try:
        packed = base64.b64decode(value.encode("ascii"), validate=True)
        with gzip.GzipFile(fileobj=io.BytesIO(packed), mode="rb") as stream:
            data = stream.read(MAX_ARTIFACT_BYTES + 1)
            trailing = stream.read(1)
    except (binascii.Error, OSError, EOFError, ValueError):
        raise ReadinessError("secret-decode") from None
    if trailing or len(data) > MAX_ARTIFACT_BYTES:
        raise ReadinessError("artifact-too-large")
    return data


# --------------------------------------------------------------------------- scope set


def qualified_scope_set(
    manifest_bytes: bytes, deployments: tuple[str, ...] | list[str], scopes: tuple[str, ...] | list[str],
) -> dict[str, Any]:
    """Derive the frozen {models, operations, scopes} set from the exact manifest bytes.

    Each deployment must be the sole target of exactly one manifest model entry, and
    every operation it lists must be declared in the manifest's top-level operations.
    """
    manifest = strict_loads(manifest_bytes)
    if not isinstance(manifest, dict):
        raise ReadinessError("scope-manifest-shape")
    models = manifest.get("models")
    operations = manifest.get("operations")
    if not isinstance(models, dict) or not isinstance(operations, list):
        raise ReadinessError("scope-manifest-shape")
    declared: dict[str, dict[str, str]] = {}
    for entry in operations:
        if (not isinstance(entry, dict) or set(entry) != {"method", "path", "stream"}
                or not all(isinstance(entry[k], str) for k in entry)
                or entry["path"] in declared):
            raise ReadinessError("scope-manifest-shape")
        declared[entry["path"]] = {k: entry[k] for k in ("method", "path", "stream")}

    names = list(deployments)
    scope_names = list(scopes)
    if not names or len(set(names)) != len(names) or any(not isinstance(n, str) for n in names):
        raise ReadinessError("scope-deployments")
    if (len(set(scope_names)) != len(scope_names)
            or any(s not in (*QUALIFIABLE_SCOPES, EMBEDDINGS_SCOPE) for s in scope_names)):
        raise ReadinessError("scope-unsupported")
    if EMBEDDINGS_SCOPE in scope_names and "/embeddings" not in declared:
        raise ReadinessError("scope-embeddings-unavailable")

    selected = []
    used: set[str] = set()
    for name in sorted(names):
        matches = []
        for key, value in models.items():
            if not isinstance(value, dict) or not isinstance(value.get("targets"), list):
                raise ReadinessError("scope-manifest-shape")
            if any(isinstance(t, dict) and t.get("deployment") == name for t in value["targets"]):
                matches.append((key, value))
        if len(matches) != 1:
            raise ReadinessError("scope-deployment-not-unique")
        key, value = matches[0]
        targets = value["targets"]
        ops = value.get("operations")
        if (len(targets) != 1 or not isinstance(targets[0].get("sku"), str)
                or not isinstance(ops, list) or not ops
                or any(not isinstance(op, str) or op not in declared for op in ops)
                or len(set(ops)) != len(ops)):
            raise ReadinessError("scope-model-shape")
        used.update(ops)
        selected.append({
            "deployment": name,
            "modelKey": key,
            "operations": sorted(ops),
            "sku": targets[0]["sku"],
        })
    return {
        "schema": SCOPE_SCHEMA_ID,
        "manifestSha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "models": selected,
        "operations": [declared[path] for path in sorted(used)],
        "scopes": sorted(scope_names),
    }


def qualified_scope_bytes(scope_set: dict[str, Any]) -> bytes:
    """Hash input: compact sorted-key ASCII JSON, no trailing newline."""
    return json.dumps(scope_set, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":")).encode("ascii")


def qualified_scope_sha256(
    manifest_bytes: bytes, deployments: tuple[str, ...] | list[str], scopes: tuple[str, ...] | list[str],
) -> str:
    return hashlib.sha256(
        qualified_scope_bytes(qualified_scope_set(manifest_bytes, deployments, scopes))).hexdigest()


# --------------------------------------------------------------------------- bindings


def derive_bindings(manifest_bytes: bytes, sidecar_bytes: bytes) -> SharedHostBinding:
    """Re-derive the bindings from the exact consumed bytes and require the pinned record.

    The audience, caller and host come from the manifest bytes, not from constants;
    the result must then equal the reviewed pin for that manifest digest.
    """
    digest = hashlib.sha256(manifest_bytes).hexdigest()
    require_placement()
    record = PINNED_BINDINGS.get(digest)
    if record is None or len(manifest_bytes) != record.manifest_bytes:
        raise ReadinessError("manifest-not-pinned")
    if hashlib.sha256(sidecar_bytes).hexdigest() != record.sidecar_sha256:
        raise ReadinessError("sidecar-not-pinned")
    manifest = strict_loads(manifest_bytes)
    try:
        gateway = manifest["gateway"]
        auth = manifest["auth"]
        base_url = gateway["baseUrl"]
        hosts = gateway["allowedHosts"]
        path_prefix = gateway["pathPrefix"]
        caller = auth["callerClientId"]
        audience = auth["audience"]
    except (KeyError, TypeError):
        raise ReadinessError("manifest-shape") from None
    if (not isinstance(base_url, str) or not isinstance(hosts, list) or len(hosts) != 1
            or not all(isinstance(v, str) for v in (hosts[0], path_prefix, caller, audience))):
        raise ReadinessError("manifest-shape")
    parts = urlsplit(base_url)
    if (parts.scheme != "https" or parts.hostname != hosts[0] or parts.port is not None
            or parts.path != path_prefix or parts.query or parts.fragment):
        raise ReadinessError("manifest-shape")
    derived = SharedHostBinding(
        manifest_sha256=digest,
        manifest_bytes=len(manifest_bytes),
        sidecar_sha256=record.sidecar_sha256,
        gateway_host=hosts[0],
        # The zone is not in the manifest; it is the reviewed pin and must contain the host.
        private_dns_zone=record.private_dns_zone,
        base_url=base_url,
        path_prefix=path_prefix,
        caller_client_id=caller,
        audience=audience,
        deployments=record.deployments,
        scopes=record.scopes,
        qualified_scope_sha256=qualified_scope_sha256(manifest_bytes, record.deployments, record.scopes),
    )
    if derived != record or not derived.gateway_host.endswith("." + derived.private_dns_zone):
        raise ReadinessError("manifest-binding-mismatch")
    return _require_placement_binding(derived)


def pinned_binding(manifest_sha256: str, sidecar_sha256: str) -> SharedHostBinding:
    require_placement()
    record = PINNED_BINDINGS.get(manifest_sha256)
    if record is None:
        raise ReadinessError("manifest-not-pinned")
    if sidecar_sha256 != record.sidecar_sha256:
        raise ReadinessError("sidecar-not-pinned")
    return _require_placement_binding(record)


# --------------------------------------------------------------------------- validation


def parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or TIMESTAMP.fullmatch(value) is None:
        raise ReadinessError("timestamp-format")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ReadinessError("timestamp-format") from None


def _exact_keys(value: Any, keys: tuple[str, ...], code: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ReadinessError(code)
    return value


def _is_true(value: Any) -> bool:
    return type(value) is bool and value is True


def _is_false(value: Any) -> bool:
    return type(value) is bool and value is False


def _guid(value: Any, code: str) -> str:
    if not isinstance(value, str) or GUID.fullmatch(value) is None:
        raise ReadinessError(code)
    return value


def _shared_identity(value: Any, expected: str | None, forbidden: frozenset[str], prefix: str) -> str:
    """Exact full-GUID match to the pinned shared S7P identity.

    Never the APIM system principal, and never any GUID in ``forbidden`` (the
    old general-purpose shared UAMI's client *and* principal IDs, rejected in
    every shared proxy identity field) -- that refusal is unconditional and
    runs before the pin check, so it holds even once a real identity is
    pinned. While ``expected`` is unset (``None``), every value refuses
    ``shared-identity-not-pinned``: a passing result is impossible until c2
    hands back the real candidate-exclusive identity.
    """
    actual = _guid(value, f"{prefix}-guid")
    if actual == APIM_SYSTEM_PRINCIPAL_ID:
        raise ReadinessError(f"{prefix}-is-apim-principal")
    if actual in forbidden:
        raise ReadinessError(f"{prefix}-is-rejected-shared-identity")
    if expected is None:
        raise ReadinessError("shared-identity-not-pinned")
    if actual != expected:
        raise ReadinessError(f"{prefix}-mismatch")
    return actual


def _check_common(name: str, value: Any) -> dict[str, Any]:
    spec = CHECKS[name]
    check = _exact_keys(value, (*COMMON, *spec["fields"]), "check-keys")
    if type(check["passed"]) is not bool:
        raise ReadinessError("check-passed-type")
    if check["evidenceSource"] not in spec["sources"]:
        raise ReadinessError("check-evidence-source")
    if not isinstance(check["evidenceRef"], str) or REFERENCE.fullmatch(check["evidenceRef"]) is None:
        raise ReadinessError("check-evidence-ref")
    parse_timestamp(check["observedAt"])
    return check


def _verify_check(name: str, check: dict[str, Any], binding: SharedHostBinding,
                  checks: dict[str, Any]) -> None:
    """Field-wise proof. ``passed=true`` contradicting its own fields refuses."""
    if name == "routeForwarding":
        if check["pathPrefix"] != binding.path_prefix:
            raise ReadinessError("route-path-prefix")
        if not _is_false(check["stripPrefix"]):
            raise ReadinessError("route-strips-prefix")
        if check["apimApiName"] != APIM_API_NAME:
            raise ReadinessError("route-apim-name")
        if check["apimApiPath"] != APIM_API_PATH:
            raise ReadinessError("route-apim-path")
        if not isinstance(check["s7pRouteConfigSha256"], str) or not HEX64.fullmatch(check["s7pRouteConfigSha256"]):
            raise ReadinessError("route-config-digest")
    elif name == "callerBinding":
        if _guid(check["callerClientId"], "caller-guid") != binding.caller_client_id:
            raise ReadinessError("caller-mismatch")
        if check["comparedAgainst"] != "shared-s7p-caller-allowlist":
            raise ReadinessError("caller-comparison-source")
        if not _is_true(check["bound"]):
            raise ReadinessError("caller-not-bound")
    elif name == "apimPolicy":
        client = _shared_identity(check["sharedS7pClientId"], SHARED_S7P_CLIENT_ID,
                                   REJECTED_SHARED_S7P_IDENTITIES, "apim-client")
        _shared_identity(check["sharedS7pPrincipalId"], SHARED_S7P_PRINCIPAL_ID,
                          REJECTED_SHARED_S7P_IDENTITIES, "apim-principal")
        if check["sharedS7pClientIdComparedAgainst"] != "apim-policy-token-appid-azp":
            raise ReadinessError("apim-client-comparison-source")
        if check["sharedS7pPrincipalIdComparedAgainst"] != "managed-identity-principal-id":
            raise ReadinessError("apim-principal-comparison-source")
        if binding.caller_client_id == client:
            raise ReadinessError("apim-identity-is-caller")
        if check["apimApiName"] != APIM_API_NAME:
            raise ReadinessError("apim-api-name")
        if check["apimApiPath"] != APIM_API_PATH:
            raise ReadinessError("apim-api-path")
        if not isinstance(check["policySha256"], str) or not HEX64.fullmatch(check["policySha256"]):
            raise ReadinessError("apim-policy-digest")
    elif name == "sharedIdentityAdmission":
        _shared_identity(check["sharedS7pClientId"], SHARED_S7P_CLIENT_ID,
                          REJECTED_SHARED_S7P_IDENTITIES, "admission-client")
        if check["apimApiName"] != APIM_API_NAME:
            raise ReadinessError("admission-api-name")
        if check["gatewayHost"] != binding.gateway_host:
            raise ReadinessError("admission-gateway-host")
        calls, succeeded = check["positiveCalls"], check["positiveCallsSucceeded"]
        if type(calls) is not int or type(succeeded) is not int or not 1 <= calls <= 1000:
            raise ReadinessError("admission-count")
        if succeeded != calls:
            raise ReadinessError("admission-not-succeeded")
    elif name == "crossAppIsolation":
        cases, refused = check["negativeCases"], check["negativeCasesRefused"]
        if type(cases) is not int or type(refused) is not int or not 1 <= cases <= 1000:
            raise ReadinessError("isolation-count")
        if refused != cases:
            raise ReadinessError("isolation-not-refused")
    elif name == "peerings":
        items = check["items"]
        if not isinstance(items, list) or not 1 <= len(items) <= 8:
            raise ReadinessError("peering-count")
        seen: set[str] = set()
        for item in items:
            item = _exact_keys(item, PEERING_ITEM, "peering-keys")
            if (not isinstance(item["id"], str) or PEERING_ID.fullmatch(item["id"]) is None
                    or not isinstance(item["remoteVirtualNetworkId"], str)
                    or VNET_ID.fullmatch(item["remoteVirtualNetworkId"]) is None):
                raise ReadinessError("peering-id")
            if item["id"].casefold() in seen:
                raise ReadinessError("peering-duplicate")
            seen.add(item["id"].casefold())
            if item["peeringState"] != "Connected" or item["peeringSyncLevel"] != "FullyInSync":
                raise ReadinessError("peering-not-connected")
    elif name == "callerDnsLink":
        if (not isinstance(check["privateDnsZoneId"], str) or not ZONE_ID.fullmatch(check["privateDnsZoneId"])
                or not isinstance(check["linkId"], str) or not LINK_ID.fullmatch(check["linkId"])
                or not isinstance(check["virtualNetworkId"], str)
                or not VNET_ID.fullmatch(check["virtualNetworkId"])):
            raise ReadinessError("dns-link-id")
        if not check["linkId"].casefold().startswith(check["privateDnsZoneId"].casefold() + "/"):
            raise ReadinessError("dns-link-zone")
        # Exactly the reviewed pinned zone, which must also contain the bound host,
        # linked to the pinned AI4IA caller VNet. This metadata never satisfies
        # readiness without the other checks and the stage's own
        # callerOriginResolution probe.
        placement = require_placement()
        zone_name = check["privateDnsZoneId"].rsplit("/", 1)[1].casefold()
        if (zone_name != placement.private_dns_zone or zone_name != binding.private_dns_zone
                or not binding.gateway_host.endswith("." + binding.private_dns_zone)):
            raise ReadinessError("dns-zone-not-gateway-domain")
        if check["virtualNetworkId"].casefold() != AI4IA_CALLER_VNET_ID.casefold():
            raise ReadinessError("dns-link-not-caller-vnet")
        if check["virtualNetworkLinkState"] != "Completed" or check["provisioningState"] != "Succeeded":
            raise ReadinessError("dns-link-state")
    if not _is_true(check["passed"]):
        raise ReadinessError("check-not-passed")


@dataclass
class ReadinessResult:
    sha256: str
    byte_length: int
    schema: str = "unknown"
    checks: dict[str, str | None] = field(default_factory=dict)

    @property
    def activation_ready(self) -> bool:
        return (set(self.checks) == set(REPORT_ORDER)
                and all(code is None for code in self.checks.values()))

    def first_failure(self) -> str | None:
        for name in REPORT_ORDER:
            code = self.checks.get(name, "not-evaluated")
            if code is not None:
                return f"{name}:{code}"
        return None

    def report(self) -> dict[str, Any]:
        return {
            "sha256": self.sha256,
            "bytes": self.byte_length,
            "schema": self.schema,
            "activationReady": self.activation_ready,
            "checks": {name: "pass" if self.checks.get(name, "not-evaluated") is None
                       else f"fail:{self.checks.get(name, 'not-evaluated')}" for name in REPORT_ORDER},
        }


def _record(result: ReadinessResult, name: str, fn: Any) -> Any:
    try:
        value = fn()
    except ReadinessError as exc:
        result.checks[name] = exc.code
        return None
    result.checks[name] = None
    return value


def validate_artifact(data: bytes, binding: SharedHostBinding, t0: datetime) -> ReadinessResult:
    """Validate every field; ``activation_ready`` only when every check passed."""
    if t0.tzinfo is None:
        raise ValueError("t0 must be timezone-aware")
    result = ReadinessResult(sha256=hashlib.sha256(data).hexdigest(), byte_length=len(data))

    def encoding() -> dict[str, Any]:
        if len(data) > MAX_ARTIFACT_BYTES:
            raise ReadinessError("artifact-too-large")
        value = strict_loads(data)
        if not isinstance(value, dict):
            raise ReadinessError("not-an-object")
        if canonical_json(value) != data:
            raise ReadinessError("not-canonical")
        return value

    document = _record(result, "encoding", encoding)
    if document is None:
        return result

    def schema() -> None:
        _exact_keys(document, TOP_LEVEL, "top-level-keys")
        if document["schema"] != SCHEMA_ID:
            raise ReadinessError("schema-id")

    _record(result, "schema", schema)
    if result.checks["schema"] is not None:
        return result
    result.schema = SCHEMA_ID

    def producer() -> None:
        value = _exact_keys(document["producer"], PRODUCER, "producer-keys")
        if value["owner"] != "c2":
            raise ReadinessError("producer-owner")
        if not isinstance(value["reviewedCommit"], str) or HEX40.fullmatch(value["reviewedCommit"]) is None:
            raise ReadinessError("producer-commit")
        if not isinstance(value["runId"], str) or REFERENCE.fullmatch(value["runId"]) is None:
            raise ReadinessError("producer-run")

    def bindings() -> None:
        value = _exact_keys(document["bindings"], BINDINGS, "binding-keys")
        expected = binding.as_bindings()
        for key in BINDINGS:
            actual = value[key]
            if type(actual) is not type(expected[key]) or actual != expected[key]:
                raise ReadinessError(f"binding-{_kebab(key)}")

    _record(result, "producer", producer)
    _record(result, "bindings", bindings)

    raw_checks = document["checks"]
    if not isinstance(raw_checks, dict) or set(raw_checks) != set(CHECKS):
        for name in CHECKS:
            result.checks[name] = "check-set"
        parsed: dict[str, dict[str, Any]] = {}
    else:
        parsed = {}
        for name in CHECKS:
            check = _record(result, name, lambda name=name: _check_common(name, raw_checks[name]))
            if check is not None:
                parsed[name] = check
        for name, check in parsed.items():
            _record(result, name, lambda name=name, check=check: _verify_check(name, check, binding, parsed))

    def freshness() -> None:
        generated = parse_timestamp(document["generatedAt"])
        lower = t0 - FRESHNESS_WINDOW
        if generated < lower:
            raise ReadinessError("generated-stale")
        if generated > t0 + CLOCK_SKEW:
            raise ReadinessError("generated-future")
        if len(parsed) != len(CHECKS):
            raise ReadinessError("observations-unavailable")
        for check in parsed.values():
            observed = parse_timestamp(check["observedAt"])
            if observed < lower:
                raise ReadinessError("observed-stale")
            if observed > generated:
                raise ReadinessError("observed-after-generated")

    _record(result, "freshness", freshness)
    return result


def _kebab(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z0-9])", "-", name).lower().replace("-2-5-6", "256")


def admit(data: bytes, manifest_bytes: bytes, sidecar_bytes: bytes, t0: datetime) -> ReadinessResult:
    """Lane admission: bindings derived from the consumed bytes; refuse unless ready."""
    binding = derive_bindings(manifest_bytes, sidecar_bytes)
    result = validate_artifact(data, binding, t0)
    if not result.activation_ready:
        raise ReadinessError(f"not-ready:{result.first_failure()}")
    return result


# ------------------------------------------------------------ stage-owned origin probe


def verify_origin_probe(result: Any) -> dict[str, Any]:
    """Classify the AI4IA-origin DNS resolution of the exact pinned shared host.

    ``result`` is the parsed output of the fixed in-replica resolver program:
    ``{"phase": "complete", "fqdn": <host>, "addresses": [...]}``, with every
    distinct IPv4 and IPv6 answer; ``phase == "overflow"`` (more answers than the
    cap) refuses rather than judging a truncated list. Only the
    sanitized classification is returned; addresses never reach a receipt.
    Every address must be a private (RFC 1918/ULA) unicast address: a public,
    loopback, link-local or unspecified answer means the caller is not resolving
    the shared environment's private zone, so it refuses. Every address must also
    equal the pinned environment static IP exactly; a different private answer
    (another environment, a stale record) refuses.
    """
    placement = require_placement()
    gateway_host = placement.host
    if not isinstance(result, dict) or set(result) != {"addresses", "fqdn", "phase"}:
        raise ReadinessError("origin-probe-shape")
    if result["phase"] == "overflow":
        raise ReadinessError("origin-probe-overflow")
    if result["phase"] != "complete":
        raise ReadinessError("origin-probe-incomplete")
    if result["fqdn"] != gateway_host:
        raise ReadinessError("origin-probe-fqdn")
    addresses = result["addresses"]
    if (not isinstance(addresses, list) or not 1 <= len(addresses) <= ORIGIN_PROBE_MAX_ADDRESSES
            or not all(isinstance(a, str) and len(a) <= 64 for a in addresses)):
        raise ReadinessError("origin-probe-addresses")
    for raw in addresses:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            raise ReadinessError("origin-probe-addresses") from None
        if (not address.is_private or address.is_loopback or address.is_link_local
                or address.is_unspecified or address.is_multicast or address.is_reserved):
            raise ReadinessError("origin-not-private")
        if address != ipaddress.ip_address(placement.private_address):
            raise ReadinessError("origin-address-mismatch")
    return {
        "resolvedPrivate": True,
        "fqdnSha256": hashlib.sha256(gateway_host.encode("ascii")).hexdigest(),
        "addressCount": len(set(addresses)),
    }


# --------------------------------------------------------------------------- CLI


def _parse_t0(value: str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc).replace(microsecond=0)
    return parse_timestamp(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="c2_shared_readiness.py",
        description="Validate a private c2 shared-host readiness artifact. Prints digests "
                    "and per-check pass/fail reason codes only.")
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate")
    validate.add_argument("--artifact", required=True)
    validate.add_argument("--manifest-sha256", required=True)
    validate.add_argument("--sidecar-sha256", required=True)
    validate.add_argument("--t0", default=None, help="UTC second-precision Z timestamp; default now")
    sub.add_parser("scope", help="print the pinned qualified scope digest and set metadata")
    args = parser.parse_args(argv)

    if args.command == "scope":
        if PLACEMENT is None:
            print(json.dumps({"refused": "placement-not-pinned"}, sort_keys=True))
            return 2
        if RPIN is None:
            print(json.dumps({"refused": "rpin-not-pinned"}, sort_keys=True))
            return 2
        print(json.dumps({
            "manifestSha256": RPIN.manifest_sha256,
            "qualifiedScopeSha256": RPIN.qualified_scope_sha256,
            "deployments": len(RPIN.deployments),
            "scopes": list(RPIN.scopes),
        }, sort_keys=True))
        return 0

    try:
        t0 = _parse_t0(args.t0)
        binding = pinned_binding(args.manifest_sha256, args.sidecar_sha256)
    except ReadinessError as exc:
        print(json.dumps({"activationReady": False, "refused": exc.code}, sort_keys=True))
        return 2
    try:
        with open(args.artifact, "rb") as handle:
            data = handle.read(MAX_ARTIFACT_BYTES + 1)
    except OSError:
        print(json.dumps({"activationReady": False, "refused": "artifact-unreadable"}, sort_keys=True))
        return 2
    result = validate_artifact(data, binding, t0)
    print(json.dumps(result.report(), sort_keys=True))
    return 0 if result.activation_ready else 1


if __name__ == "__main__":
    sys.exit(main())
