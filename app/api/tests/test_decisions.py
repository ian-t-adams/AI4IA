"""Synthetic native Decision responses through the actual API and HTTP transport."""
from __future__ import annotations

import asyncio
import copy
import json
import socket
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from ai4ia_api import gateway_discovery
from ai4ia_api.admin_pending import admin_pending_scope
from ai4ia_api.catalog import load_catalog
from ai4ia_api.decisions import MAX_REQUEST_BYTES, DecisionExecution, DecisionRequest, decision_body
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.main import create_app
from ai4ia_api.policy.context import bind_authenticated, clear_policy_context
from ai4ia_api.thin_gateway_contract import SharedGatewayManifestError, load_thin_gateway_manifest
from ai4ia_api.usage.models import cost_bearing_attempt
from tests.test_group_policy import GROUP, user as policy_user
from tests.test_shared_gateway_staging import _manifest, _settings as shared_gateway_settings
from tests.test_thin_gateway_consumer import (
    BASE as THIN_BASE, CALLER as THIN_CALLER, MODELS as THIN_MODELS, _manifest as thin_manifest,
    _settings as thin_settings, _token as thin_token,
)
from tests.conftest import FakeUsage, make_settings
from tests.decision_fixture import decision_catalog, write_apps_decision_catalog, write_decision_catalog

MODEL = "Microsoft-Decision-1"
DEPLOYMENT = "decision-1-slurmfactory-eastus2-dz"
HEADERS = {"X-Dev-User": "decision-fixture"}
BODY = {
    "model": MODEL, "input": '{"message":"The demo button looks wrong.","repeat":true}', "inputFormat": "json",
    "questions": [
        {"name": "repeat", "type": "noul", "instructions": "Is this a repeated report?"},
        {"name": "team", "type": "choice", "instructions": "Select the team.",
         "criteria": {"design": "Visual appearance", "engineering": "Crashes"}},
        {"name": "severity", "type": "score", "instructions": "Rate severity.",
         "criteria": ["Cosmetic", "Minor", "Major"]},
    ],
}
NATIVE = {
    "model": "microsoft-decision-1",
    "answers": {
        "repeat": {"type": "noul", "noul": .9},
        "team": {"type": "choice", "choice": "design", "confidence": .8,
                 "probabilities": {"design": .8, "engineering": .2}},
        "severity": {"type": "score", "score": .3, "confidence": .9,
                     "probabilities": {"0": .8, "1": .1, "2": .1}},
    },
    "usage": {"input_tokens": 123, "output_tokens": 7},
}


class NativeTransport:
    def __init__(self):
        self.body = copy.deepcopy(NATIVE)
        self.status = 200
        self.calls = []
        self.raw = None
        self.headers = {}

    def handle(self, request):
        self.calls.append(request)
        return httpx.Response(
            self.status, headers={"Content-Type": "application/json", **self.headers},
            stream=httpx.ByteStream(self.raw if self.raw is not None else json.dumps(self.body).encode()),
        )


@pytest.fixture(autouse=True)
def synthetic_catalog(tmp_path, monkeypatch):
    path = write_decision_catalog(tmp_path)
    for name in ("make_settings", "shared_gateway_settings"):
        original = globals()[name]

        def configured(*args, _original=original, **kwargs):
            settings = _original(*args, **kwargs)
            settings.model_catalog_path = str(path)
            return settings

        monkeypatch.setitem(globals(), name, configured)


@pytest.fixture
def rig():
    settings = make_settings(admin_subjects="alice")
    app = create_app(settings)
    native = NativeTransport()
    with TestClient(app) as client:
        app.state.gateway = ModelGatewayClient(
            settings, httpx.AsyncClient(transport=httpx.MockTransport(native.handle)),
        )
        meter = FakeUsage()
        app.state.usage = meter
        yield client, native, meter


