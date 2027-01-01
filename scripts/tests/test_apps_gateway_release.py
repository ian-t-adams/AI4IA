"""Drive the actual single-send release path with offline ARM state."""
from __future__ import annotations

import contextlib
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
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
SERVING = MODULE.APP + "--gwon-a0034ff-47739120631"
OLDER = MODULE.APP + "--gwon-1234567-47700000000"
NEW = MODULE.APP + "--gwon-aaaaaaa-456"
ENV = {
    "GITHUB_REPOSITORY": "ian-t-adams/AI4IA", "GITHUB_REF": "refs/heads/main",
    "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "456",
    "AZURE_SUBSCRIPTION_ID": MODULE.SUBSCRIPTION, "AZURE_ENV_NAME": "slurmfactory",
    "AI4IA_API_NETWORK_PHASE": "private", "AI4IA_APPS_GATEWAY_STAGE_ENABLED": "true",
    "AI4IA_APPS_GATEWAY_ENABLED": "true", "AI4IA_APPS_RELEASE_ACTION": "rollout",
}
KEPT_ENV = [
    {"name": "AI4IA_PRIVATE_RECOVERY_CANDIDATE", "value": "false"},
    {"name": "AI4IA_PRIVATE_COSMOS_REQUIRED", "value": "true"},
    {"name": "AI4IA_APPS_GATEWAY_ENABLED", "value": "true"},
    {"name": "AI4IA_PHOTO_AVATAR_MAX_LIVE_MINUTES", "value": "10"},
    {"name": "AI4IA_VOICE_PROVIDER_ALLOWLIST", "value": "azure_openai,speech_voice_live"},
    {"name": "AI4IA_OFFICIAL_MCP_GATEWAY_URL", "value": "https://synthetic.azure-api.net/mcp"},
    {"name": "AI4IA_OFFICIAL_MCP_SUBSCRIPTION_KEY", "secretRef": "official-mcp-subscription-key"},
    {"name": "AI4IA_WEBIQ_API_KEY", "secretRef": "webiq-api-key"},
]
LEGACY_ROWS = [
    {"name": "AI4IA_MODEL_GATEWAY_URL", "value": "https://synthetic-proxy.internal"},
    {"name": "AI4IA_MODEL_GATEWAY_API_KEY", "secretRef": "model-gateway-api-key"},
    {"name": "AI4IA_REALTIME_GATEWAY_API_KEY", "secretRef": "realtime-gateway-api-key"},
    {"name": "AI4IA_REALTIME_GA_GATEWAY_API_KEY", "secretRef": "realtime-ga-gateway-api-key"},
    {"name": "AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY", "secretRef": "speech-voice-live-gateway-api-key"},
    {"name": "AI4IA_CODE_INTERPRETER_API_KEY", "secretRef": "code-interpreter-api-key"},
    {"name": "AI4IA_REALTIME_ENABLED", "value": "false"},
    {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "value": "false"},
]


def template(suffix, image="d"):
    return {
        "revisionSuffix": suffix,
        "containers": [{
            "name": "api", "image": "synthetic.azurecr.io/ai4ia/api-slurmfactory@sha256:" + image * 64,
            "resources": {"cpu": 1, "memory": "2Gi", "ephemeralStorage": "4Gi"},
            "probes": [{"type": "Liveness", "httpGet": {"path": "/health/live", "port": 8080}}],
            "env": deepcopy(KEPT_ENV[:3] + LEGACY_ROWS[:4] + KEPT_ENV[3:] + LEGACY_ROWS[4:]),
        }],
        "scale": {"minReplicas": 1, "maxReplicas": 3},
    }


def nextlink(page=1):
    return "https://management.azure.com" + MODULE.APP_ID + f"/revisions?api-version={MODULE.API}&$skiptoken={page}"


class Cloud:
    def __init__(self, *, older=False, page_size=None):
        self.page_size = page_size
        serving = template(SERVING[len(MODULE.APP) + 2:])
        self.app = {
            "id": MODULE.APP_ID, "location": "eastus2", "tags": {"owner": "synthetic"},
            "identity": {"type": "UserAssigned", "userAssignedIdentities": {
                MODULE.IDENTITY_ID: {"clientId": "39f0bdd7-4df0-4862-858c-fd96208d87cc"},
            }},
            "properties": {
                "environmentId": MODULE.ENVIRONMENT_ID,
                "configuration": {
                    "activeRevisionsMode": "Multiple",
                    "secrets": [{"name": "model-gateway-api-key",
                                 "keyVaultUrl": "https://synthetic.vault.azure.net/secrets/key"}],
                    "ingress": {
                        "fqdn": MODULE.APP + ".synthetic.azurecontainerapps.io",
                        "external": True, "targetPort": 8080,
                        "traffic": [{"revisionName": SERVING, "weight": 100}],
                    },
                },
                "template": serving,
            },
        }
        self.revisions = {SERVING: self.revision(SERVING, serving)}
        if older:
            self.revisions[OLDER] = self.revision(OLDER, template(OLDER[len(MODULE.APP) + 2:], "e"))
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
        self.etag_version = 0

    def etag(self):
        return f'"{self.etag_version}"'

    @staticmethod
    def revision(name, value, *, active=True):
        return {
            "name": name, "properties": {
                "active": active, "healthState": "Healthy", "provisioningState": "Provisioned",
                "fqdn": name + ".synthetic.azurecontainerapps.io", "template": deepcopy(value),
            },
        }

    def traffic(self):
        return self.app["properties"]["configuration"]["ingress"]["traffic"]

    def get(self, path):
        if path == MODULE.APP_ID:
            if self.pending_traffic is not None:
                self.traffic_lag -= 1
                if self.traffic_lag <= 0:
                    self.app["properties"]["configuration"]["ingress"]["traffic"] = self.pending_traffic
                    self.pending_traffic = None
            result = self.app
        elif path == MODULE.APP_ID + "/revisions" or path.startswith(
            "https://management.azure.com" + MODULE.APP_ID + "/revisions?"
        ):
            rows = list(self.revisions.values())
            start = 0 if path == MODULE.APP_ID + "/revisions" else int(
                dict(MODULE.parse_qsl(MODULE.urlsplit(path).query))["$skiptoken"],
            )
            end = start + self.page_size if self.page_size else len(rows)
            result = {"value": rows[start:end]}
            if end < len(rows):
                result["nextLink"] = nextlink(end)
        elif path == MODULE.NETWORK.APPS_GATEWAY_VNET + "/virtualNetworkPeerings":
            result = {"value": [{
                "id": self.peer["id"],
                "properties": {key: value for key, value in self.peer.items() if key != "id"},
            }]}
        else:
            result = self.revisions[path.rsplit("/", 1)[-1]]
        return deepcopy(result), self.etag()

    def patch(self, body, etag):
        if etag != self.etag():
            raise MODULE.Refused("etag-precondition")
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
        self.etag_version += 1

    def deactivate(self, name, serving):
        serving_names = {serving} if isinstance(serving, str) else serving
        if name in serving_names:
            raise AssertionError("serving revision deactivated")
        self.writes.append({"deactivate": name})
        self.revisions[name]["properties"]["active"] = False
        self.etag_version += 1


HEALTH = {"/health/live": 200, "/health/ready": 200}


def dispatch_event(directory, action="rollout", *, dry_run=False, binding="", profile="", event=None) -> str:
    """Write the runner's workflow_dispatch payload: the only source of a typed preview binding."""
    operation = "apps-preview" if dry_run and action == "rollout" else "apps-" + action
    path = Path(directory) / "event.json"
    path.write_text(json.dumps(event if event is not None else {"inputs": {
        "operation": operation, "media_profile": profile, "preview_binding": binding}}), encoding="utf-8")
    return str(path)


class Base(unittest.TestCase):
    def run(self, result=None):
        with mock.patch.object(MODULE.time, "sleep"):
            return super().run(result)

    def release(self, cloud, action="rollout", *, dry_run=False, receipt=RECEIPT, binding="", event=None, **env):
        with tempfile.TemporaryDirectory() as directory:
            env = {**ENV, "AI4IA_APPS_RELEASE_ACTION": action, **env}
            env.setdefault("GITHUB_EVENT_PATH", dispatch_event(
                directory, action, dry_run=dry_run, binding=binding, profile=env.get("MEDIA_PROFILE", ""), event=event))
            return MODULE.execute(
                env, cloud,
                receipt if action in ("rollout", "stage") else None,
                Path(directory) / "execution.json", dry_run=dry_run,
                verifier=lambda value, _: {"receipt": value}, health_read=lambda _: HEALTH,
            )

    def printed(self, cloud, action="rollout", *, dry_run=False, binding="", **env):
        """Run the real entry point: its console text and the retained execution.json."""
        real = MODULE.execute

        def offline(*args, **kwargs):
            return real(*args, **kwargs, verifier=lambda value, _: {"receipt": value}, health_read=lambda _: HEALTH)

        with tempfile.TemporaryDirectory() as directory:
            output, producer = Path(directory) / "execution.json", Path(directory) / "producer.json"
            producer.write_text(json.dumps(RECEIPT), encoding="utf-8")
            argv = ["apps_gateway_release.py", "--output", str(output)]
            argv += ["--receipt", str(producer)] if action in ("rollout", "stage") else []
            argv += ["--dry-run"] if dry_run else []
            console = io.StringIO()
            event = dispatch_event(directory, action, dry_run=dry_run, binding=binding,
                                   profile=env.get("MEDIA_PROFILE", ""))
            environ = {**ENV, "AI4IA_APPS_RELEASE_ACTION": action, "GITHUB_EVENT_PATH": event, **env}
            with (mock.patch.dict(MODULE.os.environ, environ),
                  mock.patch.object(MODULE.sys, "argv", argv),
                  mock.patch.object(MODULE, "Azure", return_value=cloud),
                  mock.patch.object(MODULE, "execute", side_effect=offline),
                  mock.patch.object(MODULE.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)),
                  contextlib.redirect_stdout(console)):
                self.assertEqual(MODULE.main(), 0)
            return console.getvalue(), json.loads(output.read_bytes())


class InventoryTests(unittest.TestCase):
    def inventory(self, pages):
        azure = mock.Mock()
        azure.get.side_effect = [(page, None) for page in pages]
        return MODULE.inventory(azure), azure

    def test_single_and_multiple_pages_have_the_same_complete_inventory(self):
        cloud = Cloud(older=True)
        rows = list(cloud.revisions.values())
        single, _ = self.inventory([{"value": rows}])
        multiple, azure = self.inventory([
            {"value": rows[:1], "nextLink": nextlink()},
            {"value": rows[1:], "nextLink": None},
        ])
        self.assertEqual(single, rows)
        self.assertEqual(multiple, rows)
        self.assertEqual(azure.get.call_args_list, [
            mock.call(MODULE.APP_ID + "/revisions"), mock.call(nextlink()),
        ])

    def test_identical_duplicate_is_deduplicated_but_conflicting_content_refuses(self):
        row = Cloud().revisions[SERVING]
        duplicate = deepcopy(row)
        for conflict in (False, True):
            with self.subTest(conflict=conflict):
                duplicate["properties"]["active"] = not conflict
                pages = [{"value": [row], "nextLink": nextlink()}, {"value": [duplicate]}]
                if conflict:
                    with self.assertRaisesRegex(MODULE.Refused, "revision-inventory-duplicate-conflict"):
                        self.inventory(pages)
                else:
                    self.assertEqual(self.inventory(pages)[0], [row])

    def test_out_of_scope_links_refuse_before_another_get(self):
        links = [
            nextlink().replace("management.azure.com", "example.com"),
            nextlink().replace(MODULE.APP, "ca-other"),
            nextlink().replace(MODULE.API, "2024-05-01"),
            nextlink().replace("https:", "http:"),
            nextlink().replace("management.azure.com", "user@management.azure.com"),
            nextlink().replace("management.azure.com", "management.azure.com:443"),
            nextlink() + "#fragment", nextlink() + "#",
            nextlink() + "&unexpected=true", nextlink() + "&api-version=" + MODULE.API,
            nextlink() + "&skipToken=other", nextlink().replace("$skiptoken=1", "$skiptoken="),
            nextlink().replace("&$skiptoken=1", ""),
            nextlink().replace("&$skiptoken=1", "&pageSize=20"),
            nextlink().replace("/revisions?", "/revisions/other?"),
            nextlink().replace("/revisions?", "/%72evisions?"),
            nextlink().replace("https://", "https://\n"),
            nextlink() + "&broken", "", 42,
        ]
        for link in links:
            with self.subTest(link=link):
                azure = mock.Mock()
                azure.get.return_value = ({"value": [], "nextLink": link}, None)
                with self.assertRaisesRegex(MODULE.Refused, "revision-inventory-nextlink-out-of-scope"):
                    MODULE.inventory(azure)
                self.assertEqual(azure.get.call_count, 1)
        for link in (nextlink(), nextlink().replace("$skiptoken", "skipToken"),
                     nextlink().replace(MODULE.APP_ID, MODULE.APP_ID.upper()),
                     nextlink().replace("$skiptoken=1", "$skiptoken=opaque%2B%2F%3D")):
            self.assertEqual(self.inventory([{"value": [], "nextLink": link}, {"value": []}])[0], [])

    def test_live_page_size_shape_is_accepted_and_only_canonical_sizes_pass(self):
        live = ("https://management.azure.com" + MODULE.APP_ID
                + f"/revisions?api-version={MODULE.API}&pageSize=20&skipToken=" + "A" * 220)
        self.assertEqual(MODULE.revision_nextlink(live), live)
        for size in ("1", "100"):
            link = live.replace("pageSize=20", "pageSize=" + size)
            self.assertEqual(MODULE.revision_nextlink(link), link)
        for size in ("0", "101", "-1", "+20", "020", "abc", "", "２０"):
            with self.subTest(size=size), self.assertRaisesRegex(
                    MODULE.Refused, "revision-inventory-nextlink-out-of-scope"):
                MODULE.revision_nextlink(live.replace("pageSize=20", "pageSize=" + size))
        with self.assertRaisesRegex(MODULE.Refused, "revision-inventory-nextlink-out-of-scope"):
            MODULE.revision_nextlink(live + "&pageSize=20")

    def test_multi_page_inventory_follows_page_size_continuations(self):
        rows = list(Cloud(older=True).revisions.values())

        def link(token):
            return ("https://management.azure.com" + MODULE.APP_ID
                    + f"/revisions?api-version={MODULE.API}&pageSize=1&skipToken={token}")

        pages = [{"value": [row], "nextLink": link(index)} for index, row in enumerate(rows[:-1])]
        pages.append({"value": rows[-1:]})
        inventory, azure = self.inventory(pages)
        self.assertEqual(inventory, rows)
        self.assertEqual(azure.get.call_args_list, [mock.call(MODULE.APP_ID + "/revisions")]
                         + [mock.call(link(index)) for index in range(len(rows) - 1)])

    def test_loop_refuses_without_repeating_a_get(self):
        azure = mock.Mock()
        azure.get.return_value = ({"value": [], "nextLink": nextlink()}, None)
        with self.assertRaisesRegex(MODULE.Refused, "revision-inventory-nextlink-loop"):
            MODULE.inventory(azure)
        self.assertEqual(azure.get.call_count, 2)

    def test_page_cap_includes_the_terminal_page(self):
        pages = [{"value": [], "nextLink": nextlink(page)} for page in range(1, 17)]
        with self.assertRaisesRegex(MODULE.Refused, "revision-inventory-incomplete"):
            self.inventory(pages)
        pages[-1] = {"value": []}
        self.assertEqual(self.inventory(pages)[0], [])

    def test_total_row_cap_counts_rows_across_pages_including_duplicates(self):
        row = Cloud().revisions[SERVING]
        for count in (127, 128):
            with self.subTest(count=count):
                pages = [{"value": [row] * 64, "nextLink": nextlink()},
                         {"value": [row] * (count - 64)}]
                if count == 128:
                    with self.assertRaisesRegex(MODULE.Refused, "revision-inventory-incomplete"):
                        self.inventory(pages)
                else:
                    self.assertEqual(self.inventory(pages)[0], [row])

    def test_every_page_requires_the_existing_shape(self):
        for page in ({}, {"value": {}}, {"value": [], "extra": True},
                     {"value": [None]}, {"value": [{"name": 1, "properties": {}}]},
                     {"value": [{"name": "revision", "properties": []}]}, []):
            with self.subTest(page=page), self.assertRaisesRegex(
                MODULE.Refused, "revision-inventory-incomplete",
            ):
                self.inventory([{"value": [], "nextLink": nextlink()}, page])

    def test_transport_allows_only_validated_continuation_gets(self):
        azure = MODULE.Azure.__new__(MODULE.Azure)
        azure.token = "token"
        with patch.object(MODULE.transport, "http_request", return_value=(200, {}, b'{"value":[]}')) as http:
            self.assertEqual(azure.get(nextlink()), ({"value": []}, None))
            args, kwargs = http.call_args
            self.assertEqual(args, ("GET", nextlink()))
            self.assertEqual(kwargs["hosts"], {"management.azure.com"})
            self.assertEqual((kwargs["limit"], kwargs["timeout"]), (524288, 30))
            self.assertEqual(kwargs["headers"], {"Authorization": "Bearer token"})
            http.reset_mock()
            for method, path, body in (
                ("GET", nextlink().replace("management.azure.com", "example.com"), None),
                ("GET", nextlink().replace(MODULE.API, "wrong"), None),
                ("GET", nextlink().replace(MODULE.APP, "ca-other"), None),
                ("POST", nextlink(), None), ("PATCH", nextlink(), {"properties": {}}),
                ("GET", nextlink(), {}),
            ):
                with self.subTest(method=method, path=path), self.assertRaises(MODULE.Refused):
                    azure.call(method, path, body)
            http.assert_not_called()


