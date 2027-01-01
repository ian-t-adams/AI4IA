"""Drive the web release through the real transport, admission and OCI policy, offline."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from functools import partial
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from scripts.tests._loader import load_script
from scripts.tests.test_image_provenance import COMMIT, ENVIRONMENT, spdx, verified

SCRIPTS = Path(__file__).resolve().parents[1]
with patch("sys.path", [str(SCRIPTS), *sys.path]):
    web = load_script("web_release", SCRIPTS / "web_release.py")

P = web.PROVENANCE
ARM = web.transport
CURRENT = web.APP + "--c2-aaaaaaa-01234567"
NEW = web.APP + "--web-" + COMMIT[:7] + "-456"
OLDER = web.APP + "--web-aaaaaaa-123"
DOMAIN = "web.example.test"
ZONE = ".synthetic.azurecontainerapps.io"
IMAGES = {service: f"synthetic.azurecr.io/ai4ia/{service}-{web.ENVIRONMENT}@sha256:{digit * 64}"
          for service, digit in (("web", "a"), ("api", "b"))}
ORIGINAL = IMAGES["web"].replace("a" * 64, "d" * 64)
RECEIPT = {
    "schemaVersion": 1, "operation": "private-api-web-images", "repository": ARM.REPOSITORY,
    "sourceCommit": COMMIT, "runId": ENVIRONMENT["GITHUB_RUN_ID"], "runAttempt": "1",
    "images": IMAGES, "sbomCanonicalSha256": {
        service: hashlib.sha256(P.encode(spdx(image))).hexdigest() for service, image in IMAGES.items()
    },
}
ENV = {
    **ENVIRONMENT, "GITHUB_RUN_ID": "456", "GITHUB_EVENT_NAME": "workflow_dispatch",
    "AI4IA_RELEASE_OPERATION": "web-rollout", "AI4IA_RELEASE_SOURCE_SHA": COMMIT,
    "AI4IA_RELEASE_PROVISION": "false", "AI4IA_WEB_RELEASE_ENABLED": "true",
    "AI4IA_API_NETWORK_PHASE": "private", "AZURE_CLIENT_ID": ARM.CLIENT,
    "AZURE_SUBSCRIPTION_ID": ARM.SUBSCRIPTION, "AZURE_TENANT_ID": ARM.TENANT,
    "AZURE_ENV_NAME": web.ENVIRONMENT, "AI4IA_WEB_CUSTOM_DOMAIN": DOMAIN,
}


class Cloud:
    def __init__(self):
        template = {
            "revisionSuffix": CURRENT.split("--")[1],
            "containers": [{
                "name": "web", "image": ORIGINAL,
                "env": [
                    {"name": "API_BASE_URL", "value": "https://" + ARM.APPS["api"].split("/")[-1] + ZONE},
                    {"name": "KEEP", "value": "private-env"},
                    {"name": "PASSWORD", "secretRef": "private-secret-ref"},
                ],
                "resources": {"cpu": 0.5, "memory": "1Gi", "ephemeralStorage": "2Gi"},
                "probes": [], "volumeMounts": [{"volumeName": "assets", "mountPath": "/assets"}],
            }],
            "volumes": [{"name": "assets", "storageType": "EmptyDir"}],
            "scale": {"minReplicas": 1, "maxReplicas": 3},
        }
        self.ingress = {
            "external": True, "fqdn": web.APP + ZONE,
            "customDomains": [{"name": DOMAIN, "bindingType": "SniEnabled", "certificateId": "private-cert"}],
            "traffic": [{"revisionName": CURRENT, "weight": 100}],
        }
        self.props = {
            "latestRevisionName": CURRENT, "latestReadyRevisionName": CURRENT,
            "provisioningState": "Succeeded",
            "managedEnvironmentId": web.ENVIRONMENT_ID, "environmentId": web.ENVIRONMENT_ID,
            "configuration": {"activeRevisionsMode": "Multiple", "ingress": self.ingress, "secrets": None},
            "template": template,
        }
        self.app = {"id": web.APP_ID, "name": web.APP, "type": "Microsoft.App/containerApps",
                    "identity": {"type": "UserAssigned", "userAssignedIdentities": {
                        web.IDENTITY_ID: {"clientId": "synthetic", "principalId": "synthetic-principal"},
                    }}, "properties": self.props}
        self.rows = {}
        self.page_size = 20
        self.pages = []
        self.add(CURRENT, template)
        template["containers"][0]["env"][2]["value"] = ""
        self.writes, self.probes, self.proofs = [], [], []
        self.status = {}
        self.on_write = self.on_probe = self.on_proof = lambda: None
        self.on_read = lambda: None
        self.missing = None
        self.etag = None

    def after_write(self, count, callback):
        if len(self.writes) == count:
            callback(self)

    def history(self, count):
        for index in range(count):
            self.add(f"{web.APP}--c2-bbbbbbb-{index:08d}", self.props["template"], active=False)

    def add(self, name, template, *, active=True):
        revision = deepcopy(template)
        revision.pop("revisionSuffix", None)
        revision["containers"][0]["env"][2].pop("value", None)
        revision["scale"].update(cooldownPeriod=300, pollingInterval=30)
        self.rows[name] = {
            "name": name, "id": web.APP_ID + "/revisions/" + name,
            "type": "Microsoft.App/containerApps/revisions",
            "properties": {"active": active, "healthState": "Healthy", "provisioningState": "Provisioned",
                           "trafficWeight": 100 if name == self.ingress["traffic"][0]["revisionName"] else 0,
                           "runningState": "Running", "replicas": 1, "fqdn": name + ZONE, "template": revision},
        }

    def gh(self, command, **kwargs):
        if command == ["gh", "api", f"repos/{ARM.REPOSITORY}/git/ref/heads/main"]:
            return json.dumps({"object": {"sha": COMMIT}}).encode()
        if command == ["gh", "--version"]:
            return f"gh version {P.GH_VERSION} (test)\n".encode()
        assert command[1:3] == ["attestation", "verify"] and "--bundle-from-oci" in command
        image = command[3].removeprefix("oci://")
        service = next(k for k, v in IMAGES.items() if v == image)
        kind = next(k for k, v in P.PREDICATES.items() if v in command)
        self.proofs.append((service, kind))
        self.on_proof()
        proof = verified(image, kind, spdx(image))
        proof[0]["verificationResult"]["signature"]["certificate"]["buildTrigger"] = "workflow_dispatch"
        return json.dumps([] if (service, kind) == self.missing else proof).encode()

    def http(self, method, url, **kwargs):
        uri = urlsplit(url)
        if uri.hostname != ARM.ARM_HOST:
            assert method == "GET" and uri.path == "/" and not kwargs.get("headers")
            assert kwargs["hosts"] == {uri.hostname} and uri.scheme == "https"
            self.probes.append(uri.hostname)
            self.on_probe()
            return self.status.get(uri.hostname, 200), {}, b"private-body"
        assert kwargs["hosts"] == {ARM.ARM_HOST}
        assert uri.path.startswith(web.APP_ID)
        path = uri.path[len(web.APP_ID):]
        query = parse_qs(uri.query)
        assert query.pop("api-version") == [web.shared.API]
        if query:
            assert path == "/revisions" and method == "GET"
            assert set(query) == {"pageSize", "skipToken"} and query["pageSize"] == [str(self.page_size)]
        if method == "GET":
            self.on_read()
            if not path:
                data = self.app
            elif path == "/revisions":
                start = int(query["skipToken"][0].removeprefix("cursor-")) if query else 0
                end = start + self.page_size
                data = {"value": list(self.rows.values())[start:end]}
                self.pages.append((start, len(data["value"])))
                if end < len(self.rows):
                    data["nextLink"] = ARM.Arm.url(web.APP_ID + path, web.shared.API,
                                                   pageSize=str(self.page_size), skipToken=f"cursor-{end}")
            else:
                data = self.rows[path.removeprefix("/revisions/")]
            return 200, {"etag": self.etag}, json.dumps(data).encode()
        # The exclusive decision must already exist, even if the acknowledgement is lost.
        self.dispatch_count += 1
        step = json.loads((self.output / f"dispatch-{self.dispatch_count}.json").read_bytes())["dispatches"][-1]
        if method == "PATCH":
            assert not path and kwargs["headers"].get("If-Match") == self.etag
            body = json.loads(kwargs["body"])
            assert web.digest(body) == step["payloadSha256"]
            self.writes.append(body)
            if "template" in body["properties"]:
                template = deepcopy(body["properties"]["template"])
                template["containers"][0]["resources"]["ephemeralStorage"] = "2Gi"
                name = web.APP + "--" + template["revisionSuffix"]
                self.add(name, template)
                template["containers"][0]["env"][2]["value"] = ""
                template["scale"].pop("cooldownPeriod")
                template["scale"].pop("pollingInterval")
                self.props.update(template=template, latestRevisionName=name, latestReadyRevisionName=name)
            else:
                self.ingress["traffic"] = body["properties"]["configuration"]["ingress"]["traffic"]
                for name, row in self.rows.items():
                    row["properties"]["trafficWeight"] = 100 if name == self.ingress["traffic"][0]["revisionName"] else 0
        else:
            name = step["revision"]
            assert method == "POST" and path == f"/revisions/{name}/deactivate" and kwargs["body"] is None
            self.writes.append(name)
            self.rows[name]["properties"]["active"] = False
        self.on_write()
        return 202, {}, b""


def dispatch_event(path: Path, operation: str, *, binding="", profile="", event=None) -> str:
    """Write the runner's workflow_dispatch payload: the only source of a typed preview binding."""
    path.write_text(json.dumps(event if event is not None else {"inputs": {
        "operation": operation, "media_profile": profile, "preview_binding": binding}}), encoding="utf-8")
    return str(path)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_count = 0

    def release(self, cloud, operation="web-rollout", receipt=None, *, output=None, binding="", event=None,
                **overrides):
        self.run_count += 1
        cloud.dispatch_count = 0
        cloud.output = output or self.root / str(self.run_count)
        if receipt is None and operation in ("web-preview", "web-rollout"):
            receipt = RECEIPT
        azure = web.WebAzure.__new__(web.WebAzure)
        azure.token = "offline"
        env = {**ENV, "AI4IA_RELEASE_OPERATION": operation, **overrides}
        env.setdefault("GITHUB_EVENT_PATH", dispatch_event(
            self.root / f"event-{self.run_count}.json", operation, binding=binding,
            profile=env.get("MEDIA_PROFILE", ""), event=event))
        with (patch.object(ARM, "http_request", side_effect=cloud.http),
              patch.object(P.shutil, "which", return_value="gh"),
              patch.object(P, "run_bounded", side_effect=cloud.gh),
              patch("time.sleep", return_value=None),
              patch.object(web.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as login):
            result = web.execute(env, azure, receipt, cloud.output)
            if operation in ("web-preview", "web-rollout"):
                self.assertEqual(login.call_args.args[0],
                                 ["az", "acr", "login", "--subscription", ARM.SUBSCRIPTION, "--name", "synthetic"])
            else:
                login.assert_not_called()
        self.assertEqual(result, json.loads((cloud.output / "execution.json").read_bytes()))
        for path in cloud.output.glob("*.json"):
            contents = path.read_text()
            for private in ("private-env", "private-cert", "private-secret-ref", "private-body", DOMAIN):
                self.assertNotIn(private, contents)
        return result

    def printed(self, cloud, operation, binding="", **overrides):
        """Run the real entry point: its console text and the retained execution.json."""
        self.run_count += 1
        cloud.dispatch_count = 0
        cloud.output = output = self.root / f"printed-{self.run_count}"
        environ = {**ENV, "AI4IA_RELEASE_OPERATION": operation, **overrides}
        environ["GITHUB_EVENT_PATH"] = dispatch_event(
            self.root / f"event-{self.run_count}.json", operation, binding=binding,
            profile=environ.get("MEDIA_PROFILE", ""))
        if operation in ("web-preview", "web-rollout"):
            environ["PAIR_IMAGE_RECEIPT"] = json.dumps(RECEIPT)
        azure = web.WebAzure.__new__(web.WebAzure)
        azure.token = "offline"
        console = io.StringIO()
        with (patch.dict(web.os.environ, environ),
              patch.object(web.sys, "argv", ["web_release.py", "--output", str(output)]),
              patch.object(web, "WebAzure", return_value=azure),
              patch.object(ARM, "http_request", side_effect=cloud.http),
              patch.object(P.shutil, "which", return_value="gh"),
              patch.object(P, "run_bounded", side_effect=cloud.gh),
              patch("time.sleep", return_value=None),
              patch.object(web.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)),
              redirect_stdout(console)):
            self.assertEqual(web.main(), 0)
        return console.getvalue(), json.loads((output / "execution.json").read_bytes())

    def test_console_output_withholds_only_the_media_preview_binding(self):
        cloud = Cloud()
        args = {"MEDIA_PROFILE": "avatar-web-v1", "AI4IA_DEPLOYMENT_ENABLED": "false",
                "MEDIA_EXTRA_RELEASE_INPUTS": "false"}
        console, kept = self.printed(cloud, "web-preview", **args)
        binding = kept["media"]["previewBinding"]
        self.assertRegex(binding, r"\A[0-9]{10}:[a-f0-9]{64}\Z")
        self.assertNotIn(binding, console)
        redacted = web.shared.CONSOLE_REDACTED
        self.assertEqual(json.loads(console), {**kept, "media": {**kept["media"], "previewBinding": redacted}})
        # The artifact's binding is still the one the rollout must name.
        console, kept = self.printed(cloud, "web-rollout", binding=binding, **args)
        self.assertEqual(kept["media"]["previewBinding"], binding)
        self.assertNotIn(binding, console)
        self.assertEqual(json.loads(console)["media"]["previewBinding"], redacted)
        # Control: output without a media receipt is printed exactly as retained.
        console, kept = self.printed(Cloud(), "web-preview")
        self.assertNotIn("media", kept)
        self.assertEqual(console, json.dumps(kept, sort_keys=True) + "\n")

    def test_the_typed_binding_is_read_only_from_this_exact_dispatch_event(self):
        cloud = Cloud()
        args = {"MEDIA_PROFILE": "avatar-web-v1", "AI4IA_DEPLOYMENT_ENABLED": "false",
                "MEDIA_EXTRA_RELEASE_INPUTS": "false"}
        with self.assertRaisesRegex(web.Refused, "^media-binding$"):
            self.release(cloud, "web-preview", binding="1792860000:" + "f" * 64, **args)
        binding = self.release(cloud, "web-preview", **args)["media"]["previewBinding"]
        exact = {"operation": "web-rollout", "media_profile": "avatar-web-v1", "preview_binding": binding}
        for reason, change in (
            ("media-binding", {}),
            ("dispatch-binding-in-environment", {"binding": binding, "MEDIA_BINDING": binding}),
            ("web-release-admission", {"binding": binding, "GITHUB_EVENT_NAME": "push"}),
            ("web-avatar-admission", {"binding": binding, "AI4IA_DEPLOYMENT_ENABLED": "true"}),
            ("dispatch-event", {"GITHUB_EVENT_PATH": ""}),
            ("dispatch-event", {"GITHUB_EVENT_PATH": str(self.root / "absent.json")}),
            *(("dispatch-event", {"event": event}) for event in (
                {"inputs": None}, {"inputs": {**exact, "operation": "web-preview"}},
                {"inputs": {**exact, "media_profile": "avatar-text-v1"}},
                {"inputs": {**exact, "preview_binding": 1792860000}},
            )),
        ):
            with self.subTest(reason=reason, change=change), self.assertRaisesRegex(web.Refused, f"^{reason}$"):
                self.release(cloud, **{**args, **change})
        self.assertEqual(cloud.writes, [])
        for operation, extra in (("web-retire", {}), ("web-rollback", {"AI4IA_WEB_ROLLBACK_REVISION": CURRENT})):
            with self.assertRaisesRegex(web.Refused, "^web-avatar-profile-required$"):
                self.release(Cloud(), operation, binding=binding, **extra)
        # Control: the identical binding in the exact dispatch event applies.
        applied = self.release(cloud, event={"inputs": exact}, **args)
        self.assertEqual(applied["media"]["previewBinding"], binding)
        self.assertEqual(len(cloud.writes), 2)

    def test_preview_and_rollout_verify_both_exact_subjects_and_copy_the_serving_template(self):
        cloud = Cloud()
        before = deepcopy(cloud.rows[CURRENT]["properties"]["template"])
        preview = self.release(cloud, "web-preview")
        self.assertEqual((cloud.writes, cloud.probes, preview["dispatches"]), ([], [], []))
        cloud.etag = '"app-v1"'
        result = self.release(cloud)
        self.assertEqual(cloud.proofs, [(s, p) for s in ("web", "api") for p in P.PREDICATES] * 2)
        self.assertEqual((result["previousRevision"], result["revision"]), (CURRENT, NEW))
        self.assertEqual(cloud.probes, [NEW + ZONE, DOMAIN])
        self.assertEqual((result["revisionStatus"], result["publicStatus"]), (200, 200))
        before["containers"][0]["image"] = IMAGES["web"]
        before["revisionSuffix"] = NEW.split("--")[1]
        del before["containers"][0]["resources"]["ephemeralStorage"]
        self.assertEqual(cloud.writes, [
            {"properties": {"template": before}},
            {"properties": {"configuration": {"ingress": {"traffic": [{"revisionName": NEW, "weight": 100}]}}}},
        ])
        self.assertTrue(cloud.rows[CURRENT]["properties"]["active"])
        self.assertEqual([s["kind"] for s in result["dispatches"]], ["template", "traffic"])

    def test_only_bound_avatar_web_profile_projects_the_existing_api_and_can_rollback(self):
        cloud = Cloud()
        args = {"MEDIA_PROFILE": "avatar-web-v1", "AI4IA_DEPLOYMENT_ENABLED": "false",
                "MEDIA_EXTRA_RELEASE_INPUTS": "false"}
        baseline = cloud.props["template"]["containers"][0]["env"]
        preview = self.release(cloud, "web-preview", **args)
        self.assertEqual(cloud.writes, [])
        for wrong in ("", "0" * 64):
            with self.assertRaises(web.Refused):
                self.release(cloud, binding=wrong, **args)
        self.assertEqual(cloud.writes, [])
        bound = preview["media"]["previewBinding"]
        self.release(cloud, binding=bound, **args)
        additions = cloud.writes[0]["properties"]["template"]["containers"][0]["env"][len(baseline):]
        self.assertEqual(additions, [{"name": "AVATAR_LIVE_API_PUBLIC_URL", "value": baseline[0]["value"]}])
        self.assertNotIn(baseline[0]["value"], json.dumps(preview))
        with self.assertRaises(web.Refused):
            self.release(cloud, "web-retire")
        self.release(cloud, "web-rollback", AI4IA_WEB_ROLLBACK_REVISION=CURRENT)
        with self.assertRaises(web.Refused):
            self.release(cloud, "web-rollback", AI4IA_WEB_ROLLBACK_REVISION=NEW)
        self.release(cloud, "web-retire")
        self.release(cloud, GITHUB_RUN_ID="457")
        self.assertNotIn("AVATAR_LIVE_API_PUBLIC_URL", web.shared.env_rows(cloud.props["template"]))

    def test_avatar_web_gate_never_hides_other_env_drift(self):
        cloud = Cloud()
        args = {"MEDIA_PROFILE": "avatar-web-v1", "AI4IA_DEPLOYMENT_ENABLED": "false",
                "MEDIA_EXTRA_RELEASE_INPUTS": "false"}
        for overrides in ({"MEDIA_EXTRA_RELEASE_INPUTS": "true"}, {"AI4IA_DEPLOYMENT_ENABLED": "true"},
                          {"MEDIA_PROFILE": "avatar-use-v1"}):
            with self.assertRaises(web.Refused):
                self.release(cloud, "web-preview", **{**args, **overrides})
        binding = self.release(cloud, "web-preview", **args)["media"]["previewBinding"]
        for template in (cloud.props["template"], cloud.rows[CURRENT]["properties"]["template"]):
            template["containers"][0]["env"][1]["value"] = "changed"
        with self.assertRaises(web.Refused):
            self.release(cloud, binding=binding, **args)
        self.assertEqual(cloud.writes, [])
        for template in (cloud.props["template"], cloud.rows[CURRENT]["properties"]["template"]):
            template["containers"][0]["env"].append({
                "name": "AVATAR_LIVE_API_PUBLIC_URL", "value": "https://some-other.azurecontainerapps.io",
            })
        with self.assertRaises(web.Refused):
            self.release(cloud, "web-preview")

    def test_rollout_and_rollback_read_all_eleven_pages_before_and_after_creation(self):
        cloud = Cloud()
        cloud.history(200)
        full = [(offset, 20) for offset in range(0, 200, 20)]
        self.release(cloud, "web-preview")
        self.assertEqual(cloud.pages, (full + [(200, 1)]) * 2)
        cloud.pages.clear()
        self.release(cloud)
        self.assertEqual(cloud.pages, (full + [(200, 1)]) * 2 + (full + [(200, 2)]) * 3)
        self.assertEqual(len(cloud.rows), 202)
        self.release(cloud, "web-rollback", AI4IA_WEB_ROLLBACK_REVISION=CURRENT)
        self.assertEqual(self.release(cloud, "web-retire")["retired"], [NEW])
        self.assertEqual(len(cloud.rows), 202)

    def test_late_active_or_existing_candidate_blocks_the_first_write(self):
        for name, active, refusal in ((OLDER, True, "web-retire-first"),
                                      (NEW, False, "web-revision-exists-no-replay")):
            cloud = Cloud()
            cloud.history(199)
            cloud.add(name, cloud.props["template"], active=active)
            with self.subTest(name=name), self.assertRaisesRegex(web.Refused, refusal):
                self.release(cloud)
            self.assertEqual(cloud.pages[-1], (200, 1))
            self.assertEqual(cloud.writes, [])

    def test_web_history_requires_terminal_coverage_and_room_for_candidate_readback(self):
        cloud = Cloud()
        cloud.history(253)
        self.release(cloud)
        self.assertEqual(len(cloud.rows), 255)
        self.assertEqual(self.release(cloud, "web-retire")["retired"], [CURRENT])
        cloud.writes.clear()
        with self.assertRaisesRegex(web.Refused, "web-revision-inventory-full"):
            self.release(cloud, GITHUB_RUN_ID="789")
        cloud.add(OLDER, cloud.props["template"], active=False)
        with self.assertRaisesRegex(web.Refused, "revision-inventory-incomplete"):
            self.release(cloud, "web-retire")
        self.assertEqual(cloud.pages[-1], (240, 16))
        self.assertEqual(cloud.writes, [])
        cloud = Cloud()
        cloud.page_size = 12
        cloud.history(200)
        with self.assertRaisesRegex(web.Refused, "revision-inventory-incomplete"):
            self.release(cloud)
        self.assertEqual(len(cloud.pages), 16)
        self.assertEqual(cloud.writes, [])

    def test_wrong_producer_or_either_missing_signature_or_inventory_blocks_dispatch(self):
        for update in ({"sourceCommit": "f" * 40}, {"schemaVersion": True}, {"runAttempt": "2"},
                       {"operation": "private-api-image"}, {"runId": ENV["GITHUB_RUN_ID"]},
                       {"images": {"web": IMAGES["web"]}}, {"images": {**IMAGES, "web": "mutable:tag"}},
                       {"images": {k: v.replace("synthetic", "elsewhere") for k, v in IMAGES.items()}}):
            cloud = Cloud()
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.release(cloud, receipt={**RECEIPT, **update})
            self.assertEqual(cloud.writes, [])
        for service in ("web", "api"):
            for kind in P.PREDICATES:
                cloud = Cloud()
                cloud.missing = (service, kind)
                with self.subTest(missing=cloud.missing), self.assertRaisesRegex(P.ProvenanceError, "proof inventory"):
                    self.release(cloud)
                self.assertEqual(cloud.writes, [])
            cloud = Cloud()
            receipt = deepcopy(RECEIPT)
            receipt["sbomCanonicalSha256"][service] = "e" * 64
            with self.assertRaisesRegex(P.ProvenanceError, "reviewed producer inventory"):
                self.release(cloud, receipt=receipt)
            self.assertEqual(cloud.writes, [])

    def test_refuses_cross_scope_and_existing_revision_even_if_inactive(self):
        for key, value in (("AI4IA_WEB_RELEASE_ENABLED", ""), ("GITHUB_RUN_ATTEMPT", "2"),
                           ("GITHUB_EVENT_NAME", "push"), ("GITHUB_REF", "refs/heads/other"),
                           ("AZURE_CLIENT_ID", "other"), ("AZURE_SUBSCRIPTION_ID", "other"),
                           ("AI4IA_API_NETWORK_PHASE", "candidate"), ("AI4IA_RELEASE_PROVISION", "true"),
                           ("AI4IA_RELEASE_SOURCE_SHA", "f" * 40), ("AI4IA_WEB_CUSTOM_DOMAIN", "other.test")):
            cloud = Cloud()
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.release(cloud, **{key: value})
            self.assertEqual(cloud.writes, [])
        for mutate in (
            lambda c: c.add(NEW, c.props["template"], active=False),
            lambda c: c.add(OLDER, c.props["template"]),
            lambda c: c.app.update(id=ARM.APPS["api"]),
            lambda c: c.rows[CURRENT].update(id=ARM.APPS["api"] + "/revisions/" + CURRENT),
            lambda c: c.props["configuration"].update(activeRevisionsMode="Single"),
            lambda c: c.props.update(provisioningState="InProgress"),
            lambda c: c.ingress["traffic"][0].update(label="alias"),
            lambda c: c.ingress["traffic"][0].update(latestRevision=True),
            lambda c: c.ingress["traffic"][0].update(weight=100.0),
            lambda c: c.rows[CURRENT]["properties"].update(active=None),
            lambda c: c.rows[CURRENT]["properties"].update(healthState="Unhealthy"),
            lambda c: c.props["template"]["containers"][0].update(probes=None),
        ):
            cloud = Cloud()
            mutate(cloud)
            with self.subTest(mutate=mutate), self.assertRaises(web.Refused):
                self.release(cloud)
            self.assertEqual(cloud.writes, [])

    def test_before_and_after_each_write_rejects_drift_without_replay(self):
        for phase, count in (("proof", 0), ("template", 1), ("probe", 1), ("traffic", 2)):
            for mutation in (
                lambda c: c.props["configuration"].update(secrets=[]),
                lambda c: c.ingress["customDomains"][0].update(certificateId="changed"),
                lambda c: c.props["template"]["containers"][0]["env"][2].update(secretRef="changed"),
                lambda c: c.props["template"]["containers"][0].update(probes=None),
                lambda c: c.props["template"]["scale"].update(minReplicas=True),
                lambda c: c.props["template"].update(volumes=[]),
                lambda c: c.props["template"]["containers"][0]["resources"].update(ephemeralStorage="9Gi"),
            ):
                cloud = Cloud()
                if phase == "proof":
                    cloud.on_proof = partial(mutation, cloud)
                elif phase == "probe":
                    cloud.on_probe = partial(mutation, cloud)
                else:
                    cloud.on_write = partial(cloud.after_write, count, mutation)
                with self.subTest(phase=phase, mutation=mutation), self.assertRaises(web.Refused):
                    self.release(cloud)
                self.assertEqual(len(cloud.writes), count)
                self.assertFalse((cloud.output / "execution.json").exists())

    def test_pins_managed_environment_and_only_the_expected_web_identity_even_for_rollback(self):
        for mutate in (
            lambda c: c.props.update(environmentId="wrong"),
            lambda c: c.props.update(managedEnvironmentId="wrong"),
            lambda c: c.app["identity"].update(type="SystemAssigned, UserAssigned"),
            lambda c: c.app["identity"].update(userAssignedIdentities={"unknown": {}}),
            lambda c: c.app["identity"]["userAssignedIdentities"].update(extra={}),
        ):
            for operation in ("web-rollout", "web-rollback"):
                cloud = Cloud()
                extras = {}
                if operation == "web-rollback":
                    cloud.add(OLDER, cloud.props["template"])
                    extras["AI4IA_WEB_ROLLBACK_REVISION"] = OLDER
                mutate(cloud)
                with self.subTest(operation=operation, mutate=mutate), self.assertRaises(web.Refused):
                    self.release(cloud, operation, **extras)
                self.assertEqual(cloud.writes, [])

    def test_probe_activity_can_change_replica_count_but_not_lose_readiness(self):
        def change_activity(c, replicas):
            c.rows[NEW]["properties"].update(
                lastActiveTime="later", replicas=replicas, runningState="RunningAtMaxScale",
            )

        for count in (2, 0):
            cloud = Cloud()
            cloud.on_probe = partial(change_activity, cloud, count)
            if count:
                self.release(cloud)
                self.assertEqual(len(cloud.writes), 2)
            else:
                with self.assertRaises(web.Refused):
                    self.release(cloud)
                self.assertEqual(len(cloud.writes), 1)

    def test_bad_candidate_never_switches_and_failed_public_check_never_auto_reverts(self):
        for host, count in ((NEW + ZONE, 1), (DOMAIN, 2)):
            cloud = Cloud()
            cloud.status[host] = 302
            with self.assertRaisesRegex(web.Refused, "web-health"):
                self.release(cloud)
            self.assertEqual(len(cloud.writes), count)
            self.assertFalse((cloud.output / "execution.json").exists())
        for mutate in (lambda c: c.rows[NEW]["properties"].update(fqdn="other.test"),
                       lambda c: c.rows[NEW]["properties"].update(replicas=0),
                       lambda c: c.rows[NEW]["properties"].update(trafficWeight=100),
                       lambda c: c.rows[NEW]["properties"]["template"]["containers"][0].update(image=ORIGINAL),
                       lambda c: c.rows[NEW]["properties"].update(provisioningState="Failed"),
                       lambda c: c.props.update(latestReadyRevisionName=CURRENT),
                       lambda c: c.ingress["traffic"][0].update(revisionName=NEW)):
            cloud = Cloud()
            cloud.on_write = partial(mutate, cloud)
            with self.subTest(mutate=mutate), self.assertRaises(web.Refused):
                self.release(cloud)
            self.assertEqual(len(cloud.writes), 1)

    def test_waits_for_settled_app_and_deactivation_without_repeating_writes(self):
        cloud = Cloud()
        delays = []

        def on_write():
            if len(cloud.writes) == 1:
                cloud.props.update(latestReadyRevisionName=CURRENT)
            if len(cloud.writes) == 3:
                cloud.rows[CURRENT]["properties"]["active"] = True
            else:
                cloud.props.update(provisioningState="InProgress")
            delays.extend([False, False, True])

        def on_read():
            if delays and delays.pop(0):
                cloud.props.update(provisioningState="Succeeded", latestReadyRevisionName=NEW)
                if len(cloud.writes) == 3:
                    cloud.rows[CURRENT]["properties"]["active"] = False

        cloud.on_write, cloud.on_read = on_write, on_read
        self.release(cloud)
        self.assertEqual(delays, [])
        self.assertEqual(self.release(cloud, "web-retire")["retired"], [CURRENT])
        self.assertEqual(len(cloud.writes), 3)
        self.assertEqual(delays, [])

    def test_uncertain_write_keeps_exclusive_receipt_and_stops(self):
        def lose_ack(_):
            raise TimeoutError()

        for count in (1, 2):
            cloud = Cloud()
            cloud.on_write = partial(cloud.after_write, count, lose_ack)
            with self.assertRaises(TimeoutError):
                self.release(cloud)
            self.assertEqual(len(cloud.writes), count)
            self.assertEqual(len(list(cloud.output.glob("dispatch-*.json"))), count)
            self.assertFalse((cloud.output / "execution.json").exists())
            pristine = Cloud()
            with self.assertRaises(FileExistsError):
                self.release(pristine, output=cloud.output)
            self.assertEqual(pristine.writes, [])

    def test_rollback_requires_exact_unique_target_then_retire_can_release_again(self):
        cloud = Cloud()
        self.release(cloud)
        cloud.writes.clear()
        with self.assertRaises(web.Refused):
            self.release(cloud, "web-rollback", AI4IA_WEB_ROLLBACK_REVISION=NEW)
        cloud.add(OLDER, cloud.props["template"])
        with self.assertRaises(web.Refused):
            self.release(cloud, "web-rollback", AI4IA_WEB_ROLLBACK_REVISION=CURRENT)
        del cloud.rows[OLDER]
        cloud.rows[CURRENT]["properties"]["healthState"] = "Unhealthy"
        with self.assertRaises(web.Refused):
            self.release(cloud, "web-rollback", AI4IA_WEB_ROLLBACK_REVISION=CURRENT)
        cloud.rows[CURRENT]["properties"]["healthState"] = "Healthy"
        self.assertEqual(cloud.writes, [])
        self.release(cloud, "web-rollback", AI4IA_WEB_ROLLBACK_REVISION=CURRENT)
        self.assertEqual(cloud.writes, [{"properties": {"configuration": {"ingress": {
            "traffic": [{"revisionName": CURRENT, "weight": 100}],
        }}}}])
        self.assertTrue(cloud.rows[NEW]["properties"]["active"])
        self.assertEqual(cloud.probes[-2:], [CURRENT + ZONE, DOMAIN])
        self.assertEqual(self.release(cloud, "web-retire")["retired"], [NEW])
        self.assertEqual(cloud.writes[-1], NEW)
        self.assertTrue(cloud.rows[CURRENT]["properties"]["active"])
        self.release(cloud, GITHUB_RUN_ID="789")
        self.assertEqual(self.release(cloud, "web-retire")["retired"], [CURRENT])

    def test_retire_rechecks_each_target_and_rejects_unrelated_names(self):
        cloud = Cloud()
        cloud.add(web.APP + "--manual", cloud.props["template"])
        with self.assertRaises(web.Refused):
            self.release(cloud, "web-retire")
        self.assertEqual(cloud.writes, [])
        for drift in (True, False):
            cloud = Cloud()
            cloud.add(OLDER, cloud.props["template"])
            cloud.add(NEW, cloud.props["template"])
            if drift:
                cloud.on_write = partial(cloud.ingress["traffic"][0].update, revisionName=OLDER)
                with self.assertRaises(web.Refused):
                    self.release(cloud, "web-retire")
                self.assertEqual(cloud.writes, [NEW])
            else:
                self.release(cloud, "web-retire")
                self.assertEqual(cloud.writes, [NEW, OLDER])
            self.assertTrue(cloud.rows[CURRENT]["properties"]["active"])

    def test_transport_never_follows_api_scope_or_accepts_other_writes(self):
        azure = web.WebAzure.__new__(web.WebAzure)
        azure.token = "offline"
        link = ARM.Arm.url(web.APP_ID + "/revisions", web.shared.API, skipToken="opaque")
        with patch.object(ARM, "http_request", return_value=(200, {}, b'{"value":[]}')) as http:
            azure.get(link)
            self.assertEqual(http.call_args.args, ("GET", link))
            http.reset_mock()
            for path in (link.replace(web.APP_ID, ARM.APPS["api"]), ARM.APPS["api"],
                         web.shared.NETWORK.APPS_GATEWAY_VNET + "/virtualNetworkPeerings",
                         web.APP_ID + "/listSecrets", web.APP_ID + "/revisions/../../other"):
                with self.assertRaises(web.Refused):
                    azure.get(path)
            with self.assertRaises(web.Refused):
                azure.patch({"properties": {"configuration": {"secrets": []}}}, None)
            with self.assertRaises(web.Refused):
                azure.deactivate(CURRENT, CURRENT)
            with self.assertRaises(web.Refused):
                azure.deactivate(web.APP + "--manual", CURRENT)
            http.assert_not_called()