def test_native_round_trip_and_unknown_cost(rig):
    client, native, meter = rig
    options = client.get("/api/decisions/options", headers=HEADERS)
    assert options.status_code == 200 and options.headers["cache-control"] == "no-store"
    assert not native.calls and not meter.calls
    selected = next(model for model in options.json()["models"] if model["id"] == MODEL)
    response = client.post("/api/decisions/run", json={**BODY, "model": selected["id"]}, headers=HEADERS)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["answers"] == NATIVE["answers"]
    assert result["reportedModel"] == NATIVE["model"]
    assert result["usage"] == {"inputTokens": 123, "outputTokens": 7, "totalTokens": 130, "known": True}
    assert result["latencyMs"] >= 0
    assert result["costKnown"] is False and result["estimatedCostUsd"] is None
    assert result["residency"] == "us"
    assert response.headers["cache-control"] == "no-store"
    assert len(native.calls) == 1
    sent = native.calls[0]
    assert sent.url.host == "gateway.test"
    assert sent.url.path == f"/deployments/{DEPLOYMENT}/systemone"
    assert not sent.url.query
    wire = json.loads(sent.content)
    assert wire == {
        "model": DEPLOYMENT,
        "state": json.loads(BODY["input"]),
        "questions": {q["name"]: {k: v for k, v in q.items() if k != "name"} for q in BODY["questions"]},
    }
    assert len(meter.calls) == 1
    row = meter.calls[0]
    assert row["usage"].total == 130 and row["provider_completed"]
    assert row["target"].provider == "microsoft_decision"
    assert "demo" not in repr(row)