class VideoQualificationReleaseTests(Base):
    TENANT = "11111111-2222-4333-8444-555555555555"
    ADMIN = "11111111-2222-4333-8444-555555555556"
    ROLE = "synthetic-video-pilot"
    NOW = int(datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc).timestamp())

    def setUp(self):
        prices = json.loads((ROOT / "app" / "api" / "src" / "ai4ia_api" / "data" / "apps_video_prices.json").read_bytes())
        self.models = [item["id"] for item in prices["models"]]
        self.grant = (json.dumps({"schemaVersion": 1, "models": [{"id": model} for model in self.models]},
                                 indent=2) + "\n").encode()
        self.approval = {
            "profile": "video-qualification-v1", "receiptSha256": MODULE.digest(RECEIPT),
            "authorizationId": "00000000-0000-4000-8000-000000000001",
            "grantSha256": hashlib.sha256(self.grant).hexdigest(),
            "pilotSha256": hashlib.sha256(f"ai4ia.video-pilot/v1\n{self.TENANT}\n{self.ADMIN}".encode()).hexdigest(),
            "claim": "roles", "value": self.ROLE,
            "startsAt": "2026-12-29T01:00:00.321Z", "expiresAt": "2026-12-29T01:30:00.321Z",
        }
        self.env = {
            "GITHUB_SHA": RECEIPT["sourceCommit"], "AI4IA_RELEASE_SOURCE_SHA": RECEIPT["sourceCommit"],
            "AI4IA_RELEASE_PROVISION": "false", "AI4IA_PRIVATE_STEP": "foundation", "AI4IA_DEPLOYMENT_ENABLED": "false",
            "MEDIA_PROFILE": "video-qualification-v1", "MEDIA_APPROVAL": json.dumps(self.approval),
            "MEDIA_EXTRA_RELEASE_INPUTS": "false",
        }
        self.enterContext(patch.object(MODULE.time, "time", return_value=self.NOW))
        self.head = self.enterContext(patch.object(MODULE.PROVENANCE, "run_bounded",
                                                   return_value=json.dumps({"object": {"sha": "a" * 40}}).encode()))
        self.cloud = Cloud()
        self.base = self.cloud.app["properties"]["template"]
        config = {
            "AI4IA_ENV": "prod", "AI4IA_AUTH_PROVIDER": "entra", "AI4IA_ALLOW_DEV_AUTH": "False",
            "AI4IA_SESSION_STORE": "cosmos", "AI4IA_ENTRA_TENANT_ID": self.TENANT,
            "AI4IA_ADMIN_SUBJECTS": f"{self.ADMIN},11111111-2222-4333-8444-555555555557",
            "AI4IA_GROUP_POLICY_ENABLED": "True", "AI4IA_GROUP_POLICY_JSON": '{"version":1}',
            "AI4IA_HARD_QUOTA_ENABLED": "False", "AI4IA_IMAGE_BLOB_ACCOUNT_URL": "https://synthetic.blob.core.windows.net/",
            "AI4IA_IMAGE_BLOB_CONTAINER": "images",
        }
        self.base["containers"][0]["env"].extend({"name": name, "value": value} for name, value in config.items())
        self.cloud.revisions[SERVING]["properties"]["template"] = deepcopy(self.base)

    def test_only_the_reviewed_current_main_can_publish_the_approved_window(self):
        self.assertEqual(MODULE.video_grant_bytes(), self.grant)
        self.assertEqual(hashlib.sha256(self.grant).hexdigest(), MODULE.VIDEO_CANDIDATE_SHA256)
        with patch.object(MODULE, "video_grant_bytes", return_value=b'{"schemaVersion":1,"models":[]}'), \
                self.assertRaises(MODULE.Refused):
            self.release(self.cloud, dry_run=True, **self.env)
        other_bytes = self.grant.rstrip()
        altered = {**self.approval, "grantSha256": hashlib.sha256(other_bytes).hexdigest()}
        with patch.object(MODULE, "video_grant_bytes", return_value=other_bytes), self.assertRaises(MODULE.Refused):
            self.release(self.cloud, dry_run=True, **{**self.env, "MEDIA_APPROVAL": json.dumps(altered)})
        with patch.object(MODULE, "video_grant_bytes", return_value=self.grant):
            result = self.release(self.cloud, dry_run=True, **self.env)
            self.assertEqual(self.cloud.writes, [])
            binding = result["media"]["previewBinding"]
            self.assertEqual(result["media"]["models"], self.models)
            self.assertNotIn(self.ADMIN, json.dumps(result))
            self.assertNotIn(self.ROLE, json.dumps(result))
            for change in (
                {}, {"binding": "unreviewed"}, {"binding": binding, "GITHUB_SHA": "c" * 40},
                {"binding": binding, "MEDIA_APPROVAL": json.dumps({**self.approval, "value": "other"})},
            ):
                with self.subTest(change=change), self.assertRaises(MODULE.Refused):
                    self.release(self.cloud, **{**self.env, **change})
            self.assertEqual(self.cloud.writes, [])
            applied = self.release(self.cloud, binding=binding, **{**self.env, "GITHUB_RUN_ID": "457"})
        self.assertEqual(applied["media"], result["media"])
        self.assertEqual(len(self.cloud.writes), 2)
        new = self.cloud.revisions[applied["revision"]]["properties"]["template"]
        before, after = MODULE.env_rows(self.base), MODULE.env_rows(new)
        for name in before.keys() - MODULE.LEGACY_ENV:
            self.assertEqual(before[name], after[name])
        self.assertEqual(after["AI4IA_APPS_VIDEO_JOBS_PILOT_PRINCIPALS"]["value"], f"{self.TENANT}/{self.ADMIN}")
        self.assertEqual(after["AI4IA_APPS_VIDEO_JOBS_PAID_MODELS"]["value"].split(","), self.models)
        window = json.loads(after["AI4IA_APPS_VIDEO_QUALIFICATION_WINDOW"]["value"])
        self.assertEqual(window["release"], after["AI4IA_APPS_VIDEO_QUALIFICATION_RELEASE"]["value"])
        self.assertEqual(window["domains"]["models"]["mappings"][0]["allow"], ["video"])
        self.assertEqual(window["domains"]["videoModels"]["mappings"][0]["allow"], self.models)
        self.assertEqual(window["expiresAt"], self.approval["expiresAt"])
        self.assertNotIn(self.ROLE, json.dumps(applied))
        self.assertNotIn(self.ADMIN, json.dumps(applied))
        self.assertNotIn("AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES", after)
        for action in ("retire", "rollout"):
            with self.assertRaises(MODULE.Refused):
                self.release(self.cloud, action)
        self.assertEqual(self.release(self.cloud, "rollback")["revision"], SERVING)
        with self.assertRaises(MODULE.Refused):
            self.release(self.cloud, "rollback")  # rollback cannot reactivate a pilot
        with self.assertRaisesRegex(MODULE.Refused, "desired-template-drift"):
            self.release(self.cloud, dry_run=True)
        self.release(self.cloud, "retire")
        self.assertTrue(self.release(self.cloud, dry_run=True)["dryRun"])
        for template in (self.cloud.app["properties"]["template"], new):
            template["scale"]["maxReplicas"] = 6
        with self.assertRaisesRegex(MODULE.Refused, "desired-template-drift"):
            self.release(self.cloud, dry_run=True)

    def test_authorization_is_explicit_and_stable_across_receipts(self):
        for bad in (None, "", self.ADMIN, self.TENANT, "00000000-0000-4000-8000-00000000000A",
                    "00000000-0000-7000-8000-000000000001", "00000000-0000-4000-0000-000000000001", True):
            approval = {**self.approval, "authorizationId": bad}
            if bad is None:
                del approval["authorizationId"]
            with self.subTest(bad=bad), self.assertRaises(MODULE.Refused):
                self.release(self.cloud, dry_run=True, **{**self.env, "MEDIA_APPROVAL": json.dumps(approval)})
        preview = self.release(self.cloud, dry_run=True, **self.env)
        self.assertNotIn(self.approval["authorizationId"], json.dumps(preview))
        changed = {**self.approval, "authorizationId": "00000000-0000-4000-8000-000000000002"}
        with self.assertRaisesRegex(MODULE.Refused, "media-preview-changed"):
            self.release(self.cloud, binding=preview["media"]["previewBinding"],
                         **{**self.env, "MEDIA_APPROVAL": json.dumps(changed)})
        self.assertFalse(self.cloud.writes)
        windows = []
        for run in ("123", "456"):
            template = MODULE.rollout_template(self.base, IMAGE, "gwon-aaaaaaa-457")
            receipt = {**RECEIPT, "runId": run}
            MODULE.video_profile(receipt, template, {**self.approval, "receiptSha256": MODULE.digest(receipt)})
            windows.append(json.loads(MODULE.env_rows(template)[MODULE.VIDEO_WINDOW]["value"]))
        self.assertNotEqual(windows[0]["release"], windows[1]["release"])
        self.assertEqual(windows[0]["authorization"], windows[1]["authorization"])

    def test_subject_approval_requires_a_separate_release_bound_digest(self):
        approval = {**self.approval, "claim": "subject"}
        del approval["value"]
        release = MODULE.digest(approval)
        approval["value"] = hashlib.sha256(
            f"ai4ia.video-subject/v1\n{release}\n{self.TENANT}\n{self.ADMIN}".encode()
        ).hexdigest()
        env = {**self.env, "MEDIA_APPROVAL": json.dumps(approval)}
        with patch.object(MODULE, "video_grant_bytes", return_value=self.grant):
            preview = self.release(self.cloud, dry_run=True, **env)
            binding = preview["media"]["previewBinding"]
            for change in ({"value": self.ADMIN}, {"value": approval["pilotSha256"]},
                           {"expiresAt": "2026-12-29T01:29:00Z"}):
                with self.subTest(change=change), self.assertRaises(MODULE.Refused):
                    self.release(self.cloud, dry_run=True, **{**env, "MEDIA_APPROVAL": json.dumps({**approval, **change})})
            with self.assertRaises(MODULE.Refused):
                self.release(self.cloud, binding=binding, **self.env)
            self.assertEqual(self.cloud.writes, [])
            applied = self.release(self.cloud, binding=binding, **env)
        self.assertEqual(preview["media"], applied["media"])
        self.assertEqual(applied["media"]["release"], release)
        for sensitive in (self.TENANT, self.ADMIN, approval["pilotSha256"], approval["value"]):
            self.assertNotIn(sensitive, json.dumps([preview, applied]))

    def test_rejected_inputs_leave_ordinary_rollout_unaffected(self):
        with patch.object(MODULE, "video_grant_bytes", return_value=self.grant):
            for override in (
                {"MEDIA_APPROVAL": ""}, {"MEDIA_PROFILE": ""}, {"MEDIA_PROFILE": "other"},
                {"AI4IA_PRIVATE_STEP": "blob"}, {"AI4IA_RELEASE_PROVISION": "true"},
                {"AI4IA_DEPLOYMENT_ENABLED": "true"}, {"MEDIA_EXTRA_RELEASE_INPUTS": "true"},
                {"AI4IA_RELEASE_SOURCE_SHA": "b" * 40}, {"binding": "without-preview"},
                *({"MEDIA_APPROVAL": json.dumps({**self.approval, **bad})} for bad in (
                    {"claim": "subject"}, {"value": "*"}, {"claim": "groups"},
                    {"receiptSha256": "a" * 64}, {"grantSha256": "a" * 64}, {"pilotSha256": "a" * 64},
                    {"expiresAt": "2026-12-29T01:30:00.322Z"}, {"startsAt": "2026-12-29T00:59:59Z"},
                    {"extra": True},
                )),
            ):
                with self.subTest(override=override), self.assertRaises(MODULE.Refused):
                    self.release(self.cloud, dry_run=True, **{**self.env, **override})
            with self.assertRaises(MODULE.Refused):
                self.release(self.cloud, "stage", dry_run=True, AI4IA_APPS_PROOF_OWNER_OID=self.ADMIN, **self.env)
            binding = self.release(self.cloud, dry_run=True, **self.env)["media"]["previewBinding"]
            self.head.return_value = json.dumps({"object": {"sha": "d" * 40}}).encode()
            with self.assertRaises(MODULE.Refused):
                self.release(self.cloud, binding=binding, **self.env)
            self.assertEqual(self.cloud.writes, [])
        ordinary = self.release(self.cloud)
        self.assertNotIn("media", ordinary)
        self.assertFalse(any(k.startswith("AI4IA_APPS_VIDEO") for k in MODULE.env_rows(
            self.cloud.revisions[NEW]["properties"]["template"])))

    def test_baseline_and_preapproval_drift_never_dispatch(self):
        with patch.object(MODULE, "video_grant_bytes", return_value=self.grant):
            binding = self.release(self.cloud, dry_run=True, **self.env)["media"]["previewBinding"]
            for key, value in (
                ("AI4IA_GROUP_POLICY_ENABLED", "false"), ("AI4IA_ALLOW_DEV_AUTH", "true"),
                ("AI4IA_ADMIN_SUBJECTS", f"{self.ADMIN},{self.ADMIN}"), ("AI4IA_USAGE_METERING_ENABLED", "false"),
                ("AI4IA_APPS_VIDEO_JOBS_MODE", "off"), ("ai4ia_apps_video_jobs_mode", "paid"),
                ("AI4IA_APPS_GATEWAY_CONFIG_PATH", "untrusted"),
                # Avatar rows without the marker, or the marker without a verified profile.
                ("AI4IA_SPEECH_TRANSPORT", "apps_gateway"), (MODULE.AVATAR_ONLY, "true"),
                # Unsupported reserved avatar/apps Speech names, even empty, beside no marker.
                ("AI4IA_APPS_AVATAR_UNKNOWN", ""), ("AI4IA_APPS_SPEECH_FUTURE", ""),
                ("AI4IA_SPEECH_APPS_UNISSUED", "true"),
            ):
                cloud = deepcopy(self.cloud)
                for template in (cloud.app["properties"]["template"], cloud.revisions[SERVING]["properties"]["template"]):
                    env = template["containers"][0]["env"]
                    env[:] = [row for row in env if row["name"] != key] + [{"name": key, "value": value}]
                with self.subTest(key=key), self.assertRaises(MODULE.Refused):
                    self.release(cloud, dry_run=True, **self.env)
                self.assertEqual(cloud.writes, [])
            self.cloud.app["tags"]["owner"] = "changed"
            with self.assertRaises(MODULE.Refused):
                self.release(self.cloud, binding=binding, **self.env)
            self.assertEqual(self.cloud.writes, [])


