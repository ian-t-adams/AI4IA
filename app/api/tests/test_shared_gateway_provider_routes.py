"""Offline controls for the default-off provider-native JSON routes on the 2.2.0 lane."""
from __future__ import annotations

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
from tests.test_shared_gateway_staging import (
    CALLER_CLIENT_ID, SCOPE, TOKEN, _catalog_manifest, _settings, _token,
)
from tests.test_shared_gateway_v21 import resolved
from tests.test_shared_gateway_v22_lane import lane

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
        return await gateway.complete(
            deployment=deployment, messages=[{"role": "user", "content": "Synthetic"}], api="mai",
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


async def _run(settings, route: str, recorder: Recorder):
    entry, option = _option(ROUTES[route][0])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(recorder.handle), follow_redirects=True,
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
    assert request.url.path == "/ai4ia-prod/v1" + native_path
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
