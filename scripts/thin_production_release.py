"""Guarded thin stages on the existing release transport, disabled by missing trust roots."""

from __future__ import annotations

import copy
import sys
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit

from scripts import thin_production_readiness as thin
from scripts import thin_state_projection as state

if TYPE_CHECKING:
    from scripts.hosted_gateway_release import Release

STAGES = ("thin-prod-create-api", "thin-prod-qualify-api",
          "thin-prod-promote-api", "thin-prod-rollback-api")


@dataclass(frozen=True)
class RuntimeFacts:
    gateway: bytes
    workers_disabled: bool
    dts_disabled: bool
    background_disabled: bool
    single_writer: bool


class StageGate(Protocol):
    source_sha256: str

    def admit(self, stage: str, bindings: bytes, source_commit: str, now: datetime) -> None:
        """Independently verify image provenance and exact exposure/worker/action approvals."""
        ...

    def artifact(self, name: str, bindings: bytes) -> bytes:
        """Resolve only reviewed authenticated Actions artifacts, never arbitrary URLs."""
        ...

    def creation_template(self, bindings: bytes) -> dict[str, Any]:
        """Return the reviewed exact template packet, without secret values."""
        ...

    def facts(self, bindings: bytes, now: datetime) -> RuntimeFacts:
        """Fresh independent gateway, worker/trigger and single-writer evidence."""
        ...


@dataclass(frozen=True)
class Services:
    gate: StageGate | None = None
    verifier: thin.EvidenceVerifier | None = None
    policy: state.Policy | None = None


SERVICES = Services()


@dataclass(frozen=True)
class StagePins:
    bindings: bytes
    verifier_sha256: str
    projection_sha256: str
    executor_sha256: str
    readiness_sha256: str | None

    def promotion(self) -> thin.Pins:
        thin.require(thin.matches(thin.HEX64, self.readiness_sha256), "thin-prod-not-pinned")
        assert self.readiness_sha256 is not None
        return thin.Pins(self.bindings, self.readiness_sha256, self.verifier_sha256,
                         self.projection_sha256, self.executor_sha256)


def source_pins() -> StagePins:
    values = (thin.THIN_PRODUCTION_VERIFIER_SHA256, thin.THIN_PRODUCTION_PROJECTION_SHA256,
              thin.THIN_PRODUCTION_EXECUTOR_SHA256)
    thin.require(thin.THIN_PRODUCTION_BINDINGS is not None
                 and all(thin.matches(thin.HEX64, value) for value in values), "thin-prod-not-pinned")
    assert thin.THIN_PRODUCTION_BINDINGS is not None
    assert thin.THIN_PRODUCTION_VERIFIER_SHA256 is not None
    assert thin.THIN_PRODUCTION_PROJECTION_SHA256 is not None
    assert thin.THIN_PRODUCTION_EXECUTOR_SHA256 is not None
    return StagePins(thin.THIN_PRODUCTION_BINDINGS, thin.THIN_PRODUCTION_VERIFIER_SHA256,
                     thin.THIN_PRODUCTION_PROJECTION_SHA256, thin.THIN_PRODUCTION_EXECUTOR_SHA256,
                     thin.THIN_PRODUCTION_READINESS_SHA256)


def require_available(
    stage: str, *, pins: StagePins | None = None, services: Services | None = None,
) -> tuple[StagePins, Services]:
    thin.require(stage in STAGES, "thin-prod-stage-binding")
    pins = source_pins() if pins is None else pins
    services = SERVICES if services is None else services
    if stage in STAGES[2:]:
        pins.promotion()
    thin.require(services.verifier is not None, "thin-prod-evidence-verifier-unavailable")
    thin.require(services.gate is not None, "thin-prod-stage-approval-unavailable")
    thin.require(services.policy is not None, "thin-prod-projection-unavailable")
    assert services.gate is not None and services.verifier is not None
    thin.require(
        services.gate.source_sha256 == pins.verifier_sha256
        and services.verifier.source_sha256 == pins.verifier_sha256
        and thin.digest(Path(state.__file__).read_bytes()) == pins.projection_sha256
        and thin.digest(Path(__file__).read_bytes()) == pins.executor_sha256,
        "thin-prod-pins",
    )
    return pins, services


