"""Offline controls for the default-off provider-native JSON routes on the 2.2.0 lane."""
from __future__ import annotations

import io
import json

import httpx
import pytest

from ai4ia_api.catalog import load_catalog
from ai4ia_api.decisions import DecisionExecution, DecisionRequest
from ai4ia_api.gateway.attempts import no_replay_scope
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.hard_quota.models import QuotaError
from ai4ia_api.shared_gateway_contract import (
    PROVIDER_PATHS,
    SharedGatewayManifestError,
    load_shared_gateway_manifest,
)
from tests.test_decisions import BODY, NATIVE
from tests.decision_fixture import write_decision_catalog
from tests.test_shared_gateway_staging import (
    CALLER_CLIENT_ID, SCOPE, TOKEN, _catalog_manifest, _settings, _token,
)
from tests.test_shared_gateway_v21 import resolved
from tests.test_shared_gateway_v22_lane import LANE, lane

ROUTES = {
    "mai_chat": ("MAI-Thinking-1", "/deployments/{deployment}/chat/completions"),
    "images": ("gpt-image-2", "/deployments/{deployment}/images/generations"),
    "images_mai": ("MAI-Image-2.6", "/deployments/{deployment}/images/generations"),
    "images_bfl": ("FLUX.2-pro", "/deployments/{deployment}/images/generations"),
    "document_ocr": ("mistral-ocr-4-0", "/deployments/{deployment}/document/ocr"),
    "decision": ("Microsoft-Decision-1", "/deployments/{deployment}/systemone"),
    "speech": ("gpt-4o-mini-tts", "/deployments/{deployment}/audio/speech"),
}
# Synthetic MP3 frame header plus bytes that are not valid UTF-8.
AUDIO = b"\xff\xf3\x84\xc4" + bytes(range(256))
SCOPES = {"images_mai": "images", "images_bfl": "images"}


@pytest.fixture(autouse=True)
def synthetic_catalog(tmp_path, monkeypatch):
    path = write_decision_catalog(tmp_path)
    original = _settings

    def configured(*args, **kwargs):
        settings = original(*args, **kwargs)
        settings.model_catalog_path = str(path)
        return settings

    monkeypatch.setitem(globals(), "_settings", configured)


def _scope(route: str) -> str:
    return SCOPES.get(route, route)


def _option(model: str):
    settings = _settings(enabled=False)
    catalog = load_catalog(
        settings.model_catalog_path, settings.data_residency, settings.claude_runtime_enabled,
    )
    entry = catalog.get(model)
    assert entry is not None
    option = catalog.resolve_deployment(model)
    assert option is not None
    return entry, option


def provider_settings(
    route: str, *, scopes: str | None = "default", operation: bool = True,
    opt_in: bool = True, kind: str = "deployment-name", enabled: bool = True,
):
    model, path = ROUTES[route]
    _, option = _option(model)
    chat_manifest, chat_deployment = _catalog_manifest("gpt-5.2")
    manifest = lane()
    manifest["models"] = chat_manifest["models"]
    if operation:
        manifest["operations"].append({"method": "POST", "path": path, "stream": "forbidden"})
        key = option.deploymentName.lower() if kind == "deployment-name" else "synthetic-alias"
        manifest["models"][key] = {
            "kind": kind, "operations": [path],
            "targets": [{"deployment": option.deploymentName, "sku": option.sku}],
        }
    return _settings(
        enabled=enabled, manifest=manifest,
        deployments=option.deploymentName if opt_in else chat_deployment,
        scopes=_scope(route) if scopes == "default" else scopes,
    ), option


class Recorder:
    def __init__(self, route: str, status: int = 200):
        self.route = route
        self.status = status
        self.requests: list[httpx.Request] = []
        self.tokens: list[str] = []

    async def token(self, scope: str) -> str:
        self.tokens.append(scope)
        return await _token(scope)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(
                self.status, headers={"Location": "https://existing-gateway.example.invalid/x"},
                text="Synthetic provider detail",
            )
        if self.route == "mai_chat":
            body = {"choices": [{"message": {"role": "assistant", "content": "Synthetic"}}]}
        elif self.route.startswith("images"):
            body = {"data": [{"b64_json": "AA=="}]}
        elif self.route == "document_ocr":
            body = {"pages": [{"markdown": "# Synthetic"}]}
        elif self.route == "speech":
            return httpx.Response(200, headers={"Content-Type": "audio/mpeg"},
                                  stream=httpx.ByteStream(AUDIO))
        else:
            body = NATIVE
        return httpx.Response(200, headers={"Content-Type": "application/json"},
                              stream=httpx.ByteStream(json.dumps(body).encode()))