class RolloutTests(Base):
    def test_rollout_drops_only_legacy_env_and_moves_traffic(self):
        cloud = Cloud()
        result = self.release(cloud)
        self.assertEqual((result["previousRevision"], result["revision"]), (SERVING, NEW))
        self.assertEqual(result["trafficBefore"], [{"revisionName": SERVING, "weight": 100}])
        self.assertEqual(result["trafficAfter"], [{"revisionName": NEW, "weight": 100}])
        self.assertEqual(result["health"], HEALTH)
        self.assertEqual(cloud.traffic(), [{"revisionName": NEW, "weight": 100}])
        new = cloud.revisions[NEW]["properties"]["template"]["containers"][0]
        self.assertEqual(new["image"], IMAGE)
        self.assertEqual(new["env"], KEPT_ENV)
        self.assertNotIn("ephemeralStorage", new["resources"])
        self.assertEqual(result["removedEnv"], sorted(row["name"] for row in LEGACY_ROWS))
        self.assertEqual(len(cloud.writes), 2)
        self.assertEqual(set(cloud.writes[0]["properties"]), {"template"})
        # Secrets are neither read nor rewritten; they stay unreferenced.
        self.assertEqual(cloud.app["properties"]["configuration"]["secrets"][0]["name"],
                         "model-gateway-api-key")
        self.assertTrue(cloud.revisions[SERVING]["properties"]["active"])

    def test_preview_writes_nothing(self):
        cloud = Cloud()
        result = self.release(cloud, dry_run=True)
        self.assertTrue(result["dryRun"])
        self.assertFalse(result["dispatched"])
        self.assertEqual(cloud.writes, [])

    def test_async_traffic_patches_are_polled_until_confirmed(self):
        cloud = Cloud()
        cloud.traffic_delay = 3
        self.assertEqual(self.release(cloud)["trafficAfter"], [{"revisionName": NEW, "weight": 100}])
        self.assertEqual(cloud.traffic(), [{"revisionName": NEW, "weight": 100}])

    def test_flag_off_or_absent_refuses_and_on_is_the_control(self):
        for action in ("rollout", "rollback", "retire"):
            for value in ("false", ""):
                with self.subTest(action=action, value=value):
                    cloud = Cloud(older=True)
                    with self.assertRaisesRegex(MODULE.Refused, "release-admission"):
                        self.release(cloud, action, AI4IA_APPS_GATEWAY_ENABLED=value)
                    self.assertEqual(cloud.writes, [])
            self.release(Cloud(older=True), action)

    def test_gate_off_wrong_scope_and_reruns_never_dispatch(self):
        for env in (
            {"AI4IA_APPS_GATEWAY_STAGE_ENABLED": "false"}, {"GITHUB_RUN_ATTEMPT": "2"},
            {"AZURE_SUBSCRIPTION_ID": "wrong"}, {"GITHUB_REF": "refs/heads/feature"},
            {"AI4IA_API_NETWORK_PHASE": "candidate"}, {"AI4IA_APPS_RELEASE_ACTION": "bogus"},
        ):
            with self.subTest(env=env):
                cloud = Cloud()
                with self.assertRaises(MODULE.Refused):
                    self.release(cloud, **env)
                self.assertEqual(cloud.writes, [])
        self.assertEqual(self.release(Cloud())["revision"], NEW)

    def test_labeled_or_extra_traffic_refuses(self):
        for traffic in (
            [{"revisionName": SERVING, "weight": 100, "label": "apps-on"}],
            [{"revisionName": SERVING, "weight": 100}, {"revisionName": OLDER, "weight": 0, "label": "x"}],
            [{"revisionName": SERVING, "weight": 90}, {"revisionName": OLDER, "weight": 10}],
            [{"revisionName": MODULE.APP + "--c3-d6f03ff-82642864", "weight": 100}],
            [{"latestRevision": True, "weight": 100}],
        ):
            with self.subTest(traffic=traffic):
                cloud = Cloud(older=True)
                cloud.app["properties"]["configuration"]["ingress"]["traffic"] = traffic
                with self.assertRaisesRegex(MODULE.Refused, "serving-traffic-not-exact"):
                    self.release(cloud)
                self.assertEqual(cloud.writes, [])
        self.assertEqual(self.release(Cloud(older=True))["previousRevision"], SERVING)

    def test_desired_template_drift_refuses(self):
        cloud = Cloud()
        cloud.app["properties"]["template"]["containers"][0]["probes"] = []
        with self.assertRaisesRegex(MODULE.Refused, "desired-template-drift"):
            self.release(cloud)
        self.assertEqual(cloud.writes, [])

    def test_remaining_legacy_secret_reference_refuses(self):
        cloud = Cloud()
        for value in (cloud.app["properties"]["template"],
                      cloud.revisions[SERVING]["properties"]["template"]):
            value["containers"][0]["env"].append({"name": "AI4IA_FOO", "secretRef": "model-gateway-api-key"})
        with self.assertRaisesRegex(MODULE.Refused, "legacy-secret-reference"):
            self.release(cloud)
        self.assertEqual(cloud.writes, [])
        control = Cloud()
        for value in (control.app["properties"]["template"],
                      control.revisions[SERVING]["properties"]["template"]):
            value["containers"][0]["env"].append({"name": "AI4IA_FOO", "secretRef": "webiq-api-key"})
        self.assertEqual(self.release(control)["revision"], NEW)

    def test_serving_switch_must_be_exactly_on(self):
        cloud = Cloud()
        for value in (cloud.app["properties"]["template"],
                      cloud.revisions[SERVING]["properties"]["template"]):
            value["containers"][0]["env"][2] = {"name": MODULE.FLAG, "value": "false"}
        with self.assertRaisesRegex(MODULE.Refused, "serving-switch-not-on"):
            self.release(cloud)
        self.assertEqual(cloud.writes, [])

    def test_existing_revision_refuses_replay(self):
        cloud = Cloud()
        cloud.revisions[NEW] = Cloud.revision(NEW, template(NEW[len(MODULE.APP) + 2:]), active=False)
        with self.assertRaisesRegex(MODULE.Refused, "revision-already-exists-no-replay"):
            self.release(cloud)
        self.assertEqual(cloud.writes, [])
        self.assertEqual(self.release(Cloud())["revision"], NEW)

    def test_unknown_peer_refuses_before_writes(self):
        cloud = Cloud()
        cloud.peer["remoteAddressSpace"]["addressPrefixes"] = ["10.250.0.0/21"]
        with self.assertRaisesRegex(MODULE.Refused, "peering"):
            self.release(cloud)
        self.assertEqual(cloud.writes, [])

    def test_receipt_is_required_only_for_rollout(self):
        with self.assertRaisesRegex(MODULE.Refused, "receipt-required"):
            self.release(Cloud(), receipt=None)
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(MODULE.Refused, "receipt-not-applicable"):
                MODULE.execute({**ENV, "AI4IA_APPS_RELEASE_ACTION": "rollback",
                                "GITHUB_EVENT_PATH": dispatch_event(directory, "rollback")}, Cloud(older=True),
                               RECEIPT, Path(directory) / "x.json")

    def test_write_failure_keeps_dispatch_receipt_without_replay(self):
        cloud = Cloud()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "execution.json"
            with patch.object(cloud, "patch", side_effect=OSError("synthetic")) as send:
                with self.assertRaises(OSError):
                    MODULE.execute({**ENV, "GITHUB_EVENT_PATH": dispatch_event(directory)}, cloud, RECEIPT, output,
                                   verifier=lambda receipt, _: {"receipt": receipt})
            self.assertTrue(output.exists())
            self.assertIn('"dispatched": true', output.read_text())
            self.assertEqual(send.call_count, 1)

    def test_revision_name_fits_container_apps_54_character_limit(self):
        serving = Cloud().app["properties"]["template"]
        derived = MODULE.rollout_template(serving, IMAGE, "gwon-5520e6a-47719103109")
        self.assertLessEqual(len(MODULE.APP + "--" + derived["revisionSuffix"]), 54)
        for suffix in ("gw-5520e6a-47719103109", "gwon-5520e6a-" + "9" * 14):
            with self.assertRaises(MODULE.Refused):
                MODULE.rollout_template(serving, IMAGE, suffix)

    def test_health_uses_only_exact_revision_anonymous_gets(self):
        cloud = Cloud()
        self.release(cloud)
        calls = []

        def http(method, url, **kwargs):
            calls.append((method, url, kwargs))
            return 200, {}, b'{"status":"ok"}'

        with patch.object(MODULE.transport, "http_request", http):
            MODULE.health(cloud.revisions[NEW])
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(method == "GET" and "headers" not in kwargs and "body" not in kwargs
                            for method, _, kwargs in calls))
        self.assertTrue(all(NEW in url for _, url, _ in calls))


class RollbackTests(Base):
    def test_rollback_finds_and_checks_all_targets_across_pages(self):
        cloud = Cloud(older=True, page_size=1)
        self.assertEqual(self.release(cloud, "rollback")["revision"], OLDER)
        cloud = Cloud(older=True, page_size=1)
        third = MODULE.APP + "--gwon-7654321-47700000001"
        cloud.revisions[third] = Cloud.revision(third, template("gwon-7654321-47700000001"))
        with self.assertRaisesRegex(MODULE.Refused, "rollback-target-ambiguous"):
            self.release(cloud, "rollback")
        self.assertEqual(cloud.writes, [])

    def test_rollback_swaps_and_rerun_rolls_forward(self):
        cloud = Cloud()
        self.release(cloud)
        cloud.writes.clear()
        back = self.release(cloud, "rollback")
        self.assertEqual((back["previousRevision"], back["revision"]), (NEW, SERVING))
        self.assertEqual(cloud.traffic(), [{"revisionName": SERVING, "weight": 100}])
        self.assertEqual(cloud.writes, [{"properties": {"configuration": {"ingress": {
            "traffic": [{"revisionName": SERVING, "weight": 100}]}}}}])
        self.assertTrue(cloud.revisions[NEW]["properties"]["active"])
        forward = self.release(cloud, "rollback")
        self.assertEqual(forward["revision"], NEW)
        self.assertEqual(cloud.traffic(), [{"revisionName": NEW, "weight": 100}])

    def test_ambiguous_target_refuses(self):
        cloud = Cloud(older=True)
        third = MODULE.APP + "--gwon-7654321-47700000001"
        cloud.revisions[third] = Cloud.revision(third, template(third[len(MODULE.APP) + 2:]))
        with self.assertRaisesRegex(MODULE.Refused, "rollback-target-ambiguous"):
            self.release(cloud, "rollback")
        self.assertEqual(cloud.writes, [])
        cloud.revisions[third]["properties"]["active"] = False
        self.assertEqual(self.release(cloud, "rollback")["revision"], OLDER)

    def test_unavailable_target_refuses(self):
        for change in ("none", "inactive", "unhealthy", "not-gwon"):
            with self.subTest(change=change):
                cloud = Cloud(older=change != "none")
                if change == "inactive":
                    cloud.revisions[OLDER]["properties"]["active"] = False
                elif change == "unhealthy":
                    cloud.revisions[OLDER]["properties"]["healthState"] = "Unhealthy"
                elif change == "not-gwon":
                    c3 = MODULE.APP + "--c3-d6f03ff-82642864"
                    cloud.revisions = {SERVING: cloud.revisions[SERVING],
                                       c3: Cloud.revision(c3, template("c3-d6f03ff-82642864"))}
                with self.assertRaisesRegex(MODULE.Refused, "rollback-target-unavailable"):
                    self.release(cloud, "rollback")
                self.assertEqual(cloud.writes, [])
        self.assertEqual(self.release(Cloud(older=True), "rollback")["revision"], OLDER)

    THIRD = MODULE.APP + "--gwon-7654321-47700000001"

    def three(self):
        """SERVING at 100% with two healthy zero-weight alternatives: the default refuses as ambiguous."""
        cloud = Cloud(older=True)
        cloud.revisions[self.THIRD] = Cloud.revision(self.THIRD, template(self.THIRD[len(MODULE.APP) + 2:], "f"))
        return cloud

    @staticmethod
    def active(cloud):
        return sorted(name for name, row in cloud.revisions.items() if row["properties"]["active"])

    def test_explicit_revision_selects_one_of_several_without_deactivating(self):
        for choice in (OLDER, self.THIRD):
            with self.subTest(choice=choice):
                cloud = self.three()
                active = self.active(cloud)
                with self.assertRaisesRegex(MODULE.Refused, "^rollback-target-ambiguous$"):
                    self.release(cloud, "rollback")
                result = self.release(cloud, "rollback", AI4IA_APPS_ROLLBACK_REVISION=choice)
                self.assertEqual((result["previousRevision"], result["revision"], result["explicitRevision"]),
                                 (SERVING, choice, choice))
                self.assertEqual(result["candidates"], sorted([OLDER, self.THIRD]))
                self.assertEqual((result["activeBefore"], result["activeAfter"]), (active, active))
                self.assertEqual(result["health"], HEALTH)
                self.assertEqual(cloud.writes, [{"properties": {"configuration": {"ingress": {
                    "traffic": [{"revisionName": choice, "weight": 100}]}}}}])
                self.assertEqual(cloud.traffic(), [{"revisionName": choice, "weight": 100}])
                self.assertEqual(self.active(cloud), active)
                # No implicit roll-forward: still ambiguous, and going back is another explicit choice.
                with self.assertRaisesRegex(MODULE.Refused, "^rollback-target-ambiguous$"):
                    self.release(cloud, "rollback")
                self.assertEqual(self.release(cloud, "rollback", AI4IA_APPS_ROLLBACK_REVISION=SERVING)["revision"],
                                 SERVING)
                self.assertEqual(self.active(cloud), active)

    def test_explicit_revision_refusals_never_write(self):
        def inactive(cloud):
            cloud.revisions[OLDER]["properties"]["active"] = False

        def unhealthy(cloud):
            cloud.revisions[OLDER]["properties"]["healthState"] = "Unhealthy"

        def provisioning(cloud):
            cloud.revisions[OLDER]["properties"]["provisioningState"] = "Provisioning"

        def weighted(cloud):
            cloud.revisions[OLDER]["properties"]["trafficWeight"] = 10

        def staged(cloud):
            cloud.app["properties"]["configuration"]["ingress"]["traffic"] = MODULE.staged_traffic(SERVING, OLDER)

        def pilot(cloud):
            cloud.revisions[OLDER]["properties"]["template"]["containers"][0]["env"].append(
                {"name": MODULE.VIDEO_WINDOW, "value": "synthetic"})

        cases = [("^rollback-revision$", value, None) for value in (
            " ", OLDER + "\n", " " + OLDER, OLDER.upper(), OLDER[len(MODULE.APP) + 2:], MODULE.EXCEPTION_REVISION,
            MODULE.APP + "--gw-1234567-47700000000", MODULE.APP + "--c3-d6f03ff-82642864",
            "ca-web-slurmfactory--gwon-1234567-47700000000")]
        cases += [
            ("^rollback-target-is-serving$", SERVING, None),
            ("^rollback-target-unavailable$", MODULE.APP + "--gwon-fffffff-1", None),
            ("^rollback-target-unavailable$", OLDER, inactive),
            ("^rollback-target-unavailable$", OLDER, unhealthy),
            ("^rollback-target-unavailable$", OLDER, provisioning),
            ("^rollback-target-receiving-traffic$", OLDER, weighted),
            ("^staged-proof-pending$", OLDER, staged),
            ("^rollback-cannot-enable-video-pilot$", OLDER, pilot),
        ]
        for reason, value, change in cases:
            with self.subTest(reason=reason, value=value):
                cloud = self.three()
                if change:
                    change(cloud)
                with self.assertRaisesRegex(MODULE.Refused, reason):
                    self.release(cloud, "rollback", AI4IA_APPS_ROLLBACK_REVISION=value)
                self.assertEqual(cloud.writes, [])
        for action in ("rollout", "retire", "stage", "promote", "discard"):
            with self.subTest(action=action), self.assertRaisesRegex(MODULE.Refused, "^rollback-revision-not-applicable$"):
                self.release(self.three(), action, AI4IA_APPS_ROLLBACK_REVISION=OLDER)
        cloud = self.three()
        with tempfile.TemporaryDirectory() as directory, \
                self.assertRaisesRegex(MODULE.Refused, "^revision-health$"):
            MODULE.execute({**ENV, "AI4IA_APPS_RELEASE_ACTION": "rollback", "AI4IA_APPS_ROLLBACK_REVISION": OLDER,
                            "GITHUB_EVENT_PATH": dispatch_event(directory, "rollback")}, cloud, None,
                           Path(directory) / "x.json", health_read=lambda _: MODULE.require(False, "revision-health"))
        self.assertEqual(cloud.writes, [])
        self.assertEqual(self.release(cloud, "rollback", AI4IA_APPS_ROLLBACK_REVISION=OLDER)["revision"], OLDER)

    def changing(self, cloud, listing: int, change):
        """Apply ``change`` just before the given revision-inventory read."""
        real, reads = cloud.get, []

        def get(path):
            if path == MODULE.APP_ID + "/revisions":
                reads.append(path)
                if len(reads) == listing:
                    change(cloud)
            return real(path)
        return patch.object(cloud, "get", side_effect=get)

    def test_explicit_revision_refuses_a_changed_inventory_before_dispatch(self):
        def deactivate(cloud):
            cloud.revisions[self.THIRD]["properties"]["active"] = False

        def activate(cloud):
            extra = MODULE.APP + "--gwon-bbbbbbb-1"
            cloud.revisions[extra] = Cloud.revision(extra, template(extra[len(MODULE.APP) + 2:], "a"))

        def retemplate(cloud):
            cloud.revisions[OLDER]["properties"]["template"]["scale"]["maxReplicas"] = 4

        for change in (deactivate, activate, retemplate):
            with self.subTest(change=change.__name__):
                cloud = self.three()
                with self.changing(cloud, 2, change), \
                        self.assertRaisesRegex(MODULE.Refused, "^rollback-inventory-changed$"):
                    self.release(cloud, "rollback", AI4IA_APPS_ROLLBACK_REVISION=OLDER)
                self.assertEqual(cloud.writes, [])
                self.assertEqual(cloud.traffic(), [{"revisionName": SERVING, "weight": 100}])

    def test_explicit_revision_reports_any_deactivation_after_dispatch(self):
        cloud = self.three()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "execution.json"
            with self.changing(cloud, 3, lambda c: c.revisions[self.THIRD]["properties"].update(active=False)), \
                    self.assertRaisesRegex(MODULE.Refused, "^rollback-active-set-changed$"):
                MODULE.execute({**ENV, "AI4IA_APPS_RELEASE_ACTION": "rollback", "AI4IA_APPS_ROLLBACK_REVISION": OLDER,
                                "GITHUB_EVENT_PATH": dispatch_event(directory, "rollback")}, cloud, None, output,
                               health_read=lambda _: HEALTH)
            # Uncertain, never replayed: the receipt records the single dispatched write.
            self.assertIn('"dispatched": true', output.read_text())
        self.assertEqual(len(cloud.writes), 1)


