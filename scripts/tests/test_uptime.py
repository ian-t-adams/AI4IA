"""The read-only monitor recovers without approval and never equates unknown with health."""

from __future__ import annotations

import copy
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import aiohttp
import yaml

from scripts import uptime
from scripts.http_contract import HttpError, stamp
from scripts.http_transport import PublicResolver, Response, Transport
from scripts.tests import test_gating_workflows as gating

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 10, 14, 20, tzinfo=timezone.utc)
ENVIRONMENT = {
    "AI4IA_WEB_CUSTOM_DOMAIN": "web.example.test",
    "AI4IA_UPTIME_API_URL": "https://api.example.test",
}


def response(value: object, *, status: int = 200, content_type: str = "application/json") -> Response:
    body = value if isinstance(value, bytes) else json.dumps(value).encode()
    return Response(status, body, 0.01, content_type)


def rows(state: uptime.State = "up") -> list[uptime.Observation]:
    return [
        uptime.Observation(
            id=identifier,
            targetKey=uptime.target_key(f"https://{'api' if identifier.startswith('api_') else identifier}.example.test{path}"),
            state=state, reason="healthy" if state == "up" else "http_error",
            observedAt=stamp(NOW), httpStatus=200 if state == "up" else 503,
            latencyMs=10, failureStreak=0, alerting=False, transition="none",
        )
        for identifier, _, path in uptime.ENDPOINTS
    ]


def report(state: uptime.State = "up", previous: uptime.Report | None = None) -> uptime.Report:
    return uptime.finish(rows(state), previous, NOW)


class FakeTransport:
    replies: dict[str, Response | HttpError] = {}
    sent: list[tuple[str, str, dict]] = []
    allowed: set[str] = set()

    def __init__(self, allowed: set[str]):
        type(self).allowed = allowed

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def request(self, method: str, url: str, **kwargs) -> Response:
        type(self).sent.append((method, url, kwargs))
        reply = type(self).replies.get(urlsplit(url).path, response({}, status=404))
        if isinstance(reply, HttpError):
            raise reply
        return reply


def replies() -> dict[str, Response | HttpError]:
    return {
        "/": response(b"<!doctype html><html>App</html>", content_type="text/html"),
        "/health/live": response({"status": "ok"}),
        "/health/ready": response({"status": "ok", "stage": "session_store"}),
        "/AI4IA/data/inventory.js": response(
            ("// generated\nwindow.AI4IA_INVENTORY = " + json.dumps({
                "generatedAt": stamp(NOW - timedelta(hours=2)), "resources": [{
                    "name": "observed", "type": "microsoft.storage/storageaccounts",
                    "availability": "Unknown", "provisioningState": "Succeeded",
                }],
            }) + ";\n").encode(), content_type="text/javascript",
        ),
        "/AI4IA/data/status.js": response(
            ("window.AI4IA_STATUS = " + json.dumps({
                "generatedAt": stamp(NOW - timedelta(hours=2)),
                "summary": {"total": 1, "healthy": 0, "provisioned": 1, "degraded": 0,
                            "unavailable": 0, "endpointsUp": 0, "endpointsTot": 3},
                "healthSource": {"status": "available"},
                "endpoints": [
                    {"state": "unknown", "outcome": "target_unresolved"}
                    for _ in range(3)
                ],
            }) + ";\n").encode(), content_type="text/javascript",
        ),
    }