@pytest.mark.parametrize("input_format,input_value", [("text", "Synthetic report"), ("json", '{"synthetic":true}')])
def test_offline_browser_fixture_exercises_real_routes_and_native_adapter(monkeypatch, input_format, input_value):
    from tests.decision_preview import build_preview

    # Even a developer's enabled/cloud-configured environment cannot opt this
    # explicit test fixture into network services or a different auth mode.
    monkeypatch.setenv("MODEL_GATEWAY_URL", "https://not-a-fixture.invalid")
    monkeypatch.setenv("AUTH_PROVIDER", "entra")
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "not-a-fixture")
    with TestClient(build_preview()) as client:
        options = client.get("/api/decisions/options", headers=HEADERS)
        assert options.status_code == 200
        assert MODEL in [model["id"] for model in options.json()["models"]]
        assert not client.app.state.preview_native_calls
        request = {**BODY, "inputFormat": input_format, "input": input_value}
        response = client.post("/api/decisions/run", json=request, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json()["answers"] == {
            "repeat": {"type": "noul", "noul": .75},
            "team": {"type": "choice", "choice": "design", "confidence": .5,
                     "probabilities": {"design": 1.0, "engineering": 0.0}},
            "severity": {"type": "score", "score": 0.0, "confidence": .5,
                         "probabilities": {"0": 1.0, "1": 0.0, "2": 0.0}},
        }
        calls = client.app.state.preview_native_calls
        assert len(calls) == 1
        assert calls[0]["state"] == (json.loads(input_value) if input_format == "json" else input_value)
        failure = client.post("/api/decisions/run", json={
            **BODY, "inputFormat": "text", "input": "fixture:upstream-error",
        }, headers=HEADERS)
        assert failure.status_code == 502 and "no automatic retry" in failure.json()["detail"]
        assert len(calls) == 2
        assert "Synthetic provider failure" not in failure.text


def test_offline_preview_network_guard_allows_loopback_and_refuses_external_connect():
    from tests.decision_preview import offline_network

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with offline_network(), socket.socket() as client:
            client.settimeout(1)
            client.connect(listener.getsockname())
            peer, _ = listener.accept()
            peer.close()
            for connect in (client.connect, client.connect_ex):
                with pytest.raises(OSError, match="refuses non-loopback"):
                    connect(("192.0.2.1", 443))


@pytest.mark.parametrize("change", [
    {"input": " "}, {"input": "x" * 16001}, {"input": '{"a":1,"a":2}'},
    {"input": "[NaN]"}, {"input": "[1e999]"}, {"input": "null"},
    {"input": "[" * 18 + "1" + "]" * 18}, {"endpoint": "https://example.com"},
    {"questions": []}, {"questions": [BODY["questions"][0]] * 2},
    {"questions": [{"name": "q", "type": "chat", "instructions": "x"}]},
    {"questions": [{"name": "q", "type": "choice", "instructions": "x", "criteria": ["a", "b"]}]},
    {"questions": [{"name": "q", "type": "score", "instructions": "x", "criteria": ["a", "a"]}]},
    {"questions": [{"name": "q", "type": "noul", "instructions": "x", "criteria": {"maybe": "x"}}]},
])
def test_invalid_input_never_dispatches(rig, change):
    client, native, meter = rig
    result = client.post("/api/decisions/run", json={**BODY, **change}, headers=HEADERS)
    assert result.status_code == 422, result.text
    assert not native.calls and not meter.calls


def test_body_bound_and_duplicate_keys(rig):
    client, native, _ = rig
    assert client.post("/api/decisions/run", content=b"x" * 65537, headers=HEADERS).status_code == 413
    duplicate = json.dumps(BODY)[:-1] + ',"model":"other"}'
    assert client.post("/api/decisions/run", content=duplicate, headers=HEADERS).status_code == 422
    assert not native.calls


@pytest.mark.parametrize("mutation", [
    lambda b: b["answers"].pop("repeat"),
    lambda b: b["answers"]["repeat"].update(noul=True),
    lambda b: b["answers"]["repeat"].update(noul=1.01),
    lambda b: b["answers"]["team"].update(choice="missing"),
    lambda b: b["answers"]["team"].update(probabilities={"design": .2, "engineering": .2}),
    lambda b: b["answers"]["severity"].update(score=3),
    lambda b: b["answers"]["severity"].update(probabilities={"0": 1}),
    lambda b: b["answers"]["severity"].update(confidence="0.5"),
    lambda b: b.update(model=""),
    lambda b: b["usage"].update(input_tokens=True),
])
def test_malformed_native_answers_are_errors_but_metered(rig, mutation):
    client, native, meter = rig
    mutation(native.body)
    response = client.post("/api/decisions/run", json=BODY, headers=HEADERS)
    assert response.status_code == 502
    assert len(native.calls) == len(meter.calls) == 1
    assert meter.calls[0]["status"] == "error" and meter.calls[0]["provider_completed"]
    assert "answers" not in response.json()


@pytest.mark.parametrize("status", [302, 400, 401, 403, 429, 500, 503])
def test_upstream_errors_never_retry_or_expose_provider_body(rig, status):
    client, native, meter = rig
    native.status = status
    native.raw = b'{"secret":"private state should never appear"}'
    response = client.post("/api/decisions/run", json=BODY, headers=HEADERS)
    assert response.status_code == (429 if status == 429 else 502)
    assert len(native.calls) == len(meter.calls) == 1
    assert not meter.calls[0]["usage"].known
    assert "secret" not in response.text


@pytest.mark.parametrize("delay,expected", [("12", "12"), ("NaN", None), ("inf", None), ("999999", None), ("private header", None)])
def test_bounded_retry_guidance_is_visible_but_never_retried(rig, delay, expected):
    client, native, _ = rig
    native.status = 429
    native.headers["Retry-After"] = delay
    response = client.post("/api/decisions/run", json=BODY, headers=HEADERS)
    assert response.status_code == 429 and len(native.calls) == 1
    assert response.headers.get("retry-after") == expected
    if expected is not None:
        assert f"Wait {expected} seconds" in response.json()["detail"]
    else:
        assert "Run again later" in response.json()["detail"]


def test_missing_usage_stays_unknown_and_extra_provider_text_is_not_returned(rig):
    client, native, meter = rig
    native.body.pop("usage")
    native.body["explanation"] = "not part of the contract"
    response = client.post("/api/decisions/run", json=BODY, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["usage"]["totalTokens"] is None
    assert not meter.calls[0]["usage"].known
    assert "explanation" not in response.text


@pytest.mark.parametrize(
    "raw", [b"x" * 65537, b"{}", b'{"answers":NaN}', b'{"answers":{},"answers":{}}'],
    ids=["oversize", "missing", "nonfinite", "duplicate"],
)
def test_bounded_response_parser(rig, raw):
    client, native, meter = rig
    native.raw = raw
    assert client.post("/api/decisions/run", json=BODY, headers=HEADERS).status_code == 502
    assert len(native.calls) == len(meter.calls) == 1


def test_availability_residency_chat_exclusion_and_runtime_disable(rig):
    client, native, _ = rig
    catalog = client.app.state.catalog
    entry = catalog.get(MODEL)
    assert entry is not None and not entry.conversational
    assert entry not in catalog.conversational_models()
    assert client.get("/api/decisions/options", headers=HEADERS).json()["models"][0]["id"] == MODEL
    catalog.residencyPolicy = "eu"
    assert client.get("/api/decisions/options", headers=HEADERS).json() == {"models": []}
    assert client.post("/api/decisions/run", json=BODY, headers=HEADERS).status_code == 400
    catalog.residencyPolicy = "global"
    entry.runtimeEnabled = False
    assert client.get("/api/decisions/options", headers=HEADERS).json() == {"models": []}
    assert client.post("/api/decisions/run", json=BODY, headers=HEADERS).status_code == 400
    assert not native.calls
    entry.runtimeEnabled = True
    assert client.post("/api/decisions/run", json=BODY, headers=HEADERS).status_code == 200


@pytest.mark.parametrize("api", ["chat", "responses"])
@pytest.mark.asyncio
async def test_decision_is_never_dispatched_as_a_chat_protocol(api):
    native = NativeTransport()
    async with httpx.AsyncClient(transport=httpx.MockTransport(native.handle)) as http:
        gateway = ModelGatewayClient(make_settings(), http)
        with pytest.raises(ValueError, match="cannot serve chat"):
            await gateway.complete(
                deployment=DEPLOYMENT,
                messages=[{"role": "user", "content": "synthetic"}], api=api,
            )
    assert not native.calls


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.asyncio
async def test_decision_keeps_existing_route_when_shared_gateway_is_toggled(enabled):
    native = NativeTransport()
    async def unexpected_token(_scope: str) -> str:
        raise AssertionError("Decision routing must not request a shared gateway token")

    async with httpx.AsyncClient(transport=httpx.MockTransport(native.handle)) as http:
        gateway = ModelGatewayClient(
            shared_gateway_settings(enabled=enabled, manifest=_manifest()),
            http,
            shared_gateway_token_provider=unexpected_token,
        )
        result = await gateway.decide(
            deployment=DEPLOYMENT,
            request=DecisionRequest.model_validate(BODY),
            execution=DecisionExecution(),
        )

    assert result["answers"] == NATIVE["answers"]
    assert len(native.calls) == 1
    assert native.calls[0].method == "POST"
    assert native.calls[0].url == (
        f"https://existing-gateway.example.invalid/deployments/{DEPLOYMENT}/systemone"
    )
    assert "authorization" not in native.calls[0].headers


def test_authentication_and_disabled_account(rig):
    client, native, _ = rig
    from ai4ia_api.auth.base import AuthError
    original = client.app.state.auth_provider

    class Reject:
        async def authenticate(self, credentials):
            raise AuthError("Authentication required.")

    client.app.state.auth_provider = Reject()
    assert client.post("/api/decisions/run", json=BODY, headers=HEADERS).status_code == 401
    assert client.get("/api/decisions/options", headers=HEADERS).status_code == 401
    client.app.state.auth_provider = original
    uid = client.get("/api/entitlement", headers=HEADERS).json()["userId"]
    assert client.put(
        f"/api/admin/entitlements/{uid}", json={"disabled": True}, headers={"X-Dev-User": "alice"},
    ).status_code == 200
    assert client.post("/api/decisions/run", json=BODY, headers=HEADERS).status_code == 403
    assert not native.calls


@pytest.mark.asyncio
async def test_cancellation_closes_native_transport_without_replay():
    started = asyncio.Event()
    closed = asyncio.Event()

    class SlowBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            started.set()
            await asyncio.Event().wait()
            yield b""

        async def aclose(self):
            closed.set()

    calls = []
    async def send(request):
        calls.append(request)
        return httpx.Response(200, headers={"content-type": "application/json"}, stream=SlowBody())

    settings = make_settings()
    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
        gateway = ModelGatewayClient(settings, http)
        task = asyncio.create_task(gateway.decide(
            deployment=DEPLOYMENT,
            request=DecisionRequest.model_validate(BODY), execution=DecisionExecution(),
        ))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set() and len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("framing", ["length", "chunked", "truncated", "oversize"])
async def test_native_three_type_response_over_real_loopback_http(framing):
    sends = []
    finished = asyncio.Event()
    native = json.dumps(NATIVE).encode()

    async def respond(reader, writer):
        try:
            header = await reader.readuntil(b"\r\n\r\n")
            length = next(
                int(line.split(b":", 1)[1]) for line in header.split(b"\r\n")
                if line.lower().startswith(b"content-length:")
            )
            sends.append(json.loads(await reader.readexactly(length)))
            body = b"x" * 65537 if framing == "oversize" else native
            if framing == "chunked":
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                for part in (body[:43], body[43:]):
                    writer.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
                writer.write(b"0\r\n\r\n")
            else:
                writer.write(
                    f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                    + (body[:43] if framing == "truncated" else body)
                )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()
            finished.set()

    async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        gateway = ModelGatewayClient(make_settings(model_gateway_url=f"http://127.0.0.1:{port}"))
        execution = DecisionExecution()
        call = gateway.decide(
            deployment=DEPLOYMENT,
            request=DecisionRequest.model_validate(BODY), execution=execution,
        )
        if framing in {"truncated", "oversize"}:
            with pytest.raises(ModelGatewayError):
                await call
            assert not execution.usage.known
        else:
            response = await call
            assert response["answers"] == NATIVE["answers"]
            assert execution.usage.total == 130
        await asyncio.wait_for(finished.wait(), 5)
        assert len(sends) == 1
        assert sends[0]["state"] == json.loads(BODY["input"])


def test_attempt_failure_is_cost_unknown_in_ledger(rig):
    client, _, _ = rig
    from ai4ia_api.usage.service import UsageService
    from ai4ia_api.usage.pricing import load_pricing
    from ai4ia_api.usage.models import TokenUsage, UsageTarget
    service = UsageService(None, load_pricing())
    row = service.build_record(
        user_id="fixture", session_id="decision-playground", model_id=MODEL,
        target=UsageTarget.from_deployment(client.app.state.catalog.resolve_deployment(MODEL), provider="microsoft_decision"),
        usage=TokenUsage(known=False, complete=False, calls=1), status="error",
        agent=None, correlation_id=None, provider_completed=False,
    )
    assert not row.costKnown and row.estCostMicroUsd is None and cost_bearing_attempt(row)


@pytest.mark.asyncio
@pytest.mark.parametrize("limits", [
    {"requestsPerMinute": 0}, {"tokensPerDay": 1000}, {"costPerDayMicroUsd": 1_000_000},
])
async def test_hard_admission_refuses_unknown_bounds_with_allowed_control(limits):
    from ai4ia_api.hard_quota.dispatch import admission_scope
    from ai4ia_api.hard_quota.models import QuotaError
    from tests.test_hard_quota_dispatch import Harness

    h = Harness()
    h.catalog.models.extend(decision_catalog().models)
    native = NativeTransport()
    async with httpx.AsyncClient(transport=httpx.MockTransport(native.handle)) as http:
        gateway = ModelGatewayClient(h.settings, http)
        await h.limits(**limits)
        with admission_scope(h.controller, "alice"), pytest.raises(QuotaError):
            await gateway.decide(
                deployment=DEPLOYMENT,
                request=DecisionRequest.model_validate(BODY), execution=DecisionExecution(),
            )
        assert not native.calls
        await h.limits()
        with admission_scope(h.controller, "alice"):
            await gateway.decide(
                deployment=DEPLOYMENT,
                request=DecisionRequest.model_validate(BODY), execution=DecisionExecution(),
            )
        assert len(native.calls) == 1


@pytest.mark.asyncio
async def test_group_model_policy_is_rechecked_and_does_not_grant_chat(monkeypatch, tmp_path):
    from tests.test_group_policy import service, user
    from tests import test_group_policy

    monkeypatch.setattr(test_group_policy, "load_catalog", decision_catalog)

    config = {"domains": {"models": {"default": {"allow": ["decision"]}}}}
    policy, _ = service(config)
    policy.settings.model_catalog_path = str(write_decision_catalog(tmp_path))
    native = NativeTransport()
    async with httpx.AsyncClient(transport=httpx.MockTransport(native.handle)) as http:
        gateway = ModelGatewayClient(policy.settings, http)
        try:
            for allowed in (False, True):
                config["domains"]["models"]["default"]["allow"] = ["decision"] if allowed else []
                policy.settings.group_policy_json = json.dumps(config)
                bind_authenticated(policy, user())
                operation = gateway.decide(
                    deployment=DEPLOYMENT,
                    request=DecisionRequest.model_validate(BODY), execution=DecisionExecution(),
                )
                if allowed:
                    await operation
                else:
                    with pytest.raises(ModelGatewayError):
                        await operation
                    assert not native.calls
            assert len(native.calls) == 1
            with pytest.raises(ValueError, match="unsupported model API"):
                await gateway.complete(
                    deployment=DEPLOYMENT,
                    messages=[{"role": "user", "content": "synthetic"}], api="decision",
                )
            assert len(native.calls) == 1
        finally:
            clear_policy_context()


# ---- Apps lane: unissued synthetic opt-in only (the packaged manifest issues no Decision) ----

APPS_MODEL = "Microsoft-Decision-1.1"
APPS_NAME = "decision-1-1"
APPS_OPERATION = "/deployments/{deployment}/systemone"
APPS_OPERATIONS = {
    "gpt-5.4": ["/chat/completions"], "gpt-6-astra": ["/responses"],
    "text-embedding-3-large": ["/embeddings"], APPS_MODEL: [APPS_OPERATION],
}


def _apps_snapshot(state: str) -> dict:
    snapshot = copy.deepcopy(gateway_discovery.load_gateway_consumer_catalog())
    row = next(model for model in snapshot["models"] if model["name"] == APPS_NAME)
    operation = APPS_OPERATION.lstrip("/")
    if state == "unlisted":
        snapshot["models"].remove(row)
    elif state == "operation-not-enabled":
        row["ai4ia"].update(enabledOperations=[], configuredButUnavailableOperations=[operation],
                            availability=state)
    else:
        row["ai4ia"].update(
            modelNameGranted=state != "not-granted",
            enabledOperations=["systemone" if state == "bare" else operation],
            configuredButUnavailableOperations=[],
            availability="not-issued" if state == "not-issued" else "enabled",
        )
    return snapshot


def _apps_settings(tmp_path, operations, *, policy_enabled=True, pending=True, residency="global"):
    path = tmp_path / "apps-decision.json"
    path.write_text(json.dumps(thin_manifest(
        models={**THIN_MODELS, APPS_MODEL: APPS_NAME}, modelOperations=operations,
        **({"adminPending": [APPS_MODEL]} if pending else {}),
    )), encoding="utf-8")
    return thin_settings(
        apps_gateway_enabled=True, apps_gateway_config_path=str(path),
        model_catalog_path=str(write_apps_decision_catalog(tmp_path)),
        data_residency=residency, group_policy_enabled=policy_enabled,
        group_policy_json=json.dumps({"domains": {"zones": {
            "default": {"allow": []},
            "mappings": [{"claim": "groups", "value": GROUP, "allow": ["global", "us"]}],
        }}}),
    )


class _DecisionUsers:
    def __init__(self, tenant):
        self.tenant = tenant

    async def authenticate(self, credentials):
        return self.principal(credentials.headers["x-synthetic-user"])

    def principal(self, who):
        roles, groups = {
            "admin": (["admin"], [GROUP]),
            "member": ([], [GROUP]),
            "restricted-admin": (["admin"], []),
        }[who]
        return policy_user(roles=roles, groups=groups).model_copy(update={
            "tenant_id": self.tenant, "subject": who, "internal_user_id": who,
        })


@asynccontextmanager
async def _apps_lane(tmp_path, monkeypatch, state, policy_enabled, residency="global"):
    snapshot = _apps_snapshot(state)
    monkeypatch.setattr(gateway_discovery, "load_gateway_consumer_catalog", lambda: snapshot)
    settings = _apps_settings(tmp_path, APPS_OPERATIONS, policy_enabled=policy_enabled, residency=residency)
    app = create_app(settings)
    native = NativeTransport()
    native.body["model"] = "microsoft-decision-1.1"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(native.handle)) as http,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as browser,
    ):
        app.state.auth_provider = _DecisionUsers(settings.entra_tenant_id)
        app.state.gateway._http = http
        app.state.gateway._shared_token_provider = thin_token
        app.state.usage = FakeUsage()
        try:
            yield browser, native, app
        finally:
            clear_policy_context()


