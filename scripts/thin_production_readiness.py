"""Strict thin readiness schemas; independently authenticated facts default to refusal."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from scripts.c2_shared_readiness import ReadinessError, strict_loads

SCHEMA_ID = "ai4ia-thin-production-readiness/v1"
MAX_BYTES = 65536
# Kept in parity with verify-image-provenance.py's MAX_VERIFY_BYTES by the controls.
MAX_PROVENANCE_BYTES = 64 * 1024 * 1024
MAX_DEPTH = 12
CHECKS = (
    "r1Qualified", "productionProvenance", "productionRevisionReadback",
    "productionOriginPositive", "productionCrossAppIsolation",
    "gatewayAndNetwork", "workersAndRollback",
)
FIELDS = {
    "producer": ("owner", "reviewedCommit", "runId"),
    "manifest": ("sha256", "bytes", "baseUrl", "audience", "callerClientId", "model", "operation"),
    "r1": ("revisionId", "templateSha256", "manifestSha256", "imageDigest",
           "qualificationEvidenceSha256", "qualificationEvidenceBytes"),
    "productionImage": ("image", "sourceCommit", "sourceRef", "workflowIdentity",
                        "runId", "runAttempt", "verifiedEvidenceSha256", "verifiedEvidenceBytes"),
    "productionRevision": ("appId", "revisionId", "templateSha256", "appStateSha256", "identityClientId",
                           "manifestSha256", "image", "trafficWeight"),
    "rollback": ("appId", "previousRevisionId", "previousTemplateSha256", "trafficStateSha256"),
    "gateway": ("routeConfigSha256", "apiPolicySha256", "inheritedPolicySetSha256",
                "admissionConfigVersionSha256", "networkStateSha256"),
}
CHECK_FIELDS = ("evidenceRef", "sha256", "bytes", "observedAt", "passed")
PRODUCER_FIELDS = ("repository", "workflow", "workflowCommit", "runId", "runAttempt")
BINDING_FIELDS = (
    "subscriptionId", "resourceGroup", "appResourceId", "revisionId", "imageDigest",
    "revisionTemplateSha256", "appStateSha256", "manifestSha256", "callerClientId",
    "audience", "model", "operation",
)
EVIDENCE_SCHEMAS = {
    "r1Qualified": ("ai4ia-thin-r1-evidence/v1", (
        "canaryRevisionId", "canaryImageDigest", "canaryTemplateSha256", "canaryManifestSha256",
        "canaryCallerClientId", "model", "operation", "legacyPrerequisitesEvidenceRef",
        "workerSafetyEvidenceRef", "smokeEvidenceRef",
    )),
    "productionProvenance": ("ai4ia-production-image-evidence/v1", (
        "imageRepository", "imageDigest", "sourceRepository", "sourceCommit", "workflowPath",
        "workflowCommit", "runId", "runAttempt", "provenanceEvidenceRef",
        "registryReceiptEvidenceRef", "productionProof",
    )),
    "productionRevisionReadback": ("ai4ia-revision-template-evidence/v1", (
        "revisionId", "provisioned", "running", "imageDigest", "templateProjectionRef",
        "appStateProjectionRef", "appEtag", "trafficWeight",
    )),
    "productionOriginPositive": ("ai4ia-revision-positive-evidence/v1", (
        "targetRevisionId", "targetHostname", "challengeId", "requestedModel", "operation",
        "correlationId", "responseClass", "platformTraceEvidenceRef", "gatewayTraceEvidenceRef",
    )),
    "productionCrossAppIsolation": ("ai4ia-revision-negative-evidence/v1", (
        "testedPrincipalId", "requestedPartition", "targetRevisionId", "challengeId",
        "expectedDecision", "observedDecision", "correlationId", "gatewayTraceEvidenceRef",
        "backendTraceEvidenceRef",
    )),
    "workersAndRollback": ("ai4ia-worker-safety-evidence/v1", (
        "revisionId", "workerConfigProjectionRef", "triggerInventoryRef", "workerDisableEvidenceRef",
        "runtimeObservationEvidenceRef", "previousRevisionId", "previousTemplateSha256",
        "previousReady", "fullTrafficPreimageRef", "recoveryOwner", "guardedExecutorSourceCommit",
    )),
    "gatewayAndNetwork": ("ai4ia-admission-isolation-evidence/v1", (
        "gatewayResourceId", "gatewayImageDigest", "gatewayPolicySha256", "admissionProjectionRef",
        "routeProjectionRef", "networkProjectionRef", "positiveEvidenceRef", "negativeEvidenceRef",
        "ingressSourceEvidenceRef",
    )),
}
HEX64 = r"[0-9a-f]{64}"
HEX40 = r"[0-9a-f]{40}"
GUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
APP_ID = (
    rf"/subscriptions/{GUID}/resourceGroups/[A-Za-z0-9._()-]{{1,90}}"
    r"/providers/Microsoft\.App/containerApps/[a-z][a-z0-9-]{0,30}[a-z0-9]"
)
REVISION_ID = APP_ID + r"/revisions/[a-z][a-z0-9-]{0,62}[a-z0-9]"
IMAGE = (
    r"[a-z0-9][a-z0-9-]{3,48}\.azurecr\.io/ai4ia/api-[a-z0-9-]+@sha256:" + HEX64
)

# Separately reviewed source pins, never supplied by an artifact or dispatch.
THIN_PRODUCTION_BINDINGS: bytes | None = None
THIN_PRODUCTION_READINESS_SHA256: str | None = None
THIN_PRODUCTION_VERIFIER_SHA256: str | None = None
THIN_PRODUCTION_PROJECTION_SHA256: str | None = None
THIN_PRODUCTION_EXECUTOR_SHA256: str | None = None


class Refused(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def require(condition: bool, code: str) -> None:
    if not condition:
        raise Refused(code)


def encode(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def matches(pattern: str, value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def exact(value: Any, keys: Any) -> None:
    require(isinstance(value, dict) and set(value) == set(keys), "thin-prod-schema")


def bounded_json(data: bytes) -> dict[str, Any]:
    require(type(data) is bytes and 1 <= len(data) <= MAX_BYTES, "thin-prod-encoding")
    try:
        value = strict_loads(data)

        def depth(item: Any, level: int = 0) -> None:
            require(level <= MAX_DEPTH, "thin-prod-encoding")
            if isinstance(item, dict):
                for child in item.values():
                    depth(child, level + 1)
            elif isinstance(item, list):
                for child in item:
                    depth(child, level + 1)

        depth(value)
        require(encode(value) == data, "thin-prod-encoding")
    except (ReadinessError, ValueError, UnicodeError, RecursionError, OverflowError) as error:
        if isinstance(error, Refused):
            raise
        raise Refused("thin-prod-encoding") from None
    require(isinstance(value, dict), "thin-prod-schema")
    return value


def timestamp(value: Any) -> datetime:
    require(matches(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value), "thin-prod-freshness")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        raise Refused("thin-prod-freshness") from None


def fresh(observed: datetime, now: datetime) -> None:
    require(
        isinstance(now, datetime) and now.tzinfo is not None and now.utcoffset() == timedelta(0)
        and timedelta(minutes=-5) <= now - observed <= timedelta(hours=24),
        "thin-prod-freshness",
    )


def validate_bindings(doc: dict[str, Any]) -> None:
    for section, keys in FIELDS.items():
        exact(doc[section], keys)
        for key, value in doc[section].items():
            if key.lower().endswith("sha256"):
                require(matches(HEX64, value), "thin-prod-schema")
            elif key.endswith("Bytes") or key == "bytes":
                limit = MAX_PROVENANCE_BYTES if (
                    section == "productionImage" and key == "verifiedEvidenceBytes"
                ) else MAX_BYTES
                require(type(value) is int and 1 <= value <= limit, "thin-prod-schema")
            elif key in ("runId",):
                require(matches(r"[1-9][0-9]{0,19}", value), "thin-prod-schema")
            else:
                require(type(value) is str or type(value) is int, "thin-prod-schema")
    producer, manifest, image, revision, rollback = (
        doc[k] for k in ("producer", "manifest", "productionImage", "productionRevision", "rollback")
    )
    require(
        producer["owner"] == "gateway" and matches(HEX40, producer["reviewedCommit"])
        and matches(HEX40, image["sourceCommit"]) and image["sourceRef"] == "refs/heads/main"
        and type(image["runAttempt"]) is int and 1 <= image["runAttempt"] <= 999999
        and matches(IMAGE, image["image"])
        and matches(r"https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}/"
                    r"\.github/workflows/deploy\.yml@refs/heads/main",
                    image["workflowIdentity"]),
        "thin-prod-schema",
    )
    try:
        url = urlsplit(manifest["baseUrl"])
        endpoint_ok = (matches(r"https://[a-z0-9.-]+(?::[0-9]+)?(?:/[a-zA-Z0-9_-]+)*",
                               manifest["baseUrl"])
                       and url.scheme == "https" and bool(url.hostname)
                       and (url.port is None or 1 <= url.port <= 65535)
                       and not url.username and not url.password and not url.query and not url.fragment
                       and not manifest["baseUrl"].endswith("/"))
    except (ValueError, TypeError):
        endpoint_ok = False
    require(
        endpoint_ok and matches(r"api://[A-Za-z0-9._-]+", manifest["audience"])
        and matches(GUID, manifest["callerClientId"])
        and matches(r"[a-z0-9]+(?:-[a-z0-9]+)*", manifest["model"])
        and len(manifest["model"]) <= 128
        and manifest["operation"] in ("/chat/completions", "/responses")
        and matches(APP_ID, revision["appId"]) and matches(REVISION_ID, revision["revisionId"])
        and revision["revisionId"].startswith(revision["appId"] + "/revisions/")
        and matches(REVISION_ID, doc["r1"]["revisionId"])
        and matches(r"sha256:" + HEX64, doc["r1"]["imageDigest"])
        and matches(REVISION_ID, rollback["previousRevisionId"])
        and rollback["previousRevisionId"].startswith(revision["appId"] + "/revisions/")
        and rollback["appId"] == revision["appId"]
        and len({doc["r1"]["revisionId"], revision["revisionId"], rollback["previousRevisionId"]}) == 3
        and revision["identityClientId"] == manifest["callerClientId"]
        and doc["r1"]["manifestSha256"] == manifest["sha256"]
        and revision["manifestSha256"] == manifest["sha256"]
        and revision["image"] == image["image"]
        and type(revision["trafficWeight"]) is int and revision["trafficWeight"] == 0,
        "thin-prod-binding",
    )


def parse(data: bytes, now: datetime) -> dict[str, Any]:
    """Validate only the outer envelope. This does not establish evidence truth."""
    doc = bounded_json(data)
    exact(doc, (*FIELDS, "schema", "generatedAt", "checks"))
    require(doc["schema"] == SCHEMA_ID, "thin-prod-schema")
    validate_bindings(doc)
    generated = timestamp(doc["generatedAt"])
    fresh(generated, now)
    exact(doc["checks"], CHECKS)
    addresses = []
    for check in doc["checks"].values():
        exact(check, CHECK_FIELDS)
        require(
            check["passed"] is True and matches(HEX64, check["sha256"])
            and check["evidenceRef"] == "sha256:" + check["sha256"]
            and type(check["bytes"]) is int and 1 <= check["bytes"] <= MAX_BYTES,
            "thin-prod-evidence",
        )
        observed = timestamp(check["observedAt"])
        fresh(observed, now)
        require(observed <= generated + timedelta(minutes=5), "thin-prod-freshness")
        addresses.append(check["sha256"])
    require(len(set(addresses)) == len(CHECKS), "thin-prod-evidence")
    return doc


def validate_producer(producer: Any) -> None:
    exact(producer, PRODUCER_FIELDS)
    require(
        matches(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9_.-]{1,100}", producer["repository"])
        and matches(r"\.github/workflows/[A-Za-z0-9_-]+\.ya?ml", producer["workflow"])
        and matches(HEX40, producer["workflowCommit"])
        and matches(r"[1-9][0-9]{0,19}", producer["runId"])
        and type(producer["runAttempt"]) is int and 1 <= producer["runAttempt"] <= 999999,
        "thin-prod-evidence",
    )


def evidence_binding(doc: dict[str, Any]) -> dict[str, Any]:
    revision, manifest = doc["productionRevision"], doc["manifest"]
    app = revision["appId"]
    return {
        "subscriptionId": app.split("/")[2], "resourceGroup": app.split("/")[4],
        "appResourceId": app, "revisionId": revision["revisionId"],
        "imageDigest": revision["image"].split("@")[1],
        "revisionTemplateSha256": revision["templateSha256"],
        "appStateSha256": revision["appStateSha256"], "manifestSha256": manifest["sha256"],
        "callerClientId": manifest["callerClientId"], "audience": manifest["audience"],
        "model": manifest["model"], "operation": manifest["operation"],
    }


def parse_evidence(name: str, data: bytes, doc: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Validate schema and defined bindings, never authenticate a producer or infer facts."""
    require(name in EVIDENCE_SCHEMAS, "thin-prod-evidence")
    evidence = bounded_json(data)
    exact(evidence, ("schema", "observedAt", "producer", "binding", "facts", "result"))
    schema, fields = EVIDENCE_SCHEMAS[name]
    require(evidence["schema"] == schema and evidence["result"] == "pass", "thin-prod-evidence")
    validate_producer(evidence["producer"])
    observed = timestamp(evidence["observedAt"])
    fresh(observed, now)
    require(
        observed == timestamp(doc["checks"][name]["observedAt"])
        and observed <= timestamp(doc["generatedAt"]) + timedelta(minutes=5),
        "thin-prod-freshness",
    )
    exact(evidence["binding"], BINDING_FIELDS)
    require(encode(evidence["binding"]) == encode(evidence_binding(doc)), "thin-prod-binding")
    facts = evidence["facts"]
    exact(facts, fields)
    for key, value in facts.items():
        if key.endswith("Ref"):
            valid = matches("sha256:" + HEX64, value)
        elif key.endswith("Sha256"):
            valid = matches(HEX64, value)
        elif key.endswith("ImageDigest") or key == "imageDigest":
            valid = matches("sha256:" + HEX64, value)
        elif key in ("productionProof", "provisioned", "running", "previousReady"):
            valid = value is True
        elif key == "trafficWeight":
            valid = type(value) is int and value == 0
        elif key == "runAttempt":
            valid = type(value) is int and 1 <= value <= 999999
        else:
            valid = isinstance(value, str) and 1 <= len(value) <= 1024 and value.isascii()
        require(valid, "thin-prod-evidence")
    revision, manifest, rollback, r1, image = (
        doc[key] for key in ("productionRevision", "manifest", "rollback", "r1", "productionImage")
    )
    expected: dict[str, Any] = {}
    if name == "r1Qualified":
        expected = {
            "canaryRevisionId": r1["revisionId"], "canaryImageDigest": r1["imageDigest"],
            "canaryTemplateSha256": r1["templateSha256"], "canaryManifestSha256": manifest["sha256"],
            "canaryCallerClientId": manifest["callerClientId"], "model": manifest["model"],
            "operation": manifest["operation"],
        }
    elif name == "productionProvenance":
        repository, image_digest = image["image"].split("@")
        expected = {
            "imageRepository": repository, "imageDigest": image_digest,
            "sourceRepository": image["workflowIdentity"].removeprefix("https://github.com/").split("/.github/")[0],
            "sourceCommit": image["sourceCommit"], "workflowCommit": image["sourceCommit"],
            "workflowPath": ".github/workflows/deploy.yml", "runId": image["runId"],
            "runAttempt": image["runAttempt"],
        }
    elif name == "productionRevisionReadback":
        expected = {
            "revisionId": revision["revisionId"], "imageDigest": revision["image"].split("@")[1],
            "templateProjectionRef": "sha256:" + revision["templateSha256"],
            "appStateProjectionRef": "sha256:" + revision["appStateSha256"],
        }
    elif name == "productionOriginPositive":
        expected = {"targetRevisionId": revision["revisionId"], "requestedModel": manifest["model"],
                    "operation": manifest["operation"]}
        require(matches(r"[a-z0-9][a-z0-9.-]{0,252}", facts["targetHostname"]), "thin-prod-evidence")
    elif name == "productionCrossAppIsolation":
        expected = {"targetRevisionId": revision["revisionId"],
                    "expectedDecision": "deny", "observedDecision": "deny"}
        require(matches(GUID, facts["testedPrincipalId"]), "thin-prod-evidence")
    elif name == "workersAndRollback":
        expected = {
            "revisionId": revision["revisionId"], "previousRevisionId": rollback["previousRevisionId"],
            "previousTemplateSha256": rollback["previousTemplateSha256"],
            "fullTrafficPreimageRef": "sha256:" + rollback["trafficStateSha256"],
        }
        require(matches(HEX40, facts["guardedExecutorSourceCommit"]), "thin-prod-evidence")
    require(all(facts[key] == value for key, value in expected.items()), "thin-prod-binding")
    return evidence