class RetireTests(Base):
    def test_retire_includes_later_pages_and_refuses_foreign_targets_before_writes(self):
        cloud = Cloud(older=True, page_size=1)
        self.assertEqual(self.release(cloud, "retire")["retired"], [OLDER])
        self.assertEqual(cloud.writes, [{"deactivate": OLDER}])
        self.assertTrue(cloud.revisions[SERVING]["properties"]["active"])
        self.assertFalse(cloud.revisions[OLDER]["properties"]["active"])
        cloud = Cloud(older=True, page_size=1)
        foreign = MODULE.APP + "--manual-1"
        cloud.revisions[foreign] = Cloud.revision(foreign, template("manual-1"))
        with self.assertRaisesRegex(MODULE.Refused, "retire-target-out-of-scope"):
            self.release(cloud, "retire")
        self.assertEqual(cloud.writes, [])

    def test_retire_deactivates_every_other_active_revision(self):
        cloud = Cloud(older=True)
        c3 = MODULE.APP + "--c3-d6f03ff-82642864"
        gw = MODULE.APP + "--gw-a0034ff-47736955661"
        cloud.revisions[c3] = Cloud.revision(c3, template("c3-d6f03ff-82642864"))
        cloud.revisions[gw] = Cloud.revision(gw, template("gw-a0034ff-47736955661"), active=False)
        result = self.release(cloud, "retire")
        self.assertEqual(result["retired"], sorted([OLDER, c3]))
        self.assertEqual(cloud.writes, [{"deactivate": c3}, {"deactivate": OLDER}])
        self.assertTrue(cloud.revisions[SERVING]["properties"]["active"])
        self.assertEqual(cloud.traffic(), [{"revisionName": SERVING, "weight": 100}])
        cloud.writes.clear()
        self.assertEqual(self.release(cloud, "retire")["retired"], [])
        self.assertEqual(cloud.writes, [])

    def test_retire_refuses_unhealthy_serving_or_out_of_scope_targets(self):
        cloud = Cloud(older=True)
        cloud.revisions[SERVING]["properties"]["healthState"] = "Unhealthy"
        with self.assertRaisesRegex(MODULE.Refused, "serving-revision-not-healthy"):
            self.release(cloud, "retire")
        self.assertEqual(cloud.writes, [])
        cloud = Cloud(older=True)
        foreign = MODULE.APP + "--manual-1"
        cloud.revisions[foreign] = Cloud.revision(foreign, template("manual-1"))
        with self.assertRaisesRegex(MODULE.Refused, "retire-target-out-of-scope"):
            self.release(cloud, "retire")
        self.assertEqual(cloud.writes, [])

    def test_deactivate_scope_never_includes_the_serving_revision(self):
        azure = MODULE.Azure.__new__(MODULE.Azure)
        azure.token = "token"
        sent = []

        def http(method, url, **kwargs):
            sent.append((url, kwargs))
            return 200, {}, b'"Deactivate succeeded"'

        with patch.object(MODULE.transport, "http_request", http):
            for name in (SERVING, MODULE.APP + "--manual-1", "ca-other--gwon-a0034ff-1"):
                with self.subTest(name=name), self.assertRaisesRegex(MODULE.Refused, "deactivate-out-of-scope"):
                    azure.deactivate(name, SERVING)
            self.assertEqual(sent, [])
            for name in (OLDER, MODULE.APP + "--gw-b8eb272-47721134319", MODULE.APP + "--c3-d6f03ff-82642864",
                         MODULE.APP + "--c2-019c61c-53282221"):
                self.assertEqual(azure.deactivate(name, SERVING), ({}, None))
            self.assertEqual(len(sent), 4)
            self.assertTrue(all("If-Match" not in request["headers"] for _, request in sent))
            with self.assertRaisesRegex(MODULE.Refused, "arm-shape"):
                azure.get(MODULE.APP_ID)

    def test_deactivate_post_omits_if_match_and_surfaces_http_failure(self):
        azure = MODULE.Azure.__new__(MODULE.Azure)
        azure.token = "token"
        sent = []

        def http(method, url, **kwargs):
            sent.append((method, url, kwargs))
            return 412, {}, b'{"error":{"code":"PreconditionFailed"}}'

        with patch.object(MODULE.transport, "http_request", http):
            with self.assertRaisesRegex(MODULE.Refused, "arm-post-status-412"):
                azure.deactivate(NEW, {SERVING})
        self.assertEqual(len(sent), 1)
        method, url, request = sent[0]
        self.assertEqual(method, "POST")
        self.assertTrue(url.endswith("/revisions/" + NEW + "/deactivate?api-version=" + MODULE.API))
        self.assertNotIn("If-Match", request["headers"])


OWNER = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
STAGED = [{"revisionName": SERVING, "weight": 100},
          {"revisionName": NEW, "weight": 0, "label": "proof"}]


class StageTests(Base):
    def test_stage_guard_includes_active_revisions_on_later_pages(self):
        cloud = Cloud(older=True, page_size=1)
        with self.assertRaisesRegex(MODULE.Refused, "stage-requires-retired-lane"):
            self.stage(cloud)
        self.assertEqual(cloud.writes, [])
        cloud.revisions[OLDER]["properties"]["active"] = False
        self.assertEqual(self.stage(cloud)["revision"], NEW)

    def stage(self, cloud, **env):
        return self.release(cloud, "stage", AI4IA_APPS_PROOF_OWNER_OID=OWNER, **env)

    def staged(self):
        cloud = Cloud()
        result = self.stage(cloud)
        cloud.writes.clear()
        return cloud, result

    def decide(self, cloud, action, result, **env):
        values = {"AI4IA_APPS_STAGED_REVISION": NEW,
                  "AI4IA_APPS_STAGED_BASELINE": result["baselineSha256"],
                  "AI4IA_APPS_STAGED_IMAGE": IMAGE}
        return self.release(cloud, action, **{**values, **env})

    def test_stage_adds_only_a_zero_weight_label_and_records_the_baseline(self):
        cloud = Cloud()
        before = deepcopy(cloud.revisions[SERVING])
        result = self.stage(cloud)
        self.assertEqual(cloud.traffic(), STAGED)
        self.assertEqual(result["trafficBefore"], [{"revisionName": SERVING, "weight": 100}])
        self.assertEqual(result["trafficAfter"], STAGED)
        self.assertEqual((result["action"], result["revision"], result["image"], result["label"]),
                         ("stage", NEW, IMAGE, "proof"))
        self.assertEqual(result["labelFqdn"], MODULE.APP + "---proof.synthetic.azurecontainerapps.io")
        self.assertEqual(result["baseline"], {
            "traffic": [{"revisionName": SERVING, "weight": 100}],
            "activeRevisions": [{"name": SERVING, "image": before["properties"]["template"]["containers"][0]["image"]}],
        })
        self.assertEqual(cloud.revisions[SERVING], before)
        env = cloud.revisions[NEW]["properties"]["template"]["containers"][0]["env"]
        self.assertIn({"name": "AI4IA_PROOF_OWNER_OID", "value": OWNER}, env)
        # One template write, one traffic write; weight never leaves the serving revision.
        self.assertEqual(len(cloud.writes), 2)
        self.assertEqual(cloud.writes[1]["properties"]["configuration"]["ingress"]["traffic"], STAGED)
        self.assertTrue(all(row["weight"] in (0, 100) for row in cloud.traffic()))

    def test_stage_dry_run_writes_nothing(self):
        cloud = Cloud()
        result = self.stage(cloud, dry_run=True)
        self.assertFalse(result["dispatched"])
        self.assertEqual(cloud.writes, [])
        self.assertEqual(cloud.traffic(), [{"revisionName": SERVING, "weight": 100}])

    def test_stage_refusals_never_write(self):
        cases = {
            "proof-owner-required": dict(AI4IA_APPS_PROOF_OWNER_OID="not-a-guid"),
            "stage-requires-retired-lane": dict(older=True),
            "background-worker-enabled": dict(worker=True),
            "revision-already-exists-no-replay": dict(replay=True),
        }
        for reason, case in cases.items():
            with self.subTest(reason=reason):
                cloud = Cloud(older=case.pop("older", False))
                if case.pop("worker", False):
                    for row in (cloud.app["properties"]["template"],
                                cloud.revisions[SERVING]["properties"]["template"]):
                        row["containers"][0]["env"].append(
                            {"name": "AI4IA_DURABLE_WORKFLOWS_ENABLED", "value": "true"})
                if case.pop("replay", False):
                    cloud.revisions[NEW] = Cloud.revision(NEW, template(NEW[len(MODULE.APP) + 2:]), active=False)
                with self.assertRaisesRegex(MODULE.Refused, reason):
                    self.release(cloud, "stage", **{"AI4IA_APPS_PROOF_OWNER_OID": OWNER, **case})
                self.assertEqual(cloud.writes, [])
        # Control: the same fixture stages once the condition is absent, and
        # explicitly false worker flags are accepted.
        cloud = Cloud()
        for row in (cloud.app["properties"]["template"], cloud.revisions[SERVING]["properties"]["template"]):
            row["containers"][0]["env"].append({"name": "AI4IA_DURABLE_WORKFLOWS_ENABLED", "value": "false"})
        self.assertEqual(self.stage(cloud)["revision"], NEW)

    def test_pending_proof_blocks_rollout_retire_rollback_and_restage(self):
        cloud, _ = self.staged()
        for action in ("rollout", "retire", "rollback", "stage"):
            with self.subTest(action=action), self.assertRaisesRegex(MODULE.Refused, "staged-proof-pending"):
                self.release(cloud, action, **({"AI4IA_APPS_PROOF_OWNER_OID": OWNER} if action == "stage" else {}))
        self.assertEqual(cloud.writes, [])
        self.assertEqual(cloud.traffic(), STAGED)

    def test_staged_inputs_are_refused_for_other_actions(self):
        for action, env in (("rollout", {"AI4IA_APPS_STAGED_REVISION": NEW}),
                            ("retire", {"AI4IA_APPS_STAGED_IMAGE": IMAGE}),
                            ("rollback", {"AI4IA_APPS_PROOF_OWNER_OID": OWNER})):
            with self.subTest(action=action):
                cloud = Cloud(older=True)
                with self.assertRaisesRegex(MODULE.Refused, "staged-input-not-applicable"):
                    self.release(cloud, action, **env)
                self.assertEqual(cloud.writes, [])

    def test_promote_shifts_exact_revision_and_retains_previous(self):
        cloud, staged = self.staged()
        result = self.decide(cloud, "promote", staged)
        self.assertEqual(cloud.traffic(), [{"revisionName": NEW, "weight": 100}])
        self.assertEqual(cloud.writes, [{"properties": {"configuration": {"ingress": {
            "traffic": [{"revisionName": NEW, "weight": 100}]}}}}])
        self.assertEqual((result["previousRevision"], result["revision"], result["image"]), (SERVING, NEW, IMAGE))
        self.assertTrue(cloud.revisions[SERVING]["properties"]["active"])
        # Rollback after promotion returns to the stage-time serving revision.
        back = self.release(cloud, "rollback")
        self.assertEqual(back["revision"], SERVING)
        self.assertEqual(cloud.traffic(), staged["baseline"]["traffic"])

    def test_promote_refusals_never_write(self):
        other = MODULE.APP + "--gwon-bbbbbbb-457"
        cases = (
            ("staged-revision-mismatch", {"AI4IA_APPS_STAGED_REVISION": other}, None),
            ("staged-image-mismatch", {"AI4IA_APPS_STAGED_IMAGE": IMAGE[:-1] + "c"}, None),
            ("staged-image-required", {"AI4IA_APPS_STAGED_IMAGE": "latest"}, None),
            ("staged-baseline-changed", {"AI4IA_APPS_STAGED_BASELINE": "f" * 64}, None),
            ("staged-revision-not-healthy", {}, "unhealthy"),
            ("staged-label-missing", {}, "unlabeled"),
            ("staged-baseline-changed", {}, "serving-image"),
        )
        for reason, env, change in cases:
            with self.subTest(reason=reason, change=change):
                cloud, staged = self.staged()
                if change == "unhealthy":
                    cloud.revisions[NEW]["properties"]["healthState"] = "Unhealthy"
                elif change == "unlabeled":
                    cloud.app["properties"]["configuration"]["ingress"]["traffic"] = STAGED[:1]
                elif change == "serving-image":
                    cloud.revisions[SERVING]["properties"]["template"]["containers"][0]["image"] = IMAGE
                with self.assertRaisesRegex(MODULE.Refused, reason):
                    self.decide(cloud, "promote", staged, **env)
                self.assertEqual(cloud.writes, [])
        cloud, staged = self.staged()
        self.assertEqual(self.decide(cloud, "promote", staged)["revision"], NEW)

    def test_discard_restores_the_stage_time_state(self):
        cloud, staged = self.staged()
        serving_before = deepcopy(cloud.revisions[SERVING])
        result = self.decide(cloud, "discard", staged)
        self.assertEqual(cloud.traffic(), [{"revisionName": SERVING, "weight": 100}])
        self.assertEqual(cloud.writes, [
            {"properties": {"configuration": {"ingress": {"traffic": [{"revisionName": SERVING, "weight": 100}]}}}},
            {"deactivate": NEW},
        ])
        self.assertFalse(cloud.revisions[NEW]["properties"]["active"])
        self.assertEqual(cloud.revisions[SERVING], serving_before)
        self.assertEqual((result["revision"], result["discarded"]), (SERVING, NEW))
        rows = list(cloud.revisions.values())
        self.assertEqual(MODULE.digest(MODULE.lane_baseline(cloud.app, rows, None)), staged["baselineSha256"])
        # Rollback over the discarded proof selects nothing rather than the proof.
        with self.assertRaisesRegex(MODULE.Refused, "rollback-target-unavailable"):
            self.release(cloud, "rollback")
        # A fresh stage after discard is admitted (desired template is the discarded proof's).
        self.assertEqual(self.stage(cloud, GITHUB_RUN_ID="789")["revision"], MODULE.APP + "--gwon-aaaaaaa-789")

    def test_discard_on_drift_preserves_new_active_revision(self):
        cloud, staged = self.staged()
        cloud.revisions[OLDER] = Cloud.revision(OLDER, template(OLDER[len(MODULE.APP) + 2:], "e"))
        result = self.decide(cloud, "discard", staged)
        self.assertEqual(cloud.traffic(), [{"revisionName": SERVING, "weight": 100}])
        self.assertTrue(cloud.revisions[OLDER]["properties"]["active"])
        self.assertFalse(cloud.revisions[NEW]["properties"]["active"])
        self.assertTrue(result["baselineDrift"])
        self.assertFalse(result["baselineRestored"])
        self.assertEqual(result["baselineSha256"], staged["baselineSha256"])
        self.assertNotEqual(result["observedBaselineSha256"], staged["baselineSha256"])
        self.assertEqual(result["trafficAfter"], [{"revisionName": SERVING, "weight": 100}])
        self.assertEqual(cloud.writes[-1], {"deactivate": NEW})

    def test_discard_on_changed_serving_and_split_traffic_preserves_every_other_row(self):
        cloud, staged = self.staged()
        other = MODULE.APP + "--gwon-bbbbbbb-457"
        cloud.revisions[other] = Cloud.revision(other, template(other[len(MODULE.APP) + 2:], "e"))
        cloud.revisions[other]["properties"]["active"] = True
        changed_traffic = [
            {"revisionName": SERVING, "weight": 60},
            {"revisionName": other, "weight": 40},
            {"revisionName": NEW, "weight": 0, "label": "proof"},
        ]
        cloud.app["properties"]["configuration"]["ingress"]["traffic"] = deepcopy(changed_traffic)
        cloud.app["properties"]["latestRevisionName"] = other
        result = self.decide(cloud, "discard", staged)
        expected = changed_traffic[:2]
        self.assertEqual(cloud.traffic(), expected)
        self.assertEqual(result["trafficBefore"], changed_traffic)
        self.assertEqual(result["trafficAfter"], expected)
        self.assertTrue(result["baselineDrift"])
        self.assertFalse(result["baselineRestored"])
        self.assertTrue(cloud.revisions[SERVING]["properties"]["active"])
        self.assertTrue(cloud.revisions[other]["properties"]["active"])
        self.assertFalse(cloud.revisions[NEW]["properties"]["active"])
        self.assertEqual(cloud.writes, [
            {"properties": {"configuration": {"ingress": {"traffic": expected}}}},
            {"deactivate": NEW},
        ])

    def test_discard_refuses_unsafe_proof_rows(self):
        cases = (
            ("staged-proof-receiving-traffic", "weight"),
            ("staged-proof-row-ambiguous", "duplicate"),
            ("staged-revision-mismatch", "retargeted"),
            ("staged-label-missing", "unlabeled"),
            ("discard-traffic-shape", "latest-indirection"),
        )
        for reason, change in cases:
            with self.subTest(change=change):
                cloud, staged = self.staged()
                traffic = cloud.traffic()
                if change == "weight":
                    traffic[1]["weight"] = 1
                elif change == "duplicate":
                    traffic.append(deepcopy(traffic[1]))
                elif change == "retargeted":
                    traffic[1]["revisionName"] = OLDER
                elif change == "unlabeled":
                    traffic[1]["label"] = "other"
                elif change == "latest-indirection":
                    traffic[1].pop("revisionName")
                    traffic[1]["latestRevision"] = True
                with self.assertRaisesRegex(MODULE.Refused, reason):
                    self.decide(cloud, "discard", staged)
                self.assertEqual(cloud.writes, [])

    def test_discard_refuses_ambiguous_or_mismatched_proof_identity(self):
        cases = (
            ("revision-inventory-duplicate-conflict", "duplicate-inventory"),
            ("staged-revision-identity-ambiguous", "revision-response-mismatch"),
            ("staged-revision-owner-ambiguous", "missing-owner"),
            ("staged-image-mismatch", "changed-image"),
        )
        for reason, change in cases:
            with self.subTest(change=change):
                cloud, staged = self.staged()
                if change == "duplicate-inventory":
                    cloud.revisions["duplicate"] = Cloud.revision(
                        NEW, template(NEW[len(MODULE.APP) + 2:], IMAGE[-64]),
                    )
                elif change == "revision-response-mismatch":
                    cloud.revisions[NEW]["name"] = OLDER
                elif change == "missing-owner":
                    env = cloud.revisions[NEW]["properties"]["template"]["containers"][0]["env"]
                    env[:] = [row for row in env if row["name"] != "AI4IA_PROOF_OWNER_OID"]
                elif change == "changed-image":
                    cloud.revisions[NEW]["properties"]["template"]["containers"][0]["image"] = (
                        IMAGE[:-1] + "c"
                    )
                with self.assertRaisesRegex(MODULE.Refused, reason):
                    self.decide(cloud, "discard", staged)
                self.assertEqual(cloud.writes, [])

    def test_discard_uses_pinned_revision_not_latest_revision(self):
        cloud, staged = self.staged()
        cloud.revisions[OLDER] = Cloud.revision(OLDER, template(OLDER[len(MODULE.APP) + 2:], "e"))
        cloud.app["properties"]["latestRevisionName"] = OLDER
        result = self.decide(cloud, "discard", staged)
        self.assertEqual(result["discarded"], NEW)
        self.assertTrue(cloud.revisions[OLDER]["properties"]["active"])
        self.assertFalse(cloud.revisions[NEW]["properties"]["active"])

    def test_discard_refuses_if_proof_receives_traffic_before_deactivation(self):
        cloud, staged = self.staged()
        original_get = cloud.get
        app_reads = 0

        def traffic_race(path):
            nonlocal app_reads
            if path == MODULE.APP_ID:
                app_reads += 1
                if app_reads == 4:
                    cloud.app["properties"]["configuration"]["ingress"]["traffic"] = [
                        {"revisionName": SERVING, "weight": 99},
                        {"revisionName": NEW, "weight": 1, "label": "proof"},
                    ]
                    cloud.etag_version += 1
            return original_get(path)

        cloud.get = traffic_race
        with self.assertRaisesRegex(MODULE.Refused, "staged-proof-receiving-traffic"):
            self.decide(cloud, "discard", staged)
        self.assertTrue(cloud.revisions[NEW]["properties"]["active"])
        self.assertEqual(cloud.writes, [
            {"properties": {"configuration": {"ingress": {"traffic": [
                {"revisionName": SERVING, "weight": 100},
            ]}}}},
        ])

    def test_discard_requires_stage_image_and_baseline_digests(self):
        for field, reason in (
            ("AI4IA_APPS_STAGED_IMAGE", "staged-image-required"),
            ("AI4IA_APPS_STAGED_BASELINE", "staged-baseline-required"),
        ):
            with self.subTest(field=field):
                cloud, staged = self.staged()
                with self.assertRaisesRegex(MODULE.Refused, reason):
                    self.decide(cloud, "discard", staged, **{field: ""})
                self.assertEqual(cloud.writes, [])

    def test_discard_refuses_wrong_or_missing_proof(self):
        for reason, env, unlabeled in (
            ("staged-revision-mismatch", {"AI4IA_APPS_STAGED_REVISION": MODULE.APP + "--gwon-bbbbbbb-457"}, False),
            ("staged-label-missing", {}, True),
        ):
            with self.subTest(reason=reason):
                cloud, staged = self.staged()
                if unlabeled:
                    cloud.app["properties"]["configuration"]["ingress"]["traffic"] = STAGED[:1]
                with self.assertRaisesRegex(MODULE.Refused, reason):
                    self.decide(cloud, "discard", staged, **env)
                self.assertEqual(cloud.writes, [])

    def test_rollback_without_staged_row_is_unchanged(self):
        cloud = Cloud(older=True)
        self.assertEqual(self.release(cloud, "rollback")["revision"], OLDER)