@pytest.mark.parametrize("state, who, policy_enabled, residency", [
    ("enabled", "admin", True, "global"),
    ("enabled", "admin", True, "us"),
    ("enabled", "member", True, "global"),
    ("enabled", "restricted-admin", True, "global"),
    ("enabled", "admin", False, "global"),
    ("operation-not-enabled", "admin", True, "global"),
    # Contradictory snapshots: neither a denied name nor a stale operation suffices.
    ("not-granted", "admin", True, "global"),
    ("not-issued", "admin", True, "global"),
    ("unlisted", "admin", True, "global"),
    ("bare", "admin", True, "global"),
])
@pytest.mark.asyncio
async def test_apps_lane_decision_requires_admin_policy_and_full_snapshot_grant(
    tmp_path, monkeypatch, state, who, policy_enabled, residency,
):
    async with _apps_lane(tmp_path, monkeypatch, state, policy_enabled, residency) as (browser, native, app):
        meter = app.state.usage
        browser.headers["x-synthetic-user"] = who
        catalog = (await browser.get("/api/models")).json()
        options = (await browser.get("/api/decisions/options")).json()
        run = await browser.post("/api/decisions/run", json={**BODY, "model": APPS_MODEL})
    listed = [entry for entry in catalog["models"] if entry["id"] == APPS_MODEL]
    discovery = [entry for entry in catalog["gatewayDiscovery"] if entry["id"] == APPS_MODEL]
    if state != "enabled" or who != "admin" or not policy_enabled or residency == "us":
        assert not listed and not any(item["callable"] for item in discovery)
        assert options == {"models": []}
        assert run.status_code == 400
        assert not native.calls and not meter.calls
        return
    option, = listed[0]["options"]
    assert option["adminPending"] and option["deploymentName"] == APPS_NAME
    assert option["residency"] == "global" and option["dataZone"] is None
    assert discovery[0]["callable"] and discovery[0]["modelVersion"] == "1"
    assert options == {"models": [
        {"id": APPS_MODEL, "displayName": "Synthetic Decision 1.1", "residencies": ["global"]},
    ]}
    assert run.status_code == 200, run.text
    assert run.json()["answers"] == NATIVE["answers"] and run.json()["residency"] == "global"
    sent, = native.calls
    assert sent.method == "POST" and str(sent.url) == f"{THIN_BASE}/deployments/{APPS_NAME}/systemone"
    assert sent.headers["authorization"] == "Bearer synthetic-bearer"
    assert sent.headers["accept-encoding"] == "identity"
    wire = json.loads(sent.content)
    assert wire == {
        "model": APPS_NAME,
        "state": json.loads(BODY["input"]),
        "questions": {q["name"]: {k: v for k, v in q.items() if k != "name"} for q in BODY["questions"]},
    }
    row, = meter.calls
    assert row["provider_completed"] and row["target"].provider == "microsoft_decision"
    assert row["target"].deployment == APPS_NAME and row["target"].dataZone is None