@dataclass(frozen=True)
class Pins:
    bindings: bytes
    readiness_sha256: str
    verifier_sha256: str
    projection_sha256: str
    executor_sha256: str


def source_pins() -> Pins:
    require(
        THIN_PRODUCTION_BINDINGS is not None
        and all(matches(HEX64, pin) for pin in (
            THIN_PRODUCTION_READINESS_SHA256, THIN_PRODUCTION_VERIFIER_SHA256,
            THIN_PRODUCTION_PROJECTION_SHA256, THIN_PRODUCTION_EXECUTOR_SHA256,
        )),
        "thin-prod-not-pinned",
    )
    assert THIN_PRODUCTION_BINDINGS is not None
    assert THIN_PRODUCTION_READINESS_SHA256 is not None
    assert THIN_PRODUCTION_VERIFIER_SHA256 is not None
    assert THIN_PRODUCTION_PROJECTION_SHA256 is not None
    assert THIN_PRODUCTION_EXECUTOR_SHA256 is not None
    return Pins(THIN_PRODUCTION_BINDINGS, THIN_PRODUCTION_READINESS_SHA256,
                THIN_PRODUCTION_VERIFIER_SHA256, THIN_PRODUCTION_PROJECTION_SHA256,
                THIN_PRODUCTION_EXECUTOR_SHA256)