class LiveProjection:
    def __init__(self, release: Release, pins: StagePins, services: Services, *, rollback: bool = False):
        self.release, self.pins, self.services, self.rollback = release, pins, services, rollback
        self.source_sha256 = pins.projection_sha256
        self.app: dict[str, Any] = {}

    def read(self, bindings: bytes, now: datetime) -> thin.Snapshot:
        transport = sys.modules[type(self.release).__module__]

        doc = thin.bounded_json(bindings)
        thin.exact(doc, thin.FIELDS)
        thin.validate_bindings(doc)
        app_id = doc["productionRevision"]["appId"]
        arm, services = self.release.arm, self.services
        assert services.gate is not None
        app = arm.get(app_id, phase="thin-read")
        revision = arm.get(doc["productionRevision"]["revisionId"], phase="thin-read")
        previous = arm.get(doc["rollback"]["previousRevisionId"], phase="thin-read")
        auth = arm.get(app_id + "/authConfigs/current", phase="thin-read")
        thin.require(transport.exact_env_value(revision, "AI4IA_PRIVATE_RECOVERY_CANDIDATE") == "false",
                     "thin-prod-drift")
        preimage = services.gate.artifact("traffic", bindings)
        thin.require(thin.digest(preimage) == doc["rollback"]["trafficStateSha256"], "thin-prod-rollback")
        target_name, previous_name = (
            doc[key][field].rsplit("/", 1)[-1] for key, field in (
                ("productionRevision", "revisionId"), ("rollback", "previousRevisionId"),
            )
        )
        projected_app = state.inverse_traffic_state(
            app, preimage, previous_name, target_name,
        ) if self.rollback else app
        result = state.project(projected_app, revision, auth, policy=services.policy)
        previous_result = state.project(projected_app, previous, auth, policy=services.policy)
        thin.require(thin.digest(result.traffic) == doc["rollback"]["trafficStateSha256"]
                     and thin.digest(previous_result.template) == doc["rollback"]["previousTemplateSha256"],
                     "thin-prod-rollback")
        actual = dict(doc["productionRevision"])
        container = revision["properties"]["template"]["containers"][0]
        actual.update(templateSha256=thin.digest(result.template), appStateSha256=thin.digest(result.app_state),
                      image=container["image"], identityClientId=transport.exact_env_value(revision, "AZURE_CLIENT_ID"))
        manifest = transport.exact_env_value(revision, "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST")
        thin.require(isinstance(manifest, str), "thin-prod-manifest")
        actual["manifestSha256"] = thin.digest(manifest.encode("utf-8"))
        actual["trafficWeight"] = 100 if self.rollback else 0
        facts = services.gate.facts(bindings, now)
        traffic = tuple((app_id + "/revisions/" + row["revisionName"], row["weight"])
                        for row in app["properties"]["configuration"]["ingress"]["traffic"])
        # A missing explicit zero row is not a missing revision: the exact revision
        # was read above. The full raw traffic preimage is still independently bound.
        if actual["revisionId"] not in dict(traffic):
            traffic += ((actual["revisionId"], 0),)
        if doc["rollback"]["previousRevisionId"] not in dict(traffic):
            traffic += ((doc["rollback"]["previousRevisionId"], 0),)
        version = app.get("etag")
        thin.require(isinstance(version, str) and 1 <= len(version) <= 256, "thin-prod-concurrent-writer")
        assert isinstance(version, str)
        thin.require(thin.encode(arm.get(app_id, phase="thin-reread")) == thin.encode(app),
                     "thin-prod-concurrent-writer")
        self.app = app
        return thin.Snapshot(
            thin.encode(actual), thin.encode(doc["rollback"]), facts.gateway, traffic,
            transport.exact_env_value(revision, "AI4IA_SHARED_GATEWAY_CONSUMER_MODE"),
            transport.ready(revision), transport.ready(previous),
            facts.workers_disabled, facts.dts_disabled, facts.background_disabled, facts.single_writer,
            now, version,
        )


