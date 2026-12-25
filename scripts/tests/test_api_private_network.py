"""Offline phase admission and exact, read-only cloud projections."""
from __future__ import annotations

import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
import jmespath
from scripts._api_private import api_name, validate_prefixes

ROOT = Path(__file__).resolve().parents[2]

SPEC = importlib.util.spec_from_file_location("private_network_check", ROOT / "scripts/check-api-private-network.py")
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
with patch("sys.path", [str(ROOT / "scripts"), *sys.path]):
    SPEC.loader.exec_module(MODULE)
VERIFY_SPEC = importlib.util.spec_from_file_location("private_postdeploy_test", ROOT / "scripts/post-deploy-verify.py")
assert VERIFY_SPEC and VERIFY_SPEC.loader
VERIFIER = importlib.util.module_from_spec(VERIFY_SPEC)
sys.modules[VERIFY_SPEC.name] = VERIFIER
with patch("sys.path", [str(ROOT / "scripts"), *sys.path]):
    VERIFY_SPEC.loader.exec_module(VERIFIER)
SUB = "11111111-1111-4111-8111-111111111111"
SCOPE = f"/subscriptions/{SUB}/resourceGroups/rg-ai4ia-test/providers"
VNET = SCOPE + "/Microsoft.Network/virtualNetworks/vnet-ai4ia-test-api-private"
ZONE = SCOPE + "/Microsoft.Network/privateDnsZones/privatelink.documents.azure.com"
COSMOS = SCOPE + "/Microsoft.DocumentDB/databaseAccounts/cosmos-test"
IDENTITY = SCOPE + "/Microsoft.ManagedIdentity/userAssignedIdentities/id-api-test"
ENV = {
    "AZURE_ENV_NAME": "test", "AZURE_SUBSCRIPTION_ID": SUB,
    "AI4IA_API_NETWORK_PHASE": "candidate", "AI4IA_DEPLOY_VERIFY_CANARY": "false",
    "AI4IA_API_PRIVATE_VNET_PREFIX": "10.241.0.0/25",
    "AI4IA_API_PRIVATE_SUBNET_PREFIX": "10.241.0.0/26",
    "AI4IA_COSMOS_PRIVATE_ENDPOINT_SUBNET_PREFIX": "10.241.0.64/27",
}


def image(service):
    return f"synthetic.azurecr.io/ai4ia/{service}-test@sha256:" + "1" * 64


def revision(index, *, active=False, replicas=0):
    return {"name": f"ca-api-test--r{index}", "active": active, "replicas": replicas,
            "runningState": "Running" if active else "Stopped", "provisioningState": "Provisioned"}


class Cloud:
    def __init__(self, *, staged=True):
        self.calls = []
        self.apps = {}
        self.details = {}
        for name, service in (("ca-api-private-test", "api"), ("ca-api-test", "api"),
                              ("ca-web-test", "web")):
            self.apps[name] = {
                "identity": {"type": "UserAssigned", "userAssignedIdentities": {IDENTITY: {"clientId": "same"}}},
                "properties": {
                    "managedEnvironmentId": SCOPE + "/Microsoft.App/managedEnvironments/cae-ai4ia-test-api-private",
                    "latestReadyRevisionName": name + "--ready", "latestRevisionName": name + "--ready",
                    "configuration": {"ingress": {"fqdn": name + ".synthetic.azurecontainerapps.io"},
                                      "activeRevisionsMode": "Single"},
                },
            }
            self.details[name] = {"properties": {
                "active": True, "healthState": "Healthy", "provisioningState": "Provisioned",
                "template": {"containers": [{"image": image(service), "env": [
                    {"name": "AI4IA_COSMOS_ENDPOINT", "value": "https://cosmos-test.documents.azure.com:443/"},
                    {"name": "AI4IA_PRIVATE_RECOVERY_CANDIDATE", "value": str(staged).lower()},
                    {"name": "AI4IA_PRIVATE_COSMOS_REQUIRED", "value": "true"},
                ]}]},
            }}
        self.old = [{**revision(0), "name": "ca-api-test--ready"}]
        self.details["ca-web-test"]["properties"]["template"]["containers"][0]["env"] = [
            {"name": key, "value": "https://ca-api-test.synthetic.azurecontainerapps.io"}
            for key in ("API_BASE_URL", "API_PUBLIC_URL")
        ]
        self.replicas = []
        self.networks = []
        self.network = {"properties": {"vnetConfiguration": {"infrastructureSubnetId": VNET + "/subnets/api"}}}
        self.cosmos = {"id": COSMOS, "publicNetworkAccess": "Disabled", "disableLocalAuth": True}
        self.endpoint = {"privateLinkServiceConnections": [{
            "privateLinkServiceId": COSMOS, "groupIds": ["Sql"],
            "privateLinkServiceConnectionState": {"status": "Approved"},
        }]}
        self.groups = [{"privateDnsZoneConfigs": [{"privateDnsZoneId": ZONE}]}]
        self.links = [{"virtualNetwork": {"id": VNET}, "registrationEnabled": False,
                       "virtualNetworkLinkState": "Completed"}]

    def read(self, args, *, absent=False, timeout=45):
        self.calls.append(args)
        assert args[args.index("--subscription") + 1] == SUB
        assert 0 < timeout <= 45
        if args[:3] == ["rest", "--method", "get"]:
            return {"rows": copy.deepcopy(self.old)}
        if args[:3] == ["network", "vnet", "list"]:
            return copy.deepcopy(self.networks)
        assert args[args.index("-g") + 1] == "rg-ai4ia-test"
        if args[:2] == ["containerapp", "show"]:
            return copy.deepcopy(self.apps[args[args.index("-n") + 1]])
        if args[:3] == ["containerapp", "revision", "show"]:
            return copy.deepcopy(self.details[args[args.index("-n") + 1]])
        routes = [
            (["containerapp", "revision", "list"], self.old),
            (["containerapp", "replica", "list"], self.replicas),
            (["containerapp", "env", "show"], self.network),
            (["cosmosdb", "show"], self.cosmos),
            (["network", "private-endpoint", "show"], self.endpoint),
            (["network", "private-endpoint", "dns-zone-group", "list"], self.groups),
            (["network", "private-dns", "link", "vnet", "list"], self.links),
        ]
        for prefix, result in routes:
            if args[:len(prefix)] == prefix:
                return copy.deepcopy(result)
        raise AssertionError(f"Unexpected command: {args[:4]}")