class UptimeStateTests(unittest.TestCase):
    def test_fires_at_exactly_three_failures_and_does_not_repeat(self):
        previous = None
        for attempt in range(1, 7):
            previous = report("down", previous)
            for row in previous["endpoints"]:
                self.assertEqual(row["failureStreak"], min(attempt, 3))
                self.assertEqual(row["alerting"], attempt >= 3)
                self.assertEqual(row["transition"], "firing" if attempt == 3 else "none")
        self.assertEqual(previous["overall"], "down")

    def test_same_incident_recovers_on_the_first_pass_and_can_fire_again(self):
        previous = report("down", report("down", report("down")))
        current = report("up", previous)
        self.assertTrue(all(row["transition"] == "recovered" for row in current["endpoints"]))
        self.assertTrue(all(row["failureStreak"] == 0 and not row["alerting"] for row in current["endpoints"]))
        self.assertEqual(current["overall"], "up")
        again = report("down", report("down", report("down", current)))
        self.assertTrue(all(row["transition"] == "firing" for row in again["endpoints"]))

    def test_unknown_is_nonpassing_but_is_not_a_confirmed_outage(self):
        observed = rows("unknown")
        for row in observed:
            row["reason"], row["httpStatus"] = "deadline", None
        current = uptime.finish(observed, None, NOW)
        self.assertEqual(current["overall"], "unknown")
        self.assertTrue(all(row["failureStreak"] == 1 for row in current["endpoints"]))
        self.assertFalse(any(row["alerting"] for row in current["endpoints"]))

    def test_missing_stale_and_changed_history_do_not_stop_current_checks(self):
        active = report("down", report("down", report("down")))
        for missing in (None, {**active, "checkedAt": stamp(NOW - timedelta(minutes=46))}):
            with self.subTest(missing=missing is None):
                current = uptime.finish(rows(), missing, NOW)
                self.assertEqual(current["overall"], "up")
                self.assertIn(current["history"], ("unavailable", "stale"))
                failed = uptime.finish(rows("down"), missing, NOW)
                self.assertTrue(all(row["failureStreak"] == 1 for row in failed["endpoints"]))
        changed = rows("down")
        changed[0]["targetKey"] = uptime.target_key("https://replacement.example.test/")
        current = uptime.finish(changed, active, NOW)
        self.assertEqual(current["history"], "scope_changed")
        self.assertEqual(current["endpoints"][0]["failureStreak"], 1)
        self.assertEqual(current["endpoints"][1]["failureStreak"], 3)

    def test_history_window_includes_45_minutes_but_refuses_future_and_expired(self):
        active = report("down", report("down", report("down")))
        for age, expected in ((2700, "available"), (2701, "stale"), (-1, "stale")):
            previous = {**active, "checkedAt": stamp(NOW - timedelta(seconds=age))}
            current = uptime.finish(rows("down"), previous, NOW)
            self.assertEqual(current["history"], expected)
            self.assertEqual(current["endpoints"][0]["failureStreak"], 3 if expected == "available" else 1)

    def test_report_roundtrip_and_malformed_history_are_paired(self):
        valid = report()
        self.assertEqual(uptime.parse_report(json.dumps(valid).encode()), valid)
        for field, value in (
            ("id", "wrong"), ("reason", []), ("url", "https://[invalid/"),
            ("url", "https://user:password@api.example.test/health/live"),
            ("url", "https://127.0.0.1/"), ("httpStatus", True),
            ("observedAt", None), ("failureStreak", True), ("alerting", True),
            ("latencyMs", 30001), ("latencyMs", 1.1), ("state", "not-a-state"),
        ):
            with self.subTest(field=field, value=value):
                malformed = copy.deepcopy(valid)
                malformed["endpoints"][0]["targetKey" if field == "url" else field] = value
                with self.assertRaises(HttpError):
                    uptime.parse_report(json.dumps(malformed).encode())
        with self.assertRaises(HttpError):
            uptime.parse_report(b'{"version":1,"version":1}')

    def test_targets_require_public_https_origins_not_credentials_or_paths(self):
        self.assertEqual(uptime.origins(ENVIRONMENT)["api"], "https://api.example.test")
        for invalid in ("", "http://api.example.test", "https://user:pass@api.example.test",
                        "https://api.example.test/path", "https://api.example.test?token=value",
                        "https://127.0.0.1", "https://api.local", "https://api.example.test:444"):
            with self.subTest(invalid=invalid):
                self.assertIsNone(uptime.origins({**ENVIRONMENT, "AI4IA_UPTIME_API_URL": invalid})["api"])


class UptimeProbeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FakeTransport.sent = []
        FakeTransport.replies = replies()
        self.client = FakeTransport(set())

    async def test_all_three_real_probe_contracts_have_positive_controls(self):
        for identifier, _, path in uptime.ENDPOINTS:
            with self.subTest(identifier=identifier), patch.object(uptime, "now", return_value=NOW):
                row = await uptime.probe(self.client, identifier, "https://api.example.test" + path)
                self.assertEqual((row["state"], row["reason"]), ("up", "healthy"))
                self.assertEqual(row["observedAt"], stamp(NOW))
                self.assertIsNotNone(row["latencyMs"])
        self.assertEqual(len(FakeTransport.sent), 3)
        for method, _, arguments in FakeTransport.sent:
            self.assertEqual(method, "GET")
            self.assertEqual(set(arguments), {"timeout", "limit"})
            self.assertEqual(arguments["timeout"], 20)

    async def test_readiness_checks_storage_and_does_not_accept_auth_or_bad_json(self):
        for failed in (
            response({"status": "ok"}),
            response({"status": "ok", "stage": "other"}),
            response({"status": "unavailable", "stage": "session_store"}, status=503),
            response({}, status=401), response({}, status=403), response({}, status=302),
            response(b'{"status":"ok","status":"bad"}'),
            response(b'{"status":"bad","status":"ok","stage":"session_store"}'),
            response(b'{"status":"ok","stage":"session_store"}', content_type="text/html"),
            HttpError("redirect_rejected"), HttpError("response_too_large"), HttpError("deadline"),
        ):
            with self.subTest(failed=failed):
                FakeTransport.replies["/health/ready"] = failed
                row = await uptime.probe(self.client, "api_ready", "https://api.example.test/health/ready")
                self.assertNotEqual(row["state"], "up")
                self.assertNotEqual(row["reason"], "healthy")
        FakeTransport.replies["/health/ready"] = replies()["/health/ready"]
        self.assertEqual((await uptime.probe(self.client, "api_ready", "https://api.example.test/health/ready"))["state"], "up")

    async def test_retired_proxy_probe_is_absent_and_its_history_is_not_carried(self):
        self.assertNotIn("proxy", {identifier for identifier, _, _ in uptime.ENDPOINTS})
        self.assertNotIn("proxy", uptime.origins(ENVIRONMENT))
        valid = report()
        self.assertEqual(uptime.parse_report(json.dumps(valid).encode()), valid)
        legacy = copy.deepcopy(valid)
        legacy["endpoints"].insert(1, {**legacy["endpoints"][0], "id": "proxy"})
        with self.assertRaises(HttpError):
            uptime.parse_report(json.dumps(legacy).encode())

    async def test_unconfigured_target_never_sends_a_request_or_invents_timing(self):
        row = await uptime.probe(self.client, "api_ready", None)
        self.assertEqual(row["reason"], "invalid_configuration")
        self.assertIsNone(row["observedAt"])
        self.assertIsNone(row["latencyMs"])
        self.assertEqual(FakeTransport.sent, [])

    async def test_unavailable_or_corrupt_history_does_not_prevent_three_checks(self):
        for history in (
            response({}, status=404), HttpError("network_unavailable"),
            response(b"{not-json"), response({"version": 1}),
            response({**report(), "checkedAt": stamp(NOW + timedelta(minutes=5))}),
        ):
            FakeTransport.replies = {**replies(), "/AI4IA/data/uptime.json": history}
            FakeTransport.sent = []
            with tempfile.TemporaryDirectory() as temporary, patch.object(uptime, "Transport", FakeTransport), \
                    patch.object(uptime, "now", return_value=NOW), patch.dict(os.environ, {}, clear=True), \
                    redirect_stdout(io.StringIO()):
                await uptime.run("observe", Path(temporary), ENVIRONMENT)
                current = uptime.parse_report((Path(temporary) / "uptime.json").read_bytes())
                self.assertEqual(current["overall"], "up")
                self.assertNotEqual(current["history"], "available")
                self.assertEqual(len(FakeTransport.sent), 6)
                self.assertTrue(all(item[0] == "GET" for item in FakeTransport.sent))
                self.assertEqual({urlsplit(item[1]).path for item in FakeTransport.sent}, {
                    "/AI4IA/data/uptime.json", "/AI4IA/data/inventory.js", "/AI4IA/data/status.js",
                    "/", "/health/live", "/health/ready",
                })
                inventory = (Path(temporary) / "inventory.js").read_text()
                self.assertIn(stamp(NOW - timedelta(hours=2)), inventory)
                self.assertNotIn(stamp(NOW), inventory)

    async def test_snapshot_failure_never_substitutes_a_healthy_committed_seed(self):
        FakeTransport.replies["/AI4IA/data/inventory.js"] = response(b"window.AI4IA_INVENTORY = alert('no');")
        with tempfile.TemporaryDirectory() as temporary, patch.object(uptime, "now", return_value=NOW), \
                redirect_stdout(io.StringIO()) as logs:
            directory = Path(temporary)
            (directory / "inventory.js").write_text("committed healthy seed")
            await uptime.carry_snapshots(self.client, directory)
            self.assertEqual((directory / "inventory.js").read_text(), "window.AI4IA_INVENTORY = null;\n")
            self.assertIn("snapshot unavailable", logs.getvalue())
            carried = (directory / "status.js").read_text()
            # Without a matching inventory, resource counts are unknown, never zero or stale.
            self.assertIn('"total": null', carried)
            self.assertIn('"healthy": null', carried)
            self.assertIn('"endpointsTot": 3', carried)

    async def test_azure_publisher_carries_history_without_running_health_probes(self):
        current = report()
        FakeTransport.replies["/AI4IA/data/uptime.json"] = response(current)
        with tempfile.TemporaryDirectory() as temporary, patch.object(uptime, "Transport", FakeTransport), \
                patch.object(uptime, "now", return_value=NOW):
            directory = Path(temporary)
            await uptime.run("carry", directory, ENVIRONMENT)
            self.assertEqual(uptime.parse_report((directory / "uptime.json").read_bytes()), current)
            self.assertEqual(len(FakeTransport.sent), 1)
            self.assertEqual(urlsplit(FakeTransport.sent[0][1]).path, "/AI4IA/data/uptime.json")
            self.assertFalse((directory / "inventory.js").exists())

    async def test_collection_persists_firing_and_recovery_without_private_data(self):
        previous = report("down", report("down", report("down")))
        previous["endpoints"][-1]["failureStreak"] = 2
        previous["endpoints"][-1]["alerting"] = False
        previous["endpoints"][-1]["transition"] = "none"
        FakeTransport.replies = {
            **replies(), "/health/ready": response({}, status=503),
            "/AI4IA/data/uptime.json": response(previous),
        }
        with tempfile.TemporaryDirectory() as temporary, patch.object(uptime, "Transport", FakeTransport), \
                patch.object(uptime, "now", return_value=NOW), redirect_stdout(io.StringIO()) as logs:
            root = Path(temporary)
            with patch.dict(os.environ, {
                "GITHUB_STEP_SUMMARY": str(root / "summary"), "GITHUB_OUTPUT": str(root / "output"),
                "AI4IA_CANARY_CONFIG": "private" + "-fixture",
                "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "do-not" + "-export",
            }, clear=True):
                await uptime.run("observe", root, ENVIRONMENT)
            current = uptime.parse_report((root / "uptime.json").read_bytes())
            self.assertEqual(current["overall"], "down")
            self.assertEqual(current["endpoints"][-1]["transition"], "firing")
            self.assertEqual((root / "output").read_text(), "firing=true\nrecovered=true\n")
            exported = (root / "summary").read_text() + (root / "uptime.json").read_text() + logs.getvalue()
            self.assertNotIn("private-fixture", exported)
            self.assertNotIn("do-not-export", exported)
            self.assertNotIn('"status": "ok"', exported)
            self.assertIn("Collection success is not application health", exported)


class UptimeTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_dns_connects_only_to_the_approved_public_answers(self):
        resolver = PublicResolver({"web.example.test"})
        fixture = [{
            "hostname": "web.example.test", "host": "8.8.8.8", "port": 443,
            "family": socket.AF_INET, "proto": 0, "flags": 0,
        }]
        resolver._delegate.resolve = AsyncMock(return_value=fixture)
        try:
            self.assertEqual(await resolver.resolve("web.example.test", 443), fixture)
            for address in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "192.0.2.1", "::1"):
                resolver._delegate.resolve.return_value = [*fixture, {**fixture[0], "host": address}]
                with self.subTest(address=address), self.assertRaises(HttpError):
                    await resolver.resolve("web.example.test", 443)
            resolver._delegate.resolve.reset_mock()
            with self.assertRaises(HttpError):
                await resolver.resolve("unapproved.example.test", 443)
            resolver._delegate.resolve.assert_not_called()
        finally:
            await resolver.close()

    async def test_get_only_transport_enforces_bounds_and_never_follows_redirects(self):
        class Content:
            body = b'{"status":"ok"}'

            def iter_chunked(self, _size):
                async def iterate():
                    yield self.body
                return iterate()

        class HttpResponse:
            status = 200
            content_length = None
            headers = {}
            content_type = "application/json"
            content = Content()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

        result = HttpResponse()
        sent = []

        def request(method, url, **kwargs):
            sent.append((method, url, kwargs))
            return result

        transport = Transport({"https://web.example.test"})
        transport._client = SimpleNamespace(request=request)
        self.assertEqual((await transport.request("GET", "https://web.example.test/health")).object(),
                         {"status": "ok"})
        self.assertEqual(sent[0][2]["headers"], {
            "Accept": "application/json", "Accept-Encoding": "identity", "Cache-Control": "no-store",
        })
        self.assertFalse(sent[0][2]["allow_redirects"])
        for method, url in (
            ("POST", "https://web.example.test/health"),
            ("DELETE", "https://web.example.test/health"),
            ("GET", "https://other.example.test/health"),
            ("GET", "https://user:password@web.example.test/health"),
        ):
            with self.subTest(method=method, url=url), self.assertRaises(HttpError):
                await transport.request(method, url)
        self.assertEqual(len(sent), 1)
        result.content.body = b"x" * 4097
        with self.assertRaisesRegex(HttpError, "response_too_large"):
            await transport.request("GET", "https://web.example.test/health", limit=4096)
        result.status = 302
        with self.assertRaisesRegex(HttpError, "redirect_rejected"):
            await transport.request("GET", "https://web.example.test/health")
        self.assertEqual(len(sent), 3)

    async def test_session_disables_cookies_environment_auth_and_decompression(self):
        client = SimpleNamespace(close=AsyncMock())
        with patch("scripts.http_transport.aiohttp.ClientSession", return_value=client) as session, \
                patch("scripts.http_transport.aiohttp.TCPConnector") as connector:
            async with Transport({"https://web.example.test"}):
                options = session.call_args.kwargs
                self.assertFalse(options["trust_env"])
                self.assertFalse(options["auto_decompress"])
                self.assertIsInstance(options["cookie_jar"], aiohttp.DummyCookieJar)
                self.assertFalse(connector.call_args.kwargs["use_dns_cache"])
                await connector.call_args.kwargs["resolver"].close()
        client.close.assert_awaited_once()


class UptimeWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.caller = yaml.safe_load((ROOT / ".github" / "workflows" / "uptime.yml").read_text())
        self.workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "uptime-publish.yml").read_text())

    def test_monitor_is_main_only_every_15_minutes_and_has_no_model_authority(self):
        triggers = self.caller.get("on", self.caller.get(True))
        self.assertEqual(triggers["schedule"], [{"cron": "7,22,37,52 * * * *"}])
        self.assertNotIn("pull_request", triggers)
        self.assertEqual(self.workflow["permissions"], {})
        self.assertEqual(self.caller["concurrency"], {"group": "pages", "cancel-in-progress": False})
        observer = self.workflow["jobs"]["observe"]
        self.assertIn("refs/heads/main", observer["if"])
        self.assertEqual(observer["permissions"], {"contents": "read"})
        self.assertNotIn("environment", observer)
        for step in observer["steps"]:
            self.assertNotRegex(json.dumps(step), r"AZURE_CLIENT_ID|CANARY_CONFIG|OIDC|Authorization")
            self.assertNotRegex(step.get("run", ""), r"\baz(?:d)?\b|gh api|/api/sessions|/api/chat|voice")
        gating.WorkflowPermissionBoundaryTests().assert_permission_boundary(self.workflow)

    def test_publication_precedes_transition_alert_and_never_repeats_a_known_incident(self):
        deployment = self.workflow["jobs"]["deploy"]
        steps = deployment["steps"]
        deploy_index = next(index for index, step in enumerate(steps) if step.get("id") == "deployment")
        alert = next(step for step in steps if step["name"] == "Alert once for a new incident")
        self.assertGreater(steps.index(alert), deploy_index)
        self.assertEqual(alert["if"], "needs.observe.outputs.firing == 'true'")
        self.assertIn("exit 1", alert["run"])
        recovery = next(step for step in steps if step["name"] == "Record automatic recovery")
        self.assertEqual(recovery["if"], "needs.observe.outputs.recovered == 'true'")
        self.assertNotIn("exit 1", recovery["run"])
        page_workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "pages.yml").read_text())
        self.assertEqual(page_workflow["concurrency"], self.caller["concurrency"])
        publisher = yaml.safe_load((ROOT / ".github" / "workflows" / "pages-publish.yml").read_text())
        names = [step["name"] for step in publisher["jobs"]["build"]["steps"]]
        self.assertLess(names.index("Refresh deployment status snapshot"),
                        names.index("Preserve independently collected uptime observations"))
        self.assertLess(names.index("Preserve independently collected uptime observations"), names.index("Upload site artifact"))

    def test_fresh_import_has_no_api_sdk_or_credential_dependency(self):
        # Isolated Python omits the quality job's --user HTTP dependency install.
        http_site = Path(aiohttp.__file__).resolve().parent.parent
        script = f"""
import importlib
import importlib.abc
import sys
sys.path.insert(0, {str(http_site)!r})
sys.path.insert(0, {str(ROOT)!r})
class DenyApi(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname.split('.')[0] in ('ai4ia_api', 'azure', 'pydantic', 'fastapi', 'durabletask'):
            raise RuntimeError('API runtime forbidden')
sys.meta_path.insert(0, DenyApi())
try:
    importlib.import_module('pydantic')
except RuntimeError:
    pass
else:
    raise AssertionError('The dependency-denial control did not execute')
import scripts.uptime
assert not any(name.startswith('ai4ia_api') for name in sys.modules)
print('standalone HTTP runtime')
"""
        result = subprocess.run(
            [sys.executable, "-I", "-c", script], capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "standalone HTTP runtime")