class TrafficExecutor:
    def __init__(self, release: Release, pins: StagePins, services: Services, doc: dict[str, Any]):
        self.release, self.pins, self.services, self.doc = release, pins, services, doc
        self.source_sha256, self.consumed = pins.executor_sha256, False

    def execute(self, decision: thin.Decision) -> None:
        transport = sys.modules[type(self.release).__module__]

        thin.require(not self.consumed, "thin-prod-executor-reused")
        rollback = decision.action == "rollback"
        expected = self.doc["rollback"]["previousRevisionId"] if rollback else self.doc["productionRevision"]["revisionId"]
        thin.require(
            decision.revision_id == expected and decision.app_id == self.doc["productionRevision"]["appId"]
            and decision.readiness_sha256 == self.pins.readiness_sha256, "thin-prod-stage-binding",
        )
        projection = LiveProjection(self.release, self.pins, self.services, rollback=rollback)
        now = self.release.now()
        snapshot = projection.read(self.pins.bindings, now)
        thin.check_snapshot(self.doc, snapshot, now, rollback=rollback)
        thin.require(snapshot.state_version == decision.expected_state_version, "thin-prod-concurrent-writer")
        self.release.gate.require_fresh()
        name = decision.revision_id.rsplit("/", 1)[-1]
        payload = {"location": projection.app["location"], "properties": {
            "configuration": {"ingress": {"traffic": [{"revisionName": name, "weight": 100}]}}}}
        self.consumed = True
        self.release.step("thin-traffic-dispatch", revision=name, action=decision.action)
        self.release.guarded_patch("api", transport.projection(projection.app), payload, "thin-traffic")
        after = self.release.arm.get(decision.app_id, phase="thin-readback")
        revision = self.release.arm.get(decision.revision_id, phase="thin-readback")
        thin.require(transport.traffic_is(after, name) and transport.ready(revision),
                     "thin-prod-promotion-readback")
        check = LiveProjection(self.release, self.pins, self.services, rollback=not rollback)
        restored = check.read(self.pins.bindings, self.release.now())
        if rollback:
            thin.require(restored.production_revision == thin.encode(self.doc["productionRevision"])
                         and restored.rollback_ready is True and restored.single_writer is True,
                         "thin-prod-rollback")
        else:
            thin.check_snapshot(self.doc, restored, self.release.now(), rollback=True)
        self.release.receipt.update(serving=name)