@pytest.mark.asyncio
async def test_apps_lane_decision_rechecks_policy_before_token_even_with_admin_admission(tmp_path, monkeypatch):
    async with _apps_lane(tmp_path, monkeypatch, "enabled", True) as (_, native, app):
        scopes = []

        async def token(scope):
            scopes.append(scope)
            return await thin_token(scope)

        app.state.gateway._shared_token_provider = token
        catalog = app.state.catalog
        entry = catalog.get(APPS_MODEL)
        request = DecisionRequest.model_validate({**BODY, "model": APPS_MODEL})

        async def dispatch():
            return await app.state.gateway.decide(
                deployment=APPS_NAME, request=request, execution=DecisionExecution(),
            )

        clear_policy_context()
        with admin_pending_scope(True):
            for who in (None, "restricted-admin"):
                if who:
                    bind_authenticated(app.state.policy, app.state.auth_provider.principal(who))
                assert not catalog.eligible_options(entry, policy_filter=False)
                with pytest.raises(ModelGatewayError, match="Decision model is unavailable"):
                    await dispatch()
                assert not scopes and not native.calls
            bind_authenticated(app.state.policy, app.state.auth_provider.principal("admin"))
            assert catalog.eligible_options(entry, policy_filter=False)
            await dispatch()
            assert len(scopes) == len(native.calls) == 1