ADM2 = MODULE.EXCEPTION_REVISION
STALE = [MODULE.APP + "--gwon-a8b1802-50213030753", MODULE.APP + "--gwon-e9bc0bf-49006785368"]
SYNTHETIC_FIRST = "00000000-0000-0000-0000-00000000a001"
SYNTHETIC_SECOND = "00000000-0000-0000-0000-00000000a002"
SYNTHETIC_ADMINS = SYNTHETIC_FIRST + "," + SYNTHETIC_SECOND
ADMINS = {"name": "AI4IA_ADMIN_SUBJECTS", "value": SYNTHETIC_ADMINS}
DURABLE = {"name": "AI4IA_DURABLE_WORKFLOWS_ENABLED", "value": "true"}
ADM2_IMAGE = "synthetic.azurecr.io/ai4ia/api-slurmfactory@" + MODULE.EXCEPTION_IMAGE_DIGEST


def adm2_cloud(*, stale=True):
    cloud = Cloud()
    value = template("gwon-a8b1802-adm2")
    container = value["containers"][0]
    container["image"] = ADM2_IMAGE
    container["env"] += [deepcopy(ADMINS), deepcopy(DURABLE)]
    cloud.app["properties"]["template"] = deepcopy(value)
    cloud.app["properties"]["configuration"]["ingress"]["traffic"] = [{"revisionName": ADM2, "weight": 100}]
    # Native ARM shape: the revision's own template suffix key is present with null.
    value["revisionSuffix"] = None
    revision = Cloud.revision(ADM2, value)
    revision["id"] = MODULE.EXCEPTION_REVISION_ID
    revision["properties"]["runningState"] = "Running"
    cloud.revisions = {ADM2: revision}
    if stale:
        for name in STALE:
            cloud.revisions[name] = Cloud.revision(name, template(name[len(MODULE.APP) + 2:], "e"))
    return cloud


class ExceptionRevisionTests(Base):
    def setUp(self):
        # Production pins a hash of the real ordered value; tests pin a synthetic one.
        patcher = mock.patch.object(MODULE, "EXCEPTION_ADMIN_SUBJECTS_SHA256",
                                    hashlib.sha256(SYNTHETIC_ADMINS.encode("utf-8")).hexdigest())
        patcher.start()
        self.addCleanup(patcher.stop)

    def adm2_env(self, cloud):
        return cloud.revisions[ADM2]["properties"]["template"]["containers"][0]["env"]

    def adm2_template(self, cloud):
        return cloud.revisions[ADM2]["properties"]["template"]

    def test_exact_name_and_pins(self):
        self.assertEqual(ADM2, "ca-api-private-slurmfactory--gwon-a8b1802-adm2")
        self.assertEqual(MODULE.EXCEPTION_REVISION_ID, MODULE.APP_ID + "/revisions/" + ADM2)
        self.assertIsNone(MODULE.re.fullmatch(MODULE.ON_NAME, ADM2))
        self.assertIsNone(MODULE.re.fullmatch(MODULE.RETIRABLE, ADM2))
        self.assertRegex(MODULE.EXCEPTION_ADMIN_SUBJECTS_SHA256, r"^[a-f0-9]{64}$")
        self.assertRegex(MODULE.EXCEPTION_IMAGE_DIGEST, r"^sha256:[a-f0-9]{64}$")

    def test_native_null_or_absent_revision_suffix_is_accepted_and_any_value_refuses(self):
        for shape in ("null", "absent"):
            with self.subTest(shape=shape):
                cloud = adm2_cloud()
                if shape == "absent":
                    del self.adm2_template(cloud)["revisionSuffix"]
                self.assertEqual(self.release(cloud, "retire", dry_run=True)["revision"], ADM2)
        for value in ("gwon-a8b1802-adm2", "gwon-a8b1802-adm3", "", "gwon-a8b1802-50213030753"):
            for action in ("rollout", "retire", "rollback"):
                with self.subTest(value=value, action=action):
                    cloud = adm2_cloud()
                    self.adm2_template(cloud)["revisionSuffix"] = value
                    with self.assertRaisesRegex(MODULE.Refused, "exception-revision-identity"):
                        self.release(cloud, action)
                    self.assertEqual(cloud.writes, [])

    def test_revision_resource_id_must_match_exactly(self):
        for value in (None, MODULE.EXCEPTION_REVISION_ID.upper(), MODULE.EXCEPTION_REVISION_ID + "x",
                      MODULE.EXCEPTION_REVISION_ID.replace("rg-ai4ia-slurmfactory", "rg-other"),
                      MODULE.APP_ID + "/revisions/" + MODULE.APP + "--gwon-a8b1802-adm3"):
            with self.subTest(value=value):
                cloud = adm2_cloud()
                cloud.revisions[ADM2]["id"] = value
                with self.assertRaisesRegex(MODULE.Refused, "exception-revision-identity"):
                    self.release(cloud, "retire")
                self.assertEqual(cloud.writes, [])

    def test_pinned_serving_exception_is_accepted_and_each_pin_refuses(self):
        def admins(value):
            return lambda cloud: self.adm2_env(cloud).__setitem__(-2, {**ADMINS, "value": value})

        def image(value):
            return lambda cloud: self.adm2_template(cloud)["containers"][0].__setitem__("image", value)

        cases = {
            "digest": ("exception-revision-image", image(IMAGE)),
            "foreign-repository": ("exception-revision-image",
                                   image("synthetic.azurecr.io/other/api@" + MODULE.EXCEPTION_IMAGE_DIGEST)),
            "tag-suffix": ("exception-revision-image", image(ADM2_IMAGE.replace("@", ":latest@"))),
            "missing-first": ("exception-revision-admins", admins(SYNTHETIC_SECOND)),
            "missing-second": ("exception-revision-admins", admins(SYNTHETIC_FIRST)),
            "extra": ("exception-revision-admins",
                      admins(SYNTHETIC_ADMINS + ",00000000-0000-0000-0000-00000000a003")),
            "reordered": ("exception-revision-admins", admins(SYNTHETIC_SECOND + "," + SYNTHETIC_FIRST)),
            "whitespace": ("exception-revision-admins", admins(SYNTHETIC_ADMINS + " ")),
            "absent": ("exception-revision-admins", lambda cloud: self.adm2_env(cloud).pop(-2)),
            "revision-drift": ("exception-revision-template-drift", lambda cloud: self.adm2_template(cloud)
                               ["scale"].__setitem__("maxReplicas", 5)),
            "desired-drift": ("exception-revision-template-drift", lambda cloud: cloud.app["properties"]
                              ["template"]["containers"][0].__setitem__("probes", [])),
            "unhealthy": ("exception-revision-not-healthy", lambda cloud: cloud.revisions[ADM2]
                          ["properties"].__setitem__("healthState", "Unhealthy")),
            "unprovisioned": ("exception-revision-not-healthy", lambda cloud: cloud.revisions[ADM2]
                              ["properties"].__setitem__("provisioningState", "Provisioning")),
            "inactive": ("exception-revision-not-healthy", lambda cloud: cloud.revisions[ADM2]
                         ["properties"].__setitem__("active", False)),
            "stopped": ("exception-revision-not-running", lambda cloud: cloud.revisions[ADM2]
                        ["properties"].__setitem__("runningState", "Stopped")),
            "running-unknown": ("exception-revision-not-running", lambda cloud: cloud.revisions[ADM2]
                                ["properties"].pop("runningState")),
        }
        for action in ("rollout", "retire", "rollback"):
            for case, (reason, mutate) in cases.items():
                with self.subTest(action=action, case=case):
                    cloud = adm2_cloud()
                    mutate(cloud)
                    with self.assertRaisesRegex(MODULE.Refused, reason):
                        self.release(cloud, action)
                    self.assertEqual(cloud.writes, [])
        self.assertEqual(self.release(adm2_cloud(), "rollout", dry_run=True)["previousRevision"], ADM2)
        self.assertEqual(self.release(adm2_cloud(), "retire", dry_run=True)["retired"], STALE)
        with self.assertRaisesRegex(MODULE.Refused, "rollback-target-ambiguous"):
            self.release(adm2_cloud(), "rollback")

    def test_lookalike_names_and_staged_shapes_still_refuse(self):
        for name in (MODULE.APP + "--gwon-a8b1802-adm3", "ca-api-private-other--gwon-a8b1802-adm2",
                     ADM2.upper(), ADM2 + "x", MODULE.APP + "--gw-a8b1802-adm2"):
            for action in ("rollout", "retire", "rollback"):
                with self.subTest(name=name, action=action):
                    cloud = adm2_cloud()
                    cloud.app["properties"]["configuration"]["ingress"]["traffic"] = [
                        {"revisionName": name, "weight": 100}]
                    with self.assertRaisesRegex(MODULE.Refused, "serving-traffic-not-exact"):
                        self.release(cloud, action)
                    self.assertEqual(cloud.writes, [])
        cloud = adm2_cloud()
        cloud.app["properties"]["configuration"]["ingress"]["traffic"].append(
            {"revisionName": STALE[0], "weight": 0, "label": MODULE.PROOF_LABEL})
        with self.assertRaisesRegex(MODULE.Refused, "serving-traffic-not-exact"):
            self.release(cloud, "retire")
        cloud = adm2_cloud(stale=False)
        with self.assertRaisesRegex(MODULE.Refused, "stage-from-exception-revision"):
            self.release(cloud, "stage", AI4IA_APPS_PROOF_OWNER_OID="0" * 8 + "-0000-0000-0000-" + "0" * 12)
        self.assertEqual(cloud.writes, [])

    def test_retire_deactivates_exactly_the_two_stale_revisions(self):
        cloud = adm2_cloud()
        result = self.release(cloud, "retire")
        self.assertEqual((result["revision"], result["retired"]), (ADM2, STALE))
        self.assertEqual(cloud.writes, [{"deactivate": name} for name in STALE])
        self.assertTrue(cloud.revisions[ADM2]["properties"]["active"])
        self.assertEqual(cloud.traffic(), [{"revisionName": ADM2, "weight": 100}])
        with self.assertRaisesRegex(MODULE.Refused, "deactivate-out-of-scope"):
            MODULE.Azure.__new__(MODULE.Azure).deactivate(ADM2, STALE[0])

    def test_rollout_carries_admins_and_durable_workflows_then_rollback_picks_adm2(self):
        cloud = adm2_cloud()
        self.release(cloud, "retire")
        cloud.writes.clear()
        result = self.release(cloud)
        self.assertEqual((result["previousRevision"], result["revision"]), (ADM2, NEW))
        env = cloud.revisions[NEW]["properties"]["template"]["containers"][0]["env"]
        self.assertIn(ADMINS, env)
        self.assertIn(DURABLE, env)
        self.assertEqual(cloud.traffic(), [{"revisionName": NEW, "weight": 100}])
        self.assertTrue(cloud.revisions[ADM2]["properties"]["active"])
        cloud.writes.clear()
        back = self.release(cloud, "rollback")
        self.assertEqual((back["previousRevision"], back["revision"]), (NEW, ADM2))
        self.assertEqual(cloud.writes, [{"properties": {"configuration": {"ingress": {
            "traffic": [{"revisionName": ADM2, "weight": 100}]}}}}])
        # The exception is never a retire target once it stops serving.
        self.release(cloud, "rollback")
        with self.assertRaisesRegex(MODULE.Refused, "retire-target-out-of-scope"):
            self.release(cloud, "retire")
        self.assertTrue(cloud.revisions[ADM2]["properties"]["active"])

    def test_rollback_to_adm2_refuses_when_its_pins_or_derivation_break(self):
        cases = {
            "exception-revision-image": lambda cloud: cloud.revisions[ADM2]["properties"]["template"]
            ["containers"][0].__setitem__("image", IMAGE),
            "exception-revision-admins": lambda cloud: self.adm2_env(cloud).pop(-2),
            "exception-revision-template-drift": lambda cloud: cloud.app["properties"]["template"]
            ["scale"].__setitem__("maxReplicas", 5),
            "rollback-target-unavailable": lambda cloud: cloud.revisions[ADM2]["properties"]
            .__setitem__("healthState", "Unhealthy"),
        }
        for reason, mutate in cases.items():
            with self.subTest(reason=reason):
                cloud = adm2_cloud(stale=False)
                self.release(cloud)
                cloud.writes.clear()
                mutate(cloud)
                with self.assertRaisesRegex(MODULE.Refused, reason):
                    self.release(cloud, "rollback")
                self.assertEqual(cloud.writes, [])
        lookalike = MODULE.APP + "--gwon-a8b1802-adm3"
        cloud = adm2_cloud(stale=False)
        self.release(cloud)
        cloud.revisions[lookalike] = cloud.revisions.pop(ADM2)
        cloud.revisions[lookalike]["name"] = lookalike
        with self.assertRaisesRegex(MODULE.Refused, "rollback-target-unavailable"):
            self.release(cloud, "rollback")


class SecretEnvProjectionTests(Base):
    SECRET = {"name": "AI4IA_SYNTHETIC_SECRET", "secretRef": "synthetic-secret"}

    def setUp(self):
        patcher = mock.patch.object(MODULE, "EXCEPTION_ADMIN_SUBJECTS_SHA256",
                                    hashlib.sha256(SYNTHETIC_ADMINS.encode("utf-8")).hexdigest())
        patcher.start()
        self.addCleanup(patcher.stop)

    def pair(self, desired_row, revision_row):
        desired, revision = template("gwon-aaaaaaa-1"), template("gwon-aaaaaaa-1")
        for value, row in ((desired, desired_row), (revision, revision_row)):
            if row is not None:
                value["containers"][0]["env"].append(deepcopy(row))
        return desired, revision

    def test_empty_value_beside_secret_ref_matches_the_revision_projection_both_ways(self):
        desired, revision = self.pair({**self.SECRET, "value": ""}, self.SECRET)
        self.assertTrue(MODULE.same_template(desired, revision))
        self.assertTrue(MODULE.same_template(revision, desired))
        self.assertIn("value", desired["containers"][0]["env"][-1])

    def test_other_secret_env_differences_still_drift(self):
        for desired_row, revision_row in (
            ({**self.SECRET, "value": "x"}, self.SECRET),
            ({**self.SECRET, "value": ""}, {**self.SECRET, "secretRef": "synthetic-other"}),
            ({"name": self.SECRET["name"], "value": ""}, None),
            ({**self.SECRET, "value": None}, self.SECRET),
            ({**self.SECRET, "value": "", "secretRef": ""}, {"name": self.SECRET["name"], "secretRef": ""}),
        ):
            with self.subTest(desired=desired_row, revision=revision_row):
                desired, revision = self.pair(desired_row, revision_row)
                self.assertFalse(MODULE.same_template(desired, revision))
                self.assertFalse(MODULE.same_template(revision, desired))

    def test_exception_pin_accepts_the_native_shape_and_still_refuses_drift(self):
        for drift in (False, True):
            with self.subTest(drift=drift):
                cloud = adm2_cloud()
                cloud.app["properties"]["template"]["containers"][0]["env"].append({**self.SECRET, "value": ""})
                cloud.revisions[ADM2]["properties"]["template"]["containers"][0]["env"].append(dict(self.SECRET))
                if drift:
                    cloud.app["properties"]["template"]["scale"]["maxReplicas"] = 5
                    with self.assertRaisesRegex(MODULE.Refused, "exception-revision-template-drift"):
                        self.release(cloud, "retire")
                    self.assertEqual(cloud.writes, [])
                else:
                    self.assertEqual(self.release(cloud, "retire")["retired"], STALE)

    def test_rollout_desired_template_check_accepts_the_native_shape(self):
        cloud = Cloud()
        cloud.app["properties"]["template"]["containers"][0]["env"].append({**self.SECRET, "value": ""})
        cloud.revisions[SERVING]["properties"]["template"]["containers"][0]["env"].append(dict(self.SECRET))
        result = self.release(cloud)
        self.assertEqual(result["revision"], NEW)
        self.assertIn(self.SECRET, cloud.revisions[NEW]["properties"]["template"]["containers"][0]["env"])
        cloud = Cloud()
        cloud.app["properties"]["template"]["containers"][0]["env"].append({**self.SECRET, "value": "x"})
        cloud.revisions[SERVING]["properties"]["template"]["containers"][0]["env"].append(dict(self.SECRET))
        with self.assertRaisesRegex(MODULE.Refused, "desired-template-drift"):
            self.release(cloud)
        self.assertEqual(cloud.writes, [])


