"""Thin R1 parsing and binding; authenticated referenced facts remain unavailable."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from scripts import thin_production_readiness as common

SCHEMA_ID = "ai4ia-thin-r1-readiness/v1"
EVIDENCE = ("legacyPrerequisitesEvidenceRef", "workerSafetyEvidenceRef", "smokeEvidenceRef")
CANARY = ("appResourceId", "revisionId", "imageDigest", "templateSha256", "appStateSha256", "trafficWeight")
THIN_R1_BINDINGS: bytes | None = None
THIN_R1_READINESS_SHA256: str | None = None
THIN_R1_VERIFIER_SHA256: str | None = None


class ThinR1Unavailable(ValueError):
    pass


@dataclass(frozen=True)
class Pins:
    bindings: bytes
    readiness_sha256: str
    verifier_sha256: str


class Verifier(Protocol):
    source_sha256: str

    def verify(self, name: str, reference: str, readiness: bytes, now: datetime) -> bytes:
        """Authenticate the referenced legacy, worker or bounded smoke receipt."""
        ...


def parse(data: bytes, now: datetime) -> dict[str, Any]:
    doc = common.bounded_json(data)
    common.exact(doc, ("schema", "generatedAt", "producer", "canary", "manifest", "evidence"))
    common.require(doc["schema"] == SCHEMA_ID, "thin-r1-schema")
    common.validate_producer(doc["producer"])
    common.fresh(common.timestamp(doc["generatedAt"]), now)
    common.exact(doc["canary"], CANARY)
    common.exact(doc["manifest"], common.FIELDS["manifest"])
    common.exact(doc["evidence"], EVIDENCE)
    canary, manifest = doc["canary"], doc["manifest"]
    common.require(
        common.matches(common.APP_ID, canary["appResourceId"])
        and common.matches(common.REVISION_ID, canary["revisionId"])
        and canary["revisionId"].startswith(canary["appResourceId"] + "/revisions/")
        and common.matches("sha256:" + common.HEX64, canary["imageDigest"])
        and common.matches(common.HEX64, canary["templateSha256"])
        and common.matches(common.HEX64, canary["appStateSha256"])
        and type(canary["trafficWeight"]) is int and canary["trafficWeight"] == 0
        and common.matches(common.HEX64, manifest["sha256"])
        and type(manifest["bytes"]) is int and 1 <= manifest["bytes"] <= common.MAX_BYTES
        and common.matches(common.GUID, manifest["callerClientId"])
        and manifest["operation"] in ("/chat/completions", "/responses")
        and all(common.matches("sha256:" + common.HEX64, ref) for ref in doc["evidence"].values())
        and len(set(doc["evidence"].values())) == len(EVIDENCE),
        "thin-r1-binding",
    )
    return doc


def require_ready(
    data: bytes | None = None, manifest: bytes | None = None, *, now: datetime | None = None,
    pins: Pins | None = None, verifier: Verifier | None = None,
) -> dict[str, Any]:
    """No asserted readiness or legacy v1 artifact grants thin qualification."""
    if pins is None:
        if (THIN_R1_BINDINGS is None or THIN_R1_READINESS_SHA256 is None
                or THIN_R1_VERIFIER_SHA256 is None):
            raise ThinR1Unavailable("thin-r1-readiness-unavailable")
        pins = Pins(THIN_R1_BINDINGS, THIN_R1_READINESS_SHA256, THIN_R1_VERIFIER_SHA256)
    if verifier is None:
        raise ThinR1Unavailable("thin-r1-readiness-unavailable")
    now = datetime.now(timezone.utc) if now is None else now
    common.require(type(data) is bytes and type(manifest) is bytes, "thin-r1-binding")
    assert data is not None and manifest is not None
    doc = parse(data, now)
    common.require(
        common.matches(common.HEX64, pins.readiness_sha256)
        and common.matches(common.HEX64, pins.verifier_sha256)
        and verifier.source_sha256 == pins.verifier_sha256
        and common.digest(data) == pins.readiness_sha256
        and common.encode({key: doc[key] for key in ("producer", "canary", "manifest")}) == pins.bindings
        and common.digest(manifest) == doc["manifest"]["sha256"]
        and len(manifest) == doc["manifest"]["bytes"],
        "thin-r1-binding",
    )
    from ai4ia_api.catalog import load_catalog
    from ai4ia_api.thin_gateway_contract import load_thin_gateway_manifest

    issued = load_thin_gateway_manifest(
        manifest.decode("utf-8"), api_identity_client_id=doc["manifest"]["callerClientId"],
    )
    targets = [key for key, value in issued.models.items() if value == doc["manifest"]["model"]]
    profile = load_catalog().get(targets[0]) if len(targets) == 1 else None
    common.require(
        issued.base_url == doc["manifest"]["baseUrl"]
        and issued.scope == doc["manifest"]["audience"] + "/.default"
        and profile is not None and profile.runtimeEnabled and profile.conversational
        and {"chat": "/chat/completions", "responses": "/responses"}.get(profile.api)
        == doc["manifest"]["operation"],
        "thin-r1-binding",
    )
    for name, reference in doc["evidence"].items():
        evidence = verifier.verify(name, reference, data, now)
        common.require(type(evidence) is bytes and 1 <= len(evidence) <= common.MAX_BYTES
                       and "sha256:" + common.digest(evidence) == reference, "thin-r1-evidence")
        common.bounded_json(evidence)
    return doc