def test_apps_lane_decision_operation_is_exclusive_and_bound_to_the_decision_row(tmp_path):
    shared = thin_manifest(
        models={**THIN_MODELS, APPS_MODEL: APPS_NAME},
        modelOperations={**APPS_OPERATIONS, APPS_MODEL: [APPS_OPERATION, "/responses"]},
    )
    with pytest.raises(SharedGatewayManifestError, match="Decision requires an exclusive"):
        load_thin_gateway_manifest(json.dumps(shared), api_identity_client_id=THIN_CALLER)
    settings = _apps_settings(tmp_path, {**APPS_OPERATIONS, APPS_MODEL: ["/responses"]})
    with pytest.raises(RuntimeError, match="does not enable the catalog model's operation"):
        settings.gateway_consumer_catalog(load_catalog(settings.model_catalog_path))
    settings = _apps_settings(tmp_path, {**APPS_OPERATIONS, "gpt-5.4": [APPS_OPERATION]})
    with pytest.raises(RuntimeError, match="does not enable the catalog model's operation"):
        settings.gateway_consumer_catalog(load_catalog(settings.model_catalog_path))


def test_apps_lane_decision_cannot_be_issued_to_ordinary_users(tmp_path):
    settings = _apps_settings(tmp_path, APPS_OPERATIONS, pending=False)
    with pytest.raises(RuntimeError, match="admin-pending"):
        settings.gateway_consumer_catalog(load_catalog(settings.model_catalog_path))