async def _call(gateway: ModelGatewayClient, route: str, option, entry):
    deployment = option.deploymentName
    if route == "mai_chat":
        # Mirrors the plain-chat router, which resolves its own eligibility.
        return await gateway.complete(
            deployment=deployment, messages=[{"role": "user", "content": "Synthetic"}], api="mai",
            shared_gateway_eligible=True, shared_gateway_sku=option.sku,
        )
    if route.startswith("images"):
        return await gateway.generate_image(deployment=deployment, prompt="Synthetic", api=entry.api)
    if route == "document_ocr":
        return await gateway.analyze_document(
            deployment=deployment, data=b"%PDF", content_type="application/pdf",
        )
    if route == "speech":
        return await gateway.synthesize_speech(
            deployment=deployment, text="Synthetic", voice="alloy", response_format="mp3",
        )
    return await gateway.decide(
        deployment=deployment, request=DecisionRequest.model_validate(BODY),
        execution=DecisionExecution(),
    )


async def _run(settings, route: str, recorder: Recorder, *, timeout: float | None = None):
    entry, option = _option(ROUTES[route][0])
    extra = {} if timeout is None else {"timeout": timeout}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(recorder.handle), follow_redirects=True, **extra,
    ) as http:
        gateway = ModelGatewayClient(
            settings, http_client=http, shared_gateway_token_provider=recorder.token,
        )
        return await _call(gateway, route, option, entry)


@pytest.mark.parametrize("route", list(ROUTES))
@pytest.mark.parametrize("scopes,operation,opt_in,enabled", [
    (None, True, True, True),             # C3-style: deployment listed, no scope
    ("tool_loop,embeddings", True, True, True),
    ("default", False, True, True),       # manifest lacks the operation
    ("default", True, False, True),       # deployment not opted in
    ("default", True, True, False),       # shared routing off
    ("default", True, True, True),
])
async def test_provider_routes_are_default_off_and_exactly_bound(
    route, scopes, operation, opt_in, enabled,
):
    settings, option = provider_settings(
        route, scopes=scopes, operation=operation, opt_in=opt_in, enabled=enabled,
    )
    shared = scopes == "default" and operation and opt_in and enabled
    if enabled and opt_in and not operation:
        # A listed deployment absent from the manifest cannot even construct a client.
        with pytest.raises(RuntimeError, match="not in the manifest"):
            await _run(settings, route, Recorder(route))
        return
    if enabled and opt_in and not shared:
        # Startup refuses a listed deployment lacking its scope or manifest
        # operation; the runtime adapter independently stays legacy.
        with pytest.raises(RuntimeError):
            settings.validate_shared_gateway()
            settings.validate_shared_gateway_catalog()
    else:
        settings.validate_shared_gateway()
        settings.validate_shared_gateway_catalog()
    legacy, recorder = Recorder(route), Recorder(route)
    legacy_result = await _run(_settings(enabled=False), route, legacy)
    result = await _run(settings, route, recorder)
    if route == "speech":
        assert legacy_result == result == AUDIO

    assert len(legacy.requests) == len(recorder.requests) == 1
    baseline, request = legacy.requests[0], recorder.requests[0]
    assert baseline.url.host == "existing-gateway.example.invalid"
    assert recorder.tokens == ([SCOPE] if shared else [])
    if not shared:
        assert request.url == baseline.url
        assert request.content == baseline.content
        assert "authorization" not in request.headers
        return
    native_path = ROUTES[route][1].replace("{deployment}", option.deploymentName)
    assert request.url.host == "gateway.test"
    assert request.url.path == LANE + native_path
    assert request.url.query == baseline.url.query
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    expected = json.loads(baseline.content)
    if route == "mai_chat":
        assert "model" not in expected
        expected["model"] = option.deploymentName
    assert json.loads(request.content) == expected


@pytest.mark.parametrize("route", list(ROUTES))
async def test_provider_routes_refuse_no_replay_before_token_or_dispatch(route):
    settings, _ = provider_settings(route)
    recorder = Recorder(route)

    async def unexpected_token(scope):
        raise AssertionError("no-replay must refuse before authentication")

    recorder.token = unexpected_token  # type: ignore[method-assign]
    with no_replay_scope("synthetic-owner"), pytest.raises(QuotaError, match="no-replay"):
        await _run(settings, route, recorder)
    assert recorder.requests == []


