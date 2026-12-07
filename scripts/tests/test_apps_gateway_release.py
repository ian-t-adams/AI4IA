"""Drive the actual single-send release path with offline ARM state."""
from __future__ import annotations

from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    spec = importlib.util.spec_from_file_location("apps_gateway_release", ROOT / "scripts" / "apps_gateway_release.py")
    MODULE = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = MODULE
    spec.loader.exec_module(MODULE)
finally:
    sys.path.pop(0)

IMAGE = "synthetic.azurecr.io/ai4ia/api-slurmfactory@sha256:" + "b" * 64
RECEIPT = {
    "schemaVersion": 1, "operation": "private-api-image", "repository": "ian-t-adams/AI4IA",
    "sourceCommit": "a" * 40, "runId": "123", "runAttempt": "1",
    "image": IMAGE, "sbomCanonicalSha256": "c" * 64,
}
ENV = {
    "GITHUB_REPOSITORY": "ian-t-adams/AI4IA", "GITHUB_REF": "refs/heads/main",
    "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
    "AZURE_SUBSCRIPTION_ID": MODULE.SUBSCRIPTION, "AZURE_ENV_NAME": "slurmfactory",
    "AI4IA_API_NETWORK_PHASE": "private", "AI4IA_APPS_GATEWAY_STAGE_ENABLED": "true",
    "AI4IA_APPS_GATEWAY_ENABLED": "false", "AI4IA_APPS_RELEASE_ACTION": "stage",
}


class Cloud:
    def __init__(self):
        template = {
            "revisionSuffix": "c3-d6f03ff-82642864",
            "containers": [{
                "name": "api", "image": "synthetic.azurecr.io/ai4ia/api-slurmfactory@sha256:" + "d" * 64,
                "resources": {"cpu": 1, "memory": "2Gi", "ephemeralStorage": "4Gi"},
                "probes": [{"type": "Liveness", "httpGet": {"path": "/health/live", "port": 8080}}],
                "env": [
                    {"name": "AI4IA_PRIVATE_RECOVERY_CANDIDATE", "value": "false"},
                    {"name": "AI4IA_PRIVATE_COSMOS_REQUIRED", "value": "true"},
                    {"name": "AI4IA_MODEL_GATEWAY_API_KEY", "secretRef": "gateway-key"},
                    {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "value": "true"},
                ],
            }],
            "scale": {"minReplicas": 1, "maxReplicas": 3},
        }
        self.app = {
            "id": MODULE.APP_ID, "location": "eastus2", "tags": {"owner": "synthetic"},
            "identity": {"type": "UserAssigned", "userAssignedIdentities": {
                MODULE.IDENTITY_ID: {"clientId": "39f0bdd7-4df0-4862-858c-fd96208d87cc"},
            }},
            "properties": {
                "environmentId": MODULE.ENVIRONMENT_ID,
                "configuration": {
                    "activeRevisionsMode": "Multiple",
                    "secrets": [{"name": "gateway-key", "keyVaultUrl": "https://synthetic.vault.azure.net/secrets/key"}],
                    "ingress": {
                        "fqdn": MODULE.APP + ".synthetic.azurecontainerapps.io",
                        "external": True, "targetPort": 8080,
                        "traffic": [{"revisionName": MODULE.BASELINE, "weight": 100}],
                    },
                },
                "template": template,
            },
        }
        self.revisions = {MODULE.BASELINE: self.revision(MODULE.BASELINE, template)}
        self.traffic_delay = 0
        self.traffic_lag = 0
        self.pending_traffic = None
        self.peer = {
            "id": MODULE.NETWORK.APPS_GATEWAY_VNET + "/virtualNetworkPeerings/ai4ia-production-gateway",
            "remoteVirtualNetwork": {"id": MODULE.NETWORK.APPS_GATEWAY_REMOTE_VNET},
            "remoteAddressSpace": {"addressPrefixes": ["10.250.0.0/22", "192.168.252.0/24"]},
            "peeringState": "Connected", "peeringSyncLevel": "FullyInSync",
            "allowVirtualNetworkAccess": True, "allowForwardedTraffic": False,
            "allowGatewayTransit": False, "useRemoteGateways": False,
        }
        self.writes = []

    @staticmethod
    def revision(name, template):
        return {
            "name": name, "properties": {
                "active": True, "healthState": "Healthy", "provisioningState": "Provisioned",
                "fqdn": name + ".synthetic.azurecontainerapps.io", "template": deepcopy(template),
            },
        }

    def get(self, path):
        if path == MODULE.APP_ID:
            if self.pending_traffic is not None:
                self.traffic_lag -= 1
                if self.traffic_lag <= 0:
                    self.app["properties"]["configuration"]["ingress"]["traffic"] = self.pending_traffic
                    self.pending_traffic = None
            result = self.app
        elif path == MODULE.APP_ID + "/revisions":
            result = {"value": list(self.revisions.values())}
        elif path == MODULE.NETWORK.APPS_GATEWAY_VNET + "/virtualNetworkPeerings":
            result = {"value": [{
                "id": self.peer["id"],
                "properties": {key: value for key, value in self.peer.items() if key != "id"},
            }]}
        else:
            result = self.revisions[path.rsplit("/", 1)[-1]]
        return deepcopy(result), None

    def patch(self, body, etag):
        self.writes.append(deepcopy(body))
        props = body["properties"]
        if "template" in props:
            self.app["properties"]["template"] = deepcopy(props["template"])
            name = MODULE.APP + "--" + props["template"]["revisionSuffix"]
            self.revisions[name] = self.revision(name, props["template"])
            self.app["properties"]["latestRevisionName"] = name
        elif self.traffic_delay:
            # ARM accepts ingress traffic asynchronously; reads lag the 202.
            self.pending_traffic = deepcopy(props["configuration"]["ingress"]["traffic"])
            self.traffic_lag = self.traffic_delay
        else:
            self.app["properties"]["configuration"]["ingress"]["traffic"] = deepcopy(
                props["configuration"]["ingress"]["traffic"],
            )

    def deactivate(self, name):
        self.writes.append({"deactivate": name})
        self.revisions[name]["properties"]["active"] = False