def test_apps_lane_decision_cannot_skip_snapshot_via_generic_thin_settings(tmp_path):
    settings = _apps_settings(tmp_path, APPS_OPERATIONS)
    settings.apps_gateway_enabled = False
    with pytest.raises(RuntimeError, match="strict apps gateway"):
        settings.gateway_consumer_catalog(load_catalog(settings.model_catalog_path))


# ---- Apps lane prequeue guard: exact bytes, trusted refusals, one action ----

GW_ID = "0f1e2d3c-4b5a-4968-8776-655443322110"


def test_decision_size_bound_is_the_exact_utf8_wire_bytes():
    base = {"model": APPS_NAME, "state": "", "questions": {}}
    room = MAX_REQUEST_BYTES - len(decision_body(base))
    assert len(decision_body({**base, "state": "x" * room})) == MAX_REQUEST_BYTES
    with pytest.raises(ValueError, match="64 KiB"):
        decision_body({**base, "state": "x" * (room + 1)})
    # Three UTF-8 bytes each, not six-byte \u escapes: fits only when measured exactly.
    wide = "\u20ac" * (room // 3)
    assert len(decision_body({**base, "state": wide})) <= MAX_REQUEST_BYTES
    assert len(json.dumps({**base, "state": wide}).encode()) > MAX_REQUEST_BYTES


@pytest.mark.asyncio
async def test_apps_lane_decision_sends_exact_json_bytes_and_returns_gateway_id(tmp_path, monkeypatch):
    async with _apps_lane(tmp_path, monkeypatch, "enabled", True) as (browser, native, app):
        native.headers = {"x-gw-request-id": GW_ID}
        browser.headers["x-synthetic-user"] = "admin"
        body = {**BODY, "model": APPS_MODEL, "inputFormat": "text", "input": "caf\u00e9 \u20ac"}
        run = await browser.post("/api/decisions/run", json=body)
    assert run.status_code == 200, run.text
    assert run.headers["x-gw-request-id"] == GW_ID
    sent, = native.calls
    assert not sent.url.query and "content-encoding" not in sent.headers
    assert sent.headers["content-type"] == "application/json"
    assert int(sent.headers["content-length"]) == len(sent.content)
    assert "caf\u00e9 \u20ac".encode() in sent.content and b" " not in sent.content.split(b'"state"')[0]
    assert sent.content == decision_body(json.loads(sent.content))


@pytest.mark.parametrize("status, headers, refused", [
    (404, {"x-gw-error": "model_operation_not_enabled", "x-gw-request-id": GW_ID}, True),
    (403, {"x-gw-error": "caller_not_authorized", "x-gw-request-id": GW_ID}, True),
    (413, {"x-gw-error": "request_body_too_large", "x-gw-request-id": GW_ID}, True),
    (400, {"x-gw-error": "invalid_json_body", "x-gw-request-id": GW_ID}, True),
    # Not proof of zero attempts: wrong status, unpublished code, or no gateway id.
    (502, {"x-gw-error": "model_operation_not_enabled", "x-gw-request-id": GW_ID}, False),
    (404, {"x-gw-error": "gateway_error", "x-gw-request-id": GW_ID}, False),
    (404, {"x-gw-error": "model_operation_not_enabled"}, False),
    (404, {"x-gw-error": "model_operation_not_enabled", "x-gw-request-id": "not-a-uuid"}, False),
    (404, {"x-gw-request-id": GW_ID}, False),
])
@pytest.mark.asyncio
async def test_apps_lane_decision_only_trusts_documented_gateway_refusals(
    tmp_path, monkeypatch, status, headers, refused,
):
    async with _apps_lane(tmp_path, monkeypatch, "enabled", True) as (browser, native, app):
        native.status, native.headers = status, headers
        browser.headers["x-synthetic-user"] = "admin"
        run = await browser.post("/api/decisions/run", json={**BODY, "model": APPS_MODEL})
        meter = app.state.usage
    assert len(native.calls) == 1
    assert run.status_code == 502
    detail = run.json()["detail"]
    if refused:
        assert "refused" in detail and "Nothing was billed" in detail
        assert run.headers["x-gw-request-id"] == GW_ID
        assert not meter.calls
    else:
        assert "may have been billed" in detail
        row, = meter.calls
        assert row["provider_completed"] is False and row["status"] == "error"


@pytest.mark.asyncio
async def test_apps_lane_decision_refuses_a_second_run_while_one_is_in_flight(tmp_path, monkeypatch):
    async with _apps_lane(tmp_path, monkeypatch, "enabled", True) as (browser, native, app):
        entered, release = asyncio.Event(), asyncio.Event()

        async def held(request):
            entered.set()
            await release.wait()
            return native.handle(request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(held)) as http:
            app.state.gateway._http = http
            browser.headers["x-synthetic-user"] = "admin"
            run = {**BODY, "model": APPS_MODEL}
            first = asyncio.create_task(browser.post("/api/decisions/run", json=run))
            await asyncio.wait_for(entered.wait(), 5)
            second = await browser.post("/api/decisions/run", json=run)
            assert second.status_code == 409 and len(native.calls) == 0
            release.set()
            assert (await first).status_code == 200
            # Control: once the first Run finishes, the same action is admitted again.
            third = await browser.post("/api/decisions/run", json=run)
    assert third.status_code == 200 and len(native.calls) == 2