"""Offline control-flow tests; fake verifiers are not proposed evidence schemas."""

from __future__ import annotations

import copy
import sys
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import thin_production_readiness as thin

API_SRC = str(Path(__file__).resolve().parents[2] / "app" / "api" / "src")
if API_SRC not in sys.path:
    sys.path.insert(0, API_SRC)

NOW = datetime(2026, 12, 4, 23, 0, tzinfo=timezone.utc)
STAMP = "2026-12-04T23:00:00Z"
CLIENT = "11111111-2222-4333-8444-555555555555"
AUDIENCE = "api://22222222-3333-4444-8555-666666666666"
APP = ("/subscriptions/11111111-2222-4333-8444-555555555555/resourceGroups/rg-synthetic"
       "/providers/Microsoft.App/containerApps/ca-api-private-synthetic")
PROD, C3, R1 = (APP + "/revisions/" + name for name in (
    "ca-api-private-synthetic--new", "ca-api-private-synthetic--c3", "ca-api-private-synthetic--r1",
))
SOURCE_HASH = "b" * 64


class Fixture:
    def __init__(self):
        self.manifest = thin.encode({
            "baseUrl": "https://gateway.example.invalid/ai4ia-prod/v1",
            "audience": AUDIENCE, "scope": AUDIENCE + "/.default",
            "callerClientId": CLIENT, "models": {"gpt-5.4": "issued-synthetic-model"},
        })
        self.evidence = {}
        image = "example.azurecr.io/ai4ia/api-synthetic@sha256:" + "a" * 64
        self.doc = {
            "schema": thin.SCHEMA_ID, "generatedAt": STAMP,
            "producer": {"owner": "gateway", "reviewedCommit": "1" * 40, "runId": "123"},
            "manifest": {
                "sha256": thin.digest(self.manifest), "bytes": len(self.manifest),
                "baseUrl": "https://gateway.example.invalid/ai4ia-prod/v1", "audience": AUDIENCE,
                "callerClientId": CLIENT, "model": "issued-synthetic-model",
                "operation": "/chat/completions",
            },
            "r1": {"revisionId": R1, "templateSha256": "1" * 64,
                   "manifestSha256": thin.digest(self.manifest),
                   "imageDigest": "sha256:" + "c" * 64,
                   "qualificationEvidenceSha256": "2" * 64, "qualificationEvidenceBytes": 123},
            "productionImage": {
                "image": image, "sourceCommit": "3" * 40, "sourceRef": "refs/heads/main",
                "workflowIdentity": (
                    "https://github.com/example/synthetic/.github/workflows/deploy.yml@refs/heads/main"
                ),
                "runId": "456", "runAttempt": 1,
                "verifiedEvidenceSha256": "4" * 64, "verifiedEvidenceBytes": 456,
            },
            "productionRevision": {
                "appId": APP, "revisionId": PROD, "templateSha256": "5" * 64,
                "appStateSha256": "9" * 64,
                "identityClientId": CLIENT, "manifestSha256": thin.digest(self.manifest),
                "image": image, "trafficWeight": 0,
            },
            "rollback": {
                "appId": APP, "previousRevisionId": C3, "previousTemplateSha256": "6" * 64,
                "trafficStateSha256": "7" * 64,
            },
            "gateway": {key: "8" * 64 for key in thin.FIELDS["gateway"]},
            "checks": {
                name: {"evidenceRef": "sha256:" + thin.digest(data), "sha256": thin.digest(data),
                       "bytes": len(data), "observedAt": STAMP, "passed": True}
                for name, data in self.evidence.items()
            },
        }
        self.make_evidence()
        self.snapshot = thin.Snapshot(
            thin.encode(self.doc["productionRevision"]), thin.encode(self.doc["rollback"]),
            thin.encode(self.doc["gateway"]), ((PROD, 0), (C3, 100)), "thin",
            True, True, True, True, True, True, NOW, "synthetic-state-v1",
        )

    def make_evidence(self):
        doc = self.doc
        ref = "sha256:" + "d" * 64
        revision, rollback, r1, image = (
            doc[key] for key in ("productionRevision", "rollback", "r1", "productionImage")
        )
        facts = {
            "r1Qualified": {
                "canaryRevisionId": R1, "canaryImageDigest": r1["imageDigest"],
                "canaryTemplateSha256": r1["templateSha256"],
                "canaryManifestSha256": doc["manifest"]["sha256"], "canaryCallerClientId": CLIENT,
                "model": doc["manifest"]["model"], "operation": "/chat/completions",
                "legacyPrerequisitesEvidenceRef": ref, "workerSafetyEvidenceRef": ref,
                "smokeEvidenceRef": ref,
            },
            "productionProvenance": {
                "imageRepository": image["image"].split("@")[0],
                "imageDigest": image["image"].split("@")[1], "sourceRepository": "example/synthetic",
                "sourceCommit": image["sourceCommit"], "workflowCommit": image["sourceCommit"],
                "workflowPath": ".github/workflows/deploy.yml", "runId": image["runId"],
                "runAttempt": image["runAttempt"], "provenanceEvidenceRef": ref,
                "registryReceiptEvidenceRef": ref, "productionProof": True,
            },
            "productionRevisionReadback": {
                "revisionId": PROD, "provisioned": True, "running": True,
                "imageDigest": image["image"].split("@")[1],
                "templateProjectionRef": "sha256:" + revision["templateSha256"],
                "appStateProjectionRef": "sha256:" + revision["appStateSha256"],
                "appEtag": "synthetic-etag", "trafficWeight": 0,
            },
            "productionOriginPositive": {
                "targetRevisionId": PROD, "targetHostname": "synthetic.example.invalid",
                "challengeId": "synthetic-positive", "requestedModel": doc["manifest"]["model"],
                "operation": "/chat/completions", "correlationId": "synthetic-correlation",
                "responseClass": "http-200", "platformTraceEvidenceRef": ref,
                "gatewayTraceEvidenceRef": ref,
            },
            "productionCrossAppIsolation": {
                "testedPrincipalId": CLIENT, "requestedPartition": "synthetic-other",
                "targetRevisionId": PROD, "challengeId": "synthetic-negative",
                "expectedDecision": "deny", "observedDecision": "deny",
                "correlationId": "synthetic-correlation", "gatewayTraceEvidenceRef": ref,
                "backendTraceEvidenceRef": ref,
            },
            "workersAndRollback": {
                "revisionId": PROD, "workerConfigProjectionRef": ref, "triggerInventoryRef": ref,
                "workerDisableEvidenceRef": ref, "runtimeObservationEvidenceRef": ref,
                "previousRevisionId": C3, "previousTemplateSha256": rollback["previousTemplateSha256"],
                "previousReady": True, "fullTrafficPreimageRef": "sha256:" + rollback["trafficStateSha256"],
                "recoveryOwner": "synthetic-owner", "guardedExecutorSourceCommit": "1" * 40,
            },
            "gatewayAndNetwork": {
                "gatewayResourceId": APP, "gatewayImageDigest": "sha256:" + "e" * 64,
                "gatewayPolicySha256": doc["gateway"]["apiPolicySha256"],
                "admissionProjectionRef": ref, "routeProjectionRef": ref, "networkProjectionRef": ref,
                "positiveEvidenceRef": ref, "negativeEvidenceRef": ref, "ingressSourceEvidenceRef": ref,
            },
        }
        for name in thin.CHECKS:
            data = thin.encode({
                "schema": thin.EVIDENCE_SCHEMAS[name][0], "observedAt": STAMP, "result": "pass",
                "producer": {"repository": "example/synthetic", "workflow": ".github/workflows/evidence.yml",
                             "workflowCommit": "1" * 40, "runId": "789", "runAttempt": 1},
                "binding": thin.evidence_binding(doc), "facts": facts[name],
            })
            self.evidence[name] = data
            doc["checks"][name] = {
                "evidenceRef": "sha256:" + thin.digest(data), "sha256": thin.digest(data),
                "bytes": len(data), "observedAt": STAMP, "passed": True,
            }

    def pins(self, doc=None):
        doc = self.doc if doc is None else doc
        return thin.Pins(
            thin.encode({key: doc[key] for key in thin.FIELDS}), thin.digest(thin.encode(doc)),
            SOURCE_HASH, SOURCE_HASH, SOURCE_HASH,
        )