@pytest.mark.parametrize("route", list(ROUTES))
@pytest.mark.parametrize("status", [307, 503])
async def test_provider_routes_never_follow_redirects_or_echo_provider_detail(route, status):
    settings, _ = provider_settings(route)
    recorder = Recorder(route, status=status)
    with pytest.raises(ModelGatewayError) as raised:
        await _run(settings, route, recorder)
    assert len(recorder.requests) == 1
    assert recorder.requests[0].url.host == "gateway.test"
    assert raised.value.shared_gateway is True
    assert "Synthetic provider detail" not in str(raised.value)


async def test_mai_streaming_stays_on_the_legacy_route():
    settings, option = provider_settings("mai_chat")
    recorder = Recorder("mai_chat")

    def handle(request):
        recorder.requests.append(request)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text="data: [DONE]\n\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        gateway = ModelGatewayClient(settings, http_client=http, shared_gateway_token_provider=recorder.token)
        async for _ in gateway.stream(
            deployment=option.deploymentName,
            messages=[{"role": "user", "content": "Synthetic"}], api="mai",
        ):
            pass
    assert recorder.tokens == []
    assert recorder.requests[0].url.host == "existing-gateway.example.invalid"


@pytest.mark.parametrize("route", ["images", "document_ocr", "decision", "mai_chat", "speech"])
def test_startup_requires_the_routes_own_scope(route):
    settings, _ = provider_settings(route, scopes="tool_loop")
    with pytest.raises(RuntimeError, match=repr(_scope(route))):
        settings.validate_shared_gateway_catalog()
    settings, _ = provider_settings(route)
    settings.validate_shared_gateway_catalog()


def test_startup_requires_a_deployment_name_binding_for_provider_paths():
    settings, _ = provider_settings("images", kind="alias")
    with pytest.raises(RuntimeError, match="does not resolve"):
        settings.validate_shared_gateway_catalog()


@pytest.mark.parametrize("scope", ["images", "document_ocr", "decision", "mai_chat", "speech"])
def test_new_scopes_refuse_when_shared_routing_is_off(scope):
    settings = _settings(enabled=True, manifest=lane(), scopes=scope).model_copy(
        update={"shared_gateway_enabled": False},
    )
    with pytest.raises(RuntimeError):
        settings.validate_shared_gateway()


@pytest.mark.parametrize("path", sorted(PROVIDER_PATHS))
def test_provider_paths_are_lane_only_and_never_stream(path):
    value = lane()
    value["operations"].append({"method": "POST", "path": path, "stream": "forbidden"})
    load_shared_gateway_manifest(json.dumps(value), api_identity_client_id=CALLER_CLIENT_ID)
    value["operations"][-1]["stream"] = "allowed"
    with pytest.raises(SharedGatewayManifestError):
        load_shared_gateway_manifest(json.dumps(value), api_identity_client_id=CALLER_CLIENT_ID)
    older = resolved()
    older["operations"].append({"method": "POST", "path": path, "stream": "forbidden"})
    with pytest.raises(SharedGatewayManifestError):
        load_shared_gateway_manifest(json.dumps(older), api_identity_client_id=CALLER_CLIENT_ID)
    value["operations"][-1]["stream"] = "forbidden"
    with pytest.raises(SharedGatewayManifestError):
        load_shared_gateway_manifest(
            json.dumps(value), api_identity_client_id=CALLER_CLIENT_ID, pilot_mode=True,
        )


@pytest.mark.parametrize("route", ["images", "document_ocr"])
async def test_shared_image_and_ocr_keep_their_operation_timeout(route):
    """Production injects a client at the shorter gateway timeout; both routes
    must still apply the configured image/OCR timeout when moved."""
    settings, _ = provider_settings(route)
    legacy, recorder = Recorder(route), Recorder(route)
    await _run(_settings(enabled=False), route, legacy, timeout=120)
    await _run(settings, route, recorder, timeout=120)
    assert recorder.requests[0].url.host == "gateway.test"
    expected = settings.gateway_image_timeout_seconds
    assert expected != 120
    for request in (legacy.requests[0], recorder.requests[0]):
        assert request.extensions["timeout"]["read"] == expected


async def test_mai_chat_scope_alone_never_moves_an_unopted_caller():
    settings, option = provider_settings("mai_chat")
    recorder = Recorder("mai_chat")
    async with httpx.AsyncClient(transport=httpx.MockTransport(recorder.handle)) as http:
        gateway = ModelGatewayClient(settings, http_client=http, shared_gateway_token_provider=recorder.token)
        await gateway.complete(
            deployment=option.deploymentName,
            messages=[{"role": "user", "content": "Synthetic"}], api="mai",
        )
        assert recorder.tokens == []
        assert recorder.requests[0].url.host == "existing-gateway.example.invalid"
        # An eligible caller whose catalog SKU contradicts the binding fails
        # closed before dispatch, matching the chat/Responses route.
        with pytest.raises(ModelGatewayError) as raised:
            await gateway.complete(
                deployment=option.deploymentName,
                messages=[{"role": "user", "content": "Synthetic"}], api="mai",
                shared_gateway_eligible=True, shared_gateway_sku="SyntheticOtherSku",
            )
    assert raised.value.shared_gateway is True
    assert len(recorder.requests) == 1 and recorder.tokens == []