class UptimePortalTests(unittest.TestCase):
    def render(self, current: uptime.Report | None, *, bad_fetch=False, advance=0, oversized=False) -> dict:
        source = json.dumps(str(ROOT / "site" / "assets" / "app.js"))
        payload = json.dumps(current)
        script = f"""
        let clock = Date.parse({json.dumps(stamp(NOW))});
        Date.now = () => clock;
        const nodes = {{
          "uptime-endpoints": {{innerHTML: ""}},
          "uptime-updated": {{innerHTML: ""}}
        }};
        let interval, cancelled = 0, options;
        global.setTimeout = () => 1;
        global.clearTimeout = () => {{}};
        global.setInterval = callback => {{ interval = callback; }};
        global.window = {{matchMedia: () => ({{matches:false}})}};
        global.document = {{
          getElementById: id => nodes[id] || null,
          addEventListener: (_, callback) => callback(),
          querySelector: () => null
        }};
        global.fetch = async (_, settings) => {{
          options = settings;
          if ({str(bad_fetch).lower()}) throw Error("unavailable");
          const body = new TextEncoder().encode({str(oversized).lower()} ? "x".repeat(16385) : JSON.stringify({payload}));
          let read = false;
          return {{ok:true, body:{{getReader:() => ({{
            read:async () => read ? {{done:true}} : (read=true, {{done:false,value:body}}),
            cancel:async () => {{cancelled++;}}
          }})}}}};
        }};
        require({source});
        (async () => {{
          await new Promise(resolve => setImmediate(resolve));
          if ({advance}) {{
            clock += {advance} * 60000;
            await interval();
          }}
          process.stdout.write(JSON.stringify({{
            cards:nodes["uptime-endpoints"].innerHTML,
            freshness:nodes["uptime-updated"].innerHTML,
            options:{{cache:options.cache,credentials:options.credentials,redirect:options.redirect}},
            cancelled
          }}));
        }})().catch(error => {{ console.error(error); process.exitCode=1; }});
        """
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=20)
        return json.loads(result.stdout)

    def test_fresh_expected_health_is_green_and_shows_latency(self):
        rendered = self.render(report())
        self.assertEqual(rendered["cards"].count('class="badge ok"'), 3)
        self.assertIn("10 ms", rendered["cards"])
        self.assertIn("observations current", rendered["freshness"])
        self.assertEqual(rendered["options"], {"cache": "no-store", "credentials": "omit", "redirect": "error"})

    def test_carried_reports_and_renderer_refuse_contradictory_evidence(self):
        for state in ("up", "down"):
            valid = report(state, report("down", report("down")))
            carried = uptime.parse_report(json.dumps(valid).encode())
            self.assertEqual(carried, valid)
            rendered = self.render(carried)
            badge = "ok" if state == "up" else "bad"
            self.assertEqual(rendered["cards"].count(f'class="badge {badge}"'), 3)
        for state, reason, status in (
            ("down", "healthy", 200), ("down", "http_error", 200),
            ("down", "http_error", 0), ("up", "http_error", 503),
            ("unknown", "http_error", 200), ("unknown", "http_error", 503),
        ):
            with self.subTest(state=state, reason=reason, status=status):
                current = report(state)
                current["endpoints"][0].update(reason=reason, httpStatus=status)
                with self.assertRaises(HttpError):
                    uptime.parse_report(json.dumps(current).encode())
                legacy = {**current, "version": 1, "endpoints": [
                    {**{key: value for key, value in row.items() if key != "targetKey"},
                     "url": f"https://{'api' if identifier.startswith('api_') else identifier}.example.test{path}"}
                    for row, (identifier, _, path) in zip(current["endpoints"], uptime.ENDPOINTS, strict=True)
                ]}
                with self.assertRaises(HttpError):
                    uptime.parse_report(json.dumps(legacy).encode())
                rendered = self.render(current)
                first = rendered["cards"].split('<div class="card">')[1]
                self.assertIn('class="badge unknown"', first)
                self.assertIn("Health not established.", first)
                self.assertNotIn("Expected anonymous health response.", first)
                self.assertNotIn("Endpoint returned a non-passing HTTP status.", first)
        # Valid unknown control: a genuine invalid-response observation is retained and explained.
        current = report("down")
        current["endpoints"][0].update(state="unknown", reason="invalid_response", httpStatus=200)
        carried = uptime.parse_report(json.dumps(current).encode())
        self.assertEqual(carried, current)
        first = self.render(carried)["cards"].split('<div class="card">')[1]
        self.assertIn('class="badge unknown"', first)
        self.assertIn("The expected health response was not received.", first)

    def test_active_incident_requires_current_consistent_evidence(self):
        firing = report("down", report("down", report("down")))
        recovered = report("up", firing)
        past = "An incident was open at the last recorded observation; its current status is unknown."
        # Fresh controls: active and recovered claims remain.
        self.assertEqual(self.render(firing)["cards"].count("Incident active."), 3)
        self.assertNotIn(past, self.render(firing)["cards"])
        self.assertEqual(self.render(recovered)["cards"].count("Incident recovered automatically."), 3)
        # Stale: a valid alerting report 46 minutes later keeps past context only.
        stale = self.render(firing, advance=46)["cards"]
        self.assertNotIn("Incident active.", stale)
        self.assertEqual(stale.count(past), 3)
        self.assertEqual(stale.count("No current observation."), 3)
        self.assertNotIn('class="badge bad"', stale)
        # Inconsistent fresh row: the first card cannot claim an active incident.
        inconsistent = json.loads(json.dumps(firing))
        inconsistent["endpoints"][0].update(reason="healthy", httpStatus=200)
        with self.assertRaises(HttpError):
            uptime.parse_report(json.dumps(inconsistent).encode())
        cards = self.render(inconsistent)["cards"].split('<div class="card">')[1:]
        self.assertNotIn("Incident active.", cards[0])
        self.assertIn(past, cards[0])
        self.assertIn("Incident active.", cards[1])

    def test_derived_overall_transitions_and_observation_time_are_validated(self):
        firing = report("down", report("down", report("down")))
        recovered = report("up", firing)
        for current, text in ((firing, "Incident active."), (recovered, "Incident recovered automatically.")):
            with self.subTest(text=text):
                carried = uptime.parse_report(json.dumps(current).encode())
                self.assertEqual(carried, current)
                self.assertEqual(self.render(carried)["cards"].count(text), 3)
        self.assertEqual({row["transition"] for row in firing["endpoints"]}, {"firing"})
        self.assertEqual(firing["overall"], "down")
        mixed = report("up")
        mixed["endpoints"][0].update(state="down", reason="http_error", httpStatus=503, failureStreak=1)
        mixed["overall"] = uptime.overall_state(mixed["endpoints"])
        self.assertEqual(uptime.parse_report(json.dumps(mixed).encode()), mixed)

        def overall_up(value):
            value["overall"] = "up"

        def down_recovered(value):
            value["endpoints"][0].update(transition="recovered", failureStreak=0, alerting=False)

        def late_observation(value):
            value["endpoints"][0]["observedAt"] = stamp(NOW + timedelta(seconds=1))

        def firing_without_alert(value):
            value["endpoints"][0].update(transition="firing", alerting=False)

        def transition_without_history(value):
            value["history"] = "unavailable"

        for name, mutate, base in (
            ("overall", overall_up, lambda: report("down")),
            ("down recovered", down_recovered, lambda: report("down", report("down"))),
            ("late observation", late_observation, lambda: report("up")),
            ("firing without alert", firing_without_alert, lambda: report("down", report("down"))),
            ("transition without history", transition_without_history, lambda: report("up", firing)),
        ):
            with self.subTest(name):
                current = base()
                uptime.parse_report(json.dumps(current).encode())
                mutate(current)
                with self.assertRaises(HttpError):
                    uptime.parse_report(json.dumps(current).encode())
                rendered = self.render(current)["cards"]
                self.assertNotIn("Incident recovered automatically.", rendered)
                if name == "late observation":
                    first = rendered.split('<div class="card">')[1]
                    self.assertIn('class="badge unknown"', first)

    def test_stale_missing_future_failed_and_oversized_reports_are_not_green(self):
        for current, arguments in (
            (None, {}), (report(), {"bad_fetch": True}),
            (report(), {"advance": 46}), (report(), {"oversized": True}),
            ({**report(), "checkedAt": stamp(NOW + timedelta(seconds=1))}, {}),
        ):
            with self.subTest(arguments=arguments):
                rendered = self.render(current, **arguments)
                self.assertNotIn('class="badge ok"', rendered["cards"])
                self.assertEqual(rendered["cards"].count('class="badge unknown"'), 3)
                if arguments.get("oversized"):
                    self.assertEqual(rendered["cancelled"], 1)
        self.assertEqual(self.render(report(), advance=45)["cards"].count('class="badge ok"'), 3)

    def test_down_unknown_and_invalid_positive_metadata_never_render_healthy(self):
        current = report("down")
        current["endpoints"][0]["state"] = "unknown"
        current["endpoints"][1]["state"] = "up"
        rendered = self.render(current)
        self.assertEqual(rendered["cards"].count('class="badge bad"'), 1)
        self.assertNotIn('class="badge ok"', rendered["cards"])
        future = report("down")
        future["endpoints"][0]["state"] = "up"
        future["endpoints"][1]["observedAt"] = stamp(NOW + timedelta(seconds=1))
        rendered = self.render(future)
        self.assertEqual(rendered["cards"].count('class="badge bad"'), 1)
        self.assertNotIn('class="badge ok"', rendered["cards"])


if __name__ == "__main__":
    unittest.main()