class AppsReleaseTests(unittest.TestCase):
    def run_release(self, cloud, *, action="stage", dry_run=False, **env):
        with tempfile.TemporaryDirectory() as directory:
            return MODULE.execute(
                {**ENV, "AI4IA_APPS_RELEASE_ACTION": action, **env}, cloud, RECEIPT,
                Path(directory) / "execution.json", dry_run=dry_run,
                verifier=lambda receipt, _: {"receipt": receipt},
                health_read=lambda _: {"/health/live": 200, "/health/ready": 200},
            )

    def test_stage_and_rollback_dry_runs_pair_with_real_single_send_controls(self):
        cloud = Cloud()
        self.assertTrue(self.run_release(cloud, dry_run=True)["dryRun"])
        self.assertEqual(cloud.writes, [])
        result = self.run_release(cloud)
        self.assertEqual(len(cloud.writes), 2)
        self.assertEqual(result["health"], {"/health/live": 200, "/health/ready": 200})
        self.assertEqual(cloud.app["properties"]["configuration"]["ingress"]["traffic"], [
            {"revisionName": MODULE.BASELINE, "weight": 100},
            {"revisionName": result["revision"], "weight": 0, "label": "apps-off"},
        ])
        staged = cloud.revisions[result["revision"]]["properties"]["template"]
        self.assertEqual(MODULE.env_rows(staged)[MODULE.FLAG], {"name": MODULE.FLAG, "value": "false"})
        self.assertEqual(MODULE.env_rows(staged)["AI4IA_MODEL_GATEWAY_API_KEY"]["secretRef"], "gateway-key")
        self.assertEqual(staged["containers"][0]["resources"], {"cpu": 1, "memory": "2Gi"})
        before = len(cloud.writes)
        self.run_release(cloud, action="rollback", dry_run=True)
        self.assertEqual(len(cloud.writes), before)
        rollback = self.run_release(cloud, action="rollback")
        self.assertTrue(rollback["rolledBack"])
        self.assertEqual(cloud.writes[-1], {"deactivate": result["revision"]})
        self.assertEqual(cloud.app["properties"]["configuration"]["ingress"]["traffic"],
                         [{"revisionName": MODULE.BASELINE, "weight": 100}])
        self.assertFalse(cloud.revisions[result["revision"]]["properties"]["active"])
        self.assertTrue(cloud.revisions[MODULE.BASELINE]["properties"]["active"])

    def test_async_traffic_patches_are_polled_until_confirmed(self):
        for delay, succeeds in ((3, True), (10_000, False)):
            cloud = Cloud()
            cloud.traffic_delay = delay
            ticks = iter(range(0, 10_000_000, 10))
            with mock.patch.object(MODULE.time, "sleep"), \
                    mock.patch.object(MODULE.time, "monotonic", lambda: next(ticks)):
                if not succeeds:
                    with self.assertRaisesRegex(MODULE.Refused, "stage-traffic-unconfirmed"):
                        self.run_release(cloud)
                    continue
                result = self.run_release(cloud)
                self.assertEqual(result["traffic"][1]["label"], "apps-off")
                self.assertTrue(self.run_release(cloud, action="rollback")["rolledBack"])
            self.assertEqual(cloud.app["properties"]["configuration"]["ingress"]["traffic"],
                             [{"revisionName": MODULE.BASELINE, "weight": 100}])

    def test_restage_after_tested_rollback_accepts_only_the_deactivated_gw_desired_template(self):
        def rolled_back():
            cloud = Cloud()
            staged = self.run_release(cloud)["revision"]
            self.run_release(cloud, action="rollback")
            return cloud, staged

        second = {**RECEIPT, "runId": "124"}

        def restage(cloud):
            with tempfile.TemporaryDirectory() as directory:
                return MODULE.execute(
                    ENV, cloud, second, Path(directory) / "execution.json",
                    verifier=lambda receipt, _: {"receipt": receipt},
                    health_read=lambda _: {"/health/live": 200, "/health/ready": 200},
                )

        cloud, _ = rolled_back()
        result = restage(cloud)
        self.assertEqual(result["revision"], MODULE.APP + "--gw-aaaaaaa-124")
        self.assertEqual(cloud.app["properties"]["configuration"]["ingress"]["traffic"][1]["label"], "apps-off")
        for drift in ("active", "template"):
            with self.subTest(drift=drift):
                cloud, staged = rolled_back()
                if drift == "active":
                    cloud.revisions[staged]["properties"]["active"] = True
                else:
                    for template in (cloud.app["properties"]["template"],
                                     cloud.revisions[staged]["properties"]["template"]):
                        template["containers"][0]["probes"] = []
                before = len(cloud.writes)
                with self.assertRaisesRegex(MODULE.Refused, "baseline-template-mismatch"):
                    restage(cloud)
                self.assertEqual(len(cloud.writes), before)

    def test_gate_off_wrong_scope_and_reruns_never_dispatch(self):
        for env in (
            {"AI4IA_APPS_GATEWAY_STAGE_ENABLED": "false"},
            {"AI4IA_APPS_GATEWAY_ENABLED": "true"}, {"GITHUB_RUN_ATTEMPT": "2"},
            {"AZURE_SUBSCRIPTION_ID": "wrong"}, {"GITHUB_REF": "refs/heads/feature"},
            {"AI4IA_API_NETWORK_PHASE": "candidate"},
        ):
            with self.subTest(env=env):
                cloud = Cloud()
                with self.assertRaises(MODULE.Refused):
                    self.run_release(cloud, **env)
                self.assertEqual(cloud.writes, [])
        self.assertEqual(len(self.run_release(Cloud())["traffic"]), 2)
        self.assertEqual(len(self.run_release(Cloud(), AI4IA_APPS_GATEWAY_ENABLED="")["traffic"]), 2)

    def test_unknown_peer_and_template_drift_refuse_before_writes(self):
        cloud = Cloud()
        cloud.peer["remoteAddressSpace"]["addressPrefixes"] = ["10.250.0.0/21"]
        with self.assertRaisesRegex(MODULE.Refused, "peering"):
            self.run_release(cloud)
        self.assertEqual(cloud.writes, [])
        cloud = Cloud()
        cloud.app["properties"]["template"]["containers"][0]["probes"] = []
        with self.assertRaisesRegex(MODULE.Refused, "template"):
            self.run_release(cloud)
        self.assertEqual(cloud.writes, [])

    def test_existing_stage_refuses_replay(self):
        cloud = Cloud()
        stage = self.run_release(cloud)
        cloud.app["properties"]["template"] = deepcopy(
            cloud.revisions[MODULE.BASELINE]["properties"]["template"],
        )
        cloud.app["properties"]["configuration"]["ingress"]["traffic"] = [
            {"revisionName": MODULE.BASELINE, "weight": 100},
        ]
        cloud.revisions[stage["revision"]]["properties"]["active"] = False
        before = len(cloud.writes)
        with self.assertRaisesRegex(MODULE.Refused, "revision-already-exists-no-replay"):
            self.run_release(cloud)
        self.assertEqual(len(cloud.writes), before)

    def test_write_failure_keeps_dispatch_receipt_without_replay(self):
        cloud = Cloud()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "execution.json"
            with patch.object(cloud, "patch", side_effect=OSError("synthetic")) as send:
                with self.assertRaises(OSError):
                    MODULE.execute(ENV, cloud, RECEIPT, output,
                                   verifier=lambda receipt, _: {"receipt": receipt})
            self.assertTrue(output.exists())
            self.assertIn('"dispatched": true', output.read_text())
            self.assertEqual(send.call_count, 1)

    def test_revision_name_fits_container_apps_54_character_limit(self):
        template = Cloud().app["properties"]["template"]
        staged = MODULE.stage_template(template, IMAGE, "gw-5520e6a-47719103109")
        self.assertLessEqual(len(MODULE.APP + "--" + staged["revisionSuffix"]), 54)
        for suffix in ("apps-off-5520e6a-47719103109", "gw-5520e6a-" + "9" * 15):
            with self.assertRaises(MODULE.Refused):
                MODULE.stage_template(template, IMAGE, suffix)

    def test_deactivate_accepts_bare_json_string_body_but_get_does_not(self):
        azure = MODULE.Azure.__new__(MODULE.Azure)
        azure.token = "token"
        revision = MODULE.APP + "--gw-b8eb272-47721134319"

        def http(method, url, **kwargs):
            return 200, {}, b'"Deactivate succeeded"'

        with patch.object(MODULE.transport, "http_request", http):
            self.assertEqual(azure.deactivate(revision), ({}, None))
            with self.assertRaisesRegex(MODULE.Refused, "arm-shape"):
                azure.get(MODULE.APP_ID)

    def test_health_uses_only_exact_revision_anonymous_gets(self):
        cloud = Cloud()
        result = self.run_release(cloud)
        calls = []

        def http(method, url, **kwargs):
            calls.append((method, url, kwargs))
            return 200, {}, b'{"status":"ok"}'

        with patch.object(MODULE.transport, "http_request", http):
            MODULE.health(cloud.revisions[result["revision"]])
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(method == "GET" and "headers" not in kwargs and "body" not in kwargs
                            for method, _, kwargs in calls))
        self.assertTrue(all(result["revision"] in url for _, url, _ in calls))