class PrivateAdmissionTests(unittest.TestCase):
    def test_each_phase_binds_target_preserves_images_and_reads_runtime(self):
        for selected, staged in (("candidate", True), ("activate", True), ("private", False)):
            with self.subTest(selected=selected):
                cloud = Cloud(staged=staged)
                urls = []
                def ready(url):
                    urls.append(url)
                    return True
                result = MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": selected}, cloud.read, ready)
                if selected != "candidate":
                    inventory = json.loads(result.pop("AI4IA_PRIVATE_LEGACY_INVENTORY"))
                    self.assertEqual((inventory["pageCount"], inventory["rowCount"]), (1, 1))
                    self.assertEqual(inventory["activeRevisions"], [])
                self.assertEqual(result, {
                    "AZURE_API_APP_NAME": "ca-api-private-test",
                    "AI4IA_API_PRIVATE_INITIAL_IMAGE": image("api"),
                    "AI4IA_PRIVATE_WEB_IMAGE": image("web"),
                    "AI4IA_PRIVATE_MIGRATION_PENDING": "true",
                    "AI4IA_PRIVATE_EXECUTION_BLOCKERS": "[]",
                    "AI4IA_PRIVATE_COSMOS_ENDPOINT": "https://cosmos-test.documents.azure.com:443/",
                    "AI4IA_PRIVATE_API_ORIGIN": "https://ca-api-private-test.synthetic.azurecontainerapps.io",
                })
                self.assertEqual(urls, ["https://ca-api-private-test.synthetic.azurecontainerapps.io"])
                self.assertLessEqual(len(cloud.calls), 24)

    def test_first_candidate_is_inert_and_cannot_skip_to_activation(self):
        cloud = Cloud()
        cloud.apps["ca-api-private-test"] = None
        self.assertEqual(MODULE.admission(ENV, cloud.read)["AI4IA_API_PRIVATE_INITIAL_IMAGE"], MODULE.PLACEHOLDER)
        for phase in ("activate", "private"):
            with self.assertRaises(ValueError):
                MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": phase}, cloud.read)

    def test_foundation_admission_rechecks_cosmos_before_candidate_exists(self):
        cloud = Cloud()
        cloud.apps["ca-api-private-test"] = None
        self.assertEqual(MODULE.admission(ENV, cloud.read)["AI4IA_PRIVATE_MIGRATION_PENDING"], "true")
        for patch_value in ({"publicNetworkAccess": "Enabled"}, {"publicNetworkAccess": None},
                            {"disableLocalAuth": False}):
            original = copy.deepcopy(cloud.cosmos)
            cloud.cosmos.update(patch_value)
            with self.assertRaisesRegex(ValueError, "private and Entra-only"):
                MODULE.admission(ENV, cloud.read)
            cloud.cosmos = original

    def test_injected_image_and_app_values_never_override_live_binding(self):
        env = {
            **ENV, "AZURE_API_APP_NAME": "wrong-app",
            "AI4IA_API_PRIVATE_INITIAL_IMAGE": "attacker.test/api:latest",
            "AI4IA_PRIVATE_WEB_IMAGE": "attacker.test/web:latest",
        }
        result = MODULE.admission(env, Cloud().read, lambda _: True)
        self.assertEqual(result, {
            "AZURE_API_APP_NAME": "ca-api-private-test",
            "AI4IA_API_PRIVATE_INITIAL_IMAGE": image("api"),
            "AI4IA_PRIVATE_WEB_IMAGE": image("web"),
            "AI4IA_PRIVATE_MIGRATION_PENDING": "true",
            "AI4IA_PRIVATE_EXECUTION_BLOCKERS": "[]",
            "AI4IA_PRIVATE_COSMOS_ENDPOINT": "https://cosmos-test.documents.azure.com:443/",
            "AI4IA_PRIVATE_API_ORIGIN": "https://ca-api-private-test.synthetic.azurecontainerapps.io",
        })

    def test_arm_identity_key_case_is_not_a_different_identity(self):
        cloud = Cloud()
        legacy = cloud.apps["ca-api-test"]["identity"]["userAssignedIdentities"]
        value = legacy.pop(IDENTITY)
        legacy[IDENTITY.replace("/resourceGroups/", "/resourcegroups/")] = value
        self.assertEqual(MODULE.admission(ENV, cloud.read, lambda _: True)["AZURE_API_APP_NAME"],
                         "ca-api-private-test")
        for wrong in (IDENTITY.replace("id-api-test", "id-web-test"),
                      IDENTITY.replace(SUB, "22222222-2222-4222-8222-222222222222"),
                      IDENTITY.replace("rg-ai4ia-test", "rg-other-test")):
            cloud.apps["ca-api-private-test"]["identity"]["userAssignedIdentities"] = {wrong: value}
            with self.assertRaisesRegex(ValueError, "existing API managed identity"):
                MODULE.admission(ENV, cloud.read, lambda _: True)

    def test_staging_and_live_worker_guards_are_load_bearing(self):
        cloud = Cloud()
        with self.assertRaisesRegex(ValueError, "Activate and verify"):
            MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": "private"}, cloud.read, lambda _: True)
        for phase in ("activate", "private"):
            cloud = Cloud(staged=phase == "activate")
            cloud.old[0]["active"] = True
            with self.assertRaisesRegex(ValueError, "inactive before activation"):
                MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": phase}, cloud.read, lambda _: True)
        with self.assertRaisesRegex(ValueError, "demote"):
            MODULE.admission(ENV, Cloud(staged=False).read, lambda _: True)
        cloud = Cloud()
        cloud.old[0]["replicas"] = 1
        cloud.replicas = ["terminating"]
        with self.assertRaisesRegex(ValueError, "still has replicas"):
            MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": "activate"}, cloud.read, lambda _: True)

    def test_interrupted_first_stage_can_replace_only_its_inert_placeholder(self):
        cloud = Cloud()
        cloud.apps["ca-api-private-test"]["properties"]["latestReadyRevisionName"] = None
        cloud.details["ca-api-private-test"]["properties"]["healthState"] = "Unhealthy"
        cloud.details["ca-api-private-test"]["properties"]["template"]["containers"][0]["image"] = MODULE.PLACEHOLDER
        result = MODULE.admission(ENV, cloud.read, lambda _: self.fail("Placeholder is not runtime proof"))
        self.assertEqual(result["AI4IA_API_PRIVATE_INITIAL_IMAGE"], MODULE.PLACEHOLDER)
        for selected in ("activate", "private"):
            with self.assertRaisesRegex(ValueError, "placeholder"):
                MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": selected}, cloud.read, lambda _: True)

    def test_incomplete_or_changed_evidence_cannot_authorize(self):
        def container(cloud):
            return cloud.details["ca-api-private-test"]["properties"]["template"]["containers"][0]
        mutations = [
            lambda c: c.cosmos.update(publicNetworkAccess="Enabled"),
            lambda c: c.cosmos.update(disableLocalAuth=False),
            lambda c: c.network["properties"]["vnetConfiguration"].update(infrastructureSubnetId="wrong"),
            lambda c: c.endpoint["privateLinkServiceConnections"][0].update(groupIds=["MongoDB"]),
            lambda c: c.endpoint["privateLinkServiceConnections"][0]["privateLinkServiceConnectionState"].update(status="Pending"),
            lambda c: c.groups.clear(),
            lambda c: c.links[0].update(registrationEnabled=True),
            lambda c: c.apps["ca-api-private-test"]["properties"].update(latestRevisionName="pending"),
            lambda c: c.apps["ca-api-private-test"]["identity"].update(type="SystemAssigned"),
            lambda c: container(c).update(image="synthetic.azurecr.io/ai4ia/api-test:latest"),
            lambda c: container(c)["env"][0].update(value="https://another.documents.azure.com"),
            lambda c: container(c)["env"][2].update(value="false"),
            lambda c: container(c)["env"][1].update(value="unknown"),
            lambda c: c.networks.append({"id": "other", "prefixes": ["10.241.0.0/16"], "peerings": []}),
        ]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                cloud = Cloud()
                mutate(cloud)
                with self.assertRaises((ValueError, KeyError, TypeError)):
                    MODULE.admission(ENV, cloud.read, lambda _: True)
        with self.assertRaisesRegex(ValueError, "runtime"):
            MODULE.admission(ENV, Cloud().read, lambda _: False)
        with self.assertRaisesRegex(ValueError, "no-model-call"):
            MODULE.admission({**ENV, "AI4IA_DEPLOY_VERIFY_CANARY": ""}, Cloud().read, lambda _: True)

    def test_retired_legacy_app_is_admitted_only_after_completed_private_cutover(self):
        def retired(staged=False, cutover=True):
            cloud = Cloud(staged=staged)
            cloud.apps["ca-api-test"] = None
            if cutover:
                cloud.details["ca-web-test"]["properties"]["template"]["containers"][0]["env"] = [
                    {"name": key, "value": "https://ca-api-private-test.synthetic.azurecontainerapps.io"}
                    for key in ("API_BASE_URL", "API_PUBLIC_URL")
                ]
            return cloud
        cloud = retired()
        result = MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": "private"}, cloud.read, lambda _: True)
        self.assertEqual(result["AI4IA_PRIVATE_MIGRATION_PENDING"], "false")
        self.assertEqual(result["AI4IA_PRIVATE_COSMOS_ENDPOINT"], "https://cosmos-test.documents.azure.com:443/")
        self.assertNotIn("AI4IA_PRIVATE_LEGACY_INVENTORY", result)
        self.assertFalse(any(args[:3] == ["rest", "--method", "get"] for args in cloud.calls))
        # Control: the identical completed state with the legacy app present still drains it.
        present = Cloud(staged=False)
        present.details["ca-web-test"] = retired().details["ca-web-test"]
        self.assertIn("AI4IA_PRIVATE_LEGACY_INVENTORY",
                      MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": "private"}, present.read, lambda _: True))
        for phase, staged, cutover, message in (
            ("candidate", True, False, "before a completed private cutover"),
            ("activate", True, False, "before a completed private cutover"),
            ("private", False, False, "undo a completed cutover"),
            ("private", True, True, "requires an activated private API"),
        ):
            with self.subTest(phase=phase, staged=staged, cutover=cutover):
                with self.assertRaisesRegex(ValueError, message):
                    MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": phase},
                                     retired(staged, cutover).read, lambda _: True)
        cloud = retired()
        cloud.details["ca-api-private-test"]["properties"]["template"]["containers"][0]["env"][0]["value"] = "nope"
        with self.assertRaisesRegex(ValueError, "Cosmos"):
            MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": "private"}, cloud.read, lambda _: True)

    def test_legacy_cannot_silently_retarget_after_private_staging(self):
        env = {"AZURE_ENV_NAME": "test", "AZURE_SUBSCRIPTION_ID": SUB}
        cloud = Cloud()
        with self.assertRaisesRegex(ValueError, "implicit return"):
            MODULE.admission(env, cloud.read)
        cloud.apps["ca-api-private-test"] = None
        self.assertEqual(MODULE.admission(env, cloud.read), {"AZURE_API_APP_NAME": "ca-api-test"})

    def test_completed_cutover_cannot_regress_to_activation_or_candidate(self):
        cloud = Cloud(staged=False)
        for row in cloud.details["ca-web-test"]["properties"]["template"]["containers"][0]["env"]:
            row["value"] = "https://ca-api-private-test.synthetic.azurecontainerapps.io"
        self.assertEqual(MODULE.admission(
            {**ENV, "AI4IA_API_NETWORK_PHASE": "private"}, cloud.read, lambda _: True,
        )["AZURE_API_APP_NAME"], "ca-api-private-test")
        self.assertEqual(MODULE.admission(
            {**ENV, "AI4IA_API_NETWORK_PHASE": "private", "AI4IA_DEPLOY_VERIFY_CANARY": "true"},
            cloud.read, lambda _: True,
        )["AZURE_API_APP_NAME"], "ca-api-private-test")
        for phase in ("activate", "candidate"):
            with self.assertRaisesRegex(ValueError, "undo a completed cutover"):
                MODULE.admission({**ENV, "AI4IA_API_NETWORK_PHASE": phase}, cloud.read, lambda _: True)

    def test_cidr_and_name_contracts(self):
        validate_prefixes("candidate", "10.241.0.0/25", "10.241.0.0/26", "10.241.0.64/27")
        validate_prefixes("legacy", "", "", "")
        for values in (
            ("private", "", "", ""),
            ("candidate", "10.241.0.0/25", "10.241.0.0/26", "10.241.0.32/27"),
            ("candidate", "172.30.0.0/25", "172.30.0.0/26", "172.30.0.64/27"),
            ("candidate", "20.1.0.0/25", "20.1.0.0/26", "20.1.0.64/27"),
            ("legacy", "10.241.0.0/25", "", ""),
        ):
            with self.assertRaises(ValueError):
                validate_prefixes(*values)
        self.assertEqual(api_name("test", "private"), "ca-api-private-test")
        with self.assertRaises(ValueError):
            api_name("test\nINJECT=value", "private")

    def test_read_failure_is_not_absence_and_errors_do_not_leak(self):
        for error, absent in ((b"ERROR: (ResourceNotFound) absent", True),
                              (b"ERROR: (Forbidden) ResourceNotFound in detail", False)):
            result = subprocess.CompletedProcess([], 1, b"", error)
            with patch.object(MODULE.subprocess, "run", return_value=result):
                if absent:
                    self.assertIsNone(MODULE.cli(["containerapp", "show"], absent=True))
                else:
                    with self.assertRaisesRegex(ValueError, "metadata read failed"):
                        MODULE.cli(["containerapp", "show"], absent=True)

    def test_workflow_and_hooks_use_gate_before_capture_or_parameter_resolution(self):
        workflow = (ROOT / ".github/workflows/deploy.yml").read_text()
        self.assertLess(workflow.index("run: python scripts/check-api-private-network.py --release-mode"),
                        workflow.index("- name: Capture pre-provision revisions"))
        hooks = (ROOT / "azure.yaml").read_text()
        self.assertIn("resourceName: ${AZURE_API_APP_NAME}", hooks)
        self.assertEqual(hooks.count("scripts/check-api-private-network.py --azd-env"), 2)
        self.assertIn('recovery+=(--decision-options)', workflow)
        self.assertIn('--skip-canary "${recovery[@]}"', workflow)
        self.assertEqual(workflow.count(
            'if [ "${AI4IA_DEPLOY_VERIFY_CANARY:-}" = "false" ] && [ "${AI4IA_API_NETWORK_PHASE:-legacy}" = "legacy" ]; then'
        ), 2)
        for name in ("AI4IA_API_PRIVATE_INITIAL_IMAGE", "AI4IA_PRIVATE_WEB_IMAGE"):
            self.assertIn(f"      {name}: ''", workflow)
            self.assertNotIn(f"vars.{name}", workflow)