class EvidenceVerifier(Protocol):
    source_sha256: str

    def verify(self, name: str, reference: str, size: int, envelope: bytes, now: datetime) -> bytes:
        """Resolve bounded evidence privately and independently verify its contents/producer.

        Provenance must run verify-image-provenance.py's signed SLSA/SPDX policy;
        R1 must use thin_r1_readiness in addition to retained legacy checks.
        No boolean or content hash can substitute for either verification.
        """
        ...


@dataclass(frozen=True)
class Snapshot:
    """Output of a future reviewed, complete effective-state projection, not ARM JSON."""

    production_revision: bytes
    rollback: bytes
    gateway: bytes
    traffic: tuple[tuple[str, int], ...]
    consumer_mode: str
    production_ready: bool
    rollback_ready: bool
    workers_disabled: bool
    dts_disabled: bool
    background_disabled: bool
    single_writer: bool
    observed_at: datetime
    state_version: str


class Projection(Protocol):
    source_sha256: str

    def read(self, bindings: bytes, now: datetime) -> Snapshot:
        """Fresh independent read including full effective identity/configuration and traffic."""
        ...


@dataclass(frozen=True)
class Decision:
    action: Literal["promote", "rollback"]
    app_id: str
    revision_id: str
    previous_revision_id: str
    expected_state_version: str
    readiness_sha256: str