@pytest.mark.parametrize("scopes,shared", [
    ("mai_chat", False), ("summarization", False), ("mai_chat,summarization", True),
])
async def test_mai_background_callers_need_their_own_scope_and_mai_chat(scopes, shared):
    from ai4ia_api.agents.summarization import SummarizationService
    from ai4ia_api.gateway.client import shared_gateway_options_for
    from tests.test_summarization import _FakeRepo, _msg, _session

    settings, option = provider_settings("mai_chat", scopes=scopes)
    recorder = Recorder("mai_chat")
    async with httpx.AsyncClient(transport=httpx.MockTransport(recorder.handle)) as http:
        gateway = ModelGatewayClient(settings, http_client=http, shared_gateway_token_provider=recorder.token)
        for scope in ("summarization", "memory_planner", "document_processing", "tool_loop"):
            expected = shared and scope == "summarization"
            assert bool(shared_gateway_options_for(
                gateway, option.deploymentName, "mai", scope=scope,
            )) is expected
            assert shared_gateway_options_for(
                gateway, option.deploymentName, "mai", scope=scope, streaming=True,
            ) == {}
        await SummarizationService().summarize_now(
            gateway=gateway, repo=_FakeRepo(), session=_session(), user_id="u",
            deployment=option.deploymentName, prior=[_msg("Synthetic")], api="mai",
        )
    assert len(recorder.requests) == 1
    assert recorder.requests[0].url.host == ("gateway.test" if shared else "existing-gateway.example.invalid")
    assert recorder.tokens == ([SCOPE] if shared else [])


@pytest.mark.parametrize("scopes", ["mai_chat", "mai_chat,tool_loop"])
@pytest.mark.parametrize("first_result", ["empty", "timeout", "tool"])
def test_mai_tool_turn_never_replays_a_shared_dispatch(scopes, first_result, monkeypatch):
    """Real router + runtime: ``mai_chat`` alone keeps the tool loop and its
    fallback legacy; with ``tool_loop`` an empty or unknown-outcome shared
    dispatch is terminal, never retried without tools."""
    from fastapi.testclient import TestClient

    from ai4ia_api.auth.base import AuthenticatedUser
    from ai4ia_api.auth.dependencies import get_current_user
    from ai4ia_api.config import Settings
    from ai4ia_api.main import create_app
    from tests.test_chat_websearch_api import FakeWebClient, _inject_web
    from tests.test_shared_gateway_tool_fallback import _tool_call

    monkeypatch.setattr(
        Settings, "settings_customise_sources",
        classmethod(lambda cls, settings_cls, init_settings, **kwargs: (init_settings,)),
    )
    settings, option = provider_settings("mai_chat", scopes=scopes)
    settings = settings.model_copy(update={
        "model_gateway_auth_mode": "api_key",
        "model_gateway_api_key": "synthetic-proxy-key",
        "model_gateway_url": "https://existing-gateway.example.invalid/openai",
        "model_gateway_api_key_header": "S7P-KEY",
    })
    shared = "tool_loop" in scopes
    app = create_app(settings)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    recorder = Recorder("mai_chat")
    web = FakeWebClient()

    def handler(request):
        recorder.requests.append(request)
        if len(recorder.requests) == 1:
            if first_result == "timeout":
                raise httpx.ReadTimeout("synthetic unknown outcome", request=request)
            if first_result == "empty":
                return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": ""}}]})
            return _tool_call("chat")
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Synthetic answer"}}]})

    with TestClient(app) as client:
        _inject_web(client, web)
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        app.state.gateway = ModelGatewayClient(
            settings, http_client=http, shared_gateway_token_provider=recorder.token,
        )
        try:
            created = client.post("/api/sessions", json={"title": "Synthetic", "model": "MAI-Thinking-1"})
            assert created.status_code == 201, created.text
            response = client.post("/api/chat", json={
                "sessionId": created.json()["id"], "content": "Search synthetic headlines.",
                "stream": False, "allowTools": True, "allowAutomaticMemory": False,
            })
        finally:
            assert client.portal is not None
            client.portal.call(http.aclose)

    assert json.loads(recorder.requests[0].content).get("tools")
    hosts = {request.url.host for request in recorder.requests}
    assert hosts == {"gateway.test" if shared else "existing-gateway.example.invalid"}
    if shared and first_result != "tool":
        assert len(recorder.requests) == 1
        assert recorder.tokens == [SCOPE]
        assert response.status_code == 502, response.text
        assert web.calls == []
        return
    assert response.status_code == 200, response.text
    assert len(recorder.requests) == 2
    assert recorder.tokens == ([SCOPE] * 2 if shared else [])
    assert len(web.calls) == (1 if first_result == "tool" else 0)


