"""Offline request-content proof; no Azure service or model calls."""

from __future__ import annotations

import base64
import contextlib
import copy
import dataclasses
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock
from unittest.mock import patch

from scripts.tests._loader import load_script
from scripts.tests.test_hosted_gateway_release import passing_c4_smoke, release

ROOT = Path(__file__).resolve().parents[2]
CUTOVER = load_script("gateway_cutover", ROOT / "scripts" / "prepare-gateway-cutover.py")
REGEN = load_script("regenerate_c3", ROOT / "scripts" / "regenerate-c3-shared-proxy.py")
if str(ROOT / "app" / "api" / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "app" / "api" / "src"))
from ai4ia_api import catalog as runtime_catalog  # noqa: E402

RESOURCE = (
    "/subscriptions/00000000-0000-0000-0000-000000000001"
    "/resourceGroups/synthetic/providers/Microsoft.App/containerApps/api"
)
WEB_RESOURCE = RESOURCE.rsplit("/", 1)[0] + "/ca-web-test"
API_CLIENT_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def synthetic_c3_inputs(
    *, credential="managed-identity", extra_auth_field=False, activation_ready=False,
):
    example_path = ROOT / "app" / "api" / "tests" / "shared_gateway_v21.example.json"
    manifest = json.loads(example_path.read_bytes())
    manifest["contractVersion"] = "2.2.0"
    manifest["status"] = "resolved"
    manifest["gateway"].pop("anthropicBaseUrl")
    manifest["gateway"].pop("videoBaseUrl")
    manifest["gateway"].update({
        "baseUrl": "https://gateway.test/lane/v1",
        "allowedHosts": ["gateway.test"],
        "pathPrefix": "/lane/v1",
    })
    manifest["auth"].update({
        "tenantId": "11111111-2222-4333-8444-555555555555",
        "issuer": "https://login.microsoftonline.com/11111111-2222-4333-8444-555555555555/v2.0",
        "audience": "api://gateway.test",
        "scope": "api://gateway.test/.default",
        "callerClientId": API_CLIENT_ID,
        "credential": credential,
    })
    if extra_auth_field:
        manifest["auth"]["clientSecret"] = "synthetic-secret"
    for capability in manifest["capabilities"].values():
        capability["models"] = {}
    manifest_bytes = (
        json.dumps(manifest, indent=2, ensure_ascii=True).replace("\n", "\r\n") + "\r\n"
    ).encode("utf-8")
    sidecar_bytes = json.dumps({
        "activationReady": activation_ready,
        "applicationChanged": False,
        "modelRequests": 0,
        "baseUrl": manifest["gateway"]["baseUrl"],
        "callerClientId": API_CLIENT_ID,
    }, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return manifest_bytes, sidecar_bytes


def pin_synthetic_c3_inputs(manifest_bytes, sidecar_bytes):
    return (
        patch.object(
            CUTOVER, "C3_CLASSIFIED_MANIFESTS",
            {hashlib.sha256(manifest_bytes).hexdigest(): "nonconfidential-operational"},
        ),
        patch.object(
            CUTOVER, "C3_SIDECAR_SHA256", hashlib.sha256(sidecar_bytes).hexdigest(),
        ),
    )


# Synthetic placement only; the reviewed PLACEMENT pin is held (unconfirmed by c2), so
# every shared-host path below patches its own placement explicitly.
SHARED_HOST = "shared-s7p.gw-placement.test"
SHARED_BASE_URL = f"https://{SHARED_HOST}/ai4ia-prod/v1"


def shared_placement():
    readiness = CUTOVER.readiness_module()
    return patch.object(readiness, "PLACEMENT", readiness.GatewayPlacement(
        host=SHARED_HOST, private_dns_zone="gw-placement.test",
        gateway_subnet="10.40.2.0/24", private_address="10.40.2.9",
    ))


class SharedProxyRegenerationTests(unittest.TestCase):
    def inputs(self):
        manifest_bytes, sidecar_bytes = synthetic_c3_inputs()
        manifest, sidecar = json.loads(manifest_bytes), json.loads(sidecar_bytes)
        manifest["gateway"].update(
            baseUrl=CUTOVER.C3_DEDICATED_BASE_URL,
            allowedHosts=[CUTOVER.C3_DEDICATED_BASE_URL.split("/")[2]],
            pathPrefix="/ai4ia-prod/v1",
        )
        sidecar["baseUrl"] = CUTOVER.C3_DEDICATED_BASE_URL
        return json.dumps(manifest).encode(), json.dumps(sidecar).encode()

    def test_exact_derivation_preserves_original_contract_and_rollback(self):
        original, evidence = self.inputs()
        pins = pin_synthetic_c3_inputs(original, evidence)
        with pins[0], pins[1], shared_placement():
            generated, sidecar = CUTOVER.regenerate_shared_proxy_inputs(original, evidence)
            self.assertEqual(
                (generated, sidecar),
                CUTOVER.regenerate_shared_proxy_inputs(original, evidence),
            )
            updated, bound = json.loads(generated), json.loads(sidecar)
            self.assertEqual(updated["gateway"]["baseUrl"], SHARED_BASE_URL)
            self.assertEqual(updated["gateway"]["allowedHosts"], [SHARED_HOST])
            updated["gateway"]["baseUrl"] = CUTOVER.C3_DEDICATED_BASE_URL
            updated["gateway"]["allowedHosts"] = [CUTOVER.C3_DEDICATED_BASE_URL.split("/")[2]]
            self.assertEqual(updated, json.loads(original))
            self.assertEqual(bound["baseUrl"], SHARED_BASE_URL)
            transition = bound.pop("sharedProxyTransition")
            self.assertEqual(transition, {
                "sourceManifestSha256": hashlib.sha256(original).hexdigest(),
                "sourceSidecarSha256": hashlib.sha256(evidence).hexdigest(),
                "evidenceScope": "historical-input-not-shared-proxy-readiness",
            })
            bound["baseUrl"] = CUTOVER.C3_DEDICATED_BASE_URL
            self.assertEqual(bound, json.loads(evidence))
            # A derived input is not a new source classification or release pin,
            # even when recorded as the informational derived digest.
            derived = patch.multiple(
                CUTOVER,
                C3_DERIVED_SHARED_MANIFEST_SHA256=hashlib.sha256(generated).hexdigest(),
                C3_DERIVED_SHARED_SIDECAR_SHA256=hashlib.sha256(sidecar).hexdigest(),
            )
            with derived, self.assertRaisesRegex(ValueError, "exact offline classification"):
                CUTOVER.load_c3_contract(generated, sidecar, API_CLIENT_ID)
            with derived, self.assertRaisesRegex(ValueError, "sidecar digest"):
                CUTOVER.load_c3_contract(original, sidecar, API_CLIENT_ID)
            _, rollback = CUTOVER.load_c3_contract(original, evidence, API_CLIENT_ID)
            self.assertEqual(rollback.base_url, CUTOVER.C3_DEDICATED_BASE_URL)
            with patch.multiple(
                release, MANIFEST_SHA256=hashlib.sha256(original).hexdigest(),
                MANIFEST_SIZE=len(original), SIDECAR_SHA256=hashlib.sha256(evidence).hexdigest(),
                SIDECAR_SIZE=len(evidence),
            ):
                def environment(manifest_bytes, sidecar_bytes):
                    return {
                        "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST": manifest_bytes.decode(),
                        "AI4IA_SHARED_GATEWAY_BINDING_SIDECAR_GZIP_B64":
                            base64.b64encode(gzip.compress(sidecar_bytes)).decode(),
                    }

                rollback_env = environment(original, evidence)
                self.assertEqual(release.load_manifest(rollback_env), original)
                self.assertEqual(release.load_sidecar(rollback_env), evidence)
                generated_env = environment(generated, sidecar)
                with self.assertRaises(release.Refused):
                    release.load_manifest(generated_env)
                with self.assertRaises(release.Refused):
                    release.load_sidecar(generated_env)

    def test_derivation_refuses_while_placement_is_unpinned(self):
        original, evidence = self.inputs()
        pins = pin_synthetic_c3_inputs(original, evidence)
        readiness = CUTOVER.readiness_module()
        with pins[0], pins[1], patch.object(readiness, "PLACEMENT", None):
            with self.assertRaises(readiness.ReadinessError) as caught:
                CUTOVER.regenerate_shared_proxy_inputs(original, evidence)
            self.assertEqual(caught.exception.code, "placement-not-pinned")
            with self.assertRaises(readiness.ReadinessError) as caught:
                CUTOVER.shared_base_url()
            self.assertEqual(caught.exception.code, "placement-not-pinned")
        # Control: the identical inputs regenerate once a placement is pinned.
        with pins[0], pins[1], shared_placement():
            CUTOVER.regenerate_shared_proxy_inputs(original, evidence)

    def test_rpin_contract_refuses_until_placement_and_derived_pins_exist(self):
        original, evidence = self.inputs()
        pins = pin_synthetic_c3_inputs(original, evidence)
        readiness = CUTOVER.readiness_module()
        with pins[0], pins[1], shared_placement():
            generated, sidecar = CUTOVER.regenerate_shared_proxy_inputs(original, evidence)
        derived = patch.multiple(
            CUTOVER,
            C3_DERIVED_SHARED_MANIFEST_SHA256=hashlib.sha256(generated).hexdigest(),
            C3_DERIVED_SHARED_SIDECAR_SHA256=hashlib.sha256(sidecar).hexdigest(),
        )
        self.assertIsNone(CUTOVER.C3_DERIVED_SHARED_MANIFEST_SHA256)
        self.assertIsNone(CUTOVER.C3_DERIVED_SHARED_SIDECAR_SHA256)
        with shared_placement(), self.assertRaisesRegex(ValueError, "re-derived shared-host pins"):
            CUTOVER._load_c3_contract(generated, sidecar, API_CLIENT_ID, rpin=True)
        with derived, patch.object(readiness, "PLACEMENT", None), \
                self.assertRaises(readiness.ReadinessError) as caught:
            CUTOVER._load_c3_contract(generated, sidecar, API_CLIENT_ID, rpin=True)
        self.assertEqual(caught.exception.code, "placement-not-pinned")
        # Control: pinned placement plus derived pins admits the R-pin pair.
        with derived, shared_placement():
            _, manifest, _ = CUTOVER._load_c3_contract(generated, sidecar, API_CLIENT_ID, rpin=True)
        self.assertEqual(manifest.base_url, SHARED_BASE_URL)

    def test_derivation_refuses_another_source_host_even_if_classified(self):
        original, evidence = synthetic_c3_inputs()
        pins = pin_synthetic_c3_inputs(original, evidence)
        with pins[0], pins[1], self.assertRaisesRegex(ValueError, "dedicated C3 base URL"):
            CUTOVER.regenerate_shared_proxy_inputs(original, evidence)

    def test_tampered_inputs_refuse_before_parsing(self):
        original, evidence = self.inputs()
        pins = pin_synthetic_c3_inputs(original, evidence)
        with pins[0], pins[1], patch.object(CUTOVER, "_load_c3_contract") as loader:
            for manifest, sidecar in ((b"{", evidence), (original, b"{")):
                with self.subTest(manifest=manifest == original), self.assertRaisesRegex(
                    ValueError, "pinned original inputs",
                ):
                    CUTOVER.regenerate_shared_proxy_inputs(manifest, sidecar)
            loader.assert_not_called()

    def test_cli_private_outputs_reproducible_hashes_only_and_no_overwrite(self):
        original, evidence = self.inputs()
        pins = pin_synthetic_c3_inputs(original, evidence)
        with tempfile.TemporaryDirectory() as directory, pins[0], pins[1], shared_placement():
            root = Path(directory)
            (root / "original.json").write_bytes(original)
            (root / "evidence.json").write_bytes(evidence)

            def invoke(target):
                argv = ["regenerate", "--manifest", str(root / "original.json"),
                        "--sidecar", str(root / "evidence.json"),
                        "--output-directory", str(target)]
                with patch.object(REGEN, "cutover", return_value=CUTOVER), patch.object(
                    sys, "argv", argv,
                ), patch("sys.stdout", new_callable=io.StringIO) as out, patch(
                    "sys.stderr", new_callable=io.StringIO,
                ) as err:
                    result = REGEN.main()
                return result, out.getvalue(), err.getvalue()

            result, stdout, stderr = invoke(root / "first")
            self.assertEqual((result, stderr), (0, ""))
            hashes = json.loads(stdout)
            self.assertEqual(set(hashes), {
                "manifest.json", "binding-sidecar.json", "binding-sidecar.gzip.b64",
            })
            for name, digest in hashes.items():
                self.assertEqual(digest, hashlib.sha256((root / "first" / name).read_bytes()).hexdigest())
            packed = base64.b64decode((root / "first" / "binding-sidecar.gzip.b64").read_bytes())
            self.assertEqual(gzip.decompress(packed), (root / "first" / "binding-sidecar.json").read_bytes())
            self.assertEqual(packed[4:8], b"\0\0\0\0")
            self.assertEqual(invoke(root / "second"), (0, stdout, ""))
            for target in (root / "first", ROOT / "__blocked_regeneration"):
                self.assertEqual(invoke(target), (1, "", "C3 shared proxy regeneration refused\n"))
            (root / "original.json").write_bytes(b"{")
            self.assertEqual(invoke(root / "tampered"), (1, "", "C3 shared proxy regeneration refused\n"))
            self.assertFalse((root / "tampered").exists())
            self.assertEqual((root / "evidence.json").read_bytes(), evidence)


C3_DEPLOYMENTS = b"example-chat-deployment"


def synthetic_runtime_catalog(directory, *, category="chat", sku="GlobalStandard"):
    """Packaged-catalog stand-in so C3 exercises the API's real catalog validator."""
    path = Path(directory) / "model_catalog.json"
    path.write_text(json.dumps({"models": [{
        "id": "example-chat-model", "displayName": "Example chat", "category": category,
        "format": "OpenAI", "options": [{
            "region": "eastus2", "sku": sku, "deploymentName": "example-chat-deployment",
        }],
    }]}), encoding="utf-8")
    return patch.object(runtime_catalog, "_PACKAGED", path)


# Every nonempty, secret-backed or case-variant surface-scope env is refused by
# C3/C4: the reviewed cutover covers only the ordinary chat router.
SCOPE_ENV_REFUSALS = {
    "valid-tool-loop": {"name": "AI4IA_SHARED_GATEWAY_SCOPES", "value": "tool_loop"},
    "valid-multiple": {"name": "AI4IA_SHARED_GATEWAY_SCOPES", "value": "embeddings,tool_loop"},
    "unknown": {"name": "AI4IA_SHARED_GATEWAY_SCOPES", "value": "unknown_scope"},
    "whitespace": {"name": "AI4IA_SHARED_GATEWAY_SCOPES", "value": " "},
    "secret-ref": {"name": "AI4IA_SHARED_GATEWAY_SCOPES", "secretRef": "scopes"},
    "value-and-secret": {
        "name": "AI4IA_SHARED_GATEWAY_SCOPES", "value": "", "secretRef": "scopes",
    },
    "non-string": {"name": "AI4IA_SHARED_GATEWAY_SCOPES", "value": None},
    "case-empty": {"name": "ai4ia_shared_gateway_scopes", "value": ""},
    "case-tool-loop": {"name": "Ai4ia_Shared_Gateway_Scopes", "value": "tool_loop"},
}


def c3_snapshot(*, selector=True, extra_env=()):
    """C2's unchanged R1-OFF output: no opt-in list and no manifest reference."""
    app, revision = snapshot("Multiple")
    env = app["properties"]["template"]["containers"][0]["env"]
    if not selector:
        env[:] = [item for item in env if item["name"] != "AI4IA_SHARED_GATEWAY_ENABLED"]
    env.extend([
        {"name": "AI4IA_ENV", "value": "prod"},
        {"name": "AI4IA_AUTH_PROVIDER", "value": "entra"},
        {"name": "AI4IA_CHAT_PILOT_ISOLATION_ENABLED", "value": "false"},
        *copy.deepcopy(list(extra_env)),
    ])
    revision["properties"]["template"]["containers"][0]["env"] = copy.deepcopy(env)
    return app, revision


def snapshot(mode="Single", service="api"):
    resource = RESOURCE if service == "api" else WEB_RESOURCE
    app_name = "api" if service == "api" else "ca-web-test"
    revision_name = app_name + "--r0"
    env = (
        [
            {"name": "AZURE_CLIENT_ID", "value": API_CLIENT_ID},
            {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "value": "false"},
            {"name": "VOICE_UNCHANGED", "secretRef": "voice"},
        ]
        if service == "api" else [
            {"name": "API_BASE_URL", "value": "https://api.example.invalid"},
            {"name": "ENTRA_CLIENT_ID", "value": "ffffffff-aaaa-4bbb-8ccc-dddddddddddd"},
            {"name": "NEXTAUTH_SECRET", "secretRef": "web-auth"},
        ]
    )
    template = {
        "revisionSuffix": "r0",
        "containers": [{
            "name": service,
            "image": f"example.azurecr.io/ai4ia/{service}-test@sha256:" + "a" * 64,
            "env": env,
            "resources": {"cpu": 1, "memory": "2Gi"},
            "probes": [],
        }],
        "scale": {"minReplicas": 1, "maxReplicas": 3},
    }
    app = {
        "id": resource, "name": app_name, "location": "eastus2",
        "properties": {
            "provisioningState": "Succeeded",
            "latestRevisionName": revision_name, "latestReadyRevisionName": revision_name,
            "configuration": {
                "activeRevisionsMode": mode,
                "secrets": [{"name": "web-auth" if service == "web" else "shared-gateway-activation-manifest"}],
                "ingress": {
                    "external": False, "targetPort": 8000,
                    "traffic": [{"revisionName": revision_name, "weight": 100}],
                },
            },
            "template": template,
        },
    }
    revision = {
        "id": resource + "/revisions/" + revision_name, "name": revision_name,
        "properties": {
            "active": True, "healthState": "Healthy", "runningState": "Running",
            "template": copy.deepcopy(template),
        },
    }
    return app, revision


def provider_projection_snapshot(service):
    app, revision = snapshot("Multiple", service=service)
    app_name = f"ca-{service}-test"
    resource = RESOURCE.rsplit("/", 1)[0] + "/" + app_name
    revision_name = app_name + "--azd-1793658361"
    app["name"] = app_name
    app["id"] = resource
    app["properties"]["latestRevisionName"] = revision_name
    app["properties"]["latestReadyRevisionName"] = revision_name
    app["properties"]["configuration"]["ingress"]["traffic"] = [
        {"revisionName": revision_name, "weight": 100},
    ]
    app_template = app["properties"]["template"]
    app_template["revisionSuffix"] = "azd-1793658361"
    app_template["containers"][0]["resources"]["ephemeralStorage"] = "2Gi"
    revision_template = copy.deepcopy(app_template)
    revision_template.pop("revisionSuffix")
    revision_template["containers"][0]["resources"].pop("ephemeralStorage")
    revision.update({
        "id": resource + "/revisions/" + revision_name,
        "name": revision_name,
    })
    revision["properties"]["template"] = revision_template
    return app, revision


def merge_patch(target, patch):
    """RFC 7396 oracle: objects merge; arrays replace atomically in the model."""
    if not isinstance(patch, dict):
        return copy.deepcopy(patch)
    result = copy.deepcopy(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


def revision_inventory(names, *, observed_at=None, active_name="api--r0"):
    return {
        "observedAt": observed_at or datetime.now(UTC).isoformat(),
        "rows": [
            {
                "active": name == active_name,
                "health": "Healthy",
                "name": name,
                "state": "Succeeded",
            }
            for name in names
        ],
    }


class C4ProgramTests(unittest.TestCase):
    def run_program(self, *, status=200, missing_done=False, changed_model=False,
                    retry=False, cap=None, selected=None, request_model=None):
        import httpx
        from ai4ia_api.catalog import ModelCatalog
        from ai4ia_api.config import Settings
        from ai4ia_api.gateway.client import ModelGatewayClient

        deployments = selected or release.C4_DEPLOYMENTS
        manifest, _ = synthetic_c3_inputs()
        doc = json.loads(manifest)
        doc["models"] = {
            d: {"kind": "deployment-name", "operations": ["/chat/completions"],
                "targets": [{"deployment": d, "sku": release.C4_SKUS[d]}]}
            for d in release.C4_DEPLOYMENTS}
        manifest = json.dumps(doc)
        settings = Settings(
            _env_file=None, env="prod", auth_provider="entra", AZURE_CLIENT_ID=API_CLIENT_ID,
            shared_gateway_enabled=True, shared_gateway_activation_manifest=manifest,
            shared_gateway_deployments=",".join(deployments),
            model_gateway_url="https://legacy.invalid", model_gateway_auth_mode="none")
        catalog = ModelCatalog.model_validate({"models": [
            {"id": d.split("-slurmfactory")[0], "displayName": "Synthetic", "category": "chat",
             "format": "OpenAI", "api": "chat", "reasoningEffort": ["none"],
             "options": [{"deploymentName": d, "region": d.rsplit("-", 2)[1],
                          "sku": release.C4_SKUS[d]}]} for d in deployments]})
        requests = []
        real_async_client = httpx.AsyncClient

        def respond(request):
            body = json.loads(request.content)
            requests.append(body)
            model = "native-selected-model-not-the-deployment-alias"
            if status != 200:
                return httpx.Response(status, json={"error": {"message": "synthetic"}})
            if body.get("stream"):
                event = {"model": model, "choices": [{"index": 0,
                         "delta": {"content": "OK"}, "finish_reason": "stop"}]}
                text = "data: " + json.dumps(event) + "\n\n"
                if not missing_done:
                    text += "data: [DONE]\n\n"
                return httpx.Response(200, headers={"content-type": "text/event-stream",
                                                  "x-S7P-ID": "correlation-only"},
                                      text=text)
            return httpx.Response(200, headers={"x-ms-region": "untrusted-region",
                                               "x-deployment": "not-route-evidence"},
                                  json={"model": model, "choices": [
                {"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}]})

        def http_factory(**kwargs):
            return real_async_client(**kwargs, transport=httpx.MockTransport(respond))

        async def token(_scope):
            return "synthetic"

        def gateway_factory(*args, **kwargs):
            client = ModelGatewayClient(*args, **kwargs, shared_gateway_token_provider=token)
            original = client.complete

            async def complete(**call):
                result = await original(**call)
                if retry:
                    await original(**call)
                if changed_model:
                    result["model"] = "rewritten"
                return result

            client.complete = complete
            if request_model is not None:
                original_shared = client._shared_request

                async def shared(*a, **k):
                    request, url = await original_shared(*a, **k)
                    request.json["model"] = request_model
                    return request, url

                client._shared_request = shared
            return client

        with (mock.patch("httpx.AsyncClient", http_factory),
              mock.patch("ai4ia_api.config.get_settings", return_value=settings),
              mock.patch("ai4ia_api.catalog.load_catalog", return_value=catalog),
              mock.patch("ai4ia_api.gateway.client.ModelGatewayClient", gateway_factory),
              mock.patch.object(release, "MANIFEST_SHA256", hashlib.sha256(manifest.encode()).hexdigest()),
              mock.patch.object(release, "C4_MAX_REQUESTS_PER_ROUTE",
                                release.C4_MAX_REQUESTS_PER_ROUTE if cap is None else cap),
              mock.patch("sys.stdout") as output, mock.patch("logging.disable")):
            program = release.c4_smoke_program(deployments)
            exec(compile(program, "<c4-smoke>", "exec"), {})  # noqa: S102 - offline program with MockTransport
        result = json.loads(output.write.call_args[0][0].split(release.C4_SMOKE_MARK)[1])
        return result, requests

    def test_normal_client_completes_and_streams_all_22_with_same_response_identity(self):
        result, calls = self.run_program()
        self.assertTrue(release.c4_smoke_passed(result, release.C4_DEPLOYMENTS), result)
        self.assertEqual(len(calls), 44)
        self.assertEqual([c["model"] for c in calls],
                         [d for d in release.C4_DEPLOYMENTS for _ in range(2)])
        self.assertTrue(all(c.get("max_completion_tokens", c.get("max_tokens"))
                            == release.C4_MAX_OUTPUT_TOKENS for c in calls))
        clean = release.sanitize_c4_smoke(result, release.C4_DEPLOYMENTS)
        self.assertTrue(all(c["backend_identity"] == "unavailable" and c["usage"] is None
                            for c in clean["calls"]))
        self.assertNotIn("native-selected", json.dumps(clean))
        self.assertNotIn("correlation-only", json.dumps(clean))

    def test_failure_stops_immediately_without_retry_or_fallback(self):
        for kwargs, expected_calls in (({"status": 429}, 1), ({"status": 400}, 1),
                                       ({"missing_done": True}, 2),
                                       ({"changed_model": True}, 1),
                                       ({"request_model": "wrong-route"}, 0)):
            with self.subTest(kwargs=kwargs):
                result, calls = self.run_program(**kwargs)
                self.assertFalse(release.c4_smoke_passed(result, release.C4_DEPLOYMENTS))
                self.assertEqual(len(calls), expected_calls)
                self.assertLessEqual(len(result["calls"]), 2)

    def test_per_route_cap_and_per_mode_no_replay_are_enforced_before_transport(self):
        # Same normal-client fixture: only the allowed route request budget changes.
        under, calls = self.run_program(cap=2)
        self.assertTrue(release.c4_smoke_passed(under, release.C4_DEPLOYMENTS))
        self.assertEqual(len(calls), 44)
        over, calls = self.run_program(cap=1)
        self.assertFalse(release.c4_smoke_passed(over, release.C4_DEPLOYMENTS))
        self.assertEqual(len(calls), 1)
        retried, calls = self.run_program(retry=True)
        self.assertFalse(release.c4_smoke_passed(retried, release.C4_DEPLOYMENTS))
        self.assertEqual(len(calls), 1)

    def test_explicit_subset_still_requires_both_paths_and_rejects_bad_rows(self):
        selected = tuple(d for d in release.C4_DEPLOYMENTS if not d.startswith("gpt-5.2-"))
        result, calls = self.run_program(selected=selected)
        self.assertTrue(release.c4_smoke_passed(result, selected))
        self.assertEqual(len(calls), 2 * len(selected))
        result["calls"].append({"deployment": "private-unexpected", "mode": "stream"})
        clean = release.sanitize_c4_smoke(result, selected)
        self.assertFalse(release.c4_smoke_passed(clean, selected))
        self.assertEqual(clean["calls"][-1], {})
        self.assertNotIn("private-unexpected", json.dumps(clean))

    def test_all_44_results_are_required_and_private_values_never_reach_receipts(self):
        full = passing_c4_smoke()
        self.assertTrue(release.c4_smoke_passed(full, release.C4_DEPLOYMENTS))
        for index in range(44):
            broken = copy.deepcopy(full)
            broken["calls"][index]["model_unchanged"] = False
            with self.subTest(index=index):
                self.assertFalse(release.c4_smoke_passed(broken, release.C4_DEPLOYMENTS))
        for mutation in ("duplicate", "missing", "extra"):
            broken = copy.deepcopy(full)
            if mutation == "duplicate":
                broken["calls"][-1] = broken["calls"][0]
            elif mutation == "missing":
                broken["calls"].pop()
            else:
                broken["calls"].append({})
            with self.subTest(mutation=mutation):
                clean = release.sanitize_c4_smoke(broken, release.C4_DEPLOYMENTS)
                self.assertFalse(release.c4_smoke_passed(clean, release.C4_DEPLOYMENTS))


class C4BuilderTests(unittest.TestCase):
    def build(self, *, drift=None, exclude=False, scope_env=None):
        manifest_bytes, sidecar = synthetic_c3_inputs()
        manifest = json.loads(manifest_bytes)
        manifest["models"]["example-second-deployment"] = {
            "kind": "deployment-name", "operations": ["/chat/completions"],
            "targets": [{"deployment": "example-second-deployment", "sku": "GlobalStandard"}]}
        manifest_bytes = json.dumps(manifest).encode()
        patches = pin_synthetic_c3_inputs(manifest_bytes, sidecar)
        with tempfile.TemporaryDirectory() as directory, patches[0], patches[1], \
                synthetic_runtime_catalog(directory):
            catalog = json.loads(runtime_catalog._PACKAGED.read_text())
            second = copy.deepcopy(catalog["models"][0])
            second["id"] = "example-second-model"
            second["options"][0]["deploymentName"] = "example-second-deployment"
            catalog["models"].append(second)
            runtime_catalog._PACKAGED.write_text(json.dumps(catalog))
            app, revision = c3_snapshot()
            items = revision["properties"]["template"]["containers"][0]["env"]
            for item in items:
                if item["name"] == CUTOVER.C3_SELECTOR:
                    item["value"] = "true"
            items.extend([
                {"name": CUTOVER.C3_DEPLOYMENTS, "value": C3_DEPLOYMENTS.decode()},
                {"name": CUTOVER.C3_MANIFEST, "value": manifest_bytes.decode()}])
            if scope_env is not None:
                items.append(copy.deepcopy(scope_env))
            app["properties"]["template"] = copy.deepcopy(revision["properties"]["template"])
            before = copy.deepcopy(revision)
            selected = C3_DEPLOYMENTS if exclude else C3_DEPLOYMENTS + b",example-second-deployment"
            args = dict(
                resource_id=app["id"], stage="C4", suffix="c4-aaaaaaa-123",
                existing_revisions=revision_inventory(["api--r0"]),
                manifest_bytes=manifest_bytes, classification_sidecar_bytes=sidecar,
                deployments_bytes=selected, deployments_sha256=hashlib.sha256(selected).hexdigest(),
                prior_deployments_bytes=C3_DEPLOYMENTS,
                prior_deployments_sha256=hashlib.sha256(C3_DEPLOYMENTS).hexdigest())
            if drift in ("selector", "prior", "manifest", "duplicate"):
                name = {"selector": CUTOVER.C3_SELECTOR, "prior": CUTOVER.C3_DEPLOYMENTS,
                        "manifest": CUTOVER.C3_MANIFEST, "duplicate": CUTOVER.C3_SELECTOR}[drift]
                item = next(item for item in items if item["name"] == name)
                if drift == "duplicate":
                    items.append(copy.deepcopy(item))
                else:
                    item["value"] += " "
                app["properties"]["template"] = copy.deepcopy(revision["properties"]["template"])
            elif drift == "unresolved":
                args["deployments_bytes"] += b",unresolved"
                args["deployments_sha256"] = hashlib.sha256(args["deployments_bytes"]).hexdigest()
            elif drift == "prior-hash":
                args["prior_deployments_sha256"] = "0" * 64
            elif drift == "protected":
                app["properties"]["template"]["scale"]["minReplicas"] = 2
            result = CUTOVER.build_payload(app, revision, **args)
            return result, before, revision

    def test_widen_changes_only_allowlist_and_suffix_and_preserves_input(self):
        result, before, after = self.build()
        self.assertEqual(before, after)
        expected = CUTOVER.writable_template_projection(before["properties"]["template"])
        expected["revisionSuffix"] = "c4-aaaaaaa-123"
        for item in expected["containers"][0]["env"]:
            if item["name"] == CUTOVER.C3_DEPLOYMENTS:
                item["value"] = "example-chat-deployment,example-second-deployment"
        self.assertEqual(result["properties"]["template"], expected)
        self.assertEqual(result["properties"]["configuration"]["ingress"]["traffic"],
                         [{"revisionName": "api--r0", "weight": 100}])

    def test_refuses_prior_pin_drift_unresolved_and_non_widening(self):
        for drift in ("selector", "prior", "manifest", "duplicate", "unresolved",
                      "prior-hash", "protected"):
            with self.subTest(drift=drift), self.assertRaises(ValueError):
                self.build(drift=drift)
        with self.assertRaises(ValueError):
            self.build(exclude=True)

    def test_scope_env_must_be_absent_or_literally_empty(self):
        empty = {"name": CUTOVER.C3_SCOPES, "value": ""}
        result, _, _ = self.build(scope_env=empty)
        self.assertIn(empty, result["properties"]["template"]["containers"][0]["env"])
        for control, item in SCOPE_ENV_REFUSALS.items():
            with self.subTest(control=control), self.assertRaisesRegex(
                ValueError, "absent or literally empty",
            ):
                self.build(scope_env=item)


class SharedReadinessAdmissionTests(unittest.TestCase):
    """prepare-gateway-cutover admits c2 readiness only through the single parser."""

    def setUp(self):
        from scripts.tests import test_c2_shared_readiness as fixtures

        self.rm = CUTOVER.readiness_module()
        self.t0 = fixtures.T0
        self.manifest = fixtures.manifest_bytes()
        self.sidecar = fixtures.SIDECAR
        # Rebuild with the loaded module's own class so derive_bindings compares equal.
        binding = self.rm.SharedHostBinding(**dataclasses.asdict(fixtures.binding_for(self.manifest)))
        self.binding = binding
        self.artifact = self.rm.canonical_json(fixtures.artifact(binding))
        patcher = mock.patch.dict(self.rm.PINNED_BINDINGS, {binding.manifest_sha256: binding}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        placement = self.rm.GatewayPlacement(**dataclasses.asdict(fixtures.TEST_PLACEMENT))
        placed = mock.patch.object(self.rm, "PLACEMENT", placement)
        placed.start()
        self.addCleanup(placed.stop)

    def admit(self, artifact=None, pin=None):
        artifact = self.artifact if artifact is None else artifact
        return CUTOVER.admit_shared_readiness(artifact, self.manifest, self.sidecar, self.t0, pin)

    def refusal(self, **kwargs):
        with self.assertRaises(self.rm.ReadinessError) as caught:
            self.admit(**kwargs)
        return caught.exception.code

    def test_uses_the_single_parser_module(self):
        self.assertIs(CUTOVER.readiness_module(), self.rm)
        self.assertEqual(Path(self.rm.__file__).resolve(), ROOT / "scripts" / "c2_shared_readiness.py")

    def test_source_pin_is_absent_until_a_reviewed_pin_commit(self):
        self.assertIsNone(CUTOVER.C3_SHARED_READINESS_SHA256)
        self.assertEqual(self.refusal(), "readiness-not-pinned")

    def test_admits_pinned_ready_artifact_and_reports_digests_only(self):
        pin = hashlib.sha256(self.artifact).hexdigest()
        receipt = self.admit(pin=pin)
        self.assertEqual(receipt, {
            "readinessSha256": pin,
            "readinessBytes": len(self.artifact),
            "manifestSha256": hashlib.sha256(self.manifest).hexdigest(),
            "sidecarSha256": hashlib.sha256(self.sidecar).hexdigest(),
            "qualifiedScopeSha256": self.binding.qualified_scope_sha256,
            "activationReady": True,
        })
        with patch.object(CUTOVER, "C3_SHARED_READINESS_SHA256", pin):
            self.assertTrue(self.admit()["activationReady"])

    def test_unpinned_placement_refuses_a_pinned_ready_artifact(self):
        pin = hashlib.sha256(self.artifact).hexdigest()
        with mock.patch.object(self.rm, "PLACEMENT", None):
            self.assertEqual(self.refusal(pin=pin), "placement-not-pinned")
        self.assertTrue(self.admit(pin=pin)["activationReady"])

    def test_pin_mismatch_and_failed_checks_refuse(self):
        self.assertEqual(self.refusal(pin="0" * 64), "readiness-pin-mismatch")
        doc = json.loads(self.artifact)
        doc["checks"]["crossAppIsolation"]["negativeCasesRefused"] = 5
        failing = self.rm.canonical_json(doc)
        self.assertEqual(
            self.refusal(artifact=failing, pin=hashlib.sha256(failing).hexdigest()),
            "not-ready:crossAppIsolation:isolation-not-refused",
        )


class RepinBuilderTests(unittest.TestCase):
    """Stage R: the gateway-on C3 R0 rebuilt on the pinned shared host (R-pin)."""

    IMAGE = "example.azurecr.io/ai4ia/api-test@sha256:" + "b" * 64
    PRIOR = ",".join(
        f"gpt-5.4-mini-slurmfactory-{region}-{sku}"
        for region in ("eastus2", "swedencentral") for sku in ("dz", "glbl")
    ).encode()
    SUFFIX = "repin-aaaaaaa-1"

    def setUp(self):
        from scripts.tests import test_c2_shared_readiness as fixtures

        self.fx = fixtures
        self.rm = CUTOVER.readiness_module()
        self.placement = self.rm.GatewayPlacement(
            host=SHARED_HOST, private_dns_zone="gw-placement.test",
            gateway_subnet="10.40.2.0/24", private_address="10.40.2.9")

    def inputs(self, *, deployments=None, scopes=None):
        rm = self.rm
        deployments = tuple(rm.STAGE_A_DEPLOYMENTS if deployments is None else deployments)
        scopes = tuple(rm.QUALIFIABLE_SCOPES if scopes is None else scopes)
        dedicated, _ = synthetic_c3_inputs()
        manifest = json.loads(dedicated)
        manifest["gateway"].update({
            "baseUrl": self.placement.base_url, "allowedHosts": [self.placement.host],
            "pathPrefix": self.placement.path_prefix,
        })
        manifest["models"] = {
            name: {"kind": "deployment-name", "operations": ["/chat/completions", "/responses"],
                   "targets": [{"deployment": name, "sku": "DataZoneStandard"
                                if name.endswith("-dz") else "GlobalStandard"}]}
            for name in rm.STAGE_A_DEPLOYMENTS
        }
        shared = json.dumps(manifest, indent=2).encode()
        sidecar = json.dumps({
            "activationReady": False, "applicationChanged": False, "modelRequests": 0,
            "baseUrl": self.placement.base_url, "callerClientId": API_CLIENT_ID,
        }, sort_keys=True).encode()
        binding = rm.SharedHostBinding(
            manifest_sha256=hashlib.sha256(shared).hexdigest(), manifest_bytes=len(shared),
            sidecar_sha256=hashlib.sha256(sidecar).hexdigest(), gateway_host=self.placement.host,
            private_dns_zone=self.placement.private_dns_zone, base_url=self.placement.base_url,
            path_prefix=self.placement.path_prefix, caller_client_id=API_CLIENT_ID,
            audience=manifest["auth"]["audience"], deployments=deployments, scopes=scopes,
            qualified_scope_sha256=rm.qualified_scope_sha256(shared, deployments, scopes),
        )
        doc = self.fx.artifact(binding)
        doc["checks"]["callerBinding"]["callerClientId"] = API_CLIENT_ID
        zone = self.fx.SUB + "Microsoft.Network/privateDnsZones/" + self.placement.private_dns_zone
        doc["checks"]["callerDnsLink"].update(
            privateDnsZoneId=zone, linkId=zone + "/virtualNetworkLinks/caller")
        return dedicated, shared, sidecar, binding, rm.canonical_json(doc)

    def catalog(self, directory):
        path = Path(directory) / "model_catalog.json"
        path.write_text(json.dumps({"models": [{
            "id": name + "-model", "displayName": name, "category": "chat", "format": "OpenAI",
            "options": [{
                "region": "swedencentral" if "-swedencentral-" in name else "eastus2",
                "sku": "DataZoneStandard" if name.endswith("-dz") else "GlobalStandard",
                "deploymentName": name,
            }],
        } for name in self.rm.STAGE_A_DEPLOYMENTS]}), encoding="utf-8")
        return patch.object(runtime_catalog, "_PACKAGED", path)

    def build(self, *, deployments=None, scopes=None, r0_env=None, pins=None, args=None,
              app_override=None):
        dedicated, shared, sidecar, binding, artifact = self.inputs(
            deployments=deployments, scopes=scopes)
        app, revision = c3_snapshot()
        items = revision["properties"]["template"]["containers"][0]["env"]
        for item in items:
            if item["name"] == CUTOVER.C3_SELECTOR:
                item["value"] = "true"
        items.extend([
            {"name": CUTOVER.C3_DEPLOYMENTS, "value": self.PRIOR.decode()},
            {"name": CUTOVER.C3_MANIFEST, "value": dedicated.decode()}])
        if r0_env is not None:
            r0_env(items)
        app["properties"]["template"] = copy.deepcopy(revision["properties"]["template"])
        selected = {
            "readiness": hashlib.sha256(artifact).hexdigest(),
            "manifest": hashlib.sha256(shared).hexdigest(),
            "sidecar": hashlib.sha256(sidecar).hexdigest(),
            "placement": self.placement,
            "bindings": {binding.manifest_sha256: binding},
            "image": self.IMAGE,
        }
        selected.update(pins or {})
        receipt = {}
        call = dict(
            resource_id=app["id"], stage="R", suffix=self.SUFFIX, api_image=self.IMAGE,
            existing_revisions=revision_inventory(["api--r0"]), manifest_bytes=shared,
            classification_sidecar_bytes=sidecar, prior_deployments_bytes=self.PRIOR,
            prior_deployments_sha256=hashlib.sha256(self.PRIOR).hexdigest(),
            readiness_bytes=artifact, t0=self.fx.T0, recovery_candidate=True,
            admission_receipt=receipt)
        call.update(args or {})
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            for name, value in (
                ("C3_SHARED_READINESS_SHA256", selected["readiness"]),
                ("C3_DERIVED_SHARED_MANIFEST_SHA256", selected["manifest"]),
                ("C3_DERIVED_SHARED_SIDECAR_SHA256", selected["sidecar"]),
                ("REPIN_API_IMAGE", selected["image"]),
                ("C3_CLASSIFIED_MANIFESTS",
                 {hashlib.sha256(dedicated).hexdigest(): "nonconfidential-operational"}),
            ):
                stack.enter_context(patch.object(CUTOVER, name, value))
            stack.enter_context(patch.object(self.rm, "PLACEMENT", selected["placement"]))
            stack.enter_context(patch.dict(self.rm.PINNED_BINDINGS, selected["bindings"], clear=True))
            stack.enter_context(self.catalog(directory))
            before = copy.deepcopy(revision)
            target = app if app_override is None else app_override
            result = CUTOVER.build_payload(target, revision, **call)
            self.assertEqual(before, revision)
            return result, receipt, (shared, sidecar, artifact, binding)

    def env_of(self, result):
        return {item["name"]: item for item in result["properties"]["template"]["containers"][0]["env"]}

    def test_both_twins_share_image_and_rpin_and_differ_only_in_candidate_flag(self):
        twins = {}
        for candidate in (True, False):
            result, receipt, (shared, sidecar, artifact, binding) = self.build(
                args={"recovery_candidate": candidate})
            container = result["properties"]["template"]["containers"][0]
            env = self.env_of(result)
            self.assertEqual(container["image"], self.IMAGE)
            self.assertEqual(result["properties"]["template"]["revisionSuffix"], self.SUFFIX)
            self.assertEqual(result["properties"]["configuration"]["ingress"]["traffic"],
                             [{"revisionName": "api--r0", "weight": 100}])
            self.assertEqual(env[CUTOVER.C3_SELECTOR]["value"], "true")
            self.assertEqual(env[CUTOVER.C3_DEPLOYMENTS]["value"],
                             ",".join(self.rm.STAGE_A_DEPLOYMENTS))
            self.assertEqual(len(self.rm.STAGE_A_DEPLOYMENTS), 22)
            self.assertEqual(env[CUTOVER.C3_MANIFEST]["value"], shared.decode())
            self.assertEqual(env[CUTOVER.C3_SCOPES]["value"],
                             "document_processing,memory_planner,summarization,tool_loop")
            self.assertEqual(env[CUTOVER.RECOVERY_CANDIDATE]["value"], str(candidate).lower())
            # Digests only: the receipt never carries manifest, sidecar or artifact bytes.
            self.assertEqual(receipt, {
                "readinessSha256": hashlib.sha256(artifact).hexdigest(),
                "readinessBytes": len(artifact),
                "manifestSha256": hashlib.sha256(shared).hexdigest(),
                "sidecarSha256": hashlib.sha256(sidecar).hexdigest(),
                "qualifiedScopeSha256": binding.qualified_scope_sha256,
                "activationReady": True,
                "recoveryCandidate": candidate,
            })
            template = copy.deepcopy(result["properties"]["template"])
            template["containers"][0]["env"] = [
                item for item in template["containers"][0]["env"]
                if item["name"] != CUTOVER.RECOVERY_CANDIDATE]
            twins[candidate] = template
        self.assertEqual(twins[True], twins[False])

    def test_refuses_before_reading_r0_without_reviewed_pins(self):
        cases = {
            "readiness-not-pinned": {"readiness": None},
            "placement-not-pinned": {"placement": None},
            "rpin-not-pinned": {"bindings": {}},
        }
        for code, pins in cases.items():
            with self.subTest(code=code), self.assertRaises(self.rm.ReadinessError) as caught:
                # An empty app proves nothing in R0 was read before the refusal.
                self.build(pins=pins, app_override={})
            self.assertEqual(caught.exception.code, code)
        for pins in ({"manifest": None}, {"sidecar": None}):
            with self.subTest(pins=pins), self.assertRaises(self.rm.ReadinessError) as caught:
                self.build(pins=pins, app_override={})
            self.assertEqual(caught.exception.code, "rpin-not-pinned")

    def test_refuses_mismatched_derived_pins_and_readiness_pin(self):
        for pins, pattern in (
            ({"manifest": "0" * 64}, "pinned shared-host derivation"),
            ({"sidecar": "0" * 64}, "pinned derivation"),
        ):
            with self.subTest(pins=pins), self.assertRaisesRegex(ValueError, pattern):
                self.build(pins=pins)
        with self.assertRaises(self.rm.ReadinessError) as caught:
            self.build(pins={"readiness": "0" * 64})
        self.assertEqual(caught.exception.code, "readiness-pin-mismatch")

    def test_image_must_equal_the_reviewed_pin(self):
        other = "example.azurecr.io/ai4ia/api-test@sha256:" + "c" * 64
        with self.assertRaisesRegex(ValueError, "REPIN_API_IMAGE"):
            self.build(pins={"image": other})
        with self.assertRaises(self.rm.ReadinessError) as caught:
            self.build(pins={"image": None})
        self.assertEqual(caught.exception.code, "repin-image-not-pinned")
        # Control: the identical call with the pin equal to the supplied image builds.
        result, _, _ = self.build()
        self.assertEqual(result["properties"]["template"]["containers"][0]["image"], self.IMAGE)

    def test_failed_readiness_check_refuses(self):
        _, shared, sidecar, binding, artifact = self.inputs()
        doc = json.loads(artifact)
        doc["checks"]["crossAppIsolation"]["negativeCasesRefused"] = 5
        failing = self.rm.canonical_json(doc)
        with self.assertRaises(self.rm.ReadinessError) as caught:
            self.build(args={"readiness_bytes": failing},
                       pins={"readiness": hashlib.sha256(failing).hexdigest()})
        self.assertTrue(caught.exception.code.startswith("not-ready:crossAppIsolation"))

    def test_refuses_malformed_inputs_suffix_and_image(self):
        r0_image = "example.azurecr.io/ai4ia/api-test@sha256:" + "a" * 64
        cases = {
            "suffix": {"suffix": "c4-aaaaaaa-1"},
            "candidate-missing": {"recovery_candidate": None},
            "candidate-not-bool": {"recovery_candidate": 1},
            "caller-deployments": {"deployments_bytes": self.PRIOR,
                                   "deployments_sha256": hashlib.sha256(self.PRIOR).hexdigest()},
            "no-readiness": {"readiness_bytes": None},
            "no-t0": {"t0": None},
            "web-image": {"web_image": r0_image},
            "same-digest": {"api_image": r0_image},
            "other-registry": {"api_image": "other.azurecr.io/ai4ia/api-test@sha256:" + "b" * 64},
            "other-repository": {"api_image": "example.azurecr.io/ai4ia/api-next@sha256:" + "b" * 64},
            "mutable-tag": {"api_image": "example.azurecr.io/ai4ia/api-test:latest"},
            "prior-hash": {"prior_deployments_sha256": "0" * 64},
        }
        for name, args in cases.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.build(args=args)

    def test_refuses_r0_that_is_not_the_gateway_on_c3_baseline(self):
        def setter(name, value):
            def mutate(items):
                found = [item for item in items if item["name"] == name]
                if found:
                    found[0]["value"] = value
                else:
                    items.append({"name": name, "value": value})
            return mutate

        cases = {
            "selector-off": setter(CUTOVER.C3_SELECTOR, "false"),
            "prior-drift": setter(CUTOVER.C3_DEPLOYMENTS, "gpt-5.4-mini-slurmfactory-eastus2-dz"),
            "unclassified-manifest": setter(CUTOVER.C3_MANIFEST, "{}"),
            "already-candidate": setter(CUTOVER.RECOVERY_CANDIDATE, "true"),
            "pilot-on": setter("AI4IA_CHAT_PILOT_ISOLATION_ENABLED", "true"),
            "scopes-set": setter(CUTOVER.C3_SCOPES, "tool_loop"),
            "case-variant": lambda items: items.append({"name": "ai4ia_shared_gateway_scopes", "value": ""}),
            "secret-ref": lambda items: items.append(
                {"name": "AI4IA_SHARED_GATEWAY_SCOPES", "secretRef": "scopes"}),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.build(r0_env=mutate)
        # Control: R0 explicitly carrying the disabled lane values is admitted.
        result, _, _ = self.build(r0_env=lambda items: items.extend([
            {"name": CUTOVER.RECOVERY_CANDIDATE, "value": "false"},
            {"name": CUTOVER.C3_SCOPES, "value": ""}]))
        self.assertEqual(self.env_of(result)[CUTOVER.RECOVERY_CANDIDATE]["value"], "true")

    def test_frozen_set_must_be_stage_a_and_the_qualified_scopes(self):
        narrower = self.rm.STAGE_A_DEPLOYMENTS[:-1]
        for kwargs in ({"deployments": narrower}, {"scopes": ("tool_loop",)}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "frozen set"):
                self.build(**kwargs)

    def test_prior_serving_deployments_must_stay_inside_the_frozen_set(self):
        outside = b"gpt-5.4-mini-slurmfactory-westus3-glbl"
        self.assertNotIn(outside.decode(), self.rm.STAGE_A_DEPLOYMENTS)

        def r0(items):
            for item in items:
                if item["name"] == CUTOVER.C3_DEPLOYMENTS:
                    item["value"] = outside.decode()

        with self.assertRaisesRegex(ValueError, "frozen set"):
            self.build(r0_env=r0, args={
                "prior_deployments_bytes": outside,
                "prior_deployments_sha256": hashlib.sha256(outside).hexdigest()})

    def test_lane_rechecks_the_admission_receipt_it_consumes(self):
        # Defense in depth beyond admit(): the lane never writes env from a receipt
        # that is not ready or that names a different frozen scope set.
        original = CUTOVER.admit_shared_readiness
        for field, value, code in (
            ("activationReady", False, "not-ready"),
            ("qualifiedScopeSha256", "0" * 64, "qualified-scope-mismatch"),
        ):
            def tampered(*args, field=field, value=value, **kwargs):
                return {**original(*args, **kwargs), field: value}

            with self.subTest(field=field), \
                    patch.object(CUTOVER, "admit_shared_readiness", tampered), \
                    self.assertRaises(self.rm.ReadinessError) as caught:
                self.build()
            self.assertEqual(caught.exception.code, code)

    def pending(self, **kwargs):
        args = {"readiness_bytes": None, "t0": None, "qualification": "pending"}
        args.update(kwargs.pop("args", {}))
        return self.build(args=args, **kwargs)

    def test_r0_pending_builds_the_worker_free_canary_without_readiness(self):
        # Even with the readiness pin unset, R0 builds: it can never require c2's artifact.
        result, receipt, (shared, sidecar, _, binding) = self.pending(pins={"readiness": None})
        env = self.env_of(result)
        self.assertEqual(result["properties"]["template"]["containers"][0]["image"], self.IMAGE)
        self.assertEqual(env[CUTOVER.RECOVERY_CANDIDATE]["value"], "true")
        self.assertEqual(env[CUTOVER.C3_MANIFEST]["value"], shared.decode())
        # The fixture's serving baseline (the C3 stand-in) is "api--r0"; the canary gets 0%.
        serving, canary = "api--r0", "api--" + self.SUFFIX
        self.assertEqual(result["properties"]["template"]["revisionSuffix"], self.SUFFIX)
        traffic = result["properties"]["configuration"]["ingress"]["traffic"]
        self.assertEqual(traffic, [{"revisionName": serving, "weight": 100}])
        self.assertNotIn(canary, json.dumps(traffic))
        self.assertEqual(receipt, {
            "qualification": "pending", "activationReady": None,
            "manifestSha256": hashlib.sha256(shared).hexdigest(),
            "sidecarSha256": hashlib.sha256(sidecar).hexdigest(),
            "qualifiedScopeSha256": binding.qualified_scope_sha256,
            "recoveryCandidate": True,
        })
        # Same canary template as the qualified build: R1 recognizes R0's canary exactly.
        qualified, _, _ = self.build()
        self.assertEqual(result["properties"]["template"], qualified["properties"]["template"])

    def test_r0_pending_refuses_readiness_inputs_and_the_promotable_twin(self):
        _, _, _, _, artifact = self.inputs()
        for args in ({"readiness_bytes": artifact}, {"t0": self.fx.T0},
                     {"recovery_candidate": False}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.pending(args=args)

    def test_r0_pending_still_requires_the_create_pins(self):
        for pins, code in (({"placement": None}, "placement-not-pinned"),
                           ({"bindings": {}}, "rpin-not-pinned"),
                           ({"manifest": None}, "rpin-not-pinned"),
                           ({"image": None}, "repin-image-not-pinned")):
            with self.subTest(code=code, pins=pins), \
                    self.assertRaises(self.rm.ReadinessError) as caught:
                self.pending(pins=pins, app_override={})
            self.assertEqual(caught.exception.code, code)

    def test_qualification_is_only_pending_and_only_for_r(self):
        app, revision = c3_snapshot()
        for stage, value in (("R", "qualified"), ("C3", "pending")):
            with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, "qualification"):
                CUTOVER.build_payload(app, revision, resource_id=app["id"], stage=stage,
                                      qualification=value)

    def qualify(self, *, pins=None, artifact=None):
        _, shared, sidecar, binding, ready = self.inputs()
        artifact = ready if artifact is None else artifact
        selected = {"readiness": hashlib.sha256(artifact).hexdigest(),
                    "manifest": hashlib.sha256(shared).hexdigest(),
                    "sidecar": hashlib.sha256(sidecar).hexdigest(), "image": self.IMAGE}
        selected.update(pins or {})
        with contextlib.ExitStack() as stack:
            for name, key in (("C3_SHARED_READINESS_SHA256", "readiness"),
                              ("C3_DERIVED_SHARED_MANIFEST_SHA256", "manifest"),
                              ("C3_DERIVED_SHARED_SIDECAR_SHA256", "sidecar"),
                              ("REPIN_API_IMAGE", "image")):
                stack.enter_context(patch.object(CUTOVER, name, selected[key]))
            stack.enter_context(patch.object(self.rm, "PLACEMENT", self.placement))
            stack.enter_context(patch.dict(
                self.rm.PINNED_BINDINGS, {binding.manifest_sha256: binding}, clear=True))
            return CUTOVER.qualify_repin(shared, sidecar, artifact, self.fx.T0), binding

    def test_r1_qualify_admits_only_a_pinned_ready_artifact(self):
        receipt, binding = self.qualify()
        self.assertTrue(receipt["activationReady"])
        self.assertEqual(receipt["qualifiedScopeSha256"], binding.qualified_scope_sha256)
        _, _, _, _, ready = self.inputs()
        checks = json.loads(ready)["checks"]
        self.assertEqual(set(receipt["evidenceRefs"]), set(self.rm.CHECKS))
        self.assertEqual(receipt["evidenceRefs"],
                         {name: checks[name]["evidenceRef"] for name in self.rm.CHECKS})
        with self.assertRaises(self.rm.ReadinessError) as caught:
            self.qualify(pins={"readiness": None})
        self.assertEqual(caught.exception.code, "readiness-not-pinned")
        _, _, _, _, ready = self.inputs()
        doc = json.loads(ready)
        doc["checks"]["crossAppIsolation"]["negativeCasesRefused"] = 5
        failing = self.rm.canonical_json(doc)
        with self.assertRaises(self.rm.ReadinessError) as caught:
            self.qualify(artifact=failing)
        self.assertTrue(caught.exception.code.startswith("not-ready:crossAppIsolation"))
        with self.assertRaisesRegex(ValueError, "exact pinned R-pin"):
            self.qualify(pins={"manifest": "0" * 64})

    def test_canary_template_digest_tracks_writable_template_only(self):
        result, _, _ = self.pending()
        template = result["properties"]["template"]
        digest = CUTOVER.canary_template_sha256(template)
        self.assertRegex(digest, "^[0-9a-f]{64}$")
        self.assertEqual(digest, CUTOVER.canary_template_sha256(copy.deepcopy(template)))
        drifted = copy.deepcopy(template)
        drifted["containers"][0]["image"] = drifted["containers"][0]["image"][:-1] + "0"
        self.assertNotEqual(digest, CUTOVER.canary_template_sha256(drifted))

    def test_readiness_inputs_are_refused_outside_r(self):
        app, revision = c3_snapshot()
        for field, value in (("readiness_bytes", b"{}"), ("t0", datetime.now(UTC)),
                             ("recovery_candidate", False), ("admission_receipt", {})):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "only for R"):
                CUTOVER.build_payload(app, revision, resource_id=app["id"], stage="C1",
                                      **{field: value})


class ThinRepinTests(unittest.TestCase):
    """Prepared R0 bytes feed the real consumer; all remote operations are synthetic."""

    IMAGE = "example.azurecr.io/ai4ia/canary/api@sha256:" + "c" * 64
    IMAGE_SOURCE_SHA = "1" * 40
    ISSUED = "gpt-5-4-synthetic-canary"

    def setUp(self):
        fixture = RepinBuilderTests()
        fixture.setUp()
        self.fixture, self.rm = fixture, fixture.rm
        self.dedicated, self.shared, self.sidecar, self.binding, self.readiness = fixture.inputs()
        self.thin = json.dumps({
            "baseUrl": fixture.placement.base_url,
            "audience": self.binding.audience,
            "scope": self.binding.audience + "/.default",
            "callerClientId": API_CLIENT_ID,
            "models": {"gpt-5.4": self.ISSUED},
        }, separators=(",", ":")).encode()
        self.receipt = json.dumps({
            "image": self.IMAGE, "sourceSha": self.IMAGE_SOURCE_SHA,
            "runId": "123456789", "runAttempt": "1", "productionProof": False,
        }, separators=(",", ":")).encode()
        self.app, self.revision = c3_snapshot()
        items = self.revision["properties"]["template"]["containers"][0]["env"]
        next(item for item in items if item["name"] == CUTOVER.C3_SELECTOR)["value"] = "true"
        items.extend([
            {"name": CUTOVER.C3_DEPLOYMENTS, "value": fixture.PRIOR.decode()},
            {"name": CUTOVER.C3_MANIFEST, "value": self.dedicated.decode()},
            {"name": "AI4IA_ENTRA_TENANT_ID", "value": "11111111-2222-4333-8444-555555555555"},
            {"name": "AI4IA_ENTRA_AUDIENCE", "value": "api://synthetic-app"},
            {"name": "AI4IA_MODEL_GATEWAY_URL", "value": "https://legacy.example.invalid/openai"},
            {"name": "AI4IA_MODEL_GATEWAY_ALLOWED_HOSTS", "value": "legacy.example.invalid"},
            {"name": "AI4IA_MODEL_GATEWAY_AUTH_MODE", "value": "api_key"},
            {"name": "AI4IA_MODEL_GATEWAY_API_KEY", "value": "synthetic-key"},
            {"name": "AI4IA_MODEL_GATEWAY_API_KEY_HEADER", "value": "S7P-KEY"},
        ])
        self.app["properties"]["template"] = copy.deepcopy(self.revision["properties"]["template"])
        runtime_catalog.load_catalog.cache_clear()
        self.addCleanup(runtime_catalog.load_catalog.cache_clear)

    def pins(self, *, thin=None, receipt=None, **changes):
        thin = self.thin if thin is None else thin
        receipt = self.receipt if receipt is None else receipt
        values = {
            "REPIN_CONSUMER_MODE": "thin",
            "REPIN_THIN_MANIFEST_SIZE": len(thin),
            "REPIN_THIN_MANIFEST_SHA256": hashlib.sha256(thin).hexdigest(),
            "REPIN_THIN_SMOKE_NAME": self.ISSUED,
            "REPIN_THIN_IMAGE_SOURCE_SHA": self.IMAGE_SOURCE_SHA,
            "REPIN_THIN_IMAGE_RECEIPT_SHA256": hashlib.sha256(receipt).hexdigest(),
            "REPIN_API_IMAGE": self.IMAGE,
            "C3_SHARED_READINESS_SHA256": hashlib.sha256(self.readiness).hexdigest(),
            "C3_DERIVED_SHARED_MANIFEST_SHA256": hashlib.sha256(self.shared).hexdigest(),
            "C3_DERIVED_SHARED_SIDECAR_SHA256": hashlib.sha256(self.sidecar).hexdigest(),
            "C3_CLASSIFIED_MANIFESTS": {
                hashlib.sha256(self.dedicated).hexdigest(): "nonconfidential-operational",
            },
        }
        values.update(changes)
        stack = contextlib.ExitStack()
        stack.enter_context(patch.multiple(CUTOVER, **values))
        stack.enter_context(patch.object(self.rm, "PLACEMENT", self.fixture.placement))
        stack.enter_context(patch.dict(
            self.rm.PINNED_BINDINGS, {self.binding.manifest_sha256: self.binding}, clear=True,
        ))
        stack.enter_context(patch.object(release, "cutover", return_value=CUTOVER))
        return stack

    def build(self, *, thin=None, receipt=None, via_release=False, **changes):
        args = {
            "resource_id": self.app["id"], "stage": "R", "suffix": self.fixture.SUFFIX,
            "api_image": self.IMAGE, "existing_revisions": revision_inventory(["api--r0"]),
            "manifest_bytes": self.shared, "classification_sidecar_bytes": self.sidecar,
            "thin_manifest_bytes": self.thin if thin is None else thin,
            "thin_image_receipt_bytes": self.receipt if receipt is None else receipt,
            "prior_deployments_bytes": self.fixture.PRIOR,
            "prior_deployments_sha256": hashlib.sha256(self.fixture.PRIOR).hexdigest(),
            "qualification": "pending", "recovery_candidate": True,
            "admission_receipt": {},
        }
        args.update(changes)
        builder = release.build_payload if via_release else CUTOVER.build_payload
        return builder(self.app, self.revision, **args)

    def proof(self, payload):
        baseline = CUTOVER.writable_template_projection(self.revision["properties"]["template"])
        return release.repin_canary_payload_proof(
            baseline, payload, thin_binding=(self.shared, self.sidecar),
        )

    @staticmethod
    def items(payload):
        return payload["properties"]["template"]["containers"][0]["env"]

    def settings(self, payload):
        from ai4ia_api.config import Settings

        env = {item["name"]: item["value"] for item in self.items(payload) if "value" in item}
        with patch.dict(os.environ, env, clear=True):
            return Settings(_env_file=None)

    def test_prepared_payload_drives_real_router_and_gateway(self):
        import httpx
        import ipaddress
        import socket

        from fastapi.middleware.asyncexitstack import AsyncExitStackMiddleware
        from fastapi.testclient import TestClient

        from ai4ia_api.auth.base import AuthenticatedUser
        from ai4ia_api.auth.dependencies import get_current_user
        from ai4ia_api.catalog import ModelCatalog, load_catalog
        from ai4ia_api.gateway.client import ModelGatewayClient
        from ai4ia_api.main import create_app
        from ai4ia_api.shared_gateway_contract import SharedGatewayManifest

        physical = load_catalog()
        self.assertIsNone(physical.get(self.ISSUED))
        self.assertIsNone(physical.for_deployment(self.ISSUED))
        self.assertNotIn(self.ISSUED, (ROOT / "infra" / "models.json").read_text(encoding="utf-8"))
        with self.pins():
            payload = self.build()
            self.assertIsNone(self.proof(payload))
            self.assertEqual(payload["properties"]["configuration"]["ingress"]["traffic"],
                             [{"revisionName": "api--r0", "weight": 100}])
            settings = self.settings(payload)
            self.assertEqual((settings.env.value, settings.shared_gateway_consumer_mode,
                              settings.private_recovery_candidate), ("prod", "thin", True))
            self.assertEqual(settings.shared_gateway_activation_manifest.encode(), self.thin)
            self.assertEqual((settings.shared_gateway_deployment_set, settings.shared_gateway_scope_set),
                             (frozenset(), frozenset()))
            app = create_app(settings)
            app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
                internal_user_id="synthetic-owner", subject="synthetic-subject",
                issuer="synthetic-issuer", provider="entra",
            )
            sent, resolutions = [], []
            original_lookup, original_resolve = ModelCatalog.for_deployment, ModelCatalog.resolve_deployment

            def no_physical_lookup(catalog, name):
                if name == self.ISSUED:
                    self.assertEqual([o.deploymentName for o in catalog.get("gpt-5.4").options],
                                     [self.ISSUED])
                return original_lookup(catalog, name)

            def resolve(catalog, model_id, **kwargs):
                self.assertNotEqual(model_id, self.ISSUED)
                result = original_resolve(catalog, model_id, **kwargs)
                if model_id == "gpt-5.4":
                    self.assertEqual(result.deploymentName, self.ISSUED)
                    resolutions.append(model_id)
                return result

            def forbidden(*_args, **_kwargs):
                raise AssertionError("Physical gateway resolution or external network was used")

            connect = socket.socket.connect
            connect_ex = socket.socket.connect_ex
            resolve_host = socket.getaddrinfo

            def loopback(address):
                try:
                    return ipaddress.ip_address(address[0]).is_loopback
                except ValueError:
                    return False

            def safe_connect(sock, address):
                if not loopback(address):
                    forbidden()
                return connect(sock, address)

            def safe_connect_ex(sock, address):
                if not loopback(address):
                    forbidden()
                return connect_ex(sock, address)

            def safe_resolve(host, *args, **kwargs):
                if not loopback((host,)):
                    forbidden()
                return resolve_host(host, *args, **kwargs)

            def respond(request):
                sent.append(request)
                self.assertEqual(str(request.url), self.fixture.placement.base_url + "/chat/completions")
                self.assertEqual(json.loads(request.content)["model"], self.ISSUED)
                return httpx.Response(200, json={
                    "choices": [{"message": {"role": "assistant", "content": "synthetic answer"}}],
                })

            async def token(scope):
                self.assertEqual(scope, self.binding.audience + "/.default")
                return "synthetic-bearer"

            async def router_only(scope, receive, send):
                scope["app"] = app
                await AsyncExitStackMiddleware(app.router)(scope, receive, send)

            async def request_chat():
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=router_only), base_url="http://testserver",
                ) as client:
                    session = await client.post("/api/sessions", json={"model": "gpt-5.4"})
                    self.assertEqual(session.status_code, 201)
                    response = await client.post("/api/chat", json={
                        "sessionId": session.json()["id"], "content": "synthetic prompt",
                        "stream": False, "allowTools": False, "allowAutomaticMemory": False,
                    })
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertIn("synthetic answer", response.text)

            with (
                patch.object(SharedGatewayManifest, "resolve_shared_model_key", forbidden),
                patch.object(SharedGatewayManifest, "resolve_model_key", forbidden),
                patch.object(ModelCatalog, "for_deployment", no_physical_lookup),
                patch.object(ModelCatalog, "resolve_deployment", resolve),
                patch.object(socket.socket, "connect", safe_connect),
                patch.object(socket.socket, "connect_ex", safe_connect_ex),
                patch.object(socket, "getaddrinfo", safe_resolve),
                TestClient(app) as client,
            ):
                # The candidate's public middleware remains in place. Exercise the
                # router internally, as the in-replica smoke bypasses HTTP admission.
                self.assertEqual(client.post("/api/sessions", json={"model": "gpt-5.4"}).status_code, 503)
                self.assertIs(app.state.settings, settings)
                client.portal.call(app.state.gateway.close)
                http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
                app.state.gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=token)
                try:
                    client.portal.call(request_chat)
                finally:
                    client.portal.call(http.aclose)
            self.assertTrue(resolutions)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0].headers["authorization"], "Bearer synthetic-bearer")

    def test_proof_refuses_wrong_mode_and_unreviewed_deltas(self):
        with self.pins():
            payload = self.build()
            self.assertIsNone(self.proof(payload))
            mutations = {
                "missing-mode": (CUTOVER.C3_CONSUMER_MODE, None, "repin-consumer-mode"),
                "wrong-mode": (CUTOVER.C3_CONSUMER_MODE, "legacy", "repin-consumer-mode"),
                "nonliteral-mode": (CUTOVER.C3_CONSUMER_MODE, "Thin", "repin-consumer-mode"),
                "duplicate-mode": (CUTOVER.C3_CONSUMER_MODE, "duplicate", "repin-consumer-mode"),
                "candidate": (CUTOVER.RECOVERY_CANDIDATE, "false", "repin-candidate-flag"),
                "manifest": (CUTOVER.C3_MANIFEST, "{}", "repin-thin-manifest"),
                "identity": ("AZURE_CLIENT_ID", "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                             "repin-thin-binding"),
                "legacy-selector": (CUTOVER.C3_DEPLOYMENTS, "physical", "repin-thin-selectors"),
                "other-env": ("UNREVIEWED_ENV", "changed", "repin-canary-delta"),
            }
            for label, (name, value, code) in mutations.items():
                changed = copy.deepcopy(payload)
                items = self.items(changed)
                matches = [item for item in items if item["name"] == name]
                if value is None:
                    items[:] = [item for item in items if item["name"] != name]
                elif value == "duplicate":
                    items.append(copy.deepcopy(matches[0]))
                elif matches:
                    matches[0]["value"] = value
                else:
                    items.append({"name": name, "value": value})
                with self.subTest(label=label):
                    self.assertEqual(self.proof(changed), code)

    def test_real_thin_smoke_uses_payload_settings_and_refuses_enabled_controls(self):
        import httpx

        from ai4ia_api import config
        from ai4ia_api.gateway import client as client_module

        real_http, real_gateway = httpx.AsyncClient, client_module.ModelGatewayClient

        with self.pins():
            payload = self.build()
            program = release.repin_smoke_program(hashlib.sha256(self.thin).hexdigest())

            def run(settings, *, status="completed", text="ok", reason="max_output_tokens",
                    request_change=None):
                requests, clients = [], []

                def respond(request):
                    requests.append(request)
                    body = (
                        {"status": status, "incomplete_details": {"reason": reason}, "output": [
                            {"type": "message", "role": "assistant", "content": [
                                {"type": "output_text", "text": text},
                            ]},
                        ]} if request.url.path.endswith("/responses")
                        else {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}
                    )
                    return httpx.Response(
                        200, headers={"x-S7P-ID": "synthetic-route"},
                        json=body,
                    )

                async def token(scope):
                    self.assertEqual(scope, self.binding.audience + "/.default")
                    return "synthetic-bearer"

                def http_client(*args, **kwargs):
                    if request_change is not None:
                        async def change(request):
                            body = json.loads(request.content)
                            request_change(body, request)
                            request._content = json.dumps(body).encode()
                        kwargs["event_hooks"]["request"].insert(0, change)
                    return real_http(*args, **kwargs, transport=httpx.MockTransport(respond))

                def gateway(gateway_settings, *, http_client):
                    clients.append(gateway_settings)
                    return real_gateway(gateway_settings, http_client, shared_gateway_token_provider=token)

                output = io.StringIO()
                with (
                    patch.object(config, "get_settings", return_value=settings),
                    patch.object(client_module, "ModelGatewayClient", gateway),
                    patch.object(httpx, "AsyncClient", http_client),
                    patch("sys.stdout", output),
                    patch("logging.disable"),
                ):
                    exec(compile(program, "<thin-repin-smoke>", "exec"), {})  # noqa: S102
                result = json.loads(output.getvalue().split(release.REPIN_SMOKE_MARK)[1])
                return result, requests, clients

            settings = self.settings(payload)
            result, requests, clients = run(settings)
            self.assertEqual(clients, [settings])
            self.assertIs(clients[0], settings)
            self.assertTrue(release.repin_smoke_passed(
                release.sanitize_repin_smoke(result),
                hashlib.sha256(self.fixture.placement.host.encode()).hexdigest(),
            ))
            self.assertEqual(len(requests), 1)
            self.assertEqual(str(requests[0].url), self.fixture.placement.base_url + "/chat/completions")
            self.assertEqual(json.loads(requests[0].content)["model"], self.ISSUED)
            responses = json.loads(self.thin)
            responses["models"] = {"gpt-6.1-sol": self.ISSUED}
            response_bytes = json.dumps(responses, separators=(",", ":")).encode()
            with self.pins(thin=response_bytes):
                response_payload = self.build(thin=response_bytes)
                program = release.repin_smoke_program(hashlib.sha256(response_bytes).hexdigest())
                result, requests, clients = run(self.settings(response_payload))
                self.assertTrue(release.repin_smoke_passed(
                    release.sanitize_repin_smoke(result),
                    hashlib.sha256(self.fixture.placement.host.encode()).hexdigest(),
                ))
                self.assertEqual(len(requests), 1)
                self.assertEqual(str(requests[0].url), self.fixture.placement.base_url + "/responses")
                body = json.loads(requests[0].content)
                self.assertEqual(body["model"], self.ISSUED)
                self.assertEqual(body["max_output_tokens"], 128)
                from ai4ia_api.catalog import load_catalog

                self.assertEqual(body["reasoning"], {
                    "effort": load_catalog().get("gpt-6.1-sol").reasoningEffortOptions[0],
                })
                self.assertIs(body["store"], False)
                for status, text in (("incomplete", ""), ("completed", "")):
                    accepted, sent, _ = run(self.settings(response_payload), status=status, text=text)
                    self.assertEqual(len(sent), 1)
                    self.assertTrue(release.repin_smoke_passed(
                        release.sanitize_repin_smoke(accepted),
                        hashlib.sha256(self.fixture.placement.host.encode()).hexdigest(),
                    ))
                for status, reason in (("in_progress", "max_output_tokens"), ("incomplete", "content_filter")):
                    failed, sent, _ = run(self.settings(response_payload), status=status, reason=reason)
                    self.assertEqual(len(sent), 1)
                    self.assertFalse(release.repin_smoke_passed(
                        release.sanitize_repin_smoke(failed),
                        hashlib.sha256(self.fixture.placement.host.encode()).hexdigest(),
                    ))
                for change in (
                    lambda body, _: body.update(stream=True),
                    lambda body, _: body.update(store=True),
                    lambda body, _: body.update(previous_response_id="prior"),
                    lambda body, _: body.update(reasoning={"effort": "none"}),
                    lambda body, request: setattr(request, "url", request.url.copy_with(path="/chat/completions")),
                ):
                    failed, sent, _ = run(self.settings(response_payload), request_change=change)
                    self.assertEqual(sent, [])
                    self.assertFalse(release.repin_smoke_passed(
                        release.sanitize_repin_smoke(failed),
                        hashlib.sha256(self.fixture.placement.host.encode()).hexdigest(),
                    ))
                catalog = load_catalog()
                target = catalog.get("gpt-6.1-sol")
                for field, value in (("api", "embedding"), ("api", "mai"),
                                     ("reasoningEffort", []), ("reasoningEffort", None)):
                    with (
                        self.subTest(field=field, value=value),
                        patch.object(target, field, value),
                        patch("ai4ia_api.catalog.load_catalog", return_value=catalog),
                    ):
                        with self.assertRaises(self.rm.ReadinessError) as caught:
                            self.build(thin=response_bytes)
                        self.assertEqual(caught.exception.code, "repin-thin-target")
                        failed, sent, clients = run(self.settings(response_payload))
                        self.assertEqual((failed["phase"], sent, clients), ("config", [], []))
                gateway = real_gateway(self.settings(response_payload))
                request = gateway.build_responses_request(
                    deployment=self.ISSUED, messages=[{"role": "user", "content": "Reply with OK."}],
                    params={"max_tokens": release.C4_MAX_OUTPUT_TOKENS},
                )
                self.assertIs(request.json["store"], False)
                self.assertGreater(request.json["max_output_tokens"], release.C4_MAX_OUTPUT_TOKENS)
                import asyncio

                asyncio.run(gateway.close())
            program = release.repin_smoke_program(hashlib.sha256(self.thin).hexdigest())
            for flag in ("AI4IA_HARD_QUOTA_ENABLED", "AI4IA_GROUP_POLICY_ENABLED"):
                altered = copy.deepcopy(payload)
                self.items(altered).append({"name": flag, "value": "true"})
                blocked, sent, clients = run(self.settings(altered))
                with self.subTest(flag=flag):
                    self.assertEqual((blocked["phase"], sent, clients), ("controls", [], []))
                    self.assertFalse(release.repin_smoke_passed(
                        release.sanitize_repin_smoke(blocked),
                        hashlib.sha256(self.fixture.placement.host.encode()).hexdigest(),
                    ))

    def test_invalid_runtime_mode_and_targets_never_send(self):
        import asyncio
        import httpx

        from ai4ia_api.catalog import load_catalog
        from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError

        sent = []

        def respond(request):
            sent.append(request)
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        async def token(_scope):
            return "synthetic-bearer"

        with self.pins():
            payload = self.build()
            settings = self.settings(payload)
            physical = load_catalog().get("gpt-5.4").options[0].deploymentName

            async def check():
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
                    gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=token)
                    for target in ("unissued-canonical-name", physical):
                        with self.subTest(target=target), self.assertRaises(ModelGatewayError):
                            await gateway.complete(
                                deployment=target, api="chat", messages=[{"role": "user", "content": "test"}],
                            )
                        self.assertEqual(sent, [])
                    await gateway.complete(
                        deployment=self.ISSUED, api="chat", messages=[{"role": "user", "content": "test"}],
                    )
                    self.assertEqual(len(sent), 1)
                    await gateway.close()
                    for mode in (None, "legacy"):
                        altered = copy.deepcopy(payload)
                        items = self.items(altered)
                        marker = next(i for i in items if i["name"] == CUTOVER.C3_CONSUMER_MODE)
                        if mode is None:
                            items.remove(marker)
                        else:
                            marker["value"] = mode
                        with self.subTest(mode=mode), self.assertRaises(RuntimeError):
                            ModelGatewayClient(self.settings(altered), http, shared_gateway_token_provider=token)
                        self.assertEqual(len(sent), 1)

            asyncio.run(check())

    def test_thin_manifest_cannot_pass_as_legacy(self):
        with self.pins(REPIN_CONSUMER_MODE="legacy", REPIN_API_IMAGE=self.fixture.IMAGE):
            payload = self.build(thin_manifest_bytes=None, thin_image_receipt_bytes=None,
                                 api_image=self.fixture.IMAGE)
            self.assertIsNone(self.proof(payload))
            next(item for item in self.items(payload) if item["name"] == CUTOVER.C3_MANIFEST)["value"] = (
                self.thin.decode()
            )
            self.assertEqual(self.proof(payload), "repin-manifest")

    def test_binding_uses_the_app_thin_contract(self):
        from ai4ia_api import thin_gateway_contract

        with (
            self.pins(),
            patch.object(thin_gateway_contract, "load_thin_gateway_manifest",
                         wraps=thin_gateway_contract.load_thin_gateway_manifest) as loader,
        ):
            manifest = CUTOVER.validate_repin_thin_binding(
                self.thin, API_CLIENT_ID, self.shared, self.sidecar,
            )
        loader.assert_called_once_with(self.thin.decode(), api_identity_client_id=API_CLIENT_ID)
        self.assertEqual(manifest.models["gpt-5.4"], self.ISSUED)

    def test_thin_binding_refusals_precede_payload_creation(self):
        catalog = runtime_catalog.load_catalog()
        physical = next(
            option.deploymentName for entry in catalog.models for option in entry.options
            if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", option.deploymentName)
        )
        doc = json.loads(self.thin)
        cases = {
            "legacy-manifest": (self.shared, {}, "repin-thin-manifest"),
            "caller": (json.dumps({**doc, "callerClientId":
                                   "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"}).encode(),
                       {}, "repin-thin-manifest"),
            "provider-host": (json.dumps({**doc, "baseUrl": "https://example.openai.azure.com/v1"}).encode(),
                              {}, "repin-thin-manifest"),
            "wrong-binding": (json.dumps({**doc, "baseUrl": "https://other.example.invalid/v1"}).encode(),
                              {}, "repin-thin-binding"),
            "missing-name": (self.thin, {"REPIN_THIN_SMOKE_NAME": "missing-issued-name"},
                             "repin-thin-target"),
            "physical-name": (json.dumps({**doc, "models": {"gpt-5.4": physical}}).encode(),
                              {"REPIN_THIN_SMOKE_NAME": physical}, "repin-thin-target"),
            "length": (self.thin, {"REPIN_THIN_MANIFEST_SIZE": len(self.thin) + 1}, "repin-thin-manifest"),
            "digest": (self.thin, {"REPIN_THIN_MANIFEST_SHA256": "0" * 64}, "repin-thin-manifest"),
        }
        with self.pins():
            self.build()
        for label, (thin, changes, code) in cases.items():
            with self.subTest(label=label), self.pins(thin=thin, **changes):
                with self.assertRaises(self.rm.ReadinessError) as caught:
                    self.build(thin=thin)
                self.assertEqual(caught.exception.code, code)

    def test_receipt_requires_exact_producer_shape_and_source(self):
        doc = json.loads(self.receipt)
        cases = {
            "extra": ({**doc, "extra": True}, "repin-canary-receipt"),
            "missing": ({k: v for k, v in doc.items() if k != "runId"}, "repin-canary-receipt"),
            "production": ({**doc, "productionProof": True}, "repin-canary-receipt"),
            "missing-proof": ({k: v for k, v in doc.items() if k != "productionProof"},
                              "repin-canary-receipt"),
            "image": ({**doc, "image": self.IMAGE[:-1] + "d"}, "repin-canary-receipt"),
            "source": ({**doc, "sourceSha": "2" * 40}, "repin-canary-source"),
            "run-id-type": ({**doc, "runId": 123}, "repin-canary-receipt"),
            "run-attempt-type": ({**doc, "runAttempt": True}, "repin-canary-receipt"),
        }
        with self.pins():
            self.assertEqual(CUTOVER.validate_repin_canary_receipt(self.receipt, self.IMAGE), doc)
        for label, (value, code) in cases.items():
            data = json.dumps(value, separators=(",", ":")).encode()
            with self.subTest(label=label), self.pins(receipt=data):
                with self.assertRaises(self.rm.ReadinessError) as caught:
                    self.build(receipt=data)
                self.assertEqual(caught.exception.code, code)
        duplicate = self.receipt[:-1] + b',"productionProof":false}'
        with self.pins(receipt=duplicate), self.assertRaises(self.rm.ReadinessError) as caught:
            self.build(receipt=duplicate)
        self.assertEqual(caught.exception.code, "repin-canary-receipt")
        with self.pins(REPIN_THIN_IMAGE_RECEIPT_SHA256="0" * 64):
            with self.assertRaises(self.rm.ReadinessError) as caught:
                self.build()
            self.assertEqual(caught.exception.code, "repin-canary-receipt")

    def test_operator_and_image_sources_are_independently_bound(self):
        from scripts.tests.test_hosted_gateway_release import (
            APP, RepinCreateTests, env as release_env,
        )

        operator_sha = "a" * 40
        image = "acrai4iavypvgrncoed2o.azurecr.io/ai4ia/canary/api@sha256:" + "c" * 64
        image_receipt = json.dumps({**json.loads(self.receipt), "image": image}).encode()
        self.assertNotEqual(operator_sha, self.IMAGE_SOURCE_SHA)
        with (
            self.pins(receipt=image_receipt, REPIN_API_IMAGE=image),
            patch.multiple(release, REPIN_MANIFEST_SIZE=len(self.shared),
                           REPIN_SIDECAR_SIZE=len(self.sidecar), REPIN_READINESS_SIZE=len(self.readiness)),
        ):
            for stage in release.REPIN_STAGES:
                qualify = stage == "repin-qualify-api"
                extras = {
                    "AI4IA_C2_SHARED_READINESS_GZIP_B64": RepinCreateTests.packed(self.readiness),
                    "AI4IA_REPIN_CANDIDATE_REVISION": APP + "--repin-abcdef0-42",
                    "AI4IA_REPIN_CANARY_TEMPLATE_SHA256": "9" * 64,
                } if qualify else {}
                values = release_env(
                    AI4IA_RELEASE_STAGE=stage, AI4IA_ROLLBACK_REVISION=release.C3_REVISION,
                    GITHUB_SHA=operator_sha, AI4IA_REVIEWED_SHA=operator_sha,
                    AI4IA_REPIN_API_IMAGE=image, AI4IA_REPIN_SHARED_MANIFEST=self.shared.decode(),
                    AI4IA_REPIN_SHARED_SIDECAR_GZIP_B64=RepinCreateTests.packed(self.sidecar),
                    AI4IA_REPIN_THIN_MANIFEST=self.thin.decode(),
                    AI4IA_REPIN_THIN_IMAGE_RECEIPT=image_receipt.decode(), **extras,
                )
                with self.subTest(stage=stage):
                    self.assertEqual(release.validate_environment(values), stage)
                    inputs = release.load_repin_inputs(values, readiness=qualify)
                    self.assertEqual(json.loads(inputs["thin_image_receipt"])["sourceSha"],
                                     self.IMAGE_SOURCE_SHA)
                    other_operator = {**values, "GITHUB_SHA": "b" * 40, "AI4IA_REVIEWED_SHA": "b" * 40}
                    self.assertEqual(release.validate_environment(other_operator), stage)
                    self.assertEqual(release.load_repin_inputs(other_operator, readiness=qualify), inputs)
                    wrong_operator = {**values, "AI4IA_REVIEWED_SHA": self.IMAGE_SOURCE_SHA}
                    with self.assertRaises(release.Refused) as refused:
                        release.validate_environment(wrong_operator)
                    self.assertEqual(refused.exception.phase, "admission")
                    def no_credentials(*_args):
                        raise AssertionError("Operator mismatch must refuse before credentials")

                    outcome = release.execute(wrong_operator, token_source=no_credentials,
                                              arm_class=no_credentials)
                    self.assertEqual((outcome["outcome"], outcome["phase"], outcome["writes"]),
                                     ("refused", "admission", 0))

                    wrong_image_receipt = json.dumps({
                        **json.loads(image_receipt), "sourceSha": operator_sha,
                    }).encode()
                    with patch.object(CUTOVER, "REPIN_THIN_IMAGE_RECEIPT_SHA256",
                                      hashlib.sha256(wrong_image_receipt).hexdigest()):
                        with self.assertRaises(release.Refused) as refused:
                            release.load_repin_inputs(
                                {**values, "AI4IA_REPIN_THIN_IMAGE_RECEIPT": wrong_image_receipt.decode()},
                                readiness=qualify,
                            )
                    self.assertEqual(refused.exception.phase, "repin-canary-source")
                    with patch.object(CUTOVER, "REPIN_THIN_IMAGE_SOURCE_SHA", operator_sha):
                        with self.assertRaises(release.Refused) as refused:
                            release.load_repin_inputs(values, readiness=qualify)
                    self.assertEqual(refused.exception.phase, "repin-canary-source")

    def test_canary_image_is_worker_free_and_never_promotable(self):
        from scripts.tests.test_hosted_gateway_release import RepinCreateTests

        with self.pins():
            payload = self.build()
            self.assertEqual(payload["properties"]["template"]["containers"][0]["image"], self.IMAGE)
            with self.assertRaises(self.rm.ReadinessError) as caught:
                self.build(qualification=None, readiness_bytes=self.readiness, t0=self.fixture.fx.T0)
            self.assertEqual(caught.exception.code, "thin-r1-readiness-unavailable")
            with self.assertRaises(self.rm.ReadinessError) as caught:
                self.build(qualification=None, readiness_bytes=self.readiness, t0=self.fixture.fx.T0,
                           recovery_candidate=False)
            self.assertEqual(caught.exception.code, "repin-canary-promotion")
            with patch.object(release, "REPIN_OWNER_DECISION", RepinCreateTests.ACCEPTED):
                with self.assertRaises(release.Refused) as refused:
                    self.build(
                        via_release=True, qualification=None, readiness_bytes=self.readiness,
                        t0=self.fixture.fx.T0, recovery_candidate=False,
                    )
                self.assertEqual(refused.exception.phase, "repin-canary-promotion")
            app, revision = snapshot("Multiple")
            production = "example.azurecr.io/ai4ia/api-test@sha256:" + "d" * 64
            CUTOVER.build_payload(app, revision, resource_id=app["id"], stage="C2",
                                  suffix="c2-aaaaaaa-1", api_image=production,
                                  existing_revisions=revision_inventory(["api--r0"]))
            with self.assertRaisesRegex(ValueError, "exact api repository"):
                CUTOVER.build_payload(app, revision, resource_id=app["id"], stage="C2",
                                      suffix="c2-aaaaaaa-1", api_image=self.IMAGE,
                                      existing_revisions=revision_inventory(["api--r0"]))
        for image in (
            "other.azurecr.io/ai4ia/canary/api@sha256:" + "c" * 64,
            "example.azurecr.io/ai4ia/canary/other@sha256:" + "c" * 64,
            "example.azurecr.io/ai4ia/canary/api:latest",
        ):
            doc = {**json.loads(self.receipt), "image": image}
            receipt = json.dumps(doc).encode()
            with self.subTest(image=image), self.pins(receipt=receipt, REPIN_API_IMAGE=image):
                with self.assertRaises(ValueError):
                    self.build(receipt=receipt, api_image=image)

    def test_release_admits_the_canary_repository_only_for_thin_r0_and_r1(self):
        from scripts.tests.test_hosted_gateway_release import APP, env as release_env

        image = "acrai4iavypvgrncoed2o.azurecr.io/ai4ia/canary/api@sha256:" + "c" * 64

        def values(stage, candidate_image=image):
            qualify = {
                "AI4IA_REPIN_CANDIDATE_REVISION": APP + "--repin-abcdef0-42",
                "AI4IA_REPIN_CANARY_TEMPLATE_SHA256": "9" * 64,
            } if stage == "repin-qualify-api" else {}
            return release_env(AI4IA_RELEASE_STAGE=stage, AI4IA_ROLLBACK_REVISION=release.C3_REVISION,
                               AI4IA_REPIN_API_IMAGE=candidate_image, **qualify)

        with patch.object(release, "cutover", return_value=CUTOVER), \
                patch.object(CUTOVER, "REPIN_CONSUMER_MODE", "thin"):
            for stage in release.REPIN_STAGES:
                self.assertEqual(release.validate_environment(values(stage)), stage)
                for bad in (
                    "other.azurecr.io/ai4ia/canary/api@sha256:" + "c" * 64,
                    "acrai4iavypvgrncoed2o.azurecr.io/ai4ia/canary/other@sha256:" + "c" * 64,
                    "acrai4iavypvgrncoed2o.azurecr.io/ai4ia/canary/api:latest",
                ):
                    with self.subTest(stage=stage, image=bad), self.assertRaises(release.Refused):
                        release.validate_environment(values(stage, bad))
            for stage in ("c3-api", "c4-api", "rollback-api", "deactivate-api"):
                with self.subTest(stage=stage), self.assertRaises(release.Refused):
                    release.validate_environment(values(stage))
        with patch.object(release, "cutover", return_value=CUTOVER), \
                patch.object(CUTOVER, "REPIN_CONSUMER_MODE", "legacy"):
            with self.assertRaises(release.Refused):
                release.validate_environment(values("repin-create-pending-api"))

    def test_unset_thin_source_pins_refuse_before_credentials(self):
        from scripts.tests.test_hosted_gateway_release import APP, env as release_env

        self.assertEqual(CUTOVER.REPIN_CONSUMER_MODE, "legacy")
        self.assertIsNone(CUTOVER.REPIN_API_IMAGE)
        for field in ("REPIN_THIN_MANIFEST_SHA256", "REPIN_THIN_MANIFEST_SIZE",
                      "REPIN_THIN_SMOKE_NAME", "REPIN_THIN_IMAGE_SOURCE_SHA",
                      "REPIN_THIN_IMAGE_RECEIPT_SHA256"):
            self.assertIsNone(getattr(CUTOVER, field))
        image = "acrai4iavypvgrncoed2o.azurecr.io/ai4ia/canary/api@sha256:" + "c" * 64
        image_receipt = json.dumps({**json.loads(self.receipt), "image": image}).encode()

        def forbidden(*_args):
            raise AssertionError("Unset source pins must refuse before credentials")

        with (
            self.pins(receipt=image_receipt, REPIN_API_IMAGE=image),
            patch.multiple(release, REPIN_MANIFEST_SIZE=len(self.shared),
                           REPIN_SIDECAR_SIZE=len(self.sidecar), REPIN_READINESS_SIZE=len(self.readiness)),
        ):
            for stage in release.REPIN_STAGES:
                extras = {
                    "AI4IA_REPIN_CANDIDATE_REVISION": APP + "--repin-abcdef0-42",
                    "AI4IA_REPIN_CANARY_TEMPLATE_SHA256": "9" * 64,
                } if stage == "repin-qualify-api" else {}
                values = release_env(
                    AI4IA_RELEASE_STAGE=stage, AI4IA_ROLLBACK_REVISION=release.C3_REVISION,
                    AI4IA_REPIN_API_IMAGE=image, **extras,
                )
                for field, expected in (
                    ("REPIN_THIN_MANIFEST_SHA256", "repin-thin-not-pinned"),
                    ("REPIN_THIN_SMOKE_NAME", "repin-thin-not-pinned"),
                    ("REPIN_API_IMAGE", "repin-image-not-pinned"),
                    ("REPIN_THIN_IMAGE_SOURCE_SHA", "repin-canary-receipt-not-pinned"),
                    ("REPIN_THIN_IMAGE_RECEIPT_SHA256", "repin-canary-receipt-not-pinned"),
                ):
                    with self.subTest(stage=stage, field=field), patch.object(CUTOVER, field, None):
                        result = release.execute(values, token_source=forbidden, arm_class=forbidden)
                        self.assertEqual((result["outcome"], result["phase"], result["writes"]),
                                         ("refused", expected, 0))

    def test_real_r0_and_r1_bind_the_canary_receipt_and_readback(self):
        from scripts.tests.test_hosted_gateway_release import (
            APP, R0, ZERO, FakeArm, RepinCreateTests, env as release_env, metrics,
        )

        image = "acrai4iavypvgrncoed2o.azurecr.io/ai4ia/canary/api@sha256:" + "c" * 64
        image_receipt = json.dumps({**json.loads(self.receipt), "image": image}).encode()
        now = datetime.now(UTC)
        with patch.object(self.fixture.fx, "T0", now):
            _, _, _, _, self.readiness = self.fixture.inputs()
        items = copy.deepcopy(self.revision["properties"]["template"]["containers"][0]["env"])
        arm = FakeArm(image=release.IMAGES["api"], extra_env=items)
        serving = arm.revisions.pop(R0)
        serving["name"] = release.C3_REVISION
        serving["id"] = release.APPS["api"] + "/revisions/" + release.C3_REVISION
        arm.revisions[release.C3_REVISION] = serving
        arm.revisions[release.R1_REVISION] = arm.revision(release.R1_REVISION, release.IMAGES["api"], [])
        arm.app["properties"].update(latestRevisionName=release.C3_REVISION,
                                     latestReadyRevisionName=release.C3_REVISION)
        arm.app["properties"]["configuration"]["ingress"]["traffic"] = [
            {"revisionName": release.C3_REVISION, "weight": 100}]
        arm.gate_values = [metrics(ZERO, at=now - timedelta(minutes=1))]
        origin_calls, smoke_calls = [], []

        def origin(*args):
            origin_calls.append(args[2])
            return {"phase": "complete", "fqdn": self.fixture.placement.host,
                    "addresses": [self.fixture.placement.private_address]}

        def smoke(*args):
            smoke_calls.append(args[2:])
            return {
                "phase": "complete", "base": hashlib.sha256(self.fixture.placement.host.encode()).hexdigest(),
                "s7p_id_sha256": "f" * 64, "sends": 1, "status": 200,
                "shared": True, "host": True, "done": True,
            }

        def values(stage, **extra):
            inputs = {
                "AI4IA_RELEASE_STAGE": stage, "AI4IA_ROLLBACK_REVISION": release.C3_REVISION,
                "AI4IA_REPIN_API_IMAGE": image, "AI4IA_REPIN_SHARED_MANIFEST": self.shared.decode(),
                "AI4IA_REPIN_SHARED_SIDECAR_GZIP_B64": RepinCreateTests.packed(self.sidecar),
                "AI4IA_REPIN_THIN_MANIFEST": self.thin.decode(),
                "AI4IA_REPIN_THIN_IMAGE_RECEIPT": image_receipt.decode(),
            }
            inputs.update(extra)
            return release_env(**inputs)

        def runner(stage, **extra):
            output = {"steps": []}
            gate = release.DtsGate(arm, now=lambda: now, attempts=1, wait=1)
            instance = release.Release(
                arm, values(stage, **extra), output, gate=gate, now=lambda: now,
                origin_probe=origin, repin_smoke=smoke, budget=RepinCreateTests.Budget(),
            )
            return instance, output

        with (
            self.pins(receipt=image_receipt, REPIN_API_IMAGE=image),
            patch.multiple(
                release, MANIFEST_SIZE=len(self.dedicated),
                MANIFEST_SHA256=hashlib.sha256(self.dedicated).hexdigest(),
                REPIN_MANIFEST_SIZE=len(self.shared), REPIN_SIDECAR_SIZE=len(self.sidecar),
                REPIN_READINESS_SIZE=len(self.readiness),
            ),
        ):
            original_builder = release.build_payload
            for kind, expected in (
                ("missing-mode", "repin-consumer-mode"),
                ("wrong-mode", "repin-consumer-mode"),
                ("duplicate-mode", "repin-consumer-mode"),
                ("legacy-manifest", "repin-thin-manifest"),
                ("identity", "repin-thin-binding"),
                ("extra-env", "repin-canary-delta"),
            ):
                def altered(*args, **kwargs):
                    payload = original_builder(*args, **kwargs)
                    env_items = self.items(payload)
                    marker = next(i for i in env_items if i["name"] == CUTOVER.C3_CONSUMER_MODE)
                    if kind == "missing-mode":
                        env_items.remove(marker)
                    elif kind == "wrong-mode":
                        marker["value"] = "legacy"
                    elif kind == "duplicate-mode":
                        env_items.append(copy.deepcopy(marker))
                    elif kind == "legacy-manifest":
                        next(i for i in env_items if i["name"] == CUTOVER.C3_MANIFEST)["value"] = (
                            self.shared.decode()
                        )
                    elif kind == "identity":
                        next(i for i in env_items if i["name"] == "AZURE_CLIENT_ID")["value"] = (
                            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
                        )
                    else:
                        env_items.append({"name": "UNREVIEWED_ENV", "value": "changed"})
                    return payload

                with self.subTest(kind=kind), patch.object(release, "build_payload", altered):
                    refused, _ = runner("repin-create-pending-api")
                    with self.assertRaises(release.Refused) as caught:
                        refused.run("repin-create-pending-api")
                    self.assertEqual(caught.exception.phase, expected)
                    self.assertEqual((arm.writes, origin_calls, smoke_calls), (0, [], []))
            with patch.object(CUTOVER, "REPIN_THIN_SMOKE_NAME", "absent-issued-name"):
                refused, _ = runner("repin-create-pending-api")
                with self.assertRaises(release.Refused) as caught:
                    refused.run("repin-create-pending-api")
                self.assertEqual(caught.exception.phase, "repin-thin-target")
                self.assertEqual((arm.writes, origin_calls, smoke_calls), (0, [], []))
            thin_doc = json.loads(self.thin)
            physical = next(
                option.deploymentName for entry in runtime_catalog.load_catalog().models
                for option in entry.options
                if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", option.deploymentName)
            )
            invalid_bindings = {
                "missing": (b"", {}, "repin-thin-manifest"),
                "wrong-length": (self.thin, {"REPIN_THIN_MANIFEST_SIZE": len(self.thin) + 1},
                                 "repin-thin-manifest"),
                "wrong-digest": (self.thin, {"REPIN_THIN_MANIFEST_SHA256": "0" * 64},
                                 "repin-thin-manifest"),
                "legacy": (self.shared, {}, "repin-thin-manifest"),
                "caller": (json.dumps({**thin_doc, "callerClientId":
                                       "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"}).encode(),
                           {}, "repin-thin-manifest"),
                "provider-host": (json.dumps({**thin_doc, "baseUrl":
                                              "https://example.openai.azure.com/v1"}).encode(),
                                  {}, "repin-thin-manifest"),
                "wrong-binding": (json.dumps({**thin_doc, "baseUrl":
                                              "https://other.example.invalid/v1"}).encode(),
                                  {}, "repin-thin-binding"),
                "physical-only": (json.dumps({**thin_doc, "models": {"gpt-5.4": physical}}).encode(),
                                  {"REPIN_THIN_SMOKE_NAME": physical}, "repin-thin-target"),
            }
            for kind, (data, overrides, expected) in invalid_bindings.items():
                pins = {"REPIN_THIN_MANIFEST_SIZE": len(data),
                        "REPIN_THIN_MANIFEST_SHA256": hashlib.sha256(data).hexdigest()}
                pins.update(overrides)
                # The missing input is tested against the valid reviewed length.
                if kind == "missing":
                    pins["REPIN_THIN_MANIFEST_SIZE"] = len(self.thin)
                with self.subTest(kind=kind), patch.multiple(CUTOVER, **pins):
                    refused, _ = runner("repin-create-pending-api",
                                        AI4IA_REPIN_THIN_MANIFEST=data.decode())
                    with self.assertRaises(release.Refused) as caught:
                        refused.run("repin-create-pending-api")
                    self.assertEqual(caught.exception.phase, expected)
                    self.assertEqual((arm.writes, origin_calls, smoke_calls), (0, [], []))
            bad_receipt = json.dumps({**json.loads(image_receipt), "productionProof": True}).encode()
            with patch.object(CUTOVER, "REPIN_THIN_IMAGE_RECEIPT_SHA256",
                              hashlib.sha256(bad_receipt).hexdigest()):
                refused, _ = runner("repin-create-pending-api",
                                    AI4IA_REPIN_THIN_IMAGE_RECEIPT=bad_receipt.decode())
                with self.assertRaises(release.Refused) as caught:
                    refused.run("repin-create-pending-api")
                self.assertEqual(caught.exception.phase, "repin-canary-receipt")
                self.assertEqual((arm.writes, origin_calls, smoke_calls), (0, [], []))
            bad_source = json.dumps({**json.loads(image_receipt), "sourceSha": "2" * 40}).encode()
            with patch.object(CUTOVER, "REPIN_THIN_IMAGE_RECEIPT_SHA256",
                              hashlib.sha256(bad_source).hexdigest()):
                refused, _ = runner("repin-create-pending-api",
                                    AI4IA_REPIN_THIN_IMAGE_RECEIPT=bad_source.decode())
                with self.assertRaises(release.Refused) as caught:
                    refused.run("repin-create-pending-api")
                self.assertEqual(caught.exception.phase, "repin-canary-source")
                self.assertEqual((arm.writes, origin_calls, smoke_calls), (0, [], []))
            creator, created = runner("repin-create-pending-api")
            creator.run("repin-create-pending-api")
            candidate, digest = created["candidate"], created["canary_template_sha256"]
            self.assertEqual(created["create_binding"]["expected"], created["create_binding"]["actual"])
            self.assertEqual(created["create_binding"]["expected"]["image"], image)
            self.assertEqual((arm.writes, smoke_calls), (1, []))
            self.assertTrue(release.traffic_is(arm.app, release.C3_REVISION))
            self.assertTrue(creator.repin_candidate(arm.revisions[candidate], APP))
            for props in (None, [], {"template": []}, {"template": {"containers": [None]}}):
                with self.subTest(malformed=props):
                    self.assertFalse(creator.repin_candidate({"name": candidate, "properties": props}, APP))
            self.assertFalse(release.gateway_on_template(
                arm.revisions[candidate], ",".join(self.rm.STAGE_A_DEPLOYMENTS),
            ))
            qualify_args = {
                "AI4IA_C2_SHARED_READINESS_GZIP_B64": RepinCreateTests.packed(self.readiness),
                "AI4IA_REPIN_CANDIDATE_REVISION": candidate,
                "AI4IA_REPIN_CANARY_TEMPLATE_SHA256": digest,
            }
            qualifier, qualified = runner("repin-qualify-api", **qualify_args)
            with self.assertRaises(release.Refused) as caught:
                qualifier.run("repin-qualify-api")
            self.assertEqual(caught.exception.phase, "thin-r1-readiness-unavailable")
            self.assertEqual((arm.writes, smoke_calls), (1, []))
            self.assertTrue(release.traffic_is(arm.app, release.C3_REVISION))

            # Remaining controls exercise the existing recognition/smoke seam only,
            # with a fake readiness implementation, not production qualification.
            guard = patch("scripts.thin_r1_readiness.require_ready", return_value=None)
            guard.start()
            self.addCleanup(guard.stop)
            qualifier, qualified = runner("repin-qualify-api", **qualify_args)
            qualifier.run("repin-qualify-api")
            self.assertEqual((qualified["qualification"], arm.writes), ("qualified", 1))
            self.assertEqual(qualified["canary_binding"]["expected"], qualified["canary_binding"]["actual"])
            self.assertEqual(smoke_calls, [(candidate, hashlib.sha256(self.thin).hexdigest())])
            self.assertEqual(origin_calls, [candidate, candidate])
            self.assertTrue(release.traffic_is(arm.app, release.C3_REVISION))
            original = arm.revisions[candidate]
            changed = copy.deepcopy(original)
            identity = next(i for i in changed["properties"]["template"]["containers"][0]["env"]
                            if i["name"] == "AZURE_CLIENT_ID")
            identity["value"] = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
            arm.revisions[candidate] = changed
            changed_args = {**qualify_args, "AI4IA_REPIN_CANARY_TEMPLATE_SHA256":
                            CUTOVER.canary_template_sha256(changed["properties"]["template"])}
            refusal, _ = runner("repin-qualify-api", **changed_args)
            with self.assertRaises(release.Refused) as caught:
                refusal.run("repin-qualify-api")
            self.assertEqual(caught.exception.phase, "repin-thin-binding")
            self.assertEqual((arm.writes, len(smoke_calls)), (1, 1))
            arm.revisions[candidate] = original
            with patch.object(CUTOVER, "REPIN_THIN_SMOKE_NAME", "absent-issued-name"):
                refusal, _ = runner("repin-qualify-api", **qualify_args)
                with self.assertRaises(release.Refused) as caught:
                    refusal.run("repin-qualify-api")
                self.assertEqual(caught.exception.phase, "repin-thin-target")
                self.assertEqual((arm.writes, len(smoke_calls)), (1, 1))
            for name in (CUTOVER.C3_CONSUMER_MODE, CUTOVER.C3_MANIFEST):
                original = arm.revisions[candidate]
                changed = copy.deepcopy(original)
                item = next(i for i in changed["properties"]["template"]["containers"][0]["env"]
                            if i["name"] == name)
                item["value"] += "x"
                arm.revisions[candidate] = changed
                refusal, _ = runner("repin-qualify-api", **qualify_args)
                with self.subTest(name=name), self.assertRaises(release.Refused) as caught:
                    refusal.run("repin-qualify-api")
                self.assertEqual(caught.exception.phase, "repin-candidate")
                self.assertEqual((arm.writes, len(smoke_calls)), (1, 1))
                arm.revisions[candidate] = original


class CutoverTests(unittest.TestCase):
    def build(self, app, revision, **kwargs):
        return CUTOVER.build_payload(app, revision, resource_id=app["id"], **kwargs)

    def build_c3(
        self, app, revision, *, inputs=None, deployments=C3_DEPLOYMENTS, digest=None,
        category="chat", sku="GlobalStandard", **extra,
    ):
        manifest_bytes, sidecar_bytes = inputs or synthetic_c3_inputs()
        patches = pin_synthetic_c3_inputs(manifest_bytes, sidecar_bytes)
        with tempfile.TemporaryDirectory() as directory, patches[0], patches[1], \
                synthetic_runtime_catalog(directory, category=category, sku=sku):
            return self.build(
                app, revision, stage="C3", suffix="gateway-on-1",
                existing_revisions=revision_inventory(["api--r0", "api--old"]),
                manifest_bytes=manifest_bytes, classification_sidecar_bytes=sidecar_bytes,
                deployments_bytes=deployments,
                deployments_sha256=digest or hashlib.sha256(deployments).hexdigest(),
                **extra,
            )

    def test_c1_single_request_preserves_everything_except_mode_and_traffic(self):
        app, revision = snapshot()
        app["properties"]["configuration"]["ingress"]["traffic"] = [
            {"latestRevision": True, "weight": 100},
        ]
        original = copy.deepcopy(app)
        payload = self.build(app, revision, stage="C1")
        self.assertNotIn("template", payload["properties"])
        expected = copy.deepcopy(original)
        expected["properties"]["configuration"]["activeRevisionsMode"] = "Multiple"
        expected["properties"]["configuration"]["ingress"]["traffic"] = [
            {"revisionName": "api--r0", "weight": 100},
        ]
        self.assertEqual(merge_patch(app, payload), expected)
        self.assertEqual(app, original)

    def test_c1_web_transitions_single_to_multiple_and_pins_latest_r0_without_template(self):
        app, revision = snapshot("Single", service="web")
        app["properties"]["configuration"]["ingress"]["traffic"] = [
            {"latestRevision": True, "weight": 100},
        ]
        original = copy.deepcopy(app)
        payload = self.build(app, revision, stage="C1", service="web")
        self.assertNotIn("template", payload["properties"])
        expected = copy.deepcopy(original)
        expected["properties"]["configuration"]["activeRevisionsMode"] = "Multiple"
        expected["properties"]["configuration"]["ingress"]["traffic"] = [
            {"revisionName": "ca-web-test--r0", "weight": 100},
        ]
        self.assertEqual(merge_patch(app, payload), expected)
        self.assertEqual(app, original)

    def test_c1_web_rejects_wrong_mode_name_and_revision_traffic(self):
        app, revision = snapshot("Multiple", service="web")
        with self.assertRaisesRegex(ValueError, "C1 requires Single mode"):
            self.build(app, revision, stage="C1", service="web")

        app, revision = snapshot("Single", service="web")
        app["name"] = "web-test"
        app["id"] = WEB_RESOURCE.rsplit("/", 1)[0] + "/web-test"
        revision["id"] = app["id"] + "/revisions/" + revision["name"]
        with self.assertRaisesRegex(ValueError, "web resource name"):
            self.build(app, revision, stage="C1", service="web")

        app, revision = snapshot("Single", service="web")
        app["properties"]["configuration"]["ingress"]["traffic"] = [
            {"revisionName": "ca-web-test--old", "weight": 100},
        ]
        with self.assertRaisesRegex(ValueError, "traffic must identify R0"):
            self.build(app, revision, stage="C1", service="web")

    def test_c2_candidate_image_keeps_r0_at_100_and_changes_only_image_and_suffix(self):
        app, revision = snapshot("Multiple")
        original = copy.deepcopy(app)
        old_template = copy.deepcopy(revision["properties"]["template"])
        candidate_image = old_template["containers"][0]["image"].rsplit("@", 1)[0] + "@sha256:" + "b" * 64
        payload = self.build(
            app, revision, stage="C2", suffix="image-1",
            api_image=candidate_image,
            existing_revisions=revision_inventory(["api--r0", "api--legacy"]),
        )
        merged = merge_patch(app, payload)
        self.assertEqual(
            merged["properties"]["configuration"]["activeRevisionsMode"], "Multiple",
        )
        self.assertEqual(
            merged["properties"]["configuration"]["ingress"]["traffic"],
            [{"revisionName": "api--r0", "weight": 100}],
        )
        candidate = merged["properties"]["template"]
        self.assertEqual(candidate["containers"][0]["image"], candidate_image)
        self.assertEqual(candidate["revisionSuffix"], "image-1")
        self.assertEqual(
            candidate["containers"][0]["env"], old_template["containers"][0]["env"],
        )
        candidate = copy.deepcopy(candidate)
        candidate["containers"][0]["image"] = old_template["containers"][0]["image"]
        candidate["revisionSuffix"] = old_template["revisionSuffix"]
        self.assertEqual(candidate, old_template)
        self.assertEqual(app, original)

    def test_c2_web_stages_only_accepted_image_and_preserves_writable_template(self):
        app, revision = snapshot("Multiple", service="web")
        for value in (app["properties"]["template"], revision["properties"]["template"]):
            value["containers"][0]["resources"]["ephemeralStorage"] = "2Gi"
            value["initContainers"] = [{
                "name": "init",
                "image": "example.azurecr.io/ai4ia/web-init@sha256:" + "c" * 64,
                "resources": {
                    "cpu": 0.1, "memory": "1Gi", "ephemeralStorage": "1Gi",
                },
            }]
        old_template = copy.deepcopy(revision["properties"]["template"])
        original_config = copy.deepcopy(app["properties"]["configuration"])
        candidate_image = old_template["containers"][0]["image"].rsplit("@", 1)[0] + "@sha256:" + "b" * 64
        rows = revision_inventory(
            ["ca-web-test--r0", "ca-web-test--old"], active_name="ca-web-test--r0",
        )
        payload = self.build(
            app, revision, stage="C2", service="web", suffix="web-image-1",
            web_image=candidate_image, existing_revisions=rows,
        )

        merged = merge_patch(app, payload)
        candidate = merged["properties"]["template"]
        expected = CUTOVER.writable_template_projection(old_template)
        expected["revisionSuffix"] = "web-image-1"
        expected["containers"][0]["image"] = candidate_image
        self.assertEqual(candidate, expected)
        self.assertNotIn("ephemeralStorage", candidate["containers"][0]["resources"])
        self.assertNotIn("ephemeralStorage", candidate["initContainers"][0]["resources"])
        self.assertEqual(merged["properties"]["configuration"], original_config)
        self.assertEqual(
            payload["properties"]["configuration"]["ingress"]["traffic"],
            [{"revisionName": "ca-web-test--r0", "weight": 100}],
        )

    def test_api_and_web_accept_only_observed_provider_template_projection(self):
        for service in ("api", "web"):
            app, revision = provider_projection_snapshot(service)
            self.assertNotEqual(
                app["properties"]["template"], revision["properties"]["template"],
            )
            old_template = revision["properties"]["template"]
            old_image = old_template["containers"][0]["image"]
            candidate_image = old_image.rsplit("@", 1)[0] + "@sha256:" + "b" * 64
            revision_name = revision["name"]
            with self.subTest(service=service):
                kwargs = {
                    "stage": "C2",
                    "service": service,
                    "suffix": "candidate-1",
                    "existing_revisions": revision_inventory(
                        [revision_name], active_name=revision_name,
                    ),
                }
                kwargs["api_image" if service == "api" else "web_image"] = candidate_image
                payload = self.build(app, revision, **kwargs)
                expected = CUTOVER.writable_template_projection(old_template)
                expected["revisionSuffix"] = "candidate-1"
                expected["containers"][0]["image"] = candidate_image
                self.assertEqual(payload["properties"]["template"], expected)

                changed = copy.deepcopy(app)
                changed["properties"]["template"]["containers"][0]["env"][0]["value"] = "changed"
                with self.assertRaisesRegex(ValueError, "identical writable template"):
                    self.build(changed, revision, **kwargs)

                malformed = copy.deepcopy(app)
                malformed["properties"]["template"]["containers"][0]["resources"][
                    "ephemeralStorage"
                ] = {"unknown": "provider-field"}
                with self.assertRaises(ValueError):
                    self.build(malformed, revision, **kwargs)

    def test_c2_web_rejects_bad_image_revision_and_service_inputs(self):
        for control in (
            "wrong-repository", "mutable", "same-image", "suffix-collision",
            "stale-inventory", "missing-r0", "inactive-r0", "wrong-container",
            "wrong-image-argument", "wrong-source-environment-repository",
            "wrong-mode", "latest-rule", "stale-latest", "stale-ready",
        ):
            app, revision = snapshot("Multiple", service="web")
            current = revision["properties"]["template"]["containers"][0]["image"]
            candidate = current.rsplit("@", 1)[0] + "@sha256:" + "b" * 64
            names = ["ca-web-test--r0", "ca-web-test--old"]
            active_name = "ca-web-test--r0"
            rows = revision_inventory(names, active_name=active_name)
            suffix = "web-image-1"
            image = candidate
            api_image = ""
            if control == "wrong-repository":
                image = "example.azurecr.io/ai4ia/api-test@sha256:" + "b" * 64
            elif control == "mutable":
                image = "example.azurecr.io/ai4ia/web-test:mutable"
            elif control == "same-image":
                image = current
            elif control == "suffix-collision":
                names.append("ca-web-test--web-image-1")
                rows = revision_inventory(names, active_name=active_name)
            elif control == "stale-inventory":
                rows = revision_inventory(
                    names, active_name=active_name,
                    observed_at=(datetime.now(UTC) - timedelta(seconds=121)).isoformat(),
                )
            elif control == "missing-r0":
                rows = revision_inventory(
                    ["ca-web-test--old"], active_name="ca-web-test--old",
                )
            elif control == "inactive-r0":
                rows = revision_inventory(names, active_name="ca-web-test--old")
            elif control == "wrong-container":
                app["properties"]["template"]["containers"][0]["name"] = "api"
                revision["properties"]["template"]["containers"][0]["name"] = "api"
            elif control == "wrong-image-argument":
                api_image, image = candidate, ""
            elif control == "wrong-source-environment-repository":
                source_image = "example.azurecr.io/ai4ia/web-prod@sha256:" + "a" * 64
                app["properties"]["template"]["containers"][0]["image"] = source_image
                revision["properties"]["template"]["containers"][0]["image"] = source_image
                image = source_image.rsplit("@", 1)[0] + "@sha256:" + "b" * 64
            elif control == "wrong-mode":
                app["properties"]["configuration"]["activeRevisionsMode"] = "Single"
            elif control == "latest-rule":
                app["properties"]["configuration"]["ingress"]["traffic"] = [
                    {"latestRevision": True, "weight": 100},
                ]
            elif control == "stale-latest":
                app["properties"]["latestRevisionName"] = "ca-web-test--old"
            elif control == "stale-ready":
                app["properties"]["latestReadyRevisionName"] = "ca-web-test--old"
            with self.subTest(control=control), self.assertRaises(ValueError):
                self.build(
                    app, revision, stage="C2", service="web", suffix=suffix,
                    api_image=api_image, web_image=image, existing_revisions=rows,
                )

        app, revision = snapshot("Multiple", service="web")
        with self.assertRaisesRegex(ValueError, "web service supports only C1 and C2"):
            self.build(app, revision, stage="C3", service="web")

    def test_c2_rejects_stale_or_ambiguous_revision_and_image_inputs(self):
        app, revision = snapshot("Multiple")
        current_image = revision["properties"]["template"]["containers"][0]["image"]
        candidate_image = current_image.rsplit("@", 1)[0] + "@sha256:" + "b" * 64
        controls = [
            ("mode", {"app_change": ("properties", "configuration", "activeRevisionsMode", "Single")}),
            ("latest", {"app_change": ("properties", "configuration", "ingress", "traffic", [{"latestRevision": True, "weight": 100}])}),
            ("stale", {"app_change": ("properties", "latestReadyRevisionName", "api--old")}),
            ("gateway-enabled", {"env_change": ("AI4IA_SHARED_GATEWAY_ENABLED", {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "value": "true"})}),
            ("gateway-secret-ref", {"env_change": ("AI4IA_SHARED_GATEWAY_ENABLED", {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "secretRef": "gate"})}),
            ("gateway-value-and-secret-ref", {"env_change": ("AI4IA_SHARED_GATEWAY_ENABLED", {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "value": "false", "secretRef": "gate"})}),
            ("pilot-enabled", {"env_change": ("AI4IA_CHAT_PILOT_ISOLATION_ENABLED", {"name": "AI4IA_CHAT_PILOT_ISOLATION_ENABLED", "value": "true"})}),
            ("pilot-secret-ref", {"env_change": ("AI4IA_CHAT_PILOT_ISOLATION_ENABLED", {"name": "AI4IA_CHAT_PILOT_ISOLATION_ENABLED", "secretRef": "pilot"})}),
            ("duplicate-selector", {"duplicate_env": "AI4IA_SHARED_GATEWAY_ENABLED"}),
            ("same-image", {"image": current_image}),
            ("tag", {"image": current_image.split("@", 1)[0] + ":mutable"}),
            ("wrong-repository", {"image": "other.azurecr.io/ai4ia/api-test@sha256:" + "b" * 64}),
            ("existing-suffix", {"suffix": "old", "revisions": ["api--r0", "api--old"]}),
            ("missing-r0", {"revisions": ["api--old"]}),
            ("duplicate-revisions", {"revisions": ["api--r0", "api--r0"]}),
            ("candidate-exists", {"revisions": ["api--r0", "api--image-1"]}),
            ("malformed-inventory", {"revisions": ["api--r0", "not-a-revision"]}),
            ("too-many-revisions", {"revisions": ["api--r0", *[f"api--old{i}" for i in range(640)]]}),
        ]
        for label, change in controls:
            changed_app, changed_revision = copy.deepcopy((app, revision))
            revisions = revision_inventory(change.get("revisions", ["api--r0"]))
            image = change.get("image", candidate_image)
            suffix = change.get("suffix", "image-1")
            if "app_change" in change:
                path = change["app_change"]
                target = changed_app
                *keys, value = path
                for key in keys[:-1]:
                    target = target[key]
                target[keys[-1]] = value
            if "env_change" in change:
                name, value = change["env_change"]
                env = changed_app["properties"]["template"]["containers"][0]["env"]
                env[:] = [item for item in env if item["name"] != name]
                env.append(value)
                changed_revision["properties"]["template"]["containers"][0]["env"] = copy.deepcopy(env)
            if "duplicate_env" in change:
                env = changed_app["properties"]["template"]["containers"][0]["env"]
                env.append(copy.deepcopy(next(item for item in env if item["name"] == change["duplicate_env"])))
                changed_revision["properties"]["template"]["containers"][0]["env"] = copy.deepcopy(env)
            with self.subTest(control=label), self.assertRaises(ValueError):
                self.build(
                    changed_app, changed_revision, stage="C2", suffix=suffix,
                    api_image=image, existing_revisions=revisions,
                )

    def test_c2_requires_all_stage_inputs(self):
        app, revision = snapshot("Multiple")
        image = revision["properties"]["template"]["containers"][0]["image"].rsplit("@", 1)[0] + "@sha256:" + "b" * 64
        for kwargs in (
            {"api_image": image},
            {"existing_revisions": revision_inventory(["api--r0"])},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.build(app, revision, stage="C2", suffix="image-1", **kwargs)

    def test_c2_allows_absent_selector_flags_with_private_reader_rows(self):
        app, revision = snapshot("Multiple")
        for item in ("AI4IA_SHARED_GATEWAY_ENABLED",):
            app["properties"]["template"]["containers"][0]["env"] = [
                env for env in app["properties"]["template"]["containers"][0]["env"]
                if env["name"] != item
            ]
            revision["properties"]["template"]["containers"][0]["env"] = copy.deepcopy(
                app["properties"]["template"]["containers"][0]["env"]
            )
        image = revision["properties"]["template"]["containers"][0]["image"].rsplit("@", 1)[0] + "@sha256:" + "b" * 64
        payload = self.build(
            app, revision, stage="C2", suffix="image-2", api_image=image,
            existing_revisions=revision_inventory(["api--r0"]),
        )
        self.assertEqual(payload["properties"]["template"]["containers"][0]["image"], image)

    def test_c2_rejects_hand_authored_completeness_claims_and_malformed_rows(self):
        app, revision = snapshot("Multiple")
        forged = {
            "complete": True,
            "names": ["api--r0"],
            "observedAt": "2099-01-01T00:00:00+00:00",
            "pages": 1,
            "source": "Microsoft.App/containerApps/revisions",
        }
        malformed = (
            forged,
            [{"active": True, "health": "Healthy", "name": "api--r0", "state": "Succeeded", "nextLink": "https://evil.invalid"}],
            revision_inventory(["api--r0", "api--r0"]),
        )
        for rows in malformed:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.build(
                    app, revision, stage="C2", suffix="image-1",
                    api_image="example.azurecr.io/ai4ia/api-test@sha256:" + "b" * 64,
                    existing_revisions=rows,
                )

    def test_revision_inventory_rejects_naive_times_and_enforces_aware_skew_bounds(self):
        now = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
        for observed_at in (
            datetime(2000, 1, 1, tzinfo=UTC).replace(tzinfo=None).isoformat(),
            now.replace(tzinfo=None).isoformat(),
        ):
            with self.subTest(observed_at=observed_at), self.assertRaisesRegex(ValueError, "timezone offset"):
                CUTOVER.validate_revision_rows(
                    revision_inventory(["api--r0"], observed_at=observed_at),
                    "api", "api--r0", "gw22s1", now=now,
                )
        for observed in (now - timedelta(seconds=120), now + timedelta(seconds=30)):
            CUTOVER.validate_revision_rows(
                revision_inventory(["api--r0"], observed_at=observed.isoformat()),
                "api", "api--r0", "gw22s1", now=now,
            )
        for observed in (now - timedelta(seconds=121), now + timedelta(seconds=31)):
            with self.subTest(observed=observed), self.assertRaisesRegex(ValueError, "last 120 seconds"):
                CUTOVER.validate_revision_rows(
                    revision_inventory(["api--r0"], observed_at=observed.isoformat()),
                    "api", "api--r0", "gw22s1", now=now,
                )

    def test_rejects_stale_unhealthy_drifted_or_ambiguous_snapshot(self):
        for field in ("latestRevisionName", "latestReadyRevisionName", "provisioningState"):
            app, revision = snapshot()
            app["properties"][field] = "unexpected"
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.build(app, revision, stage="C1")
        for field, value in (("active", False), ("healthState", "Unhealthy"), ("runningState", "Stopped")):
            app, revision = snapshot()
            revision["properties"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.build(app, revision, stage="C1")
        for traffic in (
            [], [{"revisionName": "other", "weight": 100}],
            [{"revisionName": "api--r0", "weight": 100, "latestRevision": True}],
            [{"revisionName": "api--r0", "weight": 100, "label": "old"}],
        ):
            app, revision = snapshot()
            app["properties"]["configuration"]["ingress"]["traffic"] = traffic
            with self.subTest(traffic=traffic), self.assertRaises(ValueError):
                self.build(app, revision, stage="C1")
        app, revision = snapshot()
        app["properties"]["template"]["scale"]["minReplicas"] = 2
        with self.assertRaises(ValueError):
            self.build(app, revision, stage="C1")

    def test_c3_adds_exactly_three_literals_to_r1_off_and_preserves_every_other_field(self):
        manifest_bytes, sidecar_bytes = synthetic_c3_inputs()
        for selector in (True, False):
            app, revision = c3_snapshot(selector=selector)
            original_app = copy.deepcopy(app)
            original_template = copy.deepcopy(revision["properties"]["template"])
            payload = self.build_c3(app, revision, inputs=(manifest_bytes, sidecar_bytes))

            self.assertEqual(app, original_app)
            self.assertEqual(set(payload["properties"]), {"configuration", "template"})
            self.assertEqual(payload["properties"]["configuration"], {
                "activeRevisionsMode": "Multiple",
                "ingress": {"traffic": [{"revisionName": "api--r0", "weight": 100}]},
            })
            expected = CUTOVER.writable_template_projection(original_template)
            expected["revisionSuffix"] = "gateway-on-1"
            env = expected["containers"][0]["env"]
            enabled = {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "value": "true"}
            if selector:
                env[next(
                    i for i, item in enumerate(env)
                    if item["name"] == "AI4IA_SHARED_GATEWAY_ENABLED"
                )] = enabled
            else:
                env.append(enabled)
            env.append({
                "name": "AI4IA_SHARED_GATEWAY_DEPLOYMENTS",
                "value": C3_DEPLOYMENTS.decode("ascii"),
            })
            env.append({
                "name": "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST",
                "value": manifest_bytes.decode("utf-8"),
            })
            candidate = payload["properties"]["template"]
            with self.subTest(selector=selector):
                self.assertEqual(candidate, expected)
                self.assertEqual(
                    candidate["containers"][0]["env"][-1]["value"].encode("utf-8"),
                    manifest_bytes,
                )
                self.assertIn(
                    {"name": "VOICE_UNCHANGED", "secretRef": "voice"},
                    candidate["containers"][0]["env"],
                )
                self.assertFalse(any(
                    item.get("secretRef") == "shared-gateway-activation-manifest"
                    for item in candidate["containers"][0]["env"]
                ))

    def test_c3_refuses_anything_but_the_r1_off_baseline(self):
        controls = {
            "selector-on": c3_snapshot(),
            "selector-secret": c3_snapshot(selector=False, extra_env=[
                {"name": "AI4IA_SHARED_GATEWAY_ENABLED", "secretRef": "selector"},
            ]),
            "selector-case-variant": c3_snapshot(selector=False, extra_env=[
                {"name": "ai4ia_shared_gateway_enabled", "value": "false"},
            ]),
            "deployments-present": c3_snapshot(extra_env=[
                {"name": "AI4IA_SHARED_GATEWAY_DEPLOYMENTS", "value": "example-chat-deployment"},
            ]),
            "deployments-case-variant": c3_snapshot(extra_env=[
                {"name": "ai4ia_shared_gateway_deployments", "value": "example-chat-deployment"},
            ]),
            "manifest-secret-ref": c3_snapshot(extra_env=[{
                "name": "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST",
                "secretRef": "shared-gateway-activation-manifest",
            }]),
            "manifest-secret-other-name": c3_snapshot(extra_env=[
                {"name": "UNRELATED", "secretRef": "shared-gateway-activation-manifest"},
            ]),
            "duplicate-case-insensitive": c3_snapshot(extra_env=[
                {"name": "azure_client_id", "value": API_CLIENT_ID},
            ]),
            "catalog-path": c3_snapshot(extra_env=[
                {"name": "AI4IA_MODEL_CATALOG_PATH", "value": "/tmp/catalog.json"},
            ]),
            "runtime-field-secret": c3_snapshot(extra_env=[
                {"name": "AI4IA_DATA_RESIDENCY", "secretRef": "residency"},
            ]),
        }
        for template in (
            controls["selector-on"][0]["properties"]["template"],
            controls["selector-on"][1]["properties"]["template"],
        ):
            template["containers"][0]["env"][1]["value"] = "true"
        pilot = c3_snapshot()
        for template in (pilot[0]["properties"]["template"], pilot[1]["properties"]["template"]):
            template["containers"][0]["env"][-1]["value"] = "true"
        controls["pilot-on"] = pilot
        local = c3_snapshot()
        for template in (local[0]["properties"]["template"], local[1]["properties"]["template"]):
            template["containers"][0]["env"][3]["value"] = "local"
        controls["local-environment"] = local
        for control, (app, revision) in controls.items():
            with self.subTest(control=control), self.assertRaises(ValueError):
                self.build_c3(app, revision)

    def test_c3_scope_env_must_be_absent_or_literally_empty(self):
        empty = {"name": "AI4IA_SHARED_GATEWAY_SCOPES", "value": ""}
        app, revision = c3_snapshot(extra_env=[empty])
        payload = self.build_c3(app, revision)
        self.assertIn(empty, payload["properties"]["template"]["containers"][0]["env"])
        for control, item in SCOPE_ENV_REFUSALS.items():
            app, revision = c3_snapshot(extra_env=[item])
            with self.subTest(control=control), self.assertRaisesRegex(
                ValueError, "absent or literally empty",
            ):
                self.build_c3(app, revision)

    def test_scope_refusal_is_needed_beyond_actual_startup_settings(self):
        # Actual startup accepts a known scope (broadening routing beyond the chat
        # router) and rejects only unknown ones, so the builder must refuse both.
        from ai4ia_api.config import Settings

        class LiteralSettings(Settings):
            @classmethod
            def settings_customise_sources(cls, settings_cls, init_settings, **_sources):
                return (init_settings,)

        self.assertEqual(
            LiteralSettings(shared_gateway_scopes="tool_loop").shared_gateway_scope_set,
            frozenset({"tool_loop"}),
        )
        with self.assertRaisesRegex(RuntimeError, "unknown scope"):
            LiteralSettings(shared_gateway_scopes="unknown_scope").validate_shared_gateway()
        self.assertEqual(
            CUTOVER.C3_RUNTIME_FIELDS[CUTOVER.C3_SCOPES], "shared_gateway_scopes",
        )

    def test_c3_reuses_runtime_catalog_and_manifest_validation(self):
        for control, kwargs in {
            "not-in-manifest": {"deployments": b"example-chat-deployment,unlisted"},
            "not-conversational": {"category": "image"},
            "sku-not-in-manifest": {"sku": "DataZoneStandard"},
        }.items():
            app, revision = c3_snapshot()
            with self.subTest(control=control), self.assertRaisesRegex(
                ValueError, "startup validators",
            ):
                self.build_c3(app, revision, **kwargs)

    def test_c3_requires_the_exact_reviewed_deployment_bytes(self):
        controls = {
            "digest-mismatch": {"digest": "0" * 64},
            "digest-uppercase": {
                "digest": hashlib.sha256(C3_DEPLOYMENTS).hexdigest().upper(),
            },
            "trailing-newline": {"deployments": C3_DEPLOYMENTS + b"\n"},
            "whitespace": {"deployments": b"example-chat-deployment, other"},
            "empty-item": {"deployments": b"example-chat-deployment,"},
            "duplicate": {"deployments": b"example-chat-deployment,Example-Chat-Deployment"},
            "non-ascii": {"deployments": "example-chat-deplöyment".encode("utf-8")},
            "too-long": {"deployments": b",".join([b"a" * 60] * 70)},
        }
        for control, kwargs in controls.items():
            app, revision = c3_snapshot()
            with self.subTest(control=control), self.assertRaisesRegex(
                ValueError, "deployment opt-in",
            ):
                self.build_c3(app, revision, **kwargs)
        app, revision = c3_snapshot()
        with self.assertRaisesRegex(ValueError, "manifest inputs are accepted only for C3"):
            self.build(
                app, revision, stage="C1", deployments_bytes=C3_DEPLOYMENTS,
                deployments_sha256=hashlib.sha256(C3_DEPLOYMENTS).hexdigest(),
            )

    def test_c3_runtime_validation_ignores_process_environment(self):
        app, revision = c3_snapshot()
        with patch.dict(os.environ, {
            "AI4IA_SHARED_GATEWAY_DEPLOYMENTS": "unlisted",
            "AI4IA_MODEL_CATALOG_PATH": str(ROOT / "missing-catalog.json"),
            "AI4IA_CHAT_PILOT_ISOLATION_ENABLED": "true",
        }):
            payload = self.build_c3(app, revision)
        self.assertEqual(
            payload["properties"]["template"]["containers"][0]["env"][-2]["value"],
            C3_DEPLOYMENTS.decode("ascii"),
        )

    def test_c3_runtime_validation_uses_checked_loader_and_restores_cached_module(self):
        fake = types.ModuleType("ai4ia_api.shared_gateway_contract")
        fake.load_shared_gateway_manifest = lambda *args, **kwargs: self.fail(
            "cached, unqualified loader was invoked by runtime validation",
        )
        app, revision = c3_snapshot()
        with patch.dict(sys.modules, {"ai4ia_api.shared_gateway_contract": fake}):
            self.build_c3(app, revision)
            self.assertIs(sys.modules["ai4ia_api.shared_gateway_contract"], fake)
        with patch.dict(sys.modules):
            sys.modules.pop("ai4ia_api.shared_gateway_contract", None)
            app, revision = c3_snapshot()
            self.build_c3(app, revision)
            self.assertNotIn("ai4ia_api.shared_gateway_contract", sys.modules)

    def test_c3_requires_the_exact_qualified_loader_blob(self):
        loader_path = ROOT / "app" / "api" / "src" / "ai4ia_api" / "shared_gateway_contract.py"
        self.assertEqual(
            CUTOVER.git_blob_sha1(loader_path.read_bytes()),
            "cba0478a09c1aa5546878ad681e13fa82fc985f2",
        )

    def test_c3_ignores_preloaded_unqualified_loader(self):
        manifest_bytes, sidecar_bytes = synthetic_c3_inputs()
        patches = pin_synthetic_c3_inputs(manifest_bytes, sidecar_bytes)
        fake = types.ModuleType("ai4ia_api.shared_gateway_contract")
        fake.load_shared_gateway_manifest = lambda *args, **kwargs: self.fail(
            "cached, unqualified loader was invoked",
        )
        with patches[0], patches[1], patch.dict(
            sys.modules, {"ai4ia_api.shared_gateway_contract": fake},
        ):
            _, manifest = CUTOVER.load_c3_contract(manifest_bytes, sidecar_bytes, API_CLIENT_ID)
            self.assertEqual(manifest.contract_version, "2.2.0")
            self.assertIs(sys.modules["ai4ia_api.shared_gateway_contract"], fake)

    def test_c3_executes_checked_loader_bytes_after_disk_swap(self):
        manifest_bytes, sidecar_bytes = synthetic_c3_inputs()
        patches = pin_synthetic_c3_inputs(manifest_bytes, sidecar_bytes)
        qualified = (ROOT / "app" / "api" / "src" / "ai4ia_api" / "shared_gateway_contract.py").read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            loader_path = root / "app" / "api" / "src" / "ai4ia_api" / "shared_gateway_contract.py"
            loader_path.parent.mkdir(parents=True)
            loader_path.write_bytes(qualified)
            original_read = Path.read_bytes
            reads = []

            def swap_after_read(path):
                result = original_read(path)
                if path == loader_path:
                    reads.append(path)
                    loader_path.write_text(
                        "raise AssertionError('swapped loader executed')\n", encoding="utf-8",
                    )
                return result

            package = types.ModuleType("ai4ia_api")
            package.__path__ = [str(loader_path.parent)]
            with patches[0], patches[1], patch.object(CUTOVER, "ROOT", root), patch.object(
                Path, "read_bytes", swap_after_read,
            ), patch.dict(sys.modules, {"ai4ia_api": package}):
                sys.modules.pop("ai4ia_api.shared_gateway_contract", None)
                _, manifest = CUTOVER.load_c3_contract(manifest_bytes, sidecar_bytes, API_CLIENT_ID)
                self.assertEqual(manifest.contract_version, "2.2.0")
                self.assertEqual(reads, [loader_path])

    def test_c3_rejects_hash_sidecar_activation_and_classification_mismatches(self):
        manifest_bytes, sidecar_bytes = synthetic_c3_inputs()
        with self.assertRaisesRegex(ValueError, "exact offline classification"):
            CUTOVER.load_c3_contract(b"{", b"{", API_CLIENT_ID)

        patches = pin_synthetic_c3_inputs(manifest_bytes, sidecar_bytes)
        with patches[0], patches[1], self.assertRaisesRegex(ValueError, "sidecar digest"):
            CUTOVER.load_c3_contract(manifest_bytes, b"{}", API_CLIENT_ID)

        ready_manifest, ready_sidecar = synthetic_c3_inputs(activation_ready=True)
        ready_patches = pin_synthetic_c3_inputs(ready_manifest, ready_sidecar)
        with ready_patches[0], ready_patches[1], self.assertRaisesRegex(
            ValueError, "non-activation state",
        ):
            CUTOVER.load_c3_contract(ready_manifest, ready_sidecar, API_CLIENT_ID)

        classification_patches = pin_synthetic_c3_inputs(manifest_bytes, sidecar_bytes)
        with classification_patches[0], classification_patches[1], patch.object(
            CUTOVER, "C3_CLASSIFIED_MANIFESTS", {},
        ), self.assertRaisesRegex(ValueError, "exact offline classification"):
            CUTOVER.load_c3_contract(manifest_bytes, sidecar_bytes, API_CLIENT_ID)

    def test_c3_loader_rejects_identity_mismatch_extra_credentials_and_wrong_contract(self):
        app, revision = c3_snapshot()
        for template in (app["properties"]["template"], revision["properties"]["template"]):
            template["containers"][0]["env"][0]["value"] = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
        with self.assertRaisesRegex(ValueError, "qualified shared gateway contract loader"):
            self.build_c3(app, revision)

        for inputs in (
            synthetic_c3_inputs(credential="client-secret"),
            synthetic_c3_inputs(extra_auth_field=True),
        ):
            app, revision = c3_snapshot()
            with self.subTest(inputs=inputs), self.assertRaisesRegex(
                ValueError, "qualified shared gateway contract loader",
            ):
                self.build_c3(app, revision, inputs=inputs)
    def test_c3_cli_refuses_before_reading_snapshots_or_writing_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "blocked.json"
            command = [
                sys.executable, str(ROOT / "scripts" / "prepare-gateway-cutover.py"),
                "--stage", "C3",
                "--app", str(Path(directory) / "missing-app.json"),
                "--revision", str(Path(directory) / "missing-revision.json"),
                "--resource-id", RESOURCE, "--output", str(output),
            ]
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 1)
            self.assertIn("exact offline-classified manifest", result.stderr)
            self.assertNotIn("No such file", result.stderr)
            self.assertFalse(output.exists())

            missing_list = subprocess.run(command + [
                "--manifest", str(Path(directory) / "manifest.json"),
                "--classification-sidecar", str(Path(directory) / "sidecar.json"),
            ], capture_output=True, text=True, check=False)
            self.assertEqual(missing_list.returncode, 1)
            self.assertIn("reviewed deployment list and its digest", missing_list.stderr)
            self.assertFalse(output.exists())

    def test_cli_writes_reviewable_patch_without_overwriting_existing_output(self):
        app, revision = snapshot()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "app.json").write_text(json.dumps(app), encoding="utf-8")
            (path / "revision.json").write_text(json.dumps(revision), encoding="utf-8")
            output = path / "patch.json"
            command = [
                sys.executable, str(ROOT / "scripts" / "prepare-gateway-cutover.py"),
                "--stage", "C1", "--app", str(path / "app.json"),
                "--revision", str(path / "revision.json"),
                "--resource-id", RESOURCE, "--output", str(output),
            ]
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(output.read_text()), self.build(app, revision, stage="C1"))
            before = output.read_bytes()
            refused = subprocess.run(command, capture_output=True, text=True, check=False)
            self.assertEqual(refused.returncode, 1)
            self.assertIn("Cutover payload refused:", refused.stderr)
            self.assertEqual(output.read_bytes(), before)

    def test_cli_refuses_snapshot_or_payload_paths_inside_repository(self):
        app, revision = snapshot()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            app_path = path / "app.json"
            revision_path = path / "revision.json"
            output_path = path / "patch.json"
            app_path.write_text(json.dumps(app), encoding="utf-8")
            revision_path.write_text(json.dumps(revision), encoding="utf-8")
            blocked_input = ROOT / "__private_snapshot_test__.json"
            blocked_output = ROOT / "__private_payload_test__.json"
            self.assertFalse(blocked_input.exists())
            self.assertFalse(blocked_output.exists())

            for app_arg, output_arg in (
                (blocked_input, output_path),
                (app_path, blocked_output),
            ):
                command = [
                    sys.executable, str(ROOT / "scripts" / "prepare-gateway-cutover.py"),
                    "--stage", "C1", "--app", str(app_arg),
                    "--revision", str(revision_path),
                    "--resource-id", RESOURCE, "--output", str(output_arg),
                ]
                result = subprocess.run(command, capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode, 1)
                self.assertIn("must stay outside the repository", result.stderr)
                self.assertNotIn(str(blocked_input), result.stderr)
                self.assertNotIn(str(blocked_output), result.stderr)

            self.assertFalse(blocked_input.exists())
            self.assertFalse(blocked_output.exists())


class StaleLatestBuilderTests(unittest.TestCase):
    """latest == an inactive, stage-only lane candidate; the payload still derives from R0."""

    C2_IMAGE = "example.azurecr.io/ai4ia/api-test@sha256:" + "b" * 64
    build = CutoverTests.build

    def stale(self, app, revision, name, mutate):
        template = copy.deepcopy(revision["properties"]["template"])
        template["revisionSuffix"] = name.split("--", 1)[1]
        mutate(template["containers"][0])
        app["properties"]["latestRevisionName"] = name
        app["properties"]["latestReadyRevisionName"] = name
        app["properties"]["template"] = copy.deepcopy(template)
        return template

    def c2(self, app, revision, **kwargs):
        return CUTOVER.build_payload(
            app, revision, resource_id=app["id"], stage="C2", suffix="c2-bbbbbbb-1",
            api_image=self.C2_IMAGE,
            existing_revisions=revision_inventory(["api--r0", "api--c2-aaaaaaa-27742728"]),
            **kwargs,
        )

    def test_c2_stale_image_only_candidate_builds_the_r0_payload(self):
        app, revision = snapshot("Multiple")
        expected = self.c2(copy.deepcopy(app), copy.deepcopy(revision))
        name = "api--c2-aaaaaaa-27742728"
        template = self.stale(app, revision, name,
                              lambda c: c.update(image=self.C2_IMAGE.replace("b" * 64, "c" * 64)))
        with self.assertRaisesRegex(ValueError, "R0 must be healthy"):
            self.c2(copy.deepcopy(app), copy.deepcopy(revision))
        self.assertEqual(self.c2(app, revision, stale_latest=name, stale_template=template), expected)
        app["properties"]["latestReadyRevisionName"] = "api--r0"
        self.assertEqual(self.c2(app, revision, stale_latest=name, stale_template=template), expected)

    def test_c2_stale_refusals(self):
        def image(c):
            c["image"] = self.C2_IMAGE

        def extra(c):
            c["image"] = self.C2_IMAGE
            c["env"].append({"name": "EXTRA", "value": "1"})

        def cpu(c):
            c["resources"]["cpu"] = 2

        cases = {
            "non-lane-name": ("api--manual-1", image, None, "stale latest"),
            "c1-name": ("api--c1-aaaaaaa-27742728", image, None, "stale latest"),
            "long-run-id": ("api--c2-aaaaaaa-123456789", image, None, "stale latest"),
            "ready-third": ("api--c2-aaaaaaa-27742728", image, "api--old", "stale latest"),
            "extra-env": ("api--c2-aaaaaaa-27742728", extra, None, "stale latest"),
            "other-field": ("api--c2-aaaaaaa-27742728", cpu, None, "stale latest"),
            "c3-name-image": ("api--c3-aaaaaaa-27742728", image, None, "stale latest"),
        }
        for label, (name, mutate, ready, message) in cases.items():
            app, revision = snapshot("Multiple")
            template = self.stale(app, revision, name, mutate)
            if ready:
                app["properties"]["latestReadyRevisionName"] = ready
            with self.subTest(label), self.assertRaisesRegex(ValueError, message):
                self.c2(app, revision, stale_latest=name, stale_template=template)

    def test_stale_requires_both_inputs_c2_c3_only_and_compatible_app_template(self):
        app, revision = snapshot("Multiple")
        name = "api--c2-aaaaaaa-27742728"
        template = self.stale(app, revision, name, lambda c: c.update(image=self.C2_IMAGE))
        for kwargs in ({"stale_latest": name}, {"stale_template": template}):
            with self.subTest(kwargs=sorted(kwargs)), self.assertRaisesRegex(ValueError, "both"):
                self.c2(copy.deepcopy(app), copy.deepcopy(revision), **kwargs)
        single = copy.deepcopy(app)
        single["properties"]["configuration"]["activeRevisionsMode"] = "Single"
        with self.assertRaisesRegex(ValueError, "only for C2/C3"):
            CUTOVER.build_payload(single, revision, resource_id=app["id"], stage="C1",
                                  stale_latest=name, stale_template=template)
        app["properties"]["template"]["containers"][0]["env"].append({"name": "DRIFT", "value": "1"})
        with self.assertRaisesRegex(ValueError, "R0 must be healthy"):
            self.c2(app, revision, stale_latest=name, stale_template=template)
        app, revision = snapshot("Multiple")
        with self.assertRaisesRegex(ValueError, "stale latest"):
            self.c2(app, revision, stale_latest="api--r0",
                    stale_template=copy.deepcopy(revision["properties"]["template"]))

    def test_c3_stale_three_env_candidate_builds_the_r0_payload_and_refuses_more(self):
        build_c3 = CutoverTests.build_c3
        app, revision = c3_snapshot()
        expected = build_c3(self, copy.deepcopy(app), copy.deepcopy(revision))
        name = "api--c3-aaaaaaa-27742728"

        def on(c):
            for item in c["env"]:
                if item["name"] == "AI4IA_SHARED_GATEWAY_ENABLED":
                    item["value"] = "true"
            c["env"] += [{"name": "AI4IA_SHARED_GATEWAY_DEPLOYMENTS", "value": "x"},
                         {"name": "AI4IA_SHARED_GATEWAY_ACTIVATION_MANIFEST", "value": "{}"}]

        template = self.stale(app, revision, name, on)
        self.assertEqual(build_c3(self, app, revision, stale_latest=name, stale_template=template),
                         expected)
        for label, extra in {
            "image": lambda c: c.update(image=self.C2_IMAGE),
            "env": lambda c: c["env"].append({"name": "EXTRA", "value": "1"}),
        }.items():
            app, revision = c3_snapshot()
            template = self.stale(app, revision, name, lambda c, e=extra: (on(c), e(c)))
            with self.subTest(label), self.assertRaisesRegex(ValueError, "stale latest"):
                build_c3(self, app, revision, stale_latest=name, stale_template=template)


if __name__ == "__main__":
    unittest.main()