class PeeredPrivateNetworkTests(unittest.TestCase):
    SOURCE = "a" * 40
    REMOTE = (f"/subscriptions/{SUB}/resourceGroups/rg-gateway/providers/"
              "Microsoft.Network/virtualNetworks/vnet-gateway")

    def setUp(self):
        from unittest.mock import patch

        local = patch.object(MODULE, "APPS_GATEWAY_VNET", VNET)
        remote = patch.object(MODULE, "APPS_GATEWAY_REMOTE_VNET", self.REMOTE)
        local.start()
        remote.start()
        self.addCleanup(local.stop)
        self.addCleanup(remote.stop)

    def cloud(self, peerings=None, prefixes=("10.241.0.0/25",)):
        cloud = Cloud(staged=False)
        for row in cloud.details["ca-web-test"]["properties"]["template"]["containers"][0]["env"]:
            row["value"] = "https://ca-api-private-test.synthetic.azurecontainerapps.io"
        if peerings is None:
            peerings = [{
                "id": VNET + "/virtualNetworkPeerings/ai4ia-production-gateway",
                "remoteVirtualNetwork": {"id": self.REMOTE}, "peeringState": "Connected",
                "peeringSyncLevel": "FullyInSync", "allowVirtualNetworkAccess": True,
                "allowForwardedTraffic": False, "allowGatewayTransit": False,
                "useRemoteGateways": False,
                "remoteAddressSpace": {"addressPrefixes": ["10.250.0.0/22", "192.168.252.0/24"]},
            }]
        cloud.networks.append({"id": VNET, "prefixes": list(prefixes), "peerings": peerings})
        return cloud

    def env(self, operation="private-pair", **overrides):
        values = {**ENV, "AI4IA_API_NETWORK_PHASE": "private", "GITHUB_REF": "refs/heads/main",
                  "GITHUB_EVENT_NAME": "workflow_dispatch", "AI4IA_RELEASE_OPERATION": operation,
                  "AI4IA_RELEASE_PROVISION": "false", "AI4IA_RELEASE_SOURCE_SHA": self.SOURCE,
                  "GITHUB_SHA": self.SOURCE, "AI4IA_API_IMAGE_PRODUCER_ENABLED": "true",
                  "AI4IA_API_WEB_IMAGE_PRODUCER_ENABLED": "true", **overrides}
        return {key: value for key, value in values.items() if value is not None}

    def admit(self, cloud, env, preview=True):
        return MODULE.admission(env, cloud.read, lambda _: True, preview=preview)

    def test_exact_peer_admits_completed_private_network_for_images_and_deployment(self):
        for operation in ("private-image", "private-pair"):
            with self.subTest(operation=operation):
                result = self.admit(self.cloud(), self.env(operation))
                self.assertEqual((result["AI4IA_PRIVATE_MIGRATION_PENDING"],
                                  result["AI4IA_PRIVATE_EXECUTION_BLOCKERS"]), ("false", "[]"))
        self.admit(self.cloud(peerings=[]), self.env(AI4IA_RELEASE_OPERATION="deploy"), preview=False)
        self.admit(self.cloud(), self.env(AI4IA_RELEASE_OPERATION="deploy"), preview=False)

    def test_unknown_or_unqualified_peers_refuse_even_registry_operations(self):
        mutations = [
            lambda peer: peer.update(id=VNET + "/virtualNetworkPeerings/unknown"),
            lambda peer: peer["remoteVirtualNetwork"].update(id=VNET),
            lambda peer: peer["remoteVirtualNetwork"].update(id=self.REMOTE + "-unknown"),
            lambda peer: peer["remoteAddressSpace"].update(addressPrefixes=["10.250.0.0/21"]),
            lambda peer: peer.update(peeringState="Disconnected"),
            lambda peer: peer.update(peeringSyncLevel="RemoteNotInSync"),
            lambda peer: peer.update(allowForwardedTraffic=True),
            lambda peer: peer.update(useRemoteGateways=True),
            lambda peer: peer.update(allowGatewayTransit=True),
            lambda peer: peer.update(allowVirtualNetworkAccess=False),
        ]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                cloud = self.cloud()
                mutate(cloud.networks[0]["peerings"][0])
                with self.assertRaises(ValueError):
                    self.admit(cloud, self.env())

    def multiple(self, cloud, *names, traffic=None):
        for name in names:
            config = cloud.apps[name]["properties"]["configuration"]
            config["activeRevisionsMode"] = "Multiple"
            config["ingress"]["traffic"] = copy.deepcopy(
                traffic if traffic is not None else [{"revisionName": name + "--ready", "weight": 100}])
            cloud.apps[name]["properties"]["latestRevisionName"] = name + "--newer"
        return cloud

    def test_registry_only_producers_accept_pinned_multiple_mode_without_recovery_evidence(self):
        names = ("ca-web-test", "ca-api-private-test")
        for operation in ("private-image", "private-pair"):
            with self.subTest(operation=operation):
                result = self.admit(self.multiple(self.cloud(), *names), self.env(operation))
                self.assertEqual(result["AI4IA_PRIVATE_EXECUTION_BLOCKERS"], "[]")
                self.assertNotIn("AI4IA_PRIVATE_WEB_IMAGE", result)
        # Control: Single-mode recovery evidence is still captured for non-producer admission.
        result = self.admit(self.cloud(), self.env(AI4IA_RELEASE_OPERATION="deploy"), preview=False)
        self.assertIn("AI4IA_PRIVATE_WEB_IMAGE", result)

    def test_deploy_and_recovery_admission_still_refuse_multiple_mode(self):
        for name, message in (("ca-web-test", "Single-mode web image"),
                              ("ca-api-private-test", "Single revision mode")):
            for operation, preview in (("deploy", False), ("deploy", True), ("auto", True),
                                       ("image", True), ("private-image", False)):
                with self.subTest(name=name, operation=operation, preview=preview):
                    cloud = self.multiple(self.cloud(), name)
                    with self.assertRaisesRegex(ValueError, message):
                        self.admit(cloud, self.env(operation), preview=preview)

    def test_registry_only_multiple_mode_must_pin_one_full_weight_revision(self):
        for traffic in ([], [{"revisionName": "ca-web-test--ready", "weight": 50},
                             {"revisionName": "ca-web-test--newer", "weight": 50}],
                        [{"revisionName": "ca-web-test--ready", "weight": 99}],
                        [{"latestRevision": True, "weight": 100}],
                        [{"revisionName": "ca-web-test--ready", "weight": 100, "label": "x"}]):
            with self.subTest(traffic=traffic):
                cloud = self.multiple(self.cloud(), "ca-web-test", traffic=traffic)
                with self.assertRaisesRegex(ValueError, "exactly one named revision"):
                    self.admit(cloud, self.env("private-image"))
        cloud = self.multiple(self.cloud(), "ca-web-test")
        cloud.details["ca-web-test"]["properties"]["healthState"] = "Unhealthy"
        with self.assertRaises(ValueError):
            self.admit(cloud, self.env("private-image"))

    def blob_env(self, operation="preview", **overrides):
        return self.env(operation, **{"AI4IA_PRIVATE_STEP": "blob", "AI4IA_RELEASE_PROVISION": "true", **overrides})

    PINNED = ("ca-web-test", "ca-api-private-test")

    def test_media_blob_reads_only_the_single_pinned_healthy_revision_in_its_own_job(self):
        for operation, preview in (("preview", True), ("deploy", True), ("deploy", False)):
            env = self.blob_env(operation, AI4IA_PRIVATE_STEP="media-blob", GITHUB_JOB="media-blob",
                                GITHUB_RUN_ATTEMPT="1", AI4IA_DEPLOYMENT_ENABLED="false")
            cloud = self.multiple(self.cloud(), *self.PINNED)
            result = self.admit(cloud, env, preview)
            self.assertEqual(result["AI4IA_PRIVATE_MIGRATION_PENDING"], "false")
            self.assertNotIn("AI4IA_PRIVATE_WEB_IMAGE", result)
            revisions = [call[call.index("--revision") + 1] for call in cloud.calls if "--revision" in call]
            self.assertIn("ca-api-private-test--ready", revisions)
            self.assertFalse(any(name.endswith("--newer") for name in revisions))
            for field, value in (("GITHUB_JOB", "deploy"), ("GITHUB_RUN_ATTEMPT", "2"),
                                 ("AI4IA_PRIVATE_STEP", "blob"), ("AI4IA_RELEASE_PROVISION", "false"),
                                 ("AI4IA_DEPLOY_VERIFY_CANARY", "true"), ("AI4IA_DEPLOYMENT_ENABLED", "true")):
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, "own private main release job"):
                    self.admit(self.multiple(self.cloud(), *self.PINNED), {**env, field: value}, preview)
            with self.assertRaisesRegex(ValueError, "approved gateway peering"):
                self.admit(self.multiple(self.cloud(peerings=[]), *self.PINNED), env, preview)
            for name in self.PINNED:
                cloud = self.multiple(self.cloud(), *self.PINNED)
                cloud.apps[name]["properties"]["configuration"]["ingress"]["traffic"][0]["label"] = "staged"
                with self.assertRaisesRegex(ValueError, "exactly one named revision"):
                    self.admit(cloud, env, preview)
                cloud = self.multiple(self.cloud(), *self.PINNED)
                cloud.details[name]["properties"]["healthState"] = "Unhealthy"
                with self.assertRaisesRegex(ValueError, "not healthy"):
                    self.admit(cloud, env, preview)

    def test_media_blob_selection_exports_only_unblocked_observed_state_and_never_runs_azd(self):
        env = self.blob_env(AI4IA_PRIVATE_STEP="media-blob", GITHUB_JOB="media-blob",
                            GITHUB_RUN_ATTEMPT="1", AI4IA_DEPLOYMENT_ENABLED="false")
        state = self.admit(self.multiple(self.cloud(), *self.PINNED), env)
        for arg, operation, change in (
            ("--release-mode", "preview", {}), ("--release-mode", "deploy", {}),
            ("--release-mode", "preview", {"AI4IA_PRIVATE_MIGRATION_PENDING": "true"}),
            ("--release-mode", "preview", {"AI4IA_PRIVATE_EXECUTION_BLOCKERS": '["candidate_not_activated"]'}),
            ("--release-mode", "auto", {}), ("--azd-env", "preview", {}),
        ):
            with self.subTest(arg=arg, operation=operation, change=change), tempfile.TemporaryDirectory() as directory:
                output, export = Path(directory) / "output", Path(directory) / "env"
                dispatch = {**env, "GITHUB_OUTPUT": str(output), "GITHUB_ENV": str(export),
                            "AI4IA_RELEASE_OPERATION": operation}
                if operation == "deploy":
                    dispatch["AI4IA_PRIVATE_PREVIEW_BINDING"] = "1792860000:" + "f" * 64
                with patch.dict(os.environ, dispatch, clear=True), \
                        patch.object(sys, "argv", ["check-api-private-network.py", arg]), \
                        patch.object(MODULE, "admission", return_value={**state, **change}), \
                        patch.object(MODULE.subprocess, "run", side_effect=AssertionError("azd hook reached")), \
                        patch.object(sys, "stderr", io.StringIO()), patch.object(sys, "stdout", io.StringIO()):
                    result = MODULE.main()
                if change or operation == "auto" or arg == "--azd-env":
                    self.assertEqual(result, 1)
                    self.assertFalse(output.exists() or export.exists())
                else:
                    self.assertEqual(result, 0)
                    self.assertIn("operation=" + operation, output.read_text().splitlines())
                    self.assertEqual(dict(line.split("=", 1) for line in export.read_text().splitlines()), state)

    def test_blob_packet_accepts_pinned_multiple_and_single_without_recovery_evidence(self):
        for operation in ("preview", "deploy"):
            # Release selection reads with preview=True; the apply-time re-admission with preview=False.
            for preview in (True, False):
                for names in (self.PINNED, ("ca-web-test",), ("ca-api-private-test",), ()):
                    with self.subTest(operation=operation, preview=preview, names=names):
                        cloud = self.multiple(self.cloud(), *names)
                        result = self.admit(cloud, self.blob_env(operation), preview=preview)
                        self.assertEqual((result["AI4IA_PRIVATE_MIGRATION_PENDING"],
                                          result["AI4IA_PRIVATE_EXECUTION_BLOCKERS"]), ("false", "[]"))
                        self.assertEqual(result["AI4IA_PRIVATE_API_ORIGIN"],
                                         "https://ca-api-private-test.synthetic.azurecontainerapps.io")
                        self.assertFalse([key for key in result
                                          if key.startswith("AI4IA_PRIVATE_") and key.endswith("_IMAGE")])
                        revisions = [call[call.index("--revision") + 1] for call in cloud.calls
                                     if call[:3] == ["containerapp", "revision", "show"]]
                        self.assertTrue(revisions)
                        # The pinned traffic row, never the newer latestRevisionName, is read.
                        self.assertFalse([name for name in revisions if name.endswith("--newer")])

    def test_blob_packet_refuses_unpinned_unhealthy_or_moving_serving_revisions(self):
        for name in self.PINNED:
            for traffic in ([], [{"revisionName": name + "--ready", "weight": 50},
                                 {"revisionName": name + "--newer", "weight": 50}],
                            [{"revisionName": name + "--ready", "weight": 99}],
                            [{"latestRevision": True, "weight": 100}],
                            [{"revisionName": "", "weight": 100}],
                            [{"revisionName": name + "--ready", "weight": 100, "label": "x"}]):
                with self.subTest(name=name, traffic=traffic):
                    cloud = self.multiple(self.cloud(), *self.PINNED)
                    cloud.apps[name]["properties"]["configuration"]["ingress"]["traffic"] = traffic
                    with self.assertRaisesRegex(ValueError, "exactly one named revision"):
                        self.admit(cloud, self.blob_env())
            for field, value in (("healthState", "Unhealthy"), ("active", False),
                                 ("provisioningState", "Provisioning")):
                with self.subTest(name=name, field=field):
                    cloud = self.multiple(self.cloud(), *self.PINNED)
                    cloud.details[name]["properties"][field] = value
                    with self.assertRaisesRegex(ValueError, "not healthy"):
                        self.admit(cloud, self.blob_env())
            with self.subTest(name=name, moved=True):
                cloud = self.multiple(self.cloud(), *self.PINNED)
                original = cloud.read
                seen = []

                def moving(args, *, absent=False, timeout=45, name=name, cloud=cloud, original=original,
                           seen=seen):
                    result = original(args, absent=absent, timeout=timeout)
                    if args[:2] == ["containerapp", "show"] and args[args.index("-n") + 1] == name:
                        seen.append(1)
                        if len(seen) == 1:
                            cloud.apps[name]["properties"]["configuration"]["ingress"]["traffic"] = [
                                {"revisionName": name + "--newer", "weight": 100}]
                    return result
                with self.assertRaisesRegex(ValueError, "changed during"):
                    MODULE.admission(self.blob_env(), moving, lambda _: True, preview=True)

    def test_every_non_blob_operation_still_refuses_multiple_mode(self):
        cases = [
            self.env("deploy", AI4IA_RELEASE_PROVISION="true"),
            self.env("preview", AI4IA_RELEASE_PROVISION="true"),
            self.env("auto"),
            self.blob_env(AI4IA_PRIVATE_STEP="cutover"),
            self.blob_env(AI4IA_PRIVATE_STEP="foundation"),
            self.blob_env(AI4IA_PRIVATE_STEP=None),
            self.blob_env(AI4IA_RELEASE_PROVISION="false"),
            self.blob_env(GITHUB_EVENT_NAME="push"),
            self.blob_env("auto"),
            self.blob_env("image"),
        ]
        for name, message in (("ca-web-test", "Private recovery requires stable Single-mode web image evidence."),
                              ("ca-api-private-test", "Private API must retain Single revision mode.")):
            for index, env in enumerate(cases):
                for preview in (True, False):
                    with self.subTest(name=name, case=index, preview=preview):
                        cloud = self.multiple(self.cloud(), name)
                        with self.assertRaisesRegex(ValueError, message):
                            self.admit(cloud, env, preview=preview)
        self.assertFalse(MODULE.blob_app_read_only({**self.blob_env(), "AI4IA_API_NETWORK_PHASE": "activate"}))
        self.assertTrue(MODULE.blob_app_read_only(self.blob_env("deploy")))

    def test_blob_verify_reads_pinned_apps_only_as_a_provision_false_preview(self):
        verify = self.blob_env(AI4IA_PRIVATE_STEP="blob-verify", AI4IA_RELEASE_PROVISION="false")
        self.assertTrue(MODULE.blob_app_read_only(verify))
        result = self.admit(self.multiple(self.cloud(), *self.PINNED), verify, preview=True)
        self.assertEqual(result["AI4IA_PRIVATE_MIGRATION_PENDING"], "false")
        for update in ({"AI4IA_RELEASE_PROVISION": "true"}, {"AI4IA_RELEASE_OPERATION": "deploy"},
                       {"GITHUB_EVENT_NAME": "push"}, {"AI4IA_API_NETWORK_PHASE": "activate"}):
            with self.subTest(update=update):
                self.assertFalse(MODULE.blob_app_read_only({**verify, **update}))

    def test_peered_registry_operation_still_needs_exact_prefixes_and_completed_state(self):
        with self.assertRaisesRegex(ValueError, "standalone address plan"):
            self.admit(self.cloud(prefixes=("10.241.0.0/24",)), self.env())
        cloud = self.cloud()
        for row in cloud.details["ca-web-test"]["properties"]["template"]["containers"][0]["env"]:
            row["value"] = "https://ca-api-test.synthetic.azurecontainerapps.io"
        with self.assertRaisesRegex(ValueError, "completed, unblocked"):
            self.admit(cloud, self.env())
        cloud = self.cloud()
        cloud.apps["ca-api-private-test"] = None
        for row in cloud.details["ca-web-test"]["properties"]["template"]["containers"][0]["env"]:
            row["value"] = "https://ca-api-test.synthetic.azurecontainerapps.io"
        with self.assertRaisesRegex(ValueError, "registry-only image operation"):
            self.admit(cloud, self.env(AI4IA_API_NETWORK_PHASE="candidate"))

    def test_malformed_peering_inventory_refuses(self):
        good = {"id": VNET + "/virtualNetworkPeerings/to-gateway", "remoteVirtualNetwork": {"id": self.REMOTE}}
        for peerings in (None, "x", [None], [{}], [{**good, "id": "other/virtualNetworkPeerings/x"}],
                         [{**good, "remoteVirtualNetwork": {"id": VNET}}], [{**good, "remoteVirtualNetwork": None}],
                         [good] * 9):
            with self.subTest(peerings=peerings):
                cloud = self.cloud()
                cloud.networks[0]["peerings"] = peerings
                with self.assertRaisesRegex(ValueError, "peering inventory is invalid"):
                    self.admit(cloud, self.env())