class AppsSwitchOnTests(unittest.TestCase):
    ON = {"AI4IA_APPS_GATEWAY_ENABLED": "true", "GITHUB_RUN_ID": "456"}

    def run(self, result=None):
        with mock.patch.object(MODULE.time, "sleep"):
            return super().run(result)

    def release(self, cloud, action, *, dry_run=False, **env):
        with tempfile.TemporaryDirectory() as directory:
            return MODULE.execute(
                {**ENV, "AI4IA_APPS_RELEASE_ACTION": action, **env}, cloud, RECEIPT,
                Path(directory) / "execution.json", dry_run=dry_run,
                verifier=lambda receipt, _: {"receipt": receipt},
                health_read=lambda _: {"/health/live": 200, "/health/ready": 200},
            )

    def staged(self):
        cloud = Cloud()
        staged = self.release(cloud, "stage")["revision"]
        cloud.writes.clear()
        return cloud, staged

    def traffic(self, cloud):
        return cloud.app["properties"]["configuration"]["ingress"]["traffic"]

    def test_switch_variable_selects_the_lane(self):
        for action, switch, admitted in (
            ("stage", "false", True), ("stage", "true", False),
            ("activate", "true", True), ("activate", "false", False), ("activate", "", False),
            ("promote", "true", True), ("demote", "false", False), ("rollback", "true", False),
        ):
            env = {**ENV, "AI4IA_APPS_RELEASE_ACTION": action, "AI4IA_APPS_GATEWAY_ENABLED": switch}
            if admitted:
                MODULE.admit_release(env)
            else:
                with self.assertRaisesRegex(MODULE.Refused, "release-admission"):
                    MODULE.admit_release(env)

    def test_activate_promote_demote_and_roll_forward(self):
        cloud, off = self.staged()
        self.assertFalse(self.release(cloud, "activate", dry_run=True, **self.ON)["dispatched"])
        self.assertEqual(cloud.writes, [])
        result = self.release(cloud, "activate", **self.ON)
        on = MODULE.APP + "--gwon-aaaaaaa-456"
        self.assertEqual(result["revision"], on)
        self.assertEqual(result["health"], {"/health/live": 200, "/health/ready": 200})
        template = cloud.revisions[on]["properties"]["template"]
        rows = MODULE.env_rows(template)
        self.assertEqual(rows[MODULE.FLAG], {"name": MODULE.FLAG, "value": "true"})
        self.assertEqual(rows["AI4IA_MODEL_GATEWAY_API_KEY"]["secretRef"], "gateway-key")
        self.assertEqual(template["containers"][0]["image"], IMAGE)
        off_template = deepcopy(cloud.revisions[off]["properties"]["template"])
        for row in off_template["containers"][0]["env"]:
            if row["name"] == MODULE.FLAG:
                row["value"] = "true"
        off_template["revisionSuffix"] = "gwon-aaaaaaa-456"
        self.assertTrue(MODULE.same_template(template, off_template))
        activated = [
            {"revisionName": MODULE.BASELINE, "weight": 100},
            {"revisionName": off, "weight": 0, "label": "apps-off"},
            {"revisionName": on, "weight": 0, "label": "apps-on"},
        ]
        self.assertEqual(self.traffic(cloud), activated)
        promoted = [activated[1], {"revisionName": on, "weight": 100, "label": "apps-on"}]
        self.release(cloud, "promote", **self.ON)
        self.assertEqual(self.traffic(cloud), promoted)
        self.assertTrue(cloud.revisions[MODULE.BASELINE]["properties"]["active"])
        with self.assertRaisesRegex(MODULE.Refused, "promote-traffic-not-exact"):
            self.release(cloud, "promote", **self.ON)
        self.release(cloud, "demote", **self.ON)
        self.assertEqual(self.traffic(cloud), activated)
        with self.assertRaisesRegex(MODULE.Refused, "demote-traffic-not-exact"):
            self.release(cloud, "demote", **self.ON)
        self.release(cloud, "promote", **self.ON)
        self.assertEqual(self.traffic(cloud), promoted)
        self.assertNotIn("deactivate", str(cloud.writes))
        self.assertTrue(all(set(write["properties"]) <= {"template", "configuration"} for write in cloud.writes))

    def test_activation_refuses_replay_and_unexpected_state(self):
        cloud, _ = self.staged()
        self.release(cloud, "activate", **self.ON)
        with self.assertRaisesRegex(MODULE.Refused, "activation-traffic-not-exact"):
            self.release(cloud, "activate", **self.ON)
        cloud, _ = self.staged()
        with self.assertRaisesRegex(MODULE.Refused, "activation-run-id"):
            self.release(cloud, "activate", AI4IA_APPS_GATEWAY_ENABLED="true", GITHUB_RUN_ID="x")
        cloud, _ = self.staged()
        with self.assertRaisesRegex(MODULE.Refused, "on-revision-unavailable"):
            self.release(cloud, "promote", **self.ON)
        cloud, off = self.staged()
        cloud.revisions[MODULE.BASELINE]["properties"]["healthState"] = "Unhealthy"
        with self.assertRaisesRegex(MODULE.Refused, "baseline-not-healthy"):
            self.release(cloud, "activate", **self.ON)
        cloud, off = self.staged()
        cloud.revisions[off]["properties"]["template"]["containers"][0]["image"] = IMAGE[:-1] + "e"
        with self.assertRaisesRegex(MODULE.Refused, "staged-image"):
            self.release(cloud, "activate", **self.ON)
        self.assertEqual(cloud.writes, [])

    def test_promote_refuses_a_drifted_on_revision(self):
        cloud, _ = self.staged()
        on = self.release(cloud, "activate", **self.ON)["revision"]
        rows = cloud.revisions[on]["properties"]["template"]["containers"][0]["env"]
        next(row for row in rows if row["name"] == MODULE.FLAG)["value"] = "false"
        writes = len(cloud.writes)
        with self.assertRaisesRegex(MODULE.Refused, "on-template"):
            self.release(cloud, "promote", **self.ON)
        self.assertEqual(len(cloud.writes), writes)

    def test_restage_after_refused_activation_accepts_only_the_derived_gwon_template(self):
        def refused_activation():
            cloud, off = self.staged()
            on = self.release(cloud, "activate", **self.ON)["revision"]
            # Operator recovery after a readiness refusal: C3 only, both lane revisions inactive.
            self.traffic(cloud)[:] = [{"revisionName": MODULE.BASELINE, "weight": 100}]
            cloud.revisions[off]["properties"]["active"] = False
            cloud.revisions[on]["properties"]["active"] = False
            return cloud, on

        def restage(cloud):
            with tempfile.TemporaryDirectory() as directory:
                return MODULE.execute(
                    {**ENV, "AI4IA_APPS_RELEASE_ACTION": "stage"}, cloud, {**RECEIPT, "runId": "789"},
                    Path(directory) / "execution.json",
                    verifier=lambda receipt, _: {"receipt": receipt},
                    health_read=lambda _: {"/health/live": 200, "/health/ready": 200},
                )

        cloud, on = refused_activation()
        self.assertEqual(cloud.app["properties"]["latestRevisionName"], on)
        self.assertEqual(restage(cloud)["revision"], MODULE.APP + "--gw-aaaaaaa-789")
        for drift in ("active", "template"):
            with self.subTest(drift=drift):
                cloud, on = refused_activation()
                if drift == "active":
                    cloud.revisions[on]["properties"]["active"] = True
                else:
                    for template in (cloud.app["properties"]["template"],
                                     cloud.revisions[on]["properties"]["template"]):
                        template["containers"][0]["probes"] = []
                before = len(cloud.writes)
                with self.assertRaisesRegex(MODULE.Refused, "baseline-template-mismatch"):
                    restage(cloud)
                self.assertEqual(len(cloud.writes), before)