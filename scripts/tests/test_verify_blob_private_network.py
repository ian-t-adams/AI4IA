"""Offline controls for the post-apply Document Blob packet idempotency check."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts.tests._loader import load_script

ROOT = Path(__file__).resolve().parents[2]
with patch("sys.path", [str(ROOT / "scripts"), *sys.path]):
    VERIFY = load_script("blob_verify", ROOT / "scripts/verify-blob-private-network.py", register=True)

SUB = "00000000-0000-0000-0000-000000000001"
GROUP = "rg-ai4ia-test"
PREFIX = f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/"
VNET = PREFIX + "Microsoft.Network/virtualNetworks/vnet-ai4ia-test-api-private"
ZONE = PREFIX + "Microsoft.Network/privateDnsZones/privatelink.blob.core.windows.net"
LINK = ZONE + "/virtualNetworkLinks/ai4ia-test-api-private"
ENDPOINT = PREFIX + "Microsoft.Network/privateEndpoints/pe-ai4ia-test-api-private-blob"
ZONE_GROUP = ENDPOINT + "/privateDnsZoneGroups/default"
STORAGE = PREFIX + "Microsoft.Storage/storageAccounts/stsynthetic"
BOUND = {"subscription": SUB, "resourceGroup": GROUP, "workload": "ai4ia", "environment": "test",
         "location": "eastus2", "source": "a" * 40, "template": "b" * 64, "parameters": "c" * 64}
PARAMS = {"documentStorageAccountId": {"value": STORAGE}}


def snapshot(rid: str, kind: str, location: str | None, properties: dict | None) -> dict:
    body: dict = {"id": rid, "type": kind, "resourceGroup": GROUP}
    if location:
        body["location"] = location
    if properties is not None:
        body["properties"] = properties
    return body


def applied() -> dict:
    """Shape of the real read-only what-if of the applied packet (2026-12-12)."""
    link_after = {"registrationEnabled": False, "virtualNetwork": {"id": VNET, "resourceGroup": GROUP}}
    endpoint_after = {
        "privateLinkServiceConnections": [{"name": "document-blob", "properties": {
            "groupIds": ["blob"], "privateLinkServiceId": STORAGE}}],
        "subnet": {"id": VNET + "/subnets/cosmos", "resourceGroup": GROUP},
    }
    group_after = {"privateDnsZoneConfigs": [{"name": "document-blob", "properties": {"privateDnsZoneId": ZONE}}]}
    return {"status": "Succeeded", "error": None, "changes": [
        {"resourceId": PREFIX + "Microsoft.App/containerApps/ca-web-test", "changeType": "Ignore", "delta": None},
        {"resourceId": ZONE, "changeType": "NoChange", "delta": [],
         "after": snapshot(ZONE, "Microsoft.Network/privateDnsZones", "global", None)},
        {"resourceId": LINK, "changeType": "Modify",
         "after": snapshot(LINK, "Microsoft.Network/privateDnsZones/virtualNetworkLinks", "global", link_after),
         "delta": [{"path": "properties.resolutionPolicy", "propertyChangeType": "Delete",
                    "before": "Default", "after": None, "children": None}]},
        {"resourceId": ENDPOINT, "changeType": "Modify",
         "after": snapshot(ENDPOINT, "Microsoft.Network/privateEndpoints", "eastus2", endpoint_after),
         "delta": [{"path": "properties.isIPv6EnabledPrivateEndpoint", "propertyChangeType": "Delete",
                    "before": False, "after": None, "children": None}]},
        {"resourceId": ZONE_GROUP, "changeType": "Modify",
         "after": snapshot(ZONE_GROUP, "Microsoft.Network/privateEndpoints/privateDnsZoneGroups", None, group_after),
         "delta": [{"path": "properties.privateDnsZoneConfigs", "propertyChangeType": "Array",
                    "before": None, "after": None, "children": [{
                        "path": "0", "propertyChangeType": "Modify", "before": None, "after": None, "children": [
                            {"path": "etag", "propertyChangeType": "Delete", "before": 'W/"x"', "after": None,
                             "children": None},
                            {"path": "id", "propertyChangeType": "Delete",
                             "before": ZONE_GROUP + "/privateDnsZoneConfigs/document-blob", "after": None,
                             "children": None},
                            {"path": "properties.provisioningState", "propertyChangeType": "Delete",
                             "before": "Succeeded", "after": None, "children": None},
                            {"path": "type", "propertyChangeType": "Delete", "after": None, "children": None,
                             "before": "Microsoft.Network/privateEndpoints/privateDnsZoneGroups/privateDnsZoneConfigs"},
                        ]}]}]},
    ]}


def row(raw: dict, rid: str) -> dict:
    return next(item for item in raw["changes"] if item["resourceId"] == rid)


class VerdictTests(unittest.TestCase):
    def assert_fails(self, raw, category):
        result = VERIFY.verdict(raw, BOUND, PARAMS)
        self.assertEqual((result["status"], result["category"]), ("fail", category), result["reason"])
        return result

    def test_real_applied_shape_passes_with_only_allowlisted_paths(self):
        result = VERIFY.verdict(applied(), BOUND, PARAMS)
        self.assertEqual((result["status"], result["category"]), ("pass", "pass"), result["reason"])
        self.assertEqual([(r["resource"], r["changeType"]) for r in result["resources"]], [
            ("privateDnsZone", "NoChange"), ("virtualNetworkLink", "Modify"),
            ("privateEndpoint", "Modify"), ("privateDnsZoneGroup", "Modify")])
        self.assertEqual(result["ignoredOutsidePacket"], 1)
        self.assertFalse(result["executionAuthorized"])
        self.assertIsNone(result["binding"])
        # Content-free: no subscription, group, storage account or provider values.
        text = json.dumps(result)
        for secret in (SUB, GROUP, "stsynthetic", 'W/\\"x\\"', "Default"):
            self.assertNotIn(secret, text)

    def test_all_nochange_passes(self):
        raw = applied()
        for rid in (LINK, ENDPOINT, ZONE_GROUP):
            row(raw, rid).update(changeType="NoChange", delta=[])
        self.assertEqual(VERIFY.verdict(raw, BOUND, PARAMS)["status"], "pass")

    def test_create_or_delete_of_a_packet_resource_is_drift(self):
        for kind in ("Create", "Delete"):
            with self.subTest(kind=kind):
                raw = applied()
                row(raw, ENDPOINT)["changeType"] = kind
                self.assert_fails(raw, "drift")

    def test_unknown_modify_or_changed_live_default_is_drift(self):
        cases = [
            lambda r: row(r, LINK)["delta"].append(
                {"path": "properties.registrationEnabled", "propertyChangeType": "Modify",
                 "before": True, "after": False, "children": None}),
            lambda r: row(r, LINK)["delta"][0].update(before="NxDomainRedirect"),
            lambda r: row(r, ENDPOINT)["delta"][0].update(before=True),
            lambda r: row(r, ENDPOINT)["delta"][0].update(before=0),
            lambda r: row(r, ENDPOINT)["delta"][0].update(propertyChangeType="Modify", after=True),
            lambda r: row(r, ZONE_GROUP)["delta"][0]["children"][0]["children"].append(
                {"path": "properties.privateDnsZoneId", "propertyChangeType": "Modify",
                 "before": "x", "after": "y", "children": None}),
            lambda r: row(r, ZONE_GROUP)["delta"][0]["children"].append(
                {"path": "1", "propertyChangeType": "Delete", "before": {}, "after": None, "children": None}),
            lambda r: row(r, ZONE)["after"].update(properties={"foo": 1}),
            lambda r: row(r, ENDPOINT)["after"]["properties"]["subnet"].update(id=VNET + "/subnets/api"),
            lambda r: row(r, ZONE).update(changeType="Modify", delta=[]),
            lambda r: r["changes"].append({"resourceId": PREFIX + "Microsoft.Network/virtualNetworks/x",
                                           "changeType": "Modify"}),
        ]
        for index, mutate in enumerate(cases):
            with self.subTest(case=index):
                raw = applied()
                mutate(raw)
                result = self.assert_fails(raw, "drift")
                self.assertNotIn("NxDomainRedirect", json.dumps(result))

    def test_missing_ignored_or_unevaluable_packet_resource_is_incomplete(self):
        cases = [
            lambda r: r["changes"].remove(row(r, ZONE_GROUP)),
            lambda r: row(r, ZONE).update(changeType="Ignore"),
            lambda r: row(r, LINK).update(changeType="Deploy"),
            lambda r: row(r, LINK).update(changeType="Unsupported", unsupportedReason="x"),
            lambda r: row(r, LINK).update(changeType="Surprise"),
            lambda r: r.update(status="Failed"),
            lambda r: r.update(diagnostics=[{"code": "x"}]),
            lambda r: r.update(changes=[]),
        ]
        for index, mutate in enumerate(cases):
            with self.subTest(case=index):
                raw = applied()
                mutate(raw)
                self.assert_fails(raw, "incomplete")
        self.assert_fails("not-json-object", "incomplete")

    def test_arm_authorization_error_is_permission(self):
        for error in ({"code": "AuthorizationFailed", "message": "no"},
                      {"code": "DeploymentFailed", "details": [{"code": "LinkedAuthorizationFailed"}]}):
            with self.subTest(error=error["code"]):
                raw = applied()
                raw.update(status="Failed", error=error)
                self.assert_fails(raw, "permission")

    def test_cli_permission_denial_is_distinguished_from_other_failures(self):
        self.assertEqual(VERIFY.classify_stderr(b"ERROR: (AuthorizationFailed) The client 'x' does not have"), "permission")
        self.assertEqual(VERIFY.classify_stderr(b"ERROR: (LinkedAuthorizationFailed) nope"), "permission")
        self.assertEqual(VERIFY.classify_stderr(b"ERROR: (InvalidTemplate) bad"), "incomplete")
        denied = subprocess.CompletedProcess([], 1, b"", b"ERROR: (AuthorizationFailed) denied")
        with patch.object(VERIFY.subprocess, "run", return_value=denied):
            with self.assertRaises(VERIFY.VerifyError) as caught:
                VERIFY.read(["network", "vnet", "list"])
        self.assertEqual(caught.exception.category, "permission")


class EntryPointTests(unittest.TestCase):
    ENV = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
           "AI4IA_PRIVATE_STEP": "blob-verify", "AI4IA_RELEASE_OPERATION": "preview",
           "AI4IA_RELEASE_PROVISION": "false", "AI4IA_API_NETWORK_PHASE": "private"}

    def run_main(self, env, **patches):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary.md"
            full = {**self.ENV, **env, "RUNNER_TEMP": tmp, "GITHUB_STEP_SUMMARY": str(summary)}
            with patch.dict(os.environ, full, clear=True):
                code = VERIFY.main()
            report = json.loads((Path(tmp) / "ai4ia-blob-verify" / "report.json").read_text())
            return code, report, summary.read_text()

    def test_only_the_admitted_dispatch_reaches_azure(self):
        for update in ({"GITHUB_EVENT_NAME": "push"}, {"AI4IA_PRIVATE_STEP": "blob"},
                       {"AI4IA_RELEASE_OPERATION": "deploy"}, {"AI4IA_RELEASE_PROVISION": "true"},
                       {"GITHUB_REF": "refs/heads/release"}, {"AI4IA_PRIVATE_PREVIEW_BINDING": "1:abc"}):
            with self.subTest(update=update):
                with patch.object(VERIFY.ADMISSION, "admission") as admission:
                    code, report, _ = self.run_main(update)
                admission.assert_not_called()
                self.assertEqual((code, report["category"]), (1, "incomplete"))

    def test_pass_and_failure_write_report_and_exit_code_without_applying(self):
        values = {"AI4IA_PRIVATE_MIGRATION_PENDING": "false"}
        commands: list[list[str]] = []

        def fake_run(command, **_kwargs):
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, json.dumps(applied()).encode(), b"")

        with patch.object(VERIFY.ADMISSION, "admission", return_value=values), \
                patch.object(VERIFY.PREVIEW, "blob_compiled_context",
                             return_value=({"resources": []}, PARAMS, BOUND, None, PARAMS)), \
                patch.object(VERIFY.subprocess, "run", side_effect=fake_run):
            code, report, summary = self.run_main({})
        self.assertEqual((code, report["status"]), (0, "pass"))
        self.assertIn("privateDnsZoneGroup", summary)
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0][:4], ["az", "deployment", "group", "what-if"])
        self.assertFalse(any(word in commands[0] for word in ("create", "--confirm-with-what-if")))

        denied = subprocess.CompletedProcess([], 1, b"", b"ERROR: (AuthorizationFailed) denied")
        with patch.object(VERIFY.ADMISSION, "admission", return_value=values), \
                patch.object(VERIFY.PREVIEW, "blob_compiled_context",
                             return_value=({"resources": []}, PARAMS, BOUND, None, PARAMS)), \
                patch.object(VERIFY.subprocess, "run", return_value=denied):
            code, report, _ = self.run_main({})
        self.assertEqual((code, report["category"]), (1, "permission"))

        with patch.object(VERIFY.ADMISSION, "admission",
                          return_value={"AI4IA_PRIVATE_MIGRATION_PENDING": "true"}):
            code, report, _ = self.run_main({})
        self.assertEqual((code, report["category"]), (1, "incomplete"))


if __name__ == "__main__":
    unittest.main()