class AvatarReleaseTests(Base):
    def setUp(self):
        self.cloud = Cloud()
        self.base = self.cloud.app["properties"]["template"]
        self.approval = {
            "profile": "avatar-use-v1", "receiptSha256": MODULE.digest(RECEIPT),
            "claim": "roles", "value": "synthetic-gallery-member",
            "voiceOrigin": "wss://synthetic-private.azure-api.net",
            "model": "gpt-realtime", "liveMaxSeconds": 90, "previewCopy": False,
        }
        self.env = {
            "GITHUB_SHA": RECEIPT["sourceCommit"], "AI4IA_RELEASE_SOURCE_SHA": RECEIPT["sourceCommit"],
            "AI4IA_RELEASE_PROVISION": "false", "AI4IA_PRIVATE_STEP": "foundation", "AI4IA_DEPLOYMENT_ENABLED": "false",
            "MEDIA_EXTRA_RELEASE_INPUTS": "false", "AI4IA_WEB_CUSTOM_DOMAIN": "synthetic.example.test",
        }
        self.original_policy = {"version": 1, "domains": {"tools": {"default": {"allow": ["unscoped_service"]}}}}
        config = {
            "AI4IA_ENV": "prod", "AI4IA_AUTH_PROVIDER": "entra", "AI4IA_ALLOW_DEV_AUTH": "False",
            "AI4IA_SESSION_STORE": "cosmos", "AI4IA_GROUP_POLICY_ENABLED": "True",
            "AI4IA_GROUP_POLICY_JSON": json.dumps(self.original_policy), "AI4IA_HARD_QUOTA_ENABLED": "False",
            "AI4IA_IMAGE_BLOB_ACCOUNT_URL": "https://synthetic.blob.core.windows.net/",
            "AI4IA_PHOTO_AVATAR_BLOB_ACCOUNT_URL": "https://synthetic.blob.core.windows.net/",
            "AI4IA_PHOTO_AVATAR_BLOB_CONTAINER": "avatars", "AI4IA_VOICE_DEFAULT_PROVIDER": "azure_openai",
        }
        self.base["containers"][0]["env"].extend({"name": k, "value": v} for k, v in config.items())
        self.cloud.revisions[SERVING]["properties"]["template"] = deepcopy(self.base)
        self.enterContext(patch.object(MODULE.PROVENANCE, "run_bounded",
                                       return_value=json.dumps({"object": {"sha": "a" * 40}}).encode()))

    def options(self, **changes):
        packet = {**self.approval, **changes}
        return {**self.env, "MEDIA_PROFILE": packet["profile"], "MEDIA_APPROVAL": json.dumps(packet)}

    def test_signed_owner_modes_are_separate_and_rollback_never_reactivates(self):
        for create in (False, True):
            cloud = deepcopy(self.cloud)
            args = self.options(profile="avatar-text-v1" if create else "avatar-use-v1", previewCopy=create)
            result = self.release(cloud, dry_run=True, **args)
            self.assertEqual(cloud.writes, [])
            self.assertNotIn(self.approval["value"], json.dumps(result))
            self.assertNotIn(self.approval["voiceOrigin"], json.dumps(result))
            applied = self.release(cloud, binding=result["media"]["previewBinding"], **args)
            self.assertEqual(applied["media"], result["media"])
            rows = MODULE.env_rows(cloud.revisions[NEW]["properties"]["template"])
            self.assertEqual(rows["AI4IA_SPEECH_TRANSPORT"]["value"], "apps_gateway")
            self.assertEqual(rows["AI4IA_VOICE_PROVIDER_ALLOWLIST"]["value"], "speech_voice_live")
            self.assertEqual(rows["AI4IA_REALTIME_ALLOWED_ORIGINS"]["value"], "https://synthetic.example.test")
            self.assertEqual(rows["AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS"]["value"], "90")
            self.assertEqual(rows["AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED"]["value"], str(create).lower())
            self.assertEqual(rows["AI4IA_APPS_AVATAR_DELETE_ENABLED"]["value"], "false")
            self.assertEqual(rows["AI4IA_APPS_SPEECH_AVATAR_ONLY"]["value"], "true")
            self.assertFalse(any(k.startswith("AI4IA_APPS_VIDEO_") for k in rows))
            policy = json.loads(rows["AI4IA_GROUP_POLICY_JSON"]["value"])
            domain = policy["domains"].pop("avatars")
            self.assertEqual(policy, self.original_policy)
            self.assertEqual(domain["default"], {"allow": []})
            self.assertEqual(domain["mappings"], [{
                "claim": "roles", "value": self.approval["value"], "allow": ["use", "create"] if create else ["use"],
            }])
            domain = {"AI4IA_WEB_CUSTOM_DOMAIN": self.env["AI4IA_WEB_CUSTOM_DOMAIN"]}
            # An ordinary release would carry the validated rows without a media receipt;
            # retiring would commit them. Rollback is the avatar-off path until then.
            self.assertNotIn("media", self.release(cloud, dry_run=True, GITHUB_RUN_ID="457", **domain))
            self.assertEqual(self.release(cloud, "retire", dry_run=True, **domain)["retired"], [SERVING])
            self.assertEqual(self.release(cloud, "rollback")["revision"], SERVING)
            with self.assertRaisesRegex(MODULE.Refused, "rollback-cannot-enable-avatar"):
                self.release(cloud, "rollback")
            with self.assertRaisesRegex(MODULE.Refused, "desired-template-drift"):
                self.release(cloud, dry_run=True, GITHUB_RUN_ID="457")
            self.release(cloud, "retire")
            self.assertTrue(self.release(cloud, dry_run=True, GITHUB_RUN_ID="457")["dryRun"])
            for template in (cloud.app["properties"]["template"], cloud.revisions[NEW]["properties"]["template"]):
                row = MODULE.env_rows(template)["AI4IA_GROUP_POLICY_JSON"]
                changed = json.loads(row["value"])
                del changed["domains"]["tools"]
                row["value"] = json.dumps(changed, separators=(",", ":"))
            with self.assertRaisesRegex(MODULE.Refused, "desired-template-drift"):
                self.release(cloud, dry_run=True, GITHUB_RUN_ID="457")

    def test_avatar_approval_cannot_float_between_profiles_or_previewed_settings(self):
        base = self.options()
        binding = self.release(self.cloud, dry_run=True, **base)["media"]["previewBinding"]
        for overrides in (
            {"MEDIA_PROFILE": "avatar-text-v1"}, {"MEDIA_PROFILE": MODULE.VIDEO_PROFILE},
            self.options(profile="avatar-text-v1", previewCopy=True), self.options(liveMaxSeconds=91),
            self.options(value="other"), self.options(receiptSha256="f" * 64),
            {"AI4IA_WEB_CUSTOM_DOMAIN": "different.example.test"},
        ):
            with self.subTest(change=overrides), self.assertRaises(MODULE.Refused):
                self.release(self.cloud, binding=binding, **{**base, **overrides})
        self.assertEqual(self.cloud.writes, [])
        self.release(self.cloud, binding=binding, **base)
        self.assertEqual(len(self.cloud.writes), 2)

    def test_avatar_release_is_verified_non_video_and_keeps_its_media_receipt(self):
        for profile in MODULE.AVATAR_PROFILES:
            cloud = deepcopy(self.cloud)
            create = profile == "avatar-text-v1"
            args = self.options(profile=profile, previewCopy=create)
            binding = self.release(cloud, dry_run=True, **args)["media"]["previewBinding"]
            media = self.release(cloud, binding=binding, **args)["media"]
            self.assertEqual(set(media), {"profile", "model", "liveMaxSeconds", "previewCopy",
                                          "addedEnv", "changedEnv", "previewBinding"})
            self.assertEqual((media["profile"], media["model"], media["liveMaxSeconds"], media["previewCopy"]),
                             (profile, "gpt-realtime", 90, create))
            rows = MODULE.env_rows(cloud.revisions[NEW]["properties"]["template"])
            # The candidate the observation would run in: no video, media or manifest-override row,
            # so AI4IA_APPS_VIDEO_JOBS_MODE keeps its default "off".
            self.assertTrue(MODULE.video_isolated(rows))
            self.assertFalse(MODULE.VIDEO_ENV & rows.keys())
            self.assertTrue(set(media["addedEnv"]) <= rows.keys() and set(media["changedEnv"]) <= rows.keys())
        # The release check names exactly the rows the standalone observation refuses.
        observer = (ROOT / "app" / "api" / "src" / "ai4ia_api" / "video_jobs" / "observe_headers.py").read_text(
            encoding="utf-8")
        self.assertIn('startswith(("AI4IA_APPS_VIDEO_", "AI4IA_APPS_MEDIA_"))', observer)
        self.assertIn('== "AI4IA_APPS_GATEWAY_CONFIG_PATH"', observer)
        self.assertEqual(MODULE.VIDEO_ISOLATION_PREFIXES, ("AI4IA_APPS_VIDEO_", "AI4IA_APPS_MEDIA_"))
        for name in ("AI4IA_APPS_VIDEO_JOBS_MODE", "ai4ia_apps_media_attribution_features",
                     "AI4IA_APPS_GATEWAY_CONFIG_PATH"):
            self.assertFalse(MODULE.video_isolated({name: {}}))

    def with_rows(self, cloud, revision=SERVING, **values):
        for source in (cloud.app["properties"]["template"], cloud.revisions[revision]["properties"]["template"]):
            settings = source["containers"][0]["env"]
            settings[:] = [r for r in settings if r["name"] not in values] + [
                {"name": k, "value": v} for k, v in values.items() if v is not None]
        return cloud

    def test_admins_selector_names_the_existing_designation_without_copying_it(self):
        tenant, first, second = (f"00000000-0000-4000-8000-00000000000{n}" for n in ("a", "b", "c"))
        designated = {"AI4IA_ENTRA_TENANT_ID": tenant, "AI4IA_ADMIN_SUBJECTS": f"{first}, {second}"}
        admins = {"profile": "avatar-text-v1", "previewCopy": True, "claim": "admins", "value": "AI4IA_ADMIN_SUBJECTS"}
        args = self.options(**admins)
        cloud = self.with_rows(deepcopy(self.cloud), **designated)
        binding = self.release(cloud, dry_run=True, **args)["media"]["previewBinding"]
        result = self.release(cloud, binding=binding, **args)
        self.assertFalse({tenant, first, second} & set(json.dumps(result).replace('"', " ").split()))
        rows = MODULE.env_rows(cloud.revisions[NEW]["properties"]["template"])
        self.assertEqual(json.loads(rows["AI4IA_GROUP_POLICY_JSON"]["value"])["domains"]["avatars"]["mappings"], [
            {"claim": "admins", "value": "AI4IA_ADMIN_SUBJECTS", "allow": ["use", "create"]},
        ])
        self.assertEqual(rows["AI4IA_ADMIN_SUBJECTS"], {"name": "AI4IA_ADMIN_SUBJECTS", "value": f"{first}, {second}"})
        for changes, values in (
            ({"value": "subject"}, designated), ({"value": first}, designated), ({"claim": "subject"}, designated),
            ({}, {**designated, "AI4IA_ADMIN_SUBJECTS": None}), ({}, {**designated, "AI4IA_ADMIN_SUBJECTS": ""}),
            ({}, {**designated, "AI4IA_ADMIN_SUBJECTS": f"{first},"}),
            ({}, {**designated, "AI4IA_ADMIN_SUBJECTS": "synthetic-admin@example.invalid"}),
            ({}, {**designated, "AI4IA_ADMIN_SUBJECTS": first.upper()}),
            ({}, {**designated, "AI4IA_ENTRA_TENANT_ID": None}), ({}, {**designated, "AI4IA_ENTRA_TENANT_ID": "common"}),
        ):
            cloud = self.with_rows(deepcopy(self.cloud), **values)
            with self.subTest(changes=changes, values=values), self.assertRaises(MODULE.Refused):
                self.release(cloud, dry_run=True, **self.options(**{**admins, **changes}))
            self.assertEqual(cloud.writes, [])

    def applied(self, cloud, **changes):
        args = self.options(**changes)
        binding = self.release(cloud, dry_run=True, **args)["media"]["previewBinding"]
        self.release(cloud, binding=binding, **args)
        return cloud

    def committed(self, cloud, **changes):
        """An applied profile whose avatar-off revision has been retired."""
        self.applied(cloud, **changes)
        self.assertEqual(self.release(cloud, "retire", **self.domain)["retired"], [SERVING])
        return cloud

    @property
    def domain(self):
        return {"AI4IA_WEB_CUSTOM_DOMAIN": self.env["AI4IA_WEB_CUSTOM_DOMAIN"]}

    def test_admin_text_target_keeps_its_media_receipt_and_strict_admission(self):
        tenant, first = (f"00000000-0000-4000-8000-00000000000{n}" for n in ("a", "b"))
        cloud = self.with_rows(deepcopy(self.cloud), AI4IA_ENTRA_TENANT_ID=tenant, AI4IA_ADMIN_SUBJECTS=first)
        target = self.options(profile="avatar-text-v1", previewCopy=True, claim="admins",
                              value="AI4IA_ADMIN_SUBJECTS", liveMaxSeconds=60)
        self.assertEqual(set(json.loads(target["MEDIA_APPROVAL"])), {
            "profile", "receiptSha256", "claim", "value", "voiceOrigin", "model", "liveMaxSeconds", "previewCopy"})
        for override in (
            {"MEDIA_APPROVAL": ""}, {"MEDIA_APPROVAL": target["MEDIA_APPROVAL"].ljust(4097)}, {"MEDIA_PROFILE": ""},
            {"MEDIA_PROFILE": "avatar-web-v1"}, {"MEDIA_PROFILE": "avatar-use-v1"}, {"AI4IA_PRIVATE_STEP": "blob"},
            {"AI4IA_RELEASE_PROVISION": "true"}, {"AI4IA_DEPLOYMENT_ENABLED": "true"},
            {"MEDIA_EXTRA_RELEASE_INPUTS": "true"}, {"AI4IA_RELEASE_SOURCE_SHA": "b" * 40},
            {"GITHUB_SHA": "b" * 40}, {"binding": "without-preview"},
        ):
            with self.subTest(override=override), self.assertRaises(MODULE.Refused):
                self.release(cloud, dry_run=True, **{**target, **override})
        for action in ("rollback", "retire", "stage"):
            with self.subTest(action=action), self.assertRaisesRegex(MODULE.Refused, "media-profile-admission"):
                self.release(cloud, action, dry_run=True, **target)
        self.assertEqual(cloud.writes, [])
        self.assertTrue(self.release(cloud, dry_run=True, **{
            **target, "MEDIA_APPROVAL": target["MEDIA_APPROVAL"].ljust(4096)})["dryRun"])
        preview = self.release(cloud, dry_run=True, **target)
        applied = self.release(cloud, binding=preview["media"]["previewBinding"], **target)
        self.assertEqual(applied["media"], preview["media"])
        self.assertEqual({k: v for k, v in applied["media"].items() if k != "previewBinding"}, {
            "profile": "avatar-text-v1", "model": "gpt-realtime", "liveMaxSeconds": 60, "previewCopy": True,
            "addedEnv": [
                "AI4IA_APPS_AVATAR_DELETE_ENABLED", "AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS",
                "AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED", "AI4IA_APPS_SPEECH_AVATAR_ONLY",
                "AI4IA_PHOTO_AVATARS_ENABLED", "AI4IA_REALTIME_ALLOWED_ORIGINS", "AI4IA_SPEECH_APPS_MODEL",
                "AI4IA_SPEECH_APPS_REALTIME_ORIGIN", "AI4IA_SPEECH_TRANSPORT", "AI4IA_SPEECH_VOICE_LIVE_ENABLED",
            ],
            # The policy row changes only when no equal avatars domain exists yet.
            "changedEnv": ["AI4IA_GROUP_POLICY_JSON", "AI4IA_VOICE_DEFAULT_PROVIDER", "AI4IA_VOICE_PROVIDER_ALLOWLIST"],
        })
        self.assertRegex(applied["media"]["previewBinding"], r"\A[0-9]{10}:[a-f0-9]{64}\Z")
        rows = MODULE.env_rows(cloud.revisions[NEW]["properties"]["template"])
        self.assertTrue(MODULE.video_isolated(rows))
        self.assertEqual({name: rows[name]["value"] for name in (
            "AI4IA_APPS_AVATAR_DELETE_ENABLED", "AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS",
            "AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED", "AI4IA_APPS_SPEECH_AVATAR_ONLY")},
            {"AI4IA_APPS_AVATAR_DELETE_ENABLED": "false", "AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS": "60",
             "AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED": "true", "AI4IA_APPS_SPEECH_AVATAR_ONLY": "true"})
        self.assertEqual(json.loads(rows["AI4IA_GROUP_POLICY_JSON"]["value"])["domains"]["avatars"], {
            "default": {"allow": []},
            "mappings": [{"claim": "admins", "value": "AI4IA_ADMIN_SUBJECTS", "allow": ["use", "create"]}]})
        self.assertFalse({tenant, first} & set(json.dumps(applied).replace('"', " ").split()))
        self.assertEqual(len(cloud.writes), 2)

    def test_console_output_withholds_only_the_media_preview_binding(self):
        tenant, first = (f"00000000-0000-4000-8000-00000000000{n}" for n in ("a", "b"))
        cloud = self.with_rows(deepcopy(self.cloud), AI4IA_ENTRA_TENANT_ID=tenant, AI4IA_ADMIN_SUBJECTS=first)
        target = self.options(profile="avatar-text-v1", previewCopy=True, claim="admins",
                              value="AI4IA_ADMIN_SUBJECTS", liveMaxSeconds=60)
        console, kept = self.printed(cloud, dry_run=True, **target)
        binding = kept["media"]["previewBinding"]
        self.assertRegex(binding, r"\A[0-9]{10}:[a-f0-9]{64}\Z")
        self.assertNotIn(binding, console)
        shown = json.loads(console)
        self.assertEqual(shown["media"]["previewBinding"], MODULE.CONSOLE_REDACTED)
        self.assertEqual(shown, {**kept, "media": {**kept["media"], "previewBinding": MODULE.CONSOLE_REDACTED}})
        # The artifact's binding is still the one the rollout must name.
        console, kept = self.printed(cloud, binding=binding, **target)
        self.assertEqual(kept["media"]["previewBinding"], binding)
        self.assertNotIn(binding, console)
        self.assertEqual(len(cloud.writes), 2)
        # Control: output without a media receipt is printed exactly as retained.
        console, kept = self.printed(deepcopy(self.cloud), dry_run=True)
        self.assertNotIn("media", kept)
        self.assertEqual(console, json.dumps(kept, sort_keys=True) + "\n")

    def test_the_typed_binding_is_read_only_from_this_exact_dispatch_event(self):
        tenant, first = (f"00000000-0000-4000-8000-00000000000{n}" for n in ("a", "b"))
        cloud = self.with_rows(deepcopy(self.cloud), AI4IA_ENTRA_TENANT_ID=tenant, AI4IA_ADMIN_SUBJECTS=first)
        target = self.options(profile="avatar-text-v1", previewCopy=True, claim="admins",
                              value="AI4IA_ADMIN_SUBJECTS", liveMaxSeconds=60)
        with self.assertRaisesRegex(MODULE.Refused, "^media-binding$"):
            self.release(cloud, dry_run=True, binding="1792860000:" + "f" * 64, **target)
        binding = self.release(cloud, dry_run=True, **target)["media"]["previewBinding"]
        exact = {"operation": "apps-rollout", "media_profile": "avatar-text-v1", "preview_binding": binding}
        refused = [
            ("media-binding", {}),
            ("dispatch-binding-in-environment", {"binding": binding, "MEDIA_BINDING": binding}),
            ("dispatch-binding-in-environment", {"binding": binding, "MEDIA_BINDING": ""}),
            ("release-admission", {"binding": binding, "GITHUB_EVENT_NAME": "push"}),
            ("media-profile-admission", {"binding": binding, "AI4IA_DEPLOYMENT_ENABLED": "true"}),
            *(("dispatch-event", {"event": event}) for event in (
                [], {}, {"inputs": None}, {"inputs": [exact]},
                {"inputs": {**exact, "operation": "apps-preview"}}, {"inputs": {**exact, "operation": "apps-rollback"}},
                {"inputs": {key: value for key, value in exact.items() if key != "operation"}},
                {"inputs": {**exact, "media_profile": "avatar-use-v1"}},
                {"inputs": {key: value for key, value in exact.items() if key != "media_profile"}},
                *({"inputs": {**exact, "preview_binding": bad}} for bad in (None, 1792860000, [binding])),
            )),
        ]
        with tempfile.TemporaryDirectory() as directory:
            for name, data in (("absent", None), ("text", b"not json"),
                               ("duplicate", b'{"inputs": {}, "inputs": ' + json.dumps(exact).encode() + b"}"),
                               ("oversized", json.dumps({"inputs": exact}).encode() + b" " * MODULE.EVENT_LIMIT)):
                if data is not None:
                    (Path(directory) / name).write_bytes(data)
                refused.append(("dispatch-event", {"GITHUB_EVENT_PATH": str(Path(directory) / name)}))
            refused.append(("dispatch-event", {"GITHUB_EVENT_PATH": ""}))
            for reason, change in refused:
                with self.subTest(reason=reason, change=change), self.assertRaisesRegex(MODULE.Refused, f"^{reason}$"):
                    self.release(cloud, **{**target, **change})
        self.assertEqual(cloud.writes, [])
        # Other operations stay fail-closed on a typed binding.
        for action in ("rollout", "rollback", "retire", "stage", "promote", "discard"):
            with self.subTest(action=action), self.assertRaisesRegex(MODULE.Refused, "^media-profile-required$"):
                self.release(deepcopy(self.cloud), action, binding=binding)
        # Control: the identical binding in the exact dispatch event applies.
        applied = self.release(cloud, event={"inputs": exact}, **target)
        self.assertEqual((applied["media"]["previewBinding"], len(cloud.writes)), (binding, 2))

    def test_ordinary_releases_carry_only_a_still_valid_avatar_projection(self):
        settled = self.committed(deepcopy(self.cloud), profile="avatar-text-v1", previewCopy=True)
        cloud = deepcopy(settled)
        later = MODULE.APP + "--gwon-aaaaaaa-457"
        receipt = {**RECEIPT, "image": IMAGE[:-64] + "f" * 64}
        carried = self.release(cloud, GITHUB_RUN_ID="457", receipt=receipt, **self.domain)
        self.assertNotIn("media", carried)
        self.assertEqual((carried["revision"], carried["removedEnv"]), (later, []))
        rows = MODULE.env_rows(cloud.revisions[later]["properties"]["template"])
        self.assertEqual(rows, MODULE.env_rows(cloud.revisions[NEW]["properties"]["template"]))
        self.assertTrue(MODULE.video_isolated(rows) and MODULE.AVATAR_ROWS <= rows.keys())
        # Rollback between identical avatar settings works in both directions.
        self.assertEqual(self.release(cloud, "rollback")["revision"], NEW)
        self.assertEqual(self.release(cloud, "rollback")["revision"], later)
        # As after any ordinary rollback, retiring the newer revision leaves its template as drift.
        self.assertEqual(self.release(cloud, "rollback")["revision"], NEW)
        self.assertEqual(self.release(cloud, "retire", **self.domain)["retired"], [later])
        with self.assertRaisesRegex(MODULE.Refused, "desired-template-drift"):
            self.release(cloud, dry_run=True, GITHUB_RUN_ID="458", **self.domain)
        policy = json.loads(MODULE.env_rows(settled.app["properties"]["template"])["AI4IA_GROUP_POLICY_JSON"]["value"])

        def avatars(**mapping):
            changed = deepcopy(policy)
            changed["domains"]["avatars"]["mappings"][0].update(mapping)
            return json.dumps(changed, separators=(",", ":"))

        for values in (
            {"AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS": "3601"}, {"AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS": "090"},
            {"AI4IA_APPS_AVATAR_DELETE_ENABLED": "true"}, {"AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED": "false"},
            {"AI4IA_SPEECH_APPS_MODEL": "gpt-realtime-mini"}, {"AI4IA_PHOTO_AVATARS_ENABLED": None},
            {"AI4IA_SPEECH_APPS_REALTIME_ORIGIN": "wss://speech.services.ai.azure.com"},
            {"AI4IA_REALTIME_ALLOWED_ORIGINS": "https://other.example.test"},
            {"AI4IA_SPEECH_TRANSPORT": "legacy_gateway"}, {"AI4IA_VOICE_DEFAULT_PROVIDER": "azure_openai"},
            {"AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES": ""}, {"AI4IA_GROUP_POLICY_ENABLED": "False"},
            {"AI4IA_GROUP_POLICY_JSON": avatars(allow=["use", "create", "delete"])},
            {"AI4IA_GROUP_POLICY_JSON": avatars(value="*")},
        ):
            tampered = self.with_rows(deepcopy(settled), NEW, **values)
            with self.subTest(values=values):
                with self.assertRaisesRegex(MODULE.Refused, "avatar-carry-unverified"):
                    self.release(tampered, dry_run=True, GITHUB_RUN_ID="457", **self.domain)
                with self.assertRaisesRegex(MODULE.Refused, "keep-avatar-rollback"):
                    self.release(tampered, "retire", dry_run=True, **self.domain)
                self.assertEqual(tampered.writes, settled.writes)
        # The same rows no longer match once the configured web origin moves.
        for action, reason in (("rollout", "avatar-carry-unverified"), ("retire", "keep-avatar-rollback")):
            with self.assertRaisesRegex(MODULE.Refused, reason):
                self.release(deepcopy(settled), action, dry_run=True, GITHUB_RUN_ID="457",
                             AI4IA_WEB_CUSTOM_DOMAIN="other.example.test")
            self.assertTrue(self.release(deepcopy(settled), action, dry_run=True, GITHUB_RUN_ID="457",
                                         **self.domain)["dryRun"])

    def test_carried_admins_rows_need_the_designation_to_still_validate(self):
        tenant, first = (f"00000000-0000-4000-8000-00000000000{n}" for n in ("a", "b"))
        designated = {"AI4IA_ENTRA_TENANT_ID": tenant, "AI4IA_ADMIN_SUBJECTS": first}
        settled = self.committed(self.with_rows(deepcopy(self.cloud), **designated),
                                 claim="admins", value="AI4IA_ADMIN_SUBJECTS")
        self.assertTrue(self.release(deepcopy(settled), dry_run=True, GITHUB_RUN_ID="457", **self.domain)["dryRun"])
        for values in ({"AI4IA_ADMIN_SUBJECTS": "synthetic-admin@example.invalid"},
                       {"AI4IA_ADMIN_SUBJECTS": None}, {"AI4IA_ENTRA_TENANT_ID": "common"}):
            tampered = self.with_rows(deepcopy(settled), NEW, **values)
            with self.subTest(values=values), self.assertRaisesRegex(MODULE.Refused, "avatar-carry-unverified"):
                self.release(tampered, dry_run=True, GITHUB_RUN_ID="457", **self.domain)

    def test_rollback_never_enables_or_changes_avatar_settings(self):
        settled = self.committed(deepcopy(self.cloud))
        self.release(settled, GITHUB_RUN_ID="457", **self.domain)
        self.assertEqual(self.release(deepcopy(settled), "rollback")["revision"], NEW)
        for name, value in (("AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS", "91"), ("AI4IA_ADMIN_SUBJECTS", ""),
                            ("AI4IA_VOICE_PROVIDER_ALLOWLIST", "azure_openai,speech_voice_live"),
                            ("AI4IA_GROUP_POLICY_JSON", "{}")):
            cloud = deepcopy(settled)
            settings = cloud.revisions[NEW]["properties"]["template"]["containers"][0]["env"]
            settings[:] = [r for r in settings if r["name"] != name] + [{"name": name, "value": value}]
            with self.subTest(name=name), self.assertRaisesRegex(MODULE.Refused, "rollback-cannot-enable-avatar"):
                self.release(cloud, "rollback")
            self.assertEqual(cloud.writes, settled.writes)

    def test_no_widening_legacy_endpoints_or_conflicting_policy(self):
        for change in (
            {"claim": "subject", "value": "a" * 64}, {"value": "*"}, {"claim": "groups"}, {"model": "unoffered"},
            {"model": "gpt-realtime-mini"}, {"model": "gpt-realtime-2.1"},
            {"voiceOrigin": "wss://speech.services.ai.azure.com"}, {"voiceOrigin": "wss://other.azure-api.net/path"},
            {"previewCopy": True}, {"profile": "avatar-text-v1"}, {"delete": True},
            {"liveMaxSeconds": False}, {"liveMaxSeconds": 3601}, {"liveMaxSeconds": 0},
        ):
            with self.subTest(change=change), self.assertRaises(MODULE.Refused):
                self.release(self.cloud, dry_run=True, **self.options(**change))
        for key, value in (
            ("AI4IA_GROUP_POLICY_ENABLED", "False"),
            ("AI4IA_GROUP_POLICY_JSON", '{"domains":{"avatars":{"default":{"allow":["use"]}}}}'),
            ("AI4IA_GROUP_POLICY_JSON", '{"domains":{"zones":{"default":{"allow":["us"]}}}}'),
            ("AI4IA_PHOTO_AVATAR_BLOB_ACCOUNT_URL", "https://other.blob.core.windows.net/"),
            ("AI4IA_PHOTO_AVATAR_BLOB_CONTAINER", "other"),
            ("AI4IA_APPS_AVATAR_DELETE_ENABLED", "true"),
            ("AI4IA_APPS_VIDEO_JOBS_MODE", "paid"),
            (MODULE.VIDEO_WINDOW, ""),
            ("AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES", ""),
            ("AI4IA_APPS_GATEWAY_CONFIG_PATH", ""),
            ("AI4IA_SPEECH_TRANSPORT", "legacy_gateway"),
        ):
            cloud = deepcopy(self.cloud)
            for source in (cloud.app["properties"]["template"], cloud.revisions[SERVING]["properties"]["template"]):
                settings = source["containers"][0]["env"]
                settings[:] = [r for r in settings if r["name"] != key] + [{"name": key, "value": value}]
            with self.subTest(key=key), self.assertRaises(MODULE.Refused):
                self.release(cloud, dry_run=True, **self.options())
            self.assertEqual(cloud.writes, [])
        self.assertEqual(self.cloud.writes, [])


