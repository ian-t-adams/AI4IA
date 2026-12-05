"""Synthetic stage controls using the actual release orchestration, never live ARM."""

import copy
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from scripts import hosted_gateway_release as transport
from scripts import thin_production_readiness as thin
from scripts import thin_production_release as release
from scripts import thin_state_projection as state
from scripts.tests.test_thin_production_readiness import (
    APP,
    C3,
    CLIENT,
    NOW,
    PROD,
    SOURCE_HASH,
    FakeVerifier,
    Fixture,
)
from scripts.tests.test_thin_state_projection import fixture


class Arm:
    def __init__(self, app, revision, previous):
        self.app, self.revision, self.previous = app, revision, previous
        self.writes, self.calls, self.exists = 0, [], True

    def get(self, resource_id, *, phase):
        self.calls.append(("GET", resource_id))
        value = (self.app if resource_id == APP else {} if resource_id.endswith("/authConfigs/current")
                 else self.previous if resource_id == C3 else self.revision)
        return copy.deepcopy(value)

    def list(self, resource_id, *, phase):
        return [copy.deepcopy(self.previous)] + ([copy.deepcopy(self.revision)] if self.exists else [])

    def write(self, method, resource_id, payload, *, phase):
        self.writes += 1
        self.calls.append((method, resource_id))
        props = payload["properties"]
        if "template" in props:
            self.exists = True
            self.app["properties"]["template"] = copy.deepcopy(props["template"])
        elif "configuration" in props:
            self.app["properties"]["configuration"]["ingress"]["traffic"] = copy.deepcopy(
                props["configuration"]["ingress"]["traffic"],
            )
        else:
            self.revision["properties"].update(props)
        self.app["etag"] = str(self.writes + 1)


class Gate:
    source_sha256 = SOURCE_HASH

    def __init__(self, fixture, preimage, template):
        self.fixture, self.preimage, self.template = fixture, preimage, template
        self.facts_value = release.RuntimeFacts(
            thin.encode(fixture.doc["gateway"]), True, True, True, True,
        )
        self.approved, self.admissions = True, []

    def admit(self, stage, bindings, source_commit, now):
        self.admissions.append(stage)
        thin.require(self.approved, "thin-prod-stage-approval-unavailable")

    def artifact(self, name, bindings):
        return {"manifest": self.fixture.manifest, "readiness": thin.encode(self.fixture.doc),
                "traffic": self.preimage}[name]

    def creation_template(self, bindings):
        return copy.deepcopy(self.template)

    def facts(self, bindings, now):
        return self.facts_value