def run(
    release: Release, stage: str, *, pins: StagePins | None = None, services: Services | None = None,
) -> None:
    transport = sys.modules[type(release).__module__]

    pins, services = require_available(stage, pins=pins, services=services)
    assert services.gate is not None and services.verifier is not None
    doc = thin.bounded_json(pins.bindings)
    thin.exact(doc, thin.FIELDS)
    thin.validate_bindings(doc)
    revision, rollback = doc["productionRevision"], doc["rollback"]
    thin.require(revision["appId"] == transport.APPS["api"]
                 and rollback["previousRevisionId"] == transport.APPS["api"] + "/revisions/" + transport.C3_REVISION
                 and release.env.get("AI4IA_REPIN_API_IMAGE") == revision["image"],
                 "thin-prod-stage-binding")
    services.gate.admit(stage, pins.bindings, release.env["GITHUB_SHA"], release.now())
    target, previous = (revision["revisionId"].rsplit("/", 1)[-1],
                        rollback["previousRevisionId"].rsplit("/", 1)[-1])
    release.receipt.update(candidate=target, r0=previous)
    manifest = services.gate.artifact("manifest", pins.bindings)
    thin.validate_manifest(doc["manifest"], manifest)
    if stage == STAGES[0]:
        transport.require_promotable_owner_decision()
        app = release.arm.get(revision["appId"], phase="thin-read")
        thin.require(transport.traffic_is(app, previous), "thin-prod-traffic")
        inventory = transport.revision_rows(release.arm, revision["appId"], release.now())
        thin.require(all(row["name"] != target for row in inventory["rows"]), "thin-prod-stage-binding")
        template = services.gate.creation_template(pins.bindings)
        thin.require(template.get("revisionSuffix") == target.split("--", 1)[1]
                     and len(template.get("containers", [])) == 1
                     and template["containers"][0].get("image") == revision["image"],
                     "thin-prod-stage-binding")
        planned = {"id": revision["revisionId"], "properties": {"template": template}}
        thin.require(
            transport.exact_env_value(planned, "AI4IA_PRIVATE_RECOVERY_CANDIDATE") == "false"
            and transport.exact_env_value(planned, "AI4IA_SHARED_GATEWAY_CONSUMER_MODE") == "thin"
            and transport.exact_env_value(planned, "AZURE_CLIENT_ID") == revision["identityClientId"]
            and transport.exact_env_value(planned, "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST")
            == manifest.decode("utf-8"), "thin-prod-stage-binding",
        )
        proposed = copy.deepcopy(app)
        proposed["properties"]["template"] = template
        auth = release.arm.get(revision["appId"] + "/authConfigs/current", phase="thin-read")
        old_revision = release.arm.get(rollback["previousRevisionId"], phase="thin-read")
        old_state = state.project(app, old_revision, auth, policy=services.policy)
        thin.require(transport.ready(old_revision)
                     and thin.digest(old_state.template) == rollback["previousTemplateSha256"]
                     and thin.digest(old_state.traffic) == rollback["trafficStateSha256"],
                     "thin-prod-rollback")
        facts = services.gate.facts(pins.bindings, release.now())
        thin.require(facts.workers_disabled is True and facts.dts_disabled is True
                     and facts.background_disabled is True, "thin-prod-workers")
        thin.require(facts.single_writer is True, "thin-prod-concurrent-writer")
        thin.require(facts.gateway == thin.encode(doc["gateway"]), "thin-prod-drift")
        result = state.project(proposed, planned, auth, policy=services.policy)
        thin.require(thin.digest(result.template) == revision["templateSha256"], "thin-prod-drift")
        release.gate.require_fresh()
        release.guarded_patch("api", transport.projection(app), {"properties": {"template": template}}, "create")
        try:
            release.wait_ready("api", target)
            projection = LiveProjection(release, pins, services)
            thin.check_snapshot(doc, projection.read(pins.bindings, release.now()), release.now(), rollback=False)
        except transport.Uncertain:
            raise
        except (thin.Refused, transport.Refused):
            # Only the pre-approved, exact untrafficked revision may be contained.
            services.gate.admit("thin-prod-cleanup-api", pins.bindings, release.env["GITHUB_SHA"], release.now())
            release.deactivate("api", target, "deactivate-unpromoted", previous)
            raise
        release.step("thin-production-staged", revision=target, traffic=0)
        return
    if stage == STAGES[1]:
        # The thin selection comes from the hash-pinned production bindings, not the
        # legacy R0/R1 REPIN_CONSUMER_MODE, which stays "legacy" by default.
        thin_name = doc["manifest"]["model"]
        projection = LiveProjection(release, pins, services)
        before = projection.read(pins.bindings, release.now())
        thin.check_snapshot(doc, before, release.now(), rollback=False)
        result, diagnostics = transport.run_exec(
            release.arm, revision["appId"], target, "api",
            transport.shell_lines(transport.repin_smoke_program(
                doc["manifest"]["sha256"], recovery_candidate=False, thin_name=thin_name,
            )), transport.REPIN_SMOKE_MARK, transport.C4_CALL_TIMEOUT + 120,
        )
        result = transport.sanitize_repin_smoke(result, thin_name=thin_name)
        release.receipt["smoke"] = result
        release.receipt["exec"] = diagnostics
        host = urlsplit(doc["manifest"]["baseUrl"]).hostname
        thin.require(isinstance(host, str) and transport.repin_smoke_passed(
            result, thin.digest(host.encode("ascii")),
        ), "thin-prod-evidence")
        after = projection.read(pins.bindings, release.now())
        thin.check_snapshot(doc, after, release.now(), rollback=False)
        thin.require(before == replace(after, observed_at=before.observed_at), "thin-prod-drift")
        release.step("thin-transport-path-qualified", revision=target, production_ready=False)
        return
    readiness = services.gate.artifact("readiness", pins.bindings)
    rollback_action = stage == STAGES[3]
    decision = thin.decide(
        readiness, manifest, release.now(), rollback=rollback_action, pins=pins.promotion(),
        verifier=services.verifier, projection=LiveProjection(release, pins, services, rollback=rollback_action),
    )
    executor = TrafficExecutor(release, pins, services, thin.parse(readiness, release.now()))
    thin.execute(decision, pins=pins.promotion(), executor=executor)