@pytest.mark.parametrize("scopes", ["mai_chat", "mai_chat,tool_loop"])
@pytest.mark.parametrize("stream,first_result", [
    (True, "status_503"), (True, "empty"), (True, "timeout"), (True, "prepare_failure"),
    (False, "prepare_failure"),
])
def test_mai_streaming_tool_turn_fallback_keeps_the_legacy_lane(
    scopes, stream, first_result, monkeypatch,
):
    """Real router + runtime: a streaming MAI tool turn runs on legacy, so its
    non-stream fallback (after an error, empty or unknown-outcome stream, or a
    pre-dispatch failure) must stay legacy. A non-stream MAI turn's legitimate
    pre-dispatch fallback still uses the scoped shared lane."""
    from fastapi.testclient import TestClient

    from ai4ia_api.auth.base import AuthenticatedUser
    from ai4ia_api.auth.dependencies import get_current_user
    from ai4ia_api.config import Settings
    from ai4ia_api.main import create_app
    from ai4ia_api.memory.context import MemoryContextGuard
    from tests.test_chat_websearch_api import FakeWebClient, _inject_web

    monkeypatch.setattr(
        Settings, "settings_customise_sources",
        classmethod(lambda cls, settings_cls, init_settings, **kwargs: (init_settings,)),
    )
    if first_result == "prepare_failure":
        original_prepare = MemoryContextGuard.prepare
        prepared: list[int] = []

        async def failing_prepare(self, messages):
            prepared.append(1)
            if len(prepared) == 1:
                raise RuntimeError("synthetic pre-dispatch failure")
            return await original_prepare(self, messages)

        monkeypatch.setattr(MemoryContextGuard, "prepare", failing_prepare)
    settings, option = provider_settings("mai_chat", scopes=scopes)
    settings = settings.model_copy(update={
        "model_gateway_auth_mode": "api_key",
        "model_gateway_api_key": "synthetic-proxy-key",
        "model_gateway_url": "https://existing-gateway.example.invalid/openai",
        "model_gateway_api_key_header": "S7P-KEY",
    })
    app = create_app(settings)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    recorder = Recorder("mai_chat")
    web = FakeWebClient()

    def handler(request):
        recorder.requests.append(request)
        if json.loads(request.content).get("stream") is True:
            if first_result == "timeout":
                raise httpx.ReadTimeout("synthetic unknown outcome", request=request)
            if first_result == "status_503":
                return httpx.Response(503, json={"error": {"message": "synthetic"}})
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"},
                content=b'data: {"choices":[{"delta":{"content":""}}]}\n\ndata: [DONE]\n\n',
            )
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Synthetic answer"}}]})

    with TestClient(app) as client:
        _inject_web(client, web)
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        app.state.gateway = ModelGatewayClient(
            settings, http_client=http, shared_gateway_token_provider=recorder.token,
        )
        try:
            created = client.post("/api/sessions", json={"title": "Synthetic", "model": "MAI-Thinking-1"})
            assert created.status_code == 201, created.text
            response = client.post("/api/chat", json={
                "sessionId": created.json()["id"], "content": "Search synthetic headlines.",
                "stream": stream, "allowTools": True, "allowAutomaticMemory": False,
            })
            body = response.text
        finally:
            assert client.portal is not None
            client.portal.call(http.aclose)

    assert response.status_code == 200, body
    flags = [json.loads(request.content).get("stream") is True for request in recorder.requests]
    hosts = [request.url.host for request in recorder.requests]
    if first_result == "prepare_failure":
        assert flags == [False]
    else:
        assert flags == [True, False]
    shared = not stream and "tool_loop" in scopes
    assert hosts == ["gateway.test" if shared else "existing-gateway.example.invalid"] * len(hosts)
    assert recorder.tokens == ([SCOPE] * len(hosts) if shared else [])
    assert "Synthetic answer" in body
    assert web.calls == []