class Executor(Protocol):
    source_sha256: str

    def execute(self, decision: Decision) -> None:
        """Guard one traffic-only write with single-writer/fresh drift checks; never replay."""
        ...


class UnavailableEvidence:
    source_sha256 = ""

    def verify(self, name: str, reference: str, size: int, envelope: bytes, now: datetime) -> bytes:
        raise Refused("thin-prod-evidence-verifier-unavailable")


class UnavailableProjection:
    source_sha256 = ""

    def read(self, bindings: bytes, now: datetime) -> Snapshot:
        raise Refused("thin-prod-projection-unavailable")


class UnavailableExecutor:
    source_sha256 = ""

    def execute(self, decision: Decision) -> None:
        raise Refused("thin-prod-executor-unavailable")


def bind(data: bytes, manifest: bytes, now: datetime, pins: Pins) -> dict[str, Any]:
    require(all(matches(HEX64, value) for value in (
        pins.readiness_sha256, pins.verifier_sha256, pins.projection_sha256, pins.executor_sha256,
    )), "thin-prod-pins")
    doc = parse(data, now)
    expected = bounded_json(pins.bindings)
    exact(expected, FIELDS)
    validate_bindings(expected)
    require(digest(data) == pins.readiness_sha256
            and encode({k: doc[k] for k in FIELDS}) == pins.bindings, "thin-prod-pins")
    validate_manifest(doc["manifest"], manifest)
    return doc