class StagesTests(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture()
        app, revision, base_policy = fixture()
        app["etag"] = "1"
        template = revision["properties"]["template"]
        template["revisionSuffix"] = "new"
        template["containers"][0]["env"] = [
            {"name": "AZURE_CLIENT_ID", "value": CLIENT},
            {"name": "AI4IA_SHARED_GATEWAY_CONSUMER_MODE", "value": "thin"},
            {"name": "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST", "value": self.fixture.manifest.decode()},
            {"name": "AI4IA_PRIVATE_RECOVERY_CANDIDATE", "value": "false"},
        ]
        revision["name"] = PROD.rsplit("/", 1)[-1]
        revision["properties"].update(
            provisioningState="Provisioned", active=True, healthState="Healthy", runningState="Running", replicas=1,
        )
        app["properties"]["template"] = copy.deepcopy(template)
        previous = copy.deepcopy(revision)
        previous.update(id=C3, name=C3.rsplit("/", 1)[-1])
        previous["properties"]["template"]["revisionSuffix"] = "c3"
        fields = {}

        def inventory(value, path=""):
            if isinstance(value, dict):
                fields[path] = frozenset(value) | fields.get(path, frozenset())
                for key, child in value.items():
                    inventory(child, path + "." + key if path else key)
            elif isinstance(value, list):
                for child in value:
                    inventory(child, path + "[]")

        inventory({"app": app, "revision": revision, "auth": {}})
        policy = replace(base_policy, fields=fields,
                         nonsecret_env=frozenset(row["name"] for row in template["containers"][0]["env"]))
        projected = state.project(app, revision, {}, policy=policy)
        old = state.project(app, previous, {}, policy=policy)
        self.fixture.doc["productionRevision"].update(
            templateSha256=thin.digest(projected.template), appStateSha256=thin.digest(projected.app_state),
        )
        self.fixture.doc["rollback"].update(
            previousTemplateSha256=thin.digest(old.template), trafficStateSha256=thin.digest(projected.traffic),
        )
        self.fixture.make_evidence()
        pins = self.fixture.pins()
        self.pins = release.StagePins(
            pins.bindings, SOURCE_HASH, thin.digest(Path(state.__file__).read_bytes()),
            thin.digest(Path(release.__file__).read_bytes()), pins.readiness_sha256,
        )
        self.gate = Gate(self.fixture, projected.traffic, template)
        self.services = release.Services(self.gate, FakeVerifier(self.fixture), policy)
        self.arm = Arm(app, revision, previous)
        fresh = type("FreshGate", (), {"require_fresh": lambda self: None})()
        self.executor = transport.Release(
            self.arm, {"AI4IA_REPIN_API_IMAGE": self.fixture.doc["productionRevision"]["image"],
                       "GITHUB_SHA": "1" * 40}, {"steps": []}, gate=fresh, now=lambda: NOW,
        )
        self.app_patch = patch.dict(transport.APPS, api=APP)
        self.app_patch.start()
        self.c3_patch = patch.object(transport, "C3_REVISION", C3.rsplit("/", 1)[-1])
        self.c3_patch.start()
        self.addCleanup(self.app_patch.stop)
        self.addCleanup(self.c3_patch.stop)

    def run_stage(self, index):
        release.run(self.executor, release.STAGES[index], pins=self.pins, services=self.services)

    def test_promote_then_rollback_preserves_exact_c3_even_if_new_revision_unhealthy(self):
        self.run_stage(2)
        self.assertTrue(transport.traffic_is(self.arm.app, PROD.rsplit("/", 1)[-1]))
        self.assertEqual(self.arm.writes, 1)
        self.arm.revision["properties"]["healthState"] = "Unhealthy"
        self.run_stage(3)
        self.assertTrue(transport.traffic_is(self.arm.app, C3.rsplit("/", 1)[-1]))
        self.assertEqual(self.arm.writes, 2)
        self.assertTrue(self.arm.previous["properties"]["active"])

    def test_real_defaults_refuse_before_credentials_or_arm(self):
        for stage in release.STAGES:
            with self.subTest(stage=stage), self.assertRaisesRegex(thin.Refused, "thin-prod-not-pinned"):
                release.run(self.executor, stage)
        self.assertEqual(self.arm.calls, [])
        for services, code in (
            (replace(self.services, gate=None), "thin-prod-stage-approval-unavailable"),
            (replace(self.services, verifier=None), "thin-prod-evidence-verifier-unavailable"),
            (replace(self.services, policy=None), "thin-prod-projection-unavailable"),
        ):
            with self.subTest(code=code), self.assertRaisesRegex(thin.Refused, code):
                release.run(self.executor, release.STAGES[2], pins=self.pins, services=services)
        self.assertEqual(self.arm.calls, [])

    def test_drift_workers_traffic_approval_and_state_changes_refuse_without_write(self):
        for area in ("image", "manifest", "scale", "traffic", "workers", "single_writer", "approval", "etag"):
            with self.subTest(area=area):
                saved = copy.deepcopy((self.arm.app, self.arm.revision))
                if area in ("image", "manifest", "scale"):
                    template = self.arm.revision["properties"]["template"]
                    if area == "image":
                        template["containers"][0]["image"] = "example.azurecr.io/other@sha256:" + "f" * 64
                    elif area == "manifest":
                        template["containers"][0]["env"][2]["value"] += " "
                    else:
                        template["scale"]["maxReplicas"] = 2
                elif area == "traffic":
                    self.arm.app["properties"]["configuration"]["ingress"]["traffic"][0]["weight"] = 99
                elif area == "workers":
                    self.gate.facts_value = replace(self.gate.facts_value, workers_disabled=False)
                elif area == "single_writer":
                    self.gate.facts_value = replace(self.gate.facts_value, single_writer=False)
                elif area == "approval":
                    self.gate.approved = False
                else:
                    del self.arm.app["etag"]
                with self.assertRaises(thin.Refused):
                    self.run_stage(2)
                self.assertEqual(self.arm.writes, 0)
                self.arm.app, self.arm.revision = saved
                self.gate.approved = True
                self.gate.facts_value = replace(self.gate.facts_value, workers_disabled=True, single_writer=True)

    def test_executor_is_one_use_and_checks_decision_binding(self):
        decision = thin.decide(
            thin.encode(self.fixture.doc), self.fixture.manifest, NOW, pins=self.pins.promotion(),
            verifier=self.services.verifier, projection=release.LiveProjection(self.executor, self.pins, self.services),
        )
        executor = release.TrafficExecutor(self.executor, self.pins, self.services, self.fixture.doc)
        with self.assertRaisesRegex(thin.Refused, "thin-prod-stage-binding"):
            executor.execute(replace(decision, revision_id=C3))
        executor.execute(decision)
        with self.assertRaisesRegex(thin.Refused, "thin-prod-executor-reused"):
            executor.execute(decision)
        self.assertEqual(self.arm.writes, 1)

    def test_create_uses_reviewed_exact_template_and_cleanup_only_untrafficked_target(self):
        self.arm.exists = False
        self.arm.app["properties"]["template"] = copy.deepcopy(self.arm.previous["properties"]["template"])
        with patch.object(transport, "require_promotable_owner_decision"), patch.object(
            self.executor, "wait_ready", return_value=self.arm.revision,
        ):
            self.run_stage(0)
        self.assertEqual(self.arm.writes, 1)
        self.assertEqual(self.arm.app["properties"]["template"], self.gate.template)
        self.assertTrue(transport.traffic_is(self.arm.app, C3.rsplit("/", 1)[-1]))
        with patch.object(transport, "require_promotable_owner_decision"), self.assertRaisesRegex(
            thin.Refused, "thin-prod-stage-binding",
        ):
            self.run_stage(0)

    def test_exact_revision_exec_qualifies_transport_only_at_zero_and_cannot_reuse_drift(self):
        manifest = self.fixture.doc["manifest"]
        result = {
            "phase": "complete", "base": thin.digest(b"gateway.example.invalid"),
            "s7p_id_sha256": "f" * 64, "sends": 1, "status": 200,
            "shared": True, "host": True, "done": True,
        }
        cutover = transport.cutover()
        self.assertEqual(cutover.REPIN_CONSUMER_MODE, "legacy")
        with patch.object(transport, "run_exec", return_value=(result, {})) as execute, patch.object(
            transport, "shell_lines", wraps=transport.shell_lines,
        ) as shell:
            program = transport.repin_smoke_program(manifest["sha256"], thin_name=manifest["model"])
            self.assertIn("s.private_recovery_candidate is not True", program)
            self.assertIn("s.private_recovery_candidate is not False", transport.repin_smoke_program(
                manifest["sha256"], recovery_candidate=False, thin_name=manifest["model"],
            ))
            with self.assertRaisesRegex(transport.Refused, "repin-smoke-input"):
                transport.repin_smoke_program(manifest["sha256"], thin_name="Bad Name")
            self.assertIn("MODE = 'legacy'", transport.repin_smoke_program(manifest["sha256"]))
            self.run_stage(1)
            self.assertEqual(cutover.REPIN_CONSUMER_MODE, "legacy")
            self.assertEqual(execute.call_count, 1)
            self.assertEqual(execute.call_args.args[1:4], (APP, PROD.rsplit("/", 1)[-1], "api"))
            sent = shell.call_args.args[0]
            self.assertIn("MODE = 'thin'", sent)
            self.assertIn("DEPLOYMENT = " + repr(manifest["model"]), sent)
            self.assertEqual(self.executor.receipt["smoke"]["deployment"], manifest["model"])
            self.assertFalse(self.executor.receipt["steps"][-1]["production_ready"])
            self.assertEqual(self.arm.writes, 0)
            self.arm.revision["properties"]["template"]["scale"]["maxReplicas"] = 2
            with self.assertRaisesRegex(thin.Refused, "thin-prod-drift"):
                self.run_stage(1)
            self.assertEqual(execute.call_count, 1)

    def test_unknown_write_is_not_replayed_or_automatically_recovered(self):
        with patch.object(self.executor, "guarded_patch", side_effect=transport.Uncertain("synthetic")), self.assertRaises(
            transport.Uncertain,
        ):
            self.run_stage(2)
        self.assertEqual(self.gate.admissions, [release.STAGES[2]])

    def test_bad_readback_stops_without_a_second_traffic_write(self):
        original = self.arm.write

        def write(*args, **kwargs):
            original(*args, **kwargs)
            self.arm.app["properties"]["configuration"]["ingress"]["traffic"] = [
                {"revisionName": C3.rsplit("/", 1)[-1], "weight": 100},
            ]

        with patch.object(self.arm, "write", side_effect=write), self.assertRaisesRegex(
            thin.Refused, "thin-prod-promotion-readback",
        ):
            self.run_stage(2)
        self.assertEqual(self.arm.writes, 1)
        self.assertEqual(self.gate.admissions, [release.STAGES[2]])

    def test_create_refuses_workers_unready_rollback_and_unapproved_template_before_write(self):
        self.arm.exists = False
        self.gate.facts_value = replace(self.gate.facts_value, workers_disabled=False)
        with patch.object(transport, "require_promotable_owner_decision"), self.assertRaisesRegex(
            thin.Refused, "thin-prod-workers",
        ):
            self.run_stage(0)
        self.gate.facts_value = replace(self.gate.facts_value, workers_disabled=True)
        self.arm.previous["properties"]["healthState"] = "Unhealthy"
        with patch.object(transport, "require_promotable_owner_decision"), self.assertRaisesRegex(
            thin.Refused, "thin-prod-rollback",
        ):
            self.run_stage(0)
        self.arm.previous["properties"]["healthState"] = "Healthy"
        self.gate.template["containers"][0]["env"][-1]["value"] = "true"
        with patch.object(transport, "require_promotable_owner_decision"), self.assertRaisesRegex(
            thin.Refused, "thin-prod-stage-binding",
        ):
            self.run_stage(0)
        self.assertEqual(self.arm.writes, 0)