@pytest.mark.parametrize("payload,expected", [
    (AUDIO, 200),
    (b"<html>synthetic rewrite</html>", 502),
    (b"", 502),
    (b"\xff\xf3" + b"\0" * 25_000_000, 502),
    (None, 502),
])
def test_speech_router_keeps_binary_and_payload_guards_when_shared(payload, expected, monkeypatch):
    """Real voice router + gateway: shared speech keeps non-UTF-8 bytes, the
    configured audio timeout, its size/signature checks and sanitized errors."""
    from fastapi.testclient import TestClient

    from ai4ia_api.auth.base import AuthenticatedUser
    from ai4ia_api.auth.dependencies import get_current_user
    from ai4ia_api.config import Settings
    from ai4ia_api.main import create_app

    monkeypatch.setattr(
        Settings, "settings_customise_sources",
        classmethod(lambda cls, settings_cls, init_settings, **kwargs: (init_settings,)),
    )
    settings, option = provider_settings("speech")
    settings = settings.model_copy(update={
        "model_gateway_auth_mode": "api_key",
        "model_gateway_api_key": "synthetic-proxy-key",
        "model_gateway_url": "https://existing-gateway.example.invalid/openai",
        "model_gateway_api_key_header": "S7P-KEY",
        "gateway_audio_timeout_seconds": 42.5,
    })
    app = create_app(settings)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    recorder = Recorder("speech")

    def handler(request):
        recorder.requests.append(request)
        if payload is None:
            return httpx.Response(500, text="Synthetic provider detail")
        return httpx.Response(200, headers={"Content-Type": "audio/mpeg"}, content=payload)

    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=120)
        app.state.gateway = ModelGatewayClient(
            settings, http_client=http, shared_gateway_token_provider=recorder.token,
        )
        try:
            response = client.post("/api/voice/speech", json={
                "input": "Synthetic", "model": ROUTES["speech"][0], "format": "mp3",
            })
        finally:
            assert client.portal is not None
            client.portal.call(http.aclose)

    assert len(recorder.requests) == 1
    request = recorder.requests[0]
    assert request.url.host == "gateway.test"
    assert request.url.path.endswith(f"/deployments/{option.deploymentName}/audio/speech")
    assert request.extensions["timeout"]["read"] == 42.5
    assert response.status_code == expected, response.text[:200]
    if expected == 200:
        assert response.content == AUDIO
        assert response.headers["content-type"].startswith("audio/mpeg")
    else:
        assert "Synthetic provider detail" not in response.text


async def test_shared_mai_transport_failure_is_flagged_as_unknown_outcome():
    settings, option = provider_settings("mai_chat")

    def handler(request):
        raise httpx.ReadTimeout("synthetic unknown outcome", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http_client=http, shared_gateway_token_provider=_token)
        for eligible in (True, False):
            with pytest.raises(ModelGatewayError) as raised:
                await gateway.complete(
                    deployment=option.deploymentName,
                    messages=[{"role": "user", "content": "Synthetic"}], api="mai",
                    shared_gateway_eligible=eligible, shared_gateway_sku=option.sku,
                )
            assert raised.value.shared_gateway is eligible
# --- Shared terminal error contract (timeouts, unreadable 200s, accounting) ---


class _Timeout(Recorder):
    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        raise httpx.ReadTimeout("Synthetic provider detail", request=request)


class _Body(Recorder):
    def __init__(self, route: str, body: bytes):
        super().__init__(route)
        self.body = body

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, headers={"Content-Type": "application/json"}, content=self.body)


@pytest.mark.parametrize("route", ["images", "images_mai", "images_bfl", "document_ocr", "speech"])
async def test_shared_transport_failure_is_terminal_flagged_and_sanitized(route):
    settings, _ = provider_settings(route)
    recorder = _Timeout(route)
    with pytest.raises(ModelGatewayError) as raised:
        await _run(settings, route, recorder)
    assert len(recorder.requests) == 1
    assert recorder.requests[0].url.host == "gateway.test"
    assert raised.value.status_code == 502
    assert raised.value.shared_gateway is True
    assert raised.value.provider_responded is False
    assert "Synthetic provider detail" not in str(raised.value)
    assert raised.value.__cause__ is None
    # Legacy keeps its pre-existing raw transport error.
    legacy = _Timeout(route)
    with pytest.raises(httpx.ReadTimeout):
        await _run(_settings(enabled=False), route, legacy)
    assert len(legacy.requests) == 1
    assert legacy.requests[0].url.host == "existing-gateway.example.invalid"