def validate_manifest(binding: dict[str, Any], manifest: bytes) -> None:
    require(type(manifest) is bytes and len(manifest) == binding["bytes"]
            and digest(manifest) == binding["sha256"], "thin-prod-manifest")
    from ai4ia_api.catalog import load_catalog
    from ai4ia_api.thin_gateway_contract import load_thin_gateway_manifest

    try:
        issued = load_thin_gateway_manifest(
            manifest.decode("utf-8"), api_identity_client_id=binding["callerClientId"],
        )
        targets = [key for key, value in issued.models.items() if value == binding["model"]]
        require(len(targets) == 1, "thin-prod-manifest")
        profile = load_catalog().get(targets[0])
        require(
            issued.base_url == binding["baseUrl"]
            and issued.scope == binding["audience"] + "/.default"
            and profile is not None and profile.runtimeEnabled and profile.conversational
            and {"chat": "/chat/completions", "responses": "/responses"}.get(profile.api)
            == binding["operation"],
            "thin-prod-manifest",
        )
    except (UnicodeError, ValueError):
        raise Refused("thin-prod-manifest") from None


def check_snapshot(doc: dict, snapshot: Snapshot, now: datetime, *, rollback: bool) -> None:
    fresh(snapshot.observed_at, now)
    require(now - snapshot.observed_at <= timedelta(seconds=120), "thin-prod-freshness")
    require(snapshot.single_writer is True and bool(snapshot.state_version), "thin-prod-concurrent-writer")
    require(snapshot.rollback_ready is True and snapshot.rollback == encode(doc["rollback"]),
            "thin-prod-rollback")
    revision = dict(doc["productionRevision"])
    revision["trafficWeight"] = 100 if rollback else 0
    require(snapshot.production_revision == encode(revision) and snapshot.consumer_mode == "thin",
            "thin-prod-drift")
    weights = snapshot.traffic
    require(
        type(weights) is tuple and len(weights) >= 2
        and all(type(row) is tuple and len(row) == 2 and matches(REVISION_ID, row[0])
                and type(row[1]) is int and 0 <= row[1] <= 100 for row in weights)
        and len({row[0] for row in weights}) == len(weights)
        and sum(row[1] for row in weights) == 100
        and dict(weights).get(revision["revisionId"]) == (100 if rollback else 0)
        and dict(weights).get(doc["rollback"]["previousRevisionId"]) == (0 if rollback else 100),
        "thin-prod-traffic",
    )
    if not rollback:
        require(snapshot.gateway == encode(doc["gateway"]) and snapshot.production_ready is True,
                "thin-prod-drift")
        require(snapshot.workers_disabled is True and snapshot.dts_disabled is True
                and snapshot.background_disabled is True, "thin-prod-workers")