class LegacyRevisionInventoryTests(unittest.TestCase):
    path = f"/subscriptions/{SUB}/resourceGroups/rg-ai4ia-test/providers/Microsoft.App/containerApps/ca-api-test/revisions"

    def link(self, cursor, **overrides):
        query = {"api-version": MODULE.REVISION_API_VERSION, "pageSize": "20", "skipToken": cursor, **overrides}
        return "https://management.azure.com" + self.path + "?" + urlencode(query)

    def collect(self, pages, **kwargs):
        calls = []
        def read(args, **options):
            calls.append(args)
            self.assertGreater(options["timeout"], 0)
            self.assertLessEqual(options["timeout"], 45)
            if args[0] != "rest":
                return []
            self.assertEqual(args[args.index("--query") + 1], MODULE.REVISION_QUERY_FIELDS)
            parsed = urlsplit(args[args.index("--url") + 1])
            self.assertEqual(parsed.path, self.path)
            query = parse_qs(parsed.query)
            self.assertEqual(query["api-version"], [MODULE.REVISION_API_VERSION])
            self.assertEqual(query["pageSize"], ["20"])
            index = int(query.get("skipToken", ["0"])[0])
            return copy.deepcopy(pages[index])
        result = MODULE.legacy_revision_inventory(SUB, "rg-ai4ia-test", "ca-api-test", read, **kwargs)
        return result, calls

    def test_complete_201_rows_no_inactive_detail_sweep_and_exact_drain(self):
        rows = [revision(index) for index in range(201)]
        rows[-1]["active"] = True
        rows[-1]["replicas"] = 1
        pages = [{"rows": rows[offset:offset + 20], **(
            {"nextLink": self.link(str(offset // 20 + 1))} if offset + 20 < len(rows) else {}
        )} for offset in range(0, len(rows), 20)]
        result, calls = self.collect(pages, expected_active="ca-api-test--r200")
        self.assertEqual((result["proof"]["pageCount"], result["proof"]["rowCount"]), (11, 201))
        self.assertEqual(result["proof"]["replicaReadCount"], 1)
        self.assertEqual(len(calls), 12)
        before = result["proof"]["digest"]
        rows[-1].update(active=False, replicas=0)
        result, calls = self.collect(pages, require_drained=True)
        self.assertEqual(len(calls), 11)
        self.assertNotEqual(result["proof"]["digest"], before)
        self.assertEqual(result["proof"]["activeRevisions"], [])
        self.assertEqual(result["proof"]["replicaReadCount"], 0)

    def test_actual_projection_cannot_drop_unknown_rows(self):
        good = {"name": "ca-api-test--r0", "properties": {
            "active": False, "replicas": 0, "runningState": "Stopped", "provisioningState": "Provisioned",
        }}
        projected = jmespath.search(MODULE.REVISION_QUERY_FIELDS, {"value": [good]})
        self.collect([projected], require_drained=True)
        for bad in (None, {}, [good], {"name": "ca-api-test--r1", "properties": {"active": False}}):
            projected = jmespath.search(MODULE.REVISION_QUERY_FIELDS, {"value": [good, bad]})
            with self.subTest(bad=bad), self.assertRaises(MODULE.AdmissionError):
                self.collect([projected], require_drained=True)
        with patch.object(MODULE.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"{}", b"")) as run:
            MODULE.cli(["rest", "--method", "get"], timeout=1.25)
            self.assertEqual(run.call_args.kwargs["timeout"], 1.25)

    def test_continuation_rejects_scope_query_and_cursor_tampering(self):
        good = self.link("opaque+/=")
        self.assertEqual(MODULE.revision_continuation(good, self.path), "opaque+/=")
        bad = [
            good.replace("https:", "http:"), good.replace("management.azure.com", "other.test"),
            good.replace("/ca-api-test/", "/ca-api-other/"), good.replace("2024-10-02-preview", "2025-01-01"),
            good + "&extra=1", good + "&skipToken=again", good + "#fragment",
            good.replace("pageSize=20", "pageSize=21"), self.link(""), self.link("\n"),
            good.replace("skipToken=", "$skiptoken="), good.replace("skipToken=", "skip%54oken="),
            good.replace("management.azure.com", "management.azure.com:443"),
        ]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(MODULE.AdmissionError):
                MODULE.revision_continuation(value, self.path)
        for value in ("", False, {}, []):
            with self.subTest(value=value), self.assertRaises(MODULE.AdmissionError):
                self.collect([{"rows": [revision(0)], "nextLink": value}])

    def test_duplicates_repeated_cursor_and_all_caps_refuse(self):
        cases = [
            [{"rows": [revision(0), revision(0)]}],
            [{"rows": [revision(0)], "nextLink": self.link("1")},
             {"rows": [revision(1)], "nextLink": self.link("1")}],
            [{"rows": [revision(index)], "nextLink": self.link(str(index + 1))} for index in range(32)],
            [{"rows": [revision(index) for index in range(640)]}],
            [{"rows": [revision(0)], "nextLink": self.link("1")}, {"rows": [revision(0)]}],
        ]
        for pages in cases:
            with self.subTest(pages=len(pages)), self.assertRaises(MODULE.AdmissionError):
                self.collect(pages)
        self.collect([{"rows": [revision(index) for index in range(639)]}], require_drained=True)
        self.collect([{"rows": [revision(index)], **(
            {"nextLink": self.link(str(index + 1))} if index < 30 else {}
        )} for index in range(31)], require_drained=True)
        times = iter((0, 0, 120, 120))
        with self.assertRaisesRegex(MODULE.AdmissionError, "time cap"):
            self.collect([{"rows": [revision(0)]}], clock=lambda: next(times))
        times = iter((0, 0, 119, 120))
        with self.assertRaisesRegex(MODULE.AdmissionError, "time cap"):
            self.collect([{"rows": [revision(0)]}], clock=lambda: next(times))
        times = iter((0, 0, 119, 119))
        self.collect([{"rows": [revision(0)]}], clock=lambda: next(times))
        self.collect([{"rows": [revision(0)]}], require_drained=True)
        self.collect([{"rows": [revision(0)], "nextLink": None}], require_drained=True)

    def test_unknown_nonzero_and_multiple_active_rows_refuse(self):
        for value in (None, False, True, 0.0, "0", 1, -1):
            with self.subTest(value=value), self.assertRaises(MODULE.AdmissionError):
                self.collect([{"rows": [revision(0, replicas=value)]}], require_drained=True)
        with self.assertRaisesRegex(MODULE.AdmissionError, "approved drain"):
            self.collect([{"rows": [revision(0, active=True), revision(1, active=True)]}])
        with self.assertRaisesRegex(MODULE.AdmissionError, "approved drain"):
            self.collect([{"rows": [revision(0, active=True)]}], expected_active="ca-api-test--different")
        with self.assertRaisesRegex(MODULE.AdmissionError, "checks exceed"):
            self.collect([{"rows": [revision(index, replicas=None) for index in range(5)]}])
        with self.assertRaisesRegex(MODULE.AdmissionError, "inactive before activation"):
            self.collect([{"rows": [revision(0, active=True)]}], require_drained=True)


class NonbillableOptionsTests(unittest.TestCase):
    def test_real_postdeploy_canary_branch_requires_auth_and_never_calls_a_model(self):
        args = VERIFIER.build_parser().parse_args([
            "verify", "--state", "unused.json", "--skip-canary", "--decision-options",
        ])
        model_id = "Synthetic-Decision"
        synthetic = {"catalog": [{"name": model_id, "category": "decision"}]}
        payload = {"models": [{"id": model_id, "displayName": "Decision", "residencies": ["US"]}]}
        with patch.dict(os.environ, {**ENV, args.token_env: "synthetic-token"}), \
             patch.object(VERIFIER, "emit"), \
             patch.object(VERIFIER, "run_canary", side_effect=AssertionError("No model/session work allowed")), \
             patch.object(VERIFIER, "load_model_catalog", return_value=synthetic), \
             patch.object(VERIFIER, "http_request") as http:
            http.return_value = VERIFIER.HttpOutcome(status=200, body=json.dumps(payload).encode())
            self.assertEqual(VERIFIER._canary_failures(args, "https://candidate.test"), [])
            self.assertEqual(http.call_args.args, ("GET", "https://candidate.test/api/decisions/options"))
            self.assertEqual(http.call_args.kwargs["headers"], {"Authorization": "Bearer synthetic-token"})
            self.assertEqual(http.call_args.kwargs["body_limit"], 8192)
            for status, document in ((503, payload), (403, payload), (401, payload), (200, {"models": []}),
                                     (200, {"models": [{"id": "unknown"}]}), (200, {"notModels": []})):
                with self.subTest(status=status, document=document):
                    http.return_value = VERIFIER.HttpOutcome(status=status, body=json.dumps(document).encode())
                    self.assertTrue(VERIFIER._canary_failures(args, "https://candidate.test"))
            http.reset_mock()
            os.environ[args.token_env] = ""
            self.assertTrue(VERIFIER._canary_failures(args, "https://candidate.test"))
            http.assert_not_called()
            args.skip_canary = False
            self.assertTrue(VERIFIER._canary_failures(args, "https://candidate.test"))
            http.assert_not_called()
            args.skip_canary = True
            os.environ[args.token_env] = "synthetic-token"
            os.environ["AI4IA_API_NETWORK_PHASE"] = "legacy"
            self.assertTrue(VERIFIER._canary_failures(args, "https://candidate.test"))
            http.assert_not_called()

    def test_postdeploy_options_accept_authenticated_empty_list_only_for_empty_catalog_set(self):
        args = VERIFIER.build_parser().parse_args([
            "verify", "--state", "unused.json", "--skip-canary", "--decision-options",
        ])
        catalog = json.loads((ROOT / "infra/models.json").read_text())
        self.assertFalse([row for row in catalog["catalog"] if row["category"] == "decision"])
        with patch.dict(os.environ, {**ENV, args.token_env: "synthetic-token"}), \
             patch.object(VERIFIER, "emit"), \
             patch.object(VERIFIER, "run_canary", side_effect=AssertionError("No model/session work allowed")), \
             patch.object(VERIFIER, "http_request") as http:
            http.return_value = VERIFIER.HttpOutcome(status=200, body=b'{"models": []}')
            self.assertEqual(VERIFIER._canary_failures(args, "https://candidate.test"), [])
            stale = {"models": [{"id": "Microsoft-Decision-1", "displayName": "D", "residencies": ["US"]}]}
            for status, document in ((401, {"models": []}), (403, {"models": []}), (200, stale),
                                     (200, {"notModels": []})):
                with self.subTest(status=status, document=document):
                    http.return_value = VERIFIER.HttpOutcome(status=status, body=json.dumps(document).encode())
                    self.assertTrue(VERIFIER._canary_failures(args, "https://candidate.test"))


class ReleaseModeOutputTests(unittest.TestCase):
    """deploy.yml's app-only output check consumes these exact release-mode outputs."""

    def run_release_mode(self, values):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "github_output"
            env = {key: value for key, value in os.environ.items() if key not in ("GITHUB_ENV", "GITHUB_OUTPUT")}
            env["GITHUB_OUTPUT"] = str(output)
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(sys, "argv", ["check-api-private-network.py", "--release-mode"]), \
                    patch.object(MODULE, "admission", return_value=values) as admission, \
                    patch.object(MODULE, "deployment_operation", return_value="ordinary") as operation:
                self.assertEqual(MODULE.main(), 0)
            admission.assert_called_once()
            self.assertTrue(admission.call_args.kwargs["preview"])
            return operation, output.read_text(encoding="utf-8").splitlines()

    def test_release_mode_reports_the_validated_api_target_and_blockers(self):
        operation, lines = self.run_release_mode({
            "AZURE_API_APP_NAME": "ca-api-private-test", "AI4IA_PRIVATE_MIGRATION_PENDING": "false",
            "AI4IA_PRIVATE_EXECUTION_BLOCKERS": "[]"})
        self.assertEqual(lines, ["operation=ordinary", "migration_pending=false",
                                 "api_app_name=ca-api-private-test", "execution_blockers=[]"])
        self.assertEqual(operation.call_args.kwargs, {"pending": False, "blocked": False})
        _, lines = self.run_release_mode({
            "AZURE_API_APP_NAME": "ca-api-private-test", "AI4IA_PRIVATE_MIGRATION_PENDING": "true",
            "AI4IA_PRIVATE_EXECUTION_BLOCKERS": '["candidate_not_activated"]'})
        self.assertEqual(lines[2:], ["api_app_name=ca-api-private-test",
                                     'execution_blockers=["candidate_not_activated"]'])


if __name__ == "__main__":
    unittest.main()