@pytest.mark.parametrize("body", [b"<html>Synthetic provider detail</html>", b"[1]", b'"x"'])
async def test_shared_unreadable_image_success_is_flagged(body):
    settings, _ = provider_settings("images")
    recorder = _Body("images", body)
    with pytest.raises(ModelGatewayError) as raised:
        await _run(settings, "images", recorder)
    assert len(recorder.requests) == 1
    assert raised.value.status_code == 502
    assert raised.value.shared_gateway is True
    assert raised.value.provider_responded is True
    assert "Synthetic provider detail" not in str(raised.value)
    # Legacy behavior is unchanged: a non-JSON 200 still escapes as before.
    if body.startswith(b"<"):
        with pytest.raises(ValueError):
            await _run(_settings(enabled=False), "images", _Body("images", body))


async def test_shared_unreadable_ocr_success_is_flagged_as_responded():
    settings, _ = provider_settings("document_ocr")
    for selected, host in ((settings, "gateway.test"), (_settings(enabled=False), None)):
        recorder = _Body("document_ocr", b"<html>Synthetic provider detail</html>")
        with pytest.raises(ModelGatewayError) as raised:
            await _run(selected, "document_ocr", recorder)
        assert len(recorder.requests) == 1
        assert raised.value.status_code == 502
        assert raised.value.shared_gateway is (host is not None)
        assert raised.value.provider_responded is True


@pytest.mark.parametrize("body", [b"[1]", b'"x"', b"null"])
async def test_shared_non_object_ocr_success_is_flagged_as_responded(body):
    settings, _ = provider_settings("document_ocr")
    recorder = _Body("document_ocr", body)
    with pytest.raises(ModelGatewayError) as raised:
        await _run(settings, "document_ocr", recorder)
    assert len(recorder.requests) == 1
    assert raised.value.status_code == 502
    assert raised.value.shared_gateway is True
    assert raised.value.provider_responded is True
    # Legacy keeps returning the parsed value unchanged.
    legacy = _Body("document_ocr", body)
    assert await _run(_settings(enabled=False), "document_ocr", legacy) == json.loads(body)
    assert len(legacy.requests) == 1


async def test_shared_object_ocr_success_is_returned():
    settings, _ = provider_settings("document_ocr")
    recorder = _Body("document_ocr", b'{"pages": []}')
    assert await _run(settings, "document_ocr", recorder) == {"pages": []}
    assert len(recorder.requests) == 1


class _Usage:
    def __init__(self):
        self.calls: list[dict] = []

    async def record_completion(self, **kwargs):
        self.calls.append(kwargs)


async def _ingest_ocr(settings, handler, token=_token):
    from ai4ia_api.library.blob_store import InMemoryBlobStore
    from ai4ia_api.library.ingest import DocumentIngestor
    from ai4ia_api.library.memory_repo import InMemoryDocumentLibraryRepository
    from ai4ia_api.library.mistral_document import MistralDocumentClient

    catalog = settings.gateway_consumer_catalog(load_catalog(
        settings.model_catalog_path, settings.data_residency, settings.claude_runtime_enabled,
    ))
    requests: list[httpx.Request] = []

    def record(request):
        requests.append(request)
        return handler(request)

    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    buffer = io.BytesIO()
    writer.write(buffer)
    pdf = buffer.getvalue()
    usage = _Usage()
    async with httpx.AsyncClient(transport=httpx.MockTransport(record)) as http:
        gateway = ModelGatewayClient(settings, http_client=http, shared_gateway_token_provider=token)
        ingestor = DocumentIngestor(
            library=InMemoryDocumentLibraryRepository(), blob_store=InMemoryBlobStore(),
            settings=settings.model_copy(update={"document_understanding_enabled": True}),
            usage=usage, cu_client=None,
            mistral_client=MistralDocumentClient(gateway, catalog),
            embedder=None, chunk_store=None,
        )
        stored = await ingestor.ingest(
            user_id="u1", filename="d.pdf", content_type="application/pdf", data=pdf,
            analyzer_id="mistral-ocr",
        )
        await ingestor.enrich(
            user_id="u1", document_id=stored.document.id, data=pdf,
            content_type="application/pdf",
        )
    assert len(usage.calls) == 1
    return requests, usage.calls[0]


async def _empty_token(scope: str) -> str:
    return ""


def _timeout(request):
    raise httpx.ReadTimeout("Synthetic provider detail", request=request)


def _html(request):
    return httpx.Response(200, content=b"<html>Synthetic</html>")


def _unavailable(request):
    return httpx.Response(503, text="Synthetic provider detail")