def decide(
    data: bytes, manifest: bytes, now: datetime, *, rollback: bool = False,
    pins: Pins | None = None, verifier: EvidenceVerifier | None = None,
    projection: Projection | None = None,
) -> Decision:
    """Offline decision boundary; injected test implementations are not production proof."""
    pins = source_pins() if pins is None else pins
    doc = bind(data, manifest, now, pins)
    if not rollback:
        verifier = UnavailableEvidence() if verifier is None else verifier
        # Default implementations refuse with their own named reason even with pins set.
        for name in CHECKS:
            check = doc["checks"][name]
            evidence = verifier.verify(name, check["evidenceRef"], check["bytes"], data, now)
            require(verifier.source_sha256 == pins.verifier_sha256, "thin-prod-pins")
            require(type(evidence) is bytes and len(evidence) == check["bytes"]
                    and digest(evidence) == check["sha256"], "thin-prod-evidence")
            parse_evidence(name, evidence, doc, now)
    projection = UnavailableProjection() if projection is None else projection
    snapshot = projection.read(pins.bindings, now)
    require(projection.source_sha256 == pins.projection_sha256, "thin-prod-pins")
    check_snapshot(doc, snapshot, now, rollback=rollback)
    return Decision(
        "rollback" if rollback else "promote", doc["productionRevision"]["appId"],
        doc["rollback"]["previousRevisionId"] if rollback else doc["productionRevision"]["revisionId"],
        doc["productionRevision"]["revisionId"] if rollback else doc["rollback"]["previousRevisionId"],
        snapshot.state_version, pins.readiness_sha256,
    )


def execute(decision: Decision, *, pins: Pins | None = None, executor: Executor | None = None) -> None:
    """Dispatch only through an explicitly pinned executor; unavailable by default."""
    pins = source_pins() if pins is None else pins
    if executor is None:
        UnavailableExecutor().execute(decision)
    assert executor is not None
    require(executor.source_sha256 == pins.executor_sha256, "thin-prod-pins")
    executor.execute(decision)