class VideoOverAvatarReleaseTests(Base):
    """The signed video window beside the restored admin avatar-text-v1 60-second profile, unchanged."""
    TENANT, ADMIN, ROLE, NOW = (getattr(VideoQualificationReleaseTests, name) for name in ("TENANT", "ADMIN", "ROLE", "NOW"))
    PILOT = MODULE.APP + "--gwon-aaaaaaa-457"

    def setUp(self):
        VideoQualificationReleaseTests.setUp(self)  # Video approval, grant, clock and main-head doubles.
        self.domain = {"AI4IA_WEB_CUSTOM_DOMAIN": "synthetic.example.test"}
        self.env.update(self.domain)
        for source in (self.base, self.cloud.revisions[SERVING]["properties"]["template"]):
            source["containers"][0]["env"].extend({"name": name, "value": value} for name, value in {
                "AI4IA_PHOTO_AVATAR_BLOB_ACCOUNT_URL": "https://synthetic.blob.core.windows.net/",
                "AI4IA_PHOTO_AVATAR_BLOB_CONTAINER": "avatars", "AI4IA_VOICE_DEFAULT_PROVIDER": "azure_openai",
            }.items())
        self.avatar = {**self.env, "MEDIA_PROFILE": "avatar-text-v1", "MEDIA_APPROVAL": json.dumps({
            "profile": "avatar-text-v1", "receiptSha256": MODULE.digest(RECEIPT), "claim": "admins",
            "value": "AI4IA_ADMIN_SUBJECTS", "voiceOrigin": "wss://synthetic-private.azure-api.net",
            "model": "gpt-realtime", "liveMaxSeconds": 60, "previewCopy": True})}
        binding = self.release(self.cloud, dry_run=True, **self.avatar)["media"]["previewBinding"]
        self.release(self.cloud, binding=binding, **self.avatar)
        self.assertEqual(self.release(self.cloud, "retire", **self.domain)["retired"], [SERVING])
        self.restored = deepcopy(self.cloud.revisions[NEW]["properties"]["template"])
        self.video = {**self.env, "GITHUB_RUN_ID": "457"}

    def tampered(self, **values):
        cloud = deepcopy(self.cloud)
        for source in (cloud.app["properties"]["template"], cloud.revisions[NEW]["properties"]["template"]):
            settings = source["containers"][0]["env"]
            settings[:] = [r for r in settings if r["name"] not in values] + [
                {"name": k, "value": v} for k, v in values.items() if v is not None]
        return cloud

    def test_window_keeps_the_restored_profile_and_rolls_back_to_it(self):
        writes = len(self.cloud.writes)
        preview = self.release(self.cloud, dry_run=True, **self.video)
        self.assertEqual(len(self.cloud.writes), writes)
        applied = self.release(self.cloud, binding=preview["media"]["previewBinding"], **self.video)
        self.assertEqual(applied["media"], preview["media"])
        self.assertEqual(set(applied["media"]), {
            "profile", "release", "models", "startsAt", "expiresAt", "addedEnv", "previewBinding"})
        self.assertEqual((applied["previousRevision"], applied["revision"], applied["removedEnv"]), (NEW, self.PILOT, []))
        self.assertEqual(applied["media"]["addedEnv"], sorted(MODULE.VIDEO_ENV))
        self.assertEqual(applied["media"]["models"], ["fal-minimax-h3-max-turbo"])
        rows = MODULE.env_rows(self.cloud.revisions[self.PILOT]["properties"]["template"])
        # Exactly the serving env plus five rows; the avatar profile is kept, never re-issued.
        self.assertEqual({k: v for k, v in rows.items() if k not in MODULE.VIDEO_ENV}, MODULE.env_rows(self.restored))
        self.assertEqual(rows["AI4IA_APPS_VIDEO_JOBS_PILOT_PRINCIPALS"]["value"], f"{self.TENANT}/{self.ADMIN}")
        self.assertTrue(MODULE.video_isolated(MODULE.env_rows(self.restored)) and not MODULE.video_isolated(rows))
        for sensitive in (self.TENANT, self.ADMIN, self.ROLE):
            self.assertNotIn(sensitive, json.dumps([preview, applied]))
        for action, reason in (("retire", "keep-video-pilot-rollback"),
                               ("rollout", "rollback-video-pilot-before-another-rollout")):
            with self.subTest(action=action), self.assertRaisesRegex(MODULE.Refused, reason):
                self.release(self.cloud, action, GITHUB_RUN_ID="458", **self.domain)
        self.assertEqual(self.release(self.cloud, "rollback")["revision"], NEW)
        self.assertEqual(self.cloud.revisions[NEW]["properties"]["template"], self.restored)
        with self.assertRaisesRegex(MODULE.Refused, "rollback-cannot-enable-video-pilot"):
            self.release(self.cloud, "rollback")
        trial = self.cloud.revisions[self.PILOT]["properties"]["template"]
        marker = MODULE.env_rows(trial)[MODULE.VIDEO_WINDOW]
        marker["name"] = MODULE.VIDEO_WINDOW.lower()
        with self.assertRaisesRegex(MODULE.Refused, "rollback-cannot-enable-video-pilot"):
            self.release(self.cloud, "rollback")
        marker["name"] = MODULE.VIDEO_WINDOW
        with self.assertRaisesRegex(MODULE.Refused, "desired-template-drift"):
            self.release(self.cloud, dry_run=True, GITHUB_RUN_ID="458", **self.domain)
        self.assertEqual(self.release(self.cloud, "retire", **self.domain)["retired"], [self.PILOT])
        later = self.release(self.cloud, GITHUB_RUN_ID="458", **self.domain)
        self.assertNotIn("media", later)
        self.assertEqual(MODULE.env_rows(self.cloud.revisions[later["revision"]]["properties"]["template"]),
                         MODULE.env_rows(self.restored))

    def test_only_the_exact_restored_profile_may_serve_beside_a_window(self):
        policy = json.loads(MODULE.env_rows(self.restored)["AI4IA_GROUP_POLICY_JSON"]["value"])

        def avatars(**mapping):
            changed = deepcopy(policy)
            changed["domains"]["avatars"]["mappings"][0].update(mapping)
            return json.dumps(changed, separators=(",", ":"))

        # Still valid carried profiles; only the window's admins text 60-second pin refuses them.
        pinned = ({"AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS": "90"},
                  {"AI4IA_GROUP_POLICY_JSON": avatars(claim="roles", value=self.ROLE)},
                  {"AI4IA_GROUP_POLICY_JSON": avatars(allow=["use"]), "AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED": "false"})
        for values in pinned:
            MODULE.carry_avatar(deepcopy(self.tampered(**values).revisions[NEW]["properties"]["template"]),
                                self.domain["AI4IA_WEB_CUSTOM_DOMAIN"])
        cases = [(values, self.video, "video-avatar-profile") for values in (*pinned, *(
            {"AI4IA_APPS_AVATAR_DELETE_ENABLED": "true"}, {"AI4IA_SPEECH_APPS_MODEL": "gpt-realtime-mini"},
            {"AI4IA_SPEECH_APPS_REALTIME_ORIGIN": "wss://speech.services.ai.azure.com"},
            {"AI4IA_REALTIME_ALLOWED_ORIGINS": "https://other.example.test"},
            {"AI4IA_VOICE_PROVIDER_ALLOWLIST": "azure_openai,speech_voice_live"},
            {"AI4IA_PHOTO_AVATAR_BLOB_CONTAINER": "other"}, {"AI4IA_PHOTO_AVATARS_ENABLED": None},
            {"AI4IA_GROUP_POLICY_JSON": avatars(allow=["use", "create", "delete"])},
            {"AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES": ""}, {"AI4IA_APPS_GATEWAY_CONFIG_PATH": ""},
            # A legacy row the rollout cleanup would otherwise drop from the serving env.
            {"AI4IA_REALTIME_ENABLED": "false"},
            # Unsupported names in the reserved avatar/apps Speech namespaces, even when empty.
            {"AI4IA_APPS_AVATAR_UNKNOWN": "true"}, {"AI4IA_APPS_SPEECH_FUTURE": ""},
            {"AI4IA_SPEECH_APPS_UNISSUED": "true"},
        ))]
        cases += [
            ({}, {**self.video, "AI4IA_WEB_CUSTOM_DOMAIN": "other.example.test"}, "video-avatar-profile"),
            # Avatar rows without their marker never read as an avatar-free template.
            ({MODULE.AVATAR_ONLY: None}, self.video, "media-prerequisites"),
            # The window still names one identified operator, never every admin.
            ({}, {**self.video, "MEDIA_APPROVAL": json.dumps(
                {**self.approval, "claim": "admins", "value": "AI4IA_ADMIN_SUBJECTS"})}, "video-selector"),
            # No avatar profile is issued again over the restored one.
            ({}, {**self.avatar, "GITHUB_RUN_ID": "457"}, "media-prerequisites"),
        ]
        for values, env, reason in cases:
            cloud = self.tampered(**values)
            with self.subTest(values=values, env=env), self.assertRaisesRegex(MODULE.Refused, f"^{reason}$"):
                self.release(cloud, dry_run=True, **env)
            self.assertEqual(cloud.writes, self.cloud.writes)
        lane = deepcopy(self.cloud)  # The avatar-off predecessor is still active: not a retired lane.
        lane.revisions[SERVING]["properties"]["active"] = True
        with self.assertRaisesRegex(MODULE.Refused, "^media-exact-source-and-retired-lane$"):
            self.release(lane, dry_run=True, **self.video)
        self.assertTrue(self.release(self.tampered(), dry_run=True, **self.video)["dryRun"])
        self.assertTrue(self.release(self.tampered(AI4IA_SYNTHETIC_UNRELATED="true"), dry_run=True, **self.video)["dryRun"])