class FakeVerifier:
    source_sha256 = SOURCE_HASH

    def __init__(self, fixture):
        self.fixture, self.calls = fixture, []

    def verify(self, name, reference, size, envelope, now):
        self.calls.append(name)
        if envelope != thin.encode(self.fixture.doc):
            raise thin.Refused("synthetic-evidence-rejected")
        return self.fixture.evidence[name]


class FakeProjection:
    source_sha256 = SOURCE_HASH

    def __init__(self, fixture):
        self.fixture = fixture

    def read(self, bindings, now):
        return self.fixture.snapshot


class FakeExecutor:
    source_sha256 = SOURCE_HASH

    def __init__(self):
        self.version, self.calls = "synthetic-state-v1", []

    def execute(self, decision):
        if self.version != decision.expected_state_version:
            raise thin.Refused("synthetic-executor-drift")
        self.calls.append(decision)
        self.version = "synthetic-state-v2"


class ThinProductionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture()
        self.doc = self.fixture.doc
        self.verifier, self.projection = FakeVerifier(self.fixture), FakeProjection(self.fixture)

    def parse(self, doc=None):
        return thin.parse(thin.encode(self.doc if doc is None else doc), NOW)

    def decide(self, **kwargs):
        args = {
            "data": thin.encode(self.doc), "manifest": self.fixture.manifest, "now": NOW,
            "pins": self.fixture.pins(), "verifier": self.verifier, "projection": self.projection,
        }
        args.update(kwargs)
        return thin.decide(**args)

    def refused(self, code, call):
        with self.assertRaises(thin.Refused) as caught:
            call()
        self.assertEqual(caught.exception.code, code)

    def test_fake_guarded_promotion_and_rollback_preserve_c3(self):
        decision = self.decide()
        self.assertEqual((decision.action, decision.revision_id, decision.previous_revision_id),
                         ("promote", PROD, C3))
        self.assertEqual(self.verifier.calls, list(thin.CHECKS))
        executor = FakeExecutor()
        thin.execute(decision, pins=self.fixture.pins(), executor=executor)
        self.assertEqual(executor.calls, [decision])
        self.refused("synthetic-executor-drift",
                     lambda: thin.execute(decision, pins=self.fixture.pins(), executor=executor))
        revision = dict(self.doc["productionRevision"], trafficWeight=100)
        self.fixture.snapshot = replace(
            self.fixture.snapshot, production_revision=thin.encode(revision),
            traffic=((PROD, 100), (C3, 0)), production_ready=False,
        )
        rollback = self.decide(rollback=True)
        self.assertEqual((rollback.action, rollback.revision_id, rollback.previous_revision_id),
                         ("rollback", C3, PROD))
        recovery = FakeExecutor()
        thin.execute(rollback, pins=self.fixture.pins(), executor=recovery)
        self.assertEqual(recovery.calls, [rollback])

    def test_real_defaults_refuse_even_with_synthetic_valid_pins(self):
        self.refused("thin-prod-not-pinned", lambda: self.decide(pins=None))
        self.refused("thin-prod-evidence-verifier-unavailable", lambda: self.decide(verifier=None))
        self.refused("thin-prod-projection-unavailable", lambda: self.decide(projection=None))
        self.refused("thin-prod-executor-unavailable",
                     lambda: thin.execute(self.decide(), pins=self.fixture.pins()))

    def test_seven_closed_evidence_schemas_and_exact_production_binding(self):
        import json

        for name, data in self.fixture.evidence.items():
            good = json.loads(data)
            self.assertEqual(thin.parse_evidence(name, data, self.doc, NOW), good)
            for change in (
                lambda e: e.update(schema="unknown"),
                lambda e: e.update(result="timeout"),
                lambda e: e["facts"].update(unknown=True),
                lambda e: e["binding"].update(revisionId=R1),
                lambda e: e["binding"].update(appStateSha256="0" * 64),
                lambda e: e["binding"].update(manifestSha256="0" * 64),
                lambda e: e["producer"].update(runAttempt=True),
                lambda e: e.update(observedAt="2026-12-01T23:00:00Z"),
            ):
                bad = copy.deepcopy(good)
                change(bad)
                with self.subTest(name=name, bad=bad), self.assertRaises(thin.Refused):
                    thin.parse_evidence(name, thin.encode(bad), self.doc, NOW)
            for field in good["facts"]:
                bad = copy.deepcopy(good)
                del bad["facts"][field]
                with self.subTest(name=name, missing=field), self.assertRaises(thin.Refused):
                    thin.parse_evidence(name, thin.encode(bad), self.doc, NOW)
        provenance = json.loads(self.fixture.evidence["productionProvenance"])
        provenance["facts"]["productionProof"] = False
        self.refused("thin-prod-evidence", lambda: thin.parse_evidence(
            "productionProvenance", thin.encode(provenance), self.doc, NOW,
        ))

    def test_canonical_encoding_and_depth_are_required(self):
        data = thin.encode(self.doc)
        for bad in (data[:-1], data + b"\n", b" " + data, b"{}", b"\xff",
                    data.replace(b'"schema":', b'"schema":null,"schema":', 1),
                    b'{"value":NaN}\n', b'{"value":Infinity}\n', b"x" * (thin.MAX_BYTES + 1),
                    b'{"value":' + b"[" * 16 + b"0" + b"]" * 16 + b"}\n"):
            with self.subTest(data=bad[:25]):
                self.refused("thin-prod-encoding", lambda: thin.parse(bad, NOW))
        self.assertEqual(self.parse(), self.doc)

    def test_exact_schema_rejects_receipts_flags_missing_and_unknown_fields(self):
        canary = {"image": self.doc["productionImage"]["image"], "sourceSha": "1" * 40,
                  "runId": "1", "runAttempt": "1", "productionProof": False}
        for doc in (canary, {"productionProof": True}, dict(self.doc, productionProof=False),
                    dict(self.doc, schema="ai4ia-c2-shared-host-readiness/v1")):
            self.refused("thin-prod-schema", lambda: self.parse(doc))
        for key in self.doc:
            doc = copy.deepcopy(self.doc)
            del doc[key]
            self.refused("thin-prod-schema", lambda: self.parse(doc))
        for key in thin.FIELDS:
            doc = copy.deepcopy(self.doc)
            doc[key]["unexpected"] = True
            self.refused("thin-prod-schema", lambda: self.parse(doc))

    def test_binding_types_ids_and_target_revision_are_checked(self):
        for section, key, value in (
            ("productionRevision", "trafficWeight", 1),
            ("productionRevision", "revisionId", C3),
            ("productionRevision", "identityClientId", "a" * 36),
            ("productionRevision", "manifestSha256", "9" * 64),
            ("r1", "manifestSha256", "9" * 64),
            ("productionRevision", "image", "example.azurecr.io/ai4ia/api-synthetic:latest"),
            ("rollback", "appId", APP + "other"),
            ("manifest", "audience", "not-an-audience"),
            ("manifest", "baseUrl", "https://user:password@example.invalid"),
            ("manifest", "baseUrl", "https://gateway.example.invalid/v1\n"),
            ("manifest", "model", "Invalid_Model"),
            ("manifest", "operation", "/embeddings"),
        ):
            doc = copy.deepcopy(self.doc)
            doc[section][key] = value
            with self.subTest(section=section, key=key):
                self.refused("thin-prod-binding", lambda: self.parse(doc))
        for value in (True, 0, 1000000, "1"):
            doc = copy.deepcopy(self.doc)
            doc["productionImage"]["runAttempt"] = value
            self.refused("thin-prod-schema", lambda: self.parse(doc))
        doc = copy.deepcopy(self.doc)
        doc["productionRevision"]["trafficWeight"] = True
        self.refused("thin-prod-schema", lambda: self.parse(doc))
        for image in (
            "example.azurecr.io/ai4ia/canary/api@sha256:" + "a" * 64,
            "example.azurecr.io/ai4ia/api-synthetic:latest",
        ):
            doc = copy.deepcopy(self.doc)
            doc["productionImage"]["image"] = image
            self.refused("thin-prod-schema", lambda: self.parse(doc))

    def test_provenance_size_and_workflow_match_existing_verifier(self):
        from scripts.tests._loader import load_script

        script = Path(__file__).resolve().parents[1] / "verify-image-provenance.py"
        with patch("sys.path", [str(script.parent), *sys.path]):
            verifier = load_script("thin_production_provenance_control", script, register=True)
        self.assertEqual(thin.MAX_PROVENANCE_BYTES, verifier.MAX_VERIFY_BYTES)
        identity = verifier.identity({
            "GITHUB_REPOSITORY": "example/synthetic", "GITHUB_SHA": "3" * 40,
            "GITHUB_RUN_ID": "456", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "push",
            "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REF": "refs/heads/main",
            "GITHUB_WORKFLOW_REF": "example/synthetic/.github/workflows/deploy.yml@refs/heads/main",
            "GITHUB_WORKFLOW_SHA": "3" * 40,
        })
        self.assertEqual(self.doc["productionImage"]["workflowIdentity"], identity["workflowIdentity"])
        doc = copy.deepcopy(self.doc)
        doc["productionImage"]["verifiedEvidenceBytes"] = verifier.MAX_VERIFY_BYTES
        self.parse(doc)
        doc["productionImage"]["verifiedEvidenceBytes"] += 1
        self.refused("thin-prod-schema", lambda: self.parse(doc))
        doc["productionImage"]["verifiedEvidenceBytes"] = 65537
        self.parse(doc)

    def test_outer_binding_preserves_issued_audience_and_https_port_syntax(self):
        doc = copy.deepcopy(self.doc)
        doc["manifest"]["audience"] = "api://shared-gateway"
        doc["manifest"]["baseUrl"] = "https://gateway.example.invalid:443/ai4ia-prod/v1"
        self.parse(doc)

    def test_freshness_and_generation_skew_are_checked(self):
        for value in ("2026-12-03T22:59:59Z", "2026-12-04T23:05:01Z",
                      "2026-02-31T23:00:00Z", "2026-12-04T23:00:00+00:00", None):
            doc = copy.deepcopy(self.doc)
            doc["generatedAt"] = value
            self.refused("thin-prod-freshness", lambda: self.parse(doc))
        doc = copy.deepcopy(self.doc)
        doc["generatedAt"] = "2026-12-04T22:00:00Z"
        self.refused("thin-prod-freshness", lambda: self.parse(doc))
        self.fixture.snapshot = replace(self.fixture.snapshot, observed_at=NOW - timedelta(seconds=121))
        self.refused("thin-prod-freshness", self.decide)
        self.fixture.snapshot = replace(self.fixture.snapshot, observed_at=NOW)
        self.decide()

    def test_evidence_address_length_and_independence(self):
        for name in thin.CHECKS:
            for key, value in (("evidenceRef", "https://example.invalid/evidence"),
                               ("evidenceRef", self.doc["checks"][name]["sha256"]),
                               ("sha256", self.doc["checks"][name]["evidenceRef"]),
                               ("bytes", True), ("bytes", 0), ("passed", 1), ("passed", False)):
                doc = copy.deepcopy(self.doc)
                doc["checks"][name][key] = value
                self.refused("thin-prod-evidence", lambda: self.parse(doc))
        doc = copy.deepcopy(self.doc)
        doc["checks"]["productionProvenance"] = copy.deepcopy(doc["checks"]["r1Qualified"])
        self.refused("thin-prod-evidence", lambda: self.parse(doc))
        with patch.object(self.verifier, "verify", return_value=b"{}"):
            self.refused("thin-prod-evidence", self.decide)
        self.decide()

    def test_reviewed_pins_refuse_source_digest_producer_and_revision_reuse(self):
        original_pins = self.fixture.pins()
        for section, key, value in (
            ("productionImage", "sourceCommit", "f" * 40),
            ("productionImage", "workflowIdentity",
             self.doc["productionImage"]["workflowIdentity"].replace("example/synthetic", "other/synthetic")),
            ("productionImage", "image", self.doc["productionImage"]["image"][:-1] + "b"),
            ("productionRevision", "revisionId", PROD + "-other"),
            ("productionRevision", "templateSha256", "9" * 64),
            ("producer", "reviewedCommit", "f" * 40),
            ("gateway", "apiPolicySha256", "f" * 64),
        ):
            doc = copy.deepcopy(self.doc)
            doc[section][key] = value
            if key == "image":
                doc["productionRevision"]["image"] = value
            self.refused("thin-prod-pins", lambda: self.decide(
                data=thin.encode(doc), pins=replace(original_pins, readiness_sha256=thin.digest(thin.encode(doc))),
            ))
        self.refused("thin-prod-pins", lambda: self.decide(
            pins=replace(original_pins, readiness_sha256="0" * 64),
        ))
        self.decide()

    def test_manifest_bytes_and_catalog_operation_are_rechecked(self):
        self.refused("thin-prod-manifest", lambda: self.decide(manifest=self.fixture.manifest + b"\n"))
        for key, value in (("operation", "/responses"), ("callerClientId", CLIENT.replace("1", "2")),
                           ("audience", AUDIENCE.replace("2", "3")),
                           ("model", "unissued-model"), ("baseUrl", "https://other.example.invalid/v1")):
            doc = copy.deepcopy(self.doc)
            doc["manifest"][key] = value
            if key == "callerClientId":
                doc["productionRevision"]["identityClientId"] = value
            self.refused("thin-prod-manifest", lambda: self.decide(
                data=thin.encode(doc), pins=self.fixture.pins(doc),
            ))
        self.decide()

    def test_runtime_template_config_image_or_policy_drift_refuses(self):
        original = self.fixture.snapshot
        for field, value in (
            ("production_revision", thin.encode(dict(self.doc["productionRevision"], templateSha256="a" * 64))),
            ("production_revision", thin.encode(dict(self.doc["productionRevision"], appStateSha256="a" * 64))),
            ("production_revision", thin.encode(dict(self.doc["productionRevision"], image="other"))),
            ("gateway", thin.encode(dict(self.doc["gateway"], apiPolicySha256="a" * 64))),
            ("consumer_mode", "legacy"), ("production_ready", False),
        ):
            self.fixture.snapshot = replace(original, **{field: value})
            self.refused("thin-prod-drift", self.decide)
        self.fixture.snapshot = original
        self.decide()

    def test_unexpected_traffic_and_other_revision_refuse(self):
        original = self.fixture.snapshot
        for traffic in (
            ((PROD, 1), (C3, 99)), ((PROD, 0), (C3, 99), (R1, 1)),
            ((PROD, False), (C3, 100)), ((PROD, 0), (C3, 100), (C3, 0)),
            ((PROD, 0), (R1, 100)),
        ):
            self.fixture.snapshot = replace(original, traffic=traffic)
            self.refused("thin-prod-traffic", self.decide)
        self.fixture.snapshot = original
        self.decide()

    def test_workers_dts_and_background_must_be_disabled(self):
        original = self.fixture.snapshot
        for field in ("workers_disabled", "dts_disabled", "background_disabled"):
            self.fixture.snapshot = replace(original, **{field: False})
            self.refused("thin-prod-workers", self.decide)
        self.fixture.snapshot = original
        self.decide()

    def test_exact_ready_c3_rollback_and_full_traffic_preimage_required(self):
        original = self.fixture.snapshot
        for changes in (
            {"rollback_ready": False},
            {"rollback": thin.encode(dict(self.doc["rollback"], previousRevisionId=R1))},
            {"rollback": thin.encode(dict(self.doc["rollback"], trafficStateSha256="9" * 64))},
        ):
            self.fixture.snapshot = replace(original, **changes)
            self.refused("thin-prod-rollback", self.decide)
        self.fixture.snapshot = original
        self.decide()

    def test_concurrent_writer_or_unknown_version_refuses(self):
        original = self.fixture.snapshot
        for changes in ({"single_writer": False}, {"state_version": ""}):
            self.fixture.snapshot = replace(original, **changes)
            self.refused("thin-prod-concurrent-writer", self.decide)
        self.fixture.snapshot = original
        self.decide()


if __name__ == "__main__":
    unittest.main()