@pytest.mark.parametrize("case,dispatches,completed", [
    ("auth", 0, False),      # shared pre-dispatch failure: provider never ran
    ("timeout", 1, False),   # unknown outcome is not proof of completion
    ("malformed", 1, True),  # provider answered 200 but unreadably
    ("status", 1, True),     # provider answered with an error status
])
async def test_shared_ocr_ledger_records_completion_only_for_a_provider_response(
    case, dispatches, completed,
):
    settings, _ = provider_settings("document_ocr")
    handler = {"auth": _html, "timeout": _timeout, "malformed": _html, "status": _unavailable}[case]
    token = _empty_token if case == "auth" else _token
    requests, call = await _ingest_ocr(settings, handler, token)
    assert len(requests) == dispatches
    assert all(r.url.host == "gateway.test" for r in requests)
    assert call["status"] == "error"
    assert call["provider_completed"] is completed


@pytest.mark.parametrize("body", [
    b"[1]", b'"x"', b"null",
    b'{"pages": []}',  # control: an answered, empty object response
])
async def test_shared_ocr_ledger_records_completion_for_any_json_shape(body):
    settings, _ = provider_settings("document_ocr")
    requests, call = await _ingest_ocr(
        settings, lambda request: httpx.Response(200, content=body),
    )
    assert len(requests) == 1
    assert requests[0].url.host == "gateway.test"
    assert call["status"] == "error"
    assert call["provider_completed"] is True


@pytest.mark.parametrize("case", ["malformed", "status"])
async def test_legacy_ocr_ledger_still_records_provider_completion(case):
    handler = {"malformed": _html, "status": _unavailable}[case]
    requests, call = await _ingest_ocr(_settings(enabled=False), handler)
    assert len(requests) == 1
    assert requests[0].url.host == "existing-gateway.example.invalid"
    assert call["provider_completed"] is True


def _router_app(settings, monkeypatch):
    from ai4ia_api.auth.base import AuthenticatedUser
    from ai4ia_api.auth.dependencies import get_current_user
    from ai4ia_api.config import Settings
    from ai4ia_api.main import create_app

    monkeypatch.setattr(
        Settings, "settings_customise_sources",
        classmethod(lambda cls, settings_cls, init_settings, **kwargs: (init_settings,)),
    )
    settings = settings.model_copy(update={
        "model_gateway_auth_mode": "api_key",
        "model_gateway_api_key": "synthetic-proxy-key",
        "model_gateway_url": "https://existing-gateway.example.invalid/openai",
        "model_gateway_api_key_header": "S7P-KEY",
    })
    app = create_app(settings)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    return app, settings


@pytest.mark.parametrize("route,path,payload", [
    ("speech", "/api/voice/speech", {"input": "Synthetic", "format": "mp3"}),
    ("images", "/api/images/generations", {"prompt": "Synthetic"}),
])
@pytest.mark.parametrize("failure", ["timeout", "unreadable"])
def test_real_routers_sanitize_shared_terminal_failures(route, path, payload, failure, monkeypatch):
    from fastapi.testclient import TestClient

    if route == "speech" and failure == "unreadable":
        pytest.skip("speech success bodies are binary; covered by the payload-guard test")
    settings, option = provider_settings(route)
    app, settings = _router_app(settings, monkeypatch)
    requests: list[httpx.Request] = []

    def handler(request):
        requests.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("Synthetic provider detail", request=request)
        return httpx.Response(200, content=b"<html>Synthetic provider detail</html>")

    with TestClient(app, raise_server_exceptions=False) as client:
        if route == "images":
            # Enabled after startup so the app keeps its in-memory artifact store.
            app.state.settings = app.state.settings.model_copy(
                update={"image_generation_enabled": True},
            )
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        app.state.gateway = ModelGatewayClient(
            app.state.settings, http_client=http, shared_gateway_token_provider=_token,
        )
        try:
            response = client.post(path, json={**payload, "model": ROUTES[route][0]})
            usage = client.get("/api/usage")
        finally:
            assert client.portal is not None
            client.portal.call(http.aclose)

    assert len(requests) == 1
    assert requests[0].url.host == "gateway.test"
    assert requests[0].url.path.endswith(option.deploymentName + ROUTES[route][1].split("}")[-1])
    assert response.status_code == 502, response.text[:200]
    assert "Synthetic provider detail" not in response.text
    assert usage.status_code == 200, usage.text[:200]
    billable = list(_values(usage.json(), "billableRequests"))
    assert billable and not any(billable)


def _values(node, key):
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                yield value
            else:
                yield from _values(value, key)
    elif isinstance(node, list):
        for item in node:
            yield from _values(item, key)