class MemberVideoReleaseTests(Base):
    """Ordinary signed-in member video beside the serving admin avatar profile: no approval document."""
    TENANT, ADMIN, ROLE, NOW = (getattr(VideoQualificationReleaseTests, name) for name in ("TENANT", "ADMIN", "ROLE", "NOW"))
    MEMBER = MODULE.APP + "--gwon-aaaaaaa-457"
    LATER = MODULE.APP + "--gwon-aaaaaaa-458"
    EXPIRED = int(datetime(2027, 1, 27, 20, 57, 57, tzinfo=timezone.utc).timestamp())

    def setUp(self):
        VideoOverAvatarReleaseTests.setUp(self)  # The admin avatar-text-v1 profile serves alone on NEW.
        self.member = {**self.env, "MEDIA_PROFILE": MODULE.MEMBER_PROFILE, "MEDIA_APPROVAL": "", "GITHUB_RUN_ID": "457"}

    tampered = VideoOverAvatarReleaseTests.tampered

    def enable(self, cloud=None):
        cloud = cloud or self.cloud
        preview = self.release(cloud, dry_run=True, **self.member)
        return preview, self.release(cloud, binding=preview["media"]["previewBinding"], **self.member)

    def test_member_profile_adds_exactly_four_rows_and_needs_no_approval(self):
        writes = len(self.cloud.writes)
        with self.assertRaisesRegex(MODULE.Refused, "^media-profile-admission$"):
            self.release(self.cloud, dry_run=True, **{**self.member, "MEDIA_APPROVAL": json.dumps({"profile": "x"})})
        preview = self.release(self.cloud, dry_run=True, **self.member)
        self.assertEqual(len(self.cloud.writes), writes)
        applied = self.release(self.cloud, binding=preview["media"]["previewBinding"], **self.member)
        self.assertEqual(applied["media"], preview["media"])
        self.assertEqual(applied["media"], {
            "profile": "video-member-v1", "models": self.models, "pricesValidUntil": "2027-01-27T20:57:57Z",
            "addedEnv": sorted(MODULE.MEMBER_ROWS), "previewBinding": preview["media"]["previewBinding"]})
        self.assertEqual((applied["previousRevision"], applied["revision"], applied["removedEnv"]), (NEW, self.MEMBER, []))
        rows = MODULE.env_rows(self.cloud.revisions[self.MEMBER]["properties"]["template"])
        self.assertEqual({k: v for k, v in rows.items() if k not in MODULE.MEMBER_ROWS}, MODULE.env_rows(self.restored))
        self.assertEqual({k: rows[k]["value"] for k in MODULE.MEMBER_ROWS}, {
            "AI4IA_APPS_VIDEO_JOBS_MODE": "paid", "AI4IA_APPS_VIDEO_JOBS_PAID_MODELS": ",".join(self.models),
            "AI4IA_APPS_VIDEO_MEMBER_ACCESS": "true",
            "AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES": "video-create,video-status,video-content"})
        for sensitive in (self.TENANT, self.ADMIN):
            self.assertNotIn(sensitive, json.dumps([preview, applied]))
        # Never projected twice, and no other media profile is issued over it.
        for env in ({**self.member, "GITHUB_RUN_ID": "458"}, {**self.video, "GITHUB_RUN_ID": "458"}):
            with self.subTest(profile=env["MEDIA_PROFILE"]), self.assertRaises(MODULE.Refused):
                self.release(self.cloud, dry_run=True, **env)

    def test_rollback_turns_member_video_off_and_never_back_on(self):
        self.enable()
        self.assertEqual(self.release(self.cloud, "rollback")["revision"], NEW)
        with self.assertRaisesRegex(MODULE.Refused, "^rollback-cannot-enable-member-video$"):
            self.release(self.cloud, "rollback")
        with self.assertRaisesRegex(MODULE.Refused, "desired-template-drift"):
            self.release(self.cloud, dry_run=True, GITHUB_RUN_ID="458", **self.domain)
        self.assertEqual(self.release(self.cloud, "retire", **self.domain)["retired"], [self.MEMBER])
        later = self.release(self.cloud, GITHUB_RUN_ID="458", **self.domain)
        self.assertNotIn("media", later)
        self.assertEqual(MODULE.env_rows(self.cloud.revisions[later["revision"]]["properties"]["template"]),
                         MODULE.env_rows(self.restored))

    def test_ordinary_releases_carry_only_a_still_valid_member_projection(self):
        self.enable()
        self.assertEqual(self.release(self.cloud, "retire", **self.domain)["retired"], [NEW])
        member_rows = MODULE.env_rows(self.cloud.revisions[self.MEMBER]["properties"]["template"])
        later = self.release(self.cloud, GITHUB_RUN_ID="458", **self.domain)
        self.assertEqual(MODULE.env_rows(self.cloud.revisions[self.LATER]["properties"]["template"]), member_rows)
        # Rolling back between identical member settings is allowed.
        self.assertEqual(self.release(self.cloud, "rollback")["revision"], self.MEMBER)
        self.assertEqual(self.release(self.cloud, "rollback")["revision"], later["revision"])
        self.cloud.revisions[self.MEMBER]["properties"]["active"] = False
        drifted = [{"AI4IA_APPS_VIDEO_JOBS_PAID_MODELS": "fal-ltx-2-5-fast"},
                   {"AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES": "video-create"},
                   {"AI4IA_APPS_VIDEO_JOBS_PILOT_PRINCIPALS": f"{self.TENANT}/{self.ADMIN}"},
                   {"AI4IA_GROUP_POLICY_JSON": json.dumps({"version": 1, "domains": {"zones": {}}})}]
        for values in drifted:
            cloud = deepcopy(self.cloud)
            for source in (cloud.app["properties"]["template"], cloud.revisions[self.LATER]["properties"]["template"]):
                settings = source["containers"][0]["env"]
                settings[:] = [r for r in settings if r["name"] not in values] + [
                    {"name": k, "value": v} for k, v in values.items()]
            with self.subTest(values=values), self.assertRaisesRegex(MODULE.Refused, "^member-carry-unverified"):
                self.release(cloud, dry_run=True, GITHUB_RUN_ID="459", **self.domain)
        with patch.object(MODULE.time, "time", return_value=self.EXPIRED):
            for action, reason in (("rollout", "member-carry-unverified [(]member-prices-expired[)]"),
                                   ("retire", "keep-member-video-rollback")):
                with self.subTest(action=action), self.assertRaisesRegex(MODULE.Refused, f"^{reason}$"):
                    self.release(self.cloud, action, dry_run=True, GITHUB_RUN_ID="459", **self.domain)

    def test_explicit_rollback_between_member_and_member_off_alternatives(self):
        # The live shape after an ordinary release over a retained member-off fallback:
        # LATER serves, MEMBER (pre-change, member video on) and NEW (member video off, same avatars) stay active.
        self.enable()
        self.assertEqual(self.release(self.cloud, GITHUB_RUN_ID="458", **self.domain)["revision"], self.LATER)

        def active(cloud):
            return sorted(name for name, row in cloud.revisions.items() if row["properties"]["active"])

        expected = sorted([NEW, self.MEMBER, self.LATER])
        self.assertEqual(active(self.cloud), expected)
        writes = len(self.cloud.writes)
        with self.assertRaisesRegex(MODULE.Refused, "^rollback-target-ambiguous$"):
            self.release(self.cloud, "rollback")
        self.assertEqual(len(self.cloud.writes), writes)
        for choice in (self.MEMBER, NEW):
            with self.subTest(choice=choice):
                cloud = deepcopy(self.cloud)
                result = self.release(cloud, "rollback", AI4IA_APPS_ROLLBACK_REVISION=choice)
                self.assertEqual((result["previousRevision"], result["revision"]), (self.LATER, choice))
                self.assertEqual(result["candidates"], sorted([NEW, self.MEMBER]))
                self.assertEqual((result["activeBefore"], result["activeAfter"]), (expected, expected))
                self.assertEqual(cloud.writes[writes:], [{"properties": {"configuration": {"ingress": {
                    "traffic": [{"revisionName": choice, "weight": 100}]}}}}])
                self.assertEqual(active(cloud), expected)
                rows = MODULE.env_rows(cloud.revisions[choice]["properties"]["template"])
                self.assertEqual(MODULE.member_settings(rows) is None, choice == NEW)
                if choice == NEW:
                    # Member video is now off; no explicit choice can turn it back on.
                    for forward in (self.MEMBER, self.LATER):
                        with self.assertRaisesRegex(MODULE.Refused, "^rollback-cannot-enable-member-video$"):
                            self.release(cloud, "rollback", AI4IA_APPS_ROLLBACK_REVISION=forward)
                else:
                    self.assertEqual(self.release(cloud, "rollback", AI4IA_APPS_ROLLBACK_REVISION=self.LATER)["revision"],
                                     self.LATER)
                    self.assertEqual(self.release(cloud, "rollback", AI4IA_APPS_ROLLBACK_REVISION=NEW)["revision"], NEW)
                self.assertEqual(active(cloud), expected)
                self.assertFalse([write for write in cloud.writes[writes:] if "deactivate" in write])

    def test_member_profile_refuses_any_template_it_cannot_govern(self):
        policy = json.loads(MODULE.env_rows(self.restored)["AI4IA_GROUP_POLICY_JSON"]["value"])
        cases = [({"AI4IA_GROUP_POLICY_JSON": json.dumps(
                    {**policy, "domains": {**policy["domains"], domain: {"default": {}}}})}, "member-policy")
                 for domain in ("models", "videoModels", "zones")]
        cases += [
            ({"AI4IA_ENTRA_ALLOWED_TENANTS": "00000000-0000-4000-8000-000000000002"}, "member-prerequisites"),
            ({"AI4IA_CHAT_PILOT_ISOLATION_ENABLED": "true"}, "member-prerequisites"),
            ({"AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES": ""}, "member-isolation"),
            ({"AI4IA_APPS_GATEWAY_CONFIG_PATH": ""}, "member-isolation"),
            ({"AI4IA_APPS_AVATAR_DELETE_ENABLED": "true"}, "member-avatar-profile"),
            ({"AI4IA_HARD_QUOTA_ENABLED": "true"}, "media-prerequisites"),
            ({"AI4IA_USAGE_METERING_ENABLED": "false"}, "media-prerequisites"),
            # A legacy row the rollout cleanup would otherwise drop from the serving env.
            ({"AI4IA_REALTIME_ENABLED": "false"}, "member-serving-env"),
        ]
        for values, reason in cases:
            cloud = self.tampered(**values)
            with self.subTest(values=values), self.assertRaisesRegex(MODULE.Refused, f"^{reason}$"):
                self.release(cloud, dry_run=True, **self.member)
            self.assertEqual(cloud.writes, self.cloud.writes)
        with self.assertRaisesRegex(MODULE.Refused, "^member-avatar-profile$"):
            self.release(self.cloud, dry_run=True, **{**self.member, "AI4IA_WEB_CUSTOM_DOMAIN": "other.example.test"})
        with patch.object(MODULE.time, "time", return_value=self.EXPIRED), \
                self.assertRaisesRegex(MODULE.Refused, "^member-prices-expired$"):
            self.release(self.cloud, dry_run=True, **self.member)
        self.assertTrue(self.release(self.tampered(), dry_run=True, **self.member)["dryRun"])


class LegacyEnvTests(unittest.TestCase):
    def test_legacy_env_names_left_api_bicep(self):
        bicep = (ROOT / "infra" / "modules" / "api.bicep").read_text(encoding="utf-8")
        emitted = {name for name in MODULE.LEGACY_ENV if f"'{name}'" in bicep}
        # Still emitted by Bicep but inert under the apps lane (its own manifest, defaults off).
        self.assertEqual(emitted, {"AI4IA_GATEWAY_ATTEMPTS_V1_STAGED", "AI4IA_SHARED_GATEWAY_ENABLED",
                                   "AI4IA_SHARED_GATEWAY_DEPLOYMENTS",
                                   "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST"})
        for secret in MODULE.LEGACY_SECRETS:
            self.assertNotIn(secret, bicep)
        self.assertNotIn(MODULE.FLAG, MODULE.LEGACY_ENV)


if __name__ == "__main__":
    unittest.main()
