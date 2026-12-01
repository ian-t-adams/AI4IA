"""Offline controls for the default-off multipart routes on the 2.2.0 lane.

These use synthetic MockTransport only. They prove the adapter's request shape;
they do not prove the deployed proxy or the provider accepts it.
"""
from __future__ import annotations

import json

import httpx
import pytest

from ai4ia_api.gateway.attempts import no_replay_scope
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.hard_quota.models import QuotaError
from tests.test_shared_gateway_provider_routes import _option
from tests.test_shared_gateway_staging import SCOPE, TOKEN, _catalog_manifest, _settings, _token
from tests.test_shared_gateway_v22_lane import lane

GENERATE = "/deployments/{deployment}/images/generations"
EDIT = "/deployments/{deployment}/images/edits"
TRANSCRIBE = "/deployments/{deployment}/audio/transcriptions"
ROUTES = {
    "image_edits": ("gpt-image-2", EDIT, "images,image_edits"),
    "transcription": ("whisper", TRANSCRIBE, "transcription"),
}
# Bytes that are not valid UTF-8 and contain CRLF, so any re-encoding shows.
IMAGE = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
AUDIO = b"RIFF\xff\xfe\r\n--" + bytes(range(256))


def multipart_settings(
    route: str, *, scopes: str | None = "default", operation: bool = True,
    opt_in: bool = True, enabled: bool = True,
):
    model, path, default_scopes = ROUTES[route]
    _, option = _option(model)
    chat_manifest, chat_deployment = _catalog_manifest("gpt-5.2")
    manifest = lane()
    manifest["models"] = chat_manifest["models"]
    paths = [GENERATE] if route == "image_edits" else []
    if operation:
        paths.append(path)
    for item in paths:
        manifest["operations"].append({"method": "POST", "path": item, "stream": "forbidden"})
    if paths:
        manifest["models"][option.deploymentName.lower()] = {
            "kind": "deployment-name", "operations": paths,
            "targets": [{"deployment": option.deploymentName, "sku": option.sku}],
        }
    return _settings(
        enabled=enabled, manifest=manifest,
        deployments=option.deploymentName if opt_in else chat_deployment,
        scopes=default_scopes if scopes == "default" else scopes,
    ), option


class Recorder:
    def __init__(self, status: int = 200, body: bytes | None = None):
        self.status = status
        self.body = body
        self.requests: list[httpx.Request] = []
        self.tokens: list[str] = []

    async def token(self, scope: str) -> str:
        self.tokens.append(scope)
        return await _token(scope)

    def handle(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(
                self.status, headers={"Location": "https://existing-gateway.example.invalid/x"},
                text="Synthetic provider detail",
            )
        body = self.body if self.body is not None else json.dumps(
            {"text": "Synthetic", "data": [{"b64_json": "AA=="}]},
        ).encode()
        return httpx.Response(200, headers={"Content-Type": "application/json"}, content=body)


def _canonical(request: httpx.Request) -> tuple[str, bytes]:
    """The media type plus the body with its random boundary normalized."""
    media, _, boundary = request.headers["content-type"].partition("; boundary=")
    assert boundary
    return media, request.content.replace(boundary.encode(), b"SYNTHETIC-BOUNDARY")


async def _call(gateway: ModelGatewayClient, route: str, deployment: str):
    if route == "image_edits":
        return await gateway.edit_image(
            deployment=deployment, prompt="Synthetic", image=IMAGE,
            image_content_type="image/png", mask=IMAGE, size="1024x1024",
        )
    return await gateway.transcribe(
        deployment=deployment, audio=AUDIO, filename="synthetic.wav",
        content_type="audio/wav", language="en",
    )


async def _run(settings, route: str, recorder: Recorder, *, timeout: float | None = None):
    _, option = _option(ROUTES[route][0])
    extra = {} if timeout is None else {"timeout": timeout}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(recorder.handle), follow_redirects=True, **extra,
    ) as http:
        gateway = ModelGatewayClient(
            settings, http_client=http, shared_gateway_token_provider=recorder.token,
        )
        return await _call(gateway, route, option.deploymentName)


@pytest.mark.parametrize("route", list(ROUTES))
@pytest.mark.parametrize("scopes,operation,opt_in,enabled", [
    ("images", True, True, True),         # edit scope absent; images alone never edits
    ("default", False, True, True),       # manifest lacks the multipart operation
    ("default", True, False, True),       # deployment not opted in
    ("default", True, True, False),       # shared routing off
    ("default", True, True, True),
])
async def test_multipart_routes_are_default_off_and_preserve_the_form(
    route, scopes, operation, opt_in, enabled,
):
    settings, option = multipart_settings(
        route, scopes=scopes, operation=operation, opt_in=opt_in, enabled=enabled,
    )
    shared = scopes == "default" and operation and opt_in and enabled
    if route == "transcription" and enabled and opt_in and not operation:
        with pytest.raises(RuntimeError, match="not in the manifest"):
            await _run(settings, route, Recorder())
        return
    legacy, recorder = Recorder(), Recorder()
    legacy_result = await _run(_settings(enabled=False), route, legacy)
    result = await _run(settings, route, recorder)

    assert legacy_result == result
    assert len(legacy.requests) == len(recorder.requests) == 1
    baseline, request = legacy.requests[0], recorder.requests[0]
    assert baseline.url.host == "existing-gateway.example.invalid"
    assert recorder.tokens == ([SCOPE] if shared else [])
    # The form, its parts and their bytes are unchanged on both routes.
    assert _canonical(request) == _canonical(baseline)
    assert _canonical(request)[0] == "multipart/form-data"
    payload = IMAGE if route == "image_edits" else AUDIO
    assert payload in request.content
    if not shared:
        assert request.url == baseline.url
        assert "authorization" not in request.headers
        return
    native_path = ROUTES[route][1].replace("{deployment}", option.deploymentName)
    assert request.url.host == "gateway.test"
    assert request.url.path == "/ai4ia-prod/v1" + native_path
    assert request.url.query == baseline.url.query
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    # Only the bearer credential and httpx's own framing headers are sent.
    sent = {name.lower() for name in request.headers}
    assert sent <= {
        "authorization", "content-type", "content-length", "host", "accept",
        "accept-encoding", "connection", "user-agent",
    }, sent


@pytest.mark.parametrize("route", list(ROUTES))
async def test_multipart_routes_refuse_no_replay_before_token_or_dispatch(route):
    settings, _ = multipart_settings(route)
    recorder = Recorder()

    async def unexpected_token(scope):
        raise AssertionError("no-replay must refuse before authentication")

    recorder.token = unexpected_token  # type: ignore[method-assign]
    with no_replay_scope("synthetic-owner"), pytest.raises(QuotaError, match="no-replay"):
        await _run(settings, route, recorder)
    assert recorder.requests == []


@pytest.mark.parametrize("route", list(ROUTES))
@pytest.mark.parametrize("status,body", [(307, None), (503, None), (200, b"<html>rewrite</html>")])
async def test_multipart_routes_never_redirect_retry_or_echo_provider_detail(route, status, body):
    settings, _ = multipart_settings(route)
    recorder = Recorder(status=status, body=body)
    with pytest.raises(ModelGatewayError) as raised:
        await _run(settings, route, recorder)
    assert len(recorder.requests) == 1
    assert recorder.requests[0].url.host == "gateway.test"
    assert raised.value.shared_gateway is True
    assert "Synthetic provider detail" not in str(raised.value)
    assert "rewrite" not in str(raised.value)


@pytest.mark.parametrize("route,setting", [
    ("image_edits", "gateway_image_timeout_seconds"),
    ("transcription", "gateway_audio_timeout_seconds"),
])
async def test_multipart_routes_keep_their_operation_timeout(route, setting):
    settings, _ = multipart_settings(route)
    settings = settings.model_copy(update={setting: 42.5})
    recorder = Recorder()
    await _run(settings, route, recorder, timeout=120)
    assert recorder.requests[0].url.host == "gateway.test"
    assert recorder.requests[0].extensions["timeout"]["read"] == 42.5


def test_startup_requires_the_edit_operation_only_when_its_scope_is_selected():
    settings, _ = multipart_settings("image_edits", operation=False)
    with pytest.raises(RuntimeError, match="image-edit operation"):
        settings.validate_shared_gateway_catalog()
    settings, _ = multipart_settings("image_edits", operation=False, scopes="images")
    settings.validate_shared_gateway_catalog()
    settings, _ = multipart_settings("image_edits")
    settings.validate_shared_gateway_catalog()


def test_startup_requires_the_transcription_scope():
    settings, _ = multipart_settings("transcription", scopes="tool_loop")
    with pytest.raises(RuntimeError, match="'transcription'"):
        settings.validate_shared_gateway_catalog()
    settings, _ = multipart_settings("transcription")
    settings.validate_shared_gateway_catalog()


@pytest.mark.parametrize("scope", ["image_edits", "transcription"])
def test_multipart_scopes_refuse_when_shared_routing_is_off(scope):
    settings = _settings(enabled=True, manifest=lane(), scopes=scope).model_copy(
        update={"shared_gateway_enabled": False},
    )
    with pytest.raises(RuntimeError):
        settings.validate_shared_gateway()


@pytest.mark.parametrize("upstream_status,expected", [(200, 200), (500, 502)])
def test_transcription_router_sends_the_upload_unchanged_when_shared(
    upstream_status, expected, monkeypatch,
):
    """Real voice router + gateway: the uploaded bytes reach the shared lane
    unchanged, with the audio timeout, and failures stay sanitized."""
    from fastapi.testclient import TestClient

    from ai4ia_api.auth.base import AuthenticatedUser
    from ai4ia_api.auth.dependencies import get_current_user
    from ai4ia_api.config import Settings
    from ai4ia_api.main import create_app

    monkeypatch.setattr(
        Settings, "settings_customise_sources",
        classmethod(lambda cls, settings_cls, init_settings, **kwargs: (init_settings,)),
    )
    settings, option = multipart_settings("transcription")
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
    recorder = Recorder(status=upstream_status)

    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(recorder.handle), timeout=120)
        app.state.gateway = ModelGatewayClient(
            settings, http_client=http, shared_gateway_token_provider=recorder.token,
        )
        try:
            response = client.post(
                "/api/voice/transcriptions",
                files={"file": ("synthetic.wav", AUDIO, "audio/wav")},
                data={"model": ROUTES["transcription"][0]},
            )
        finally:
            assert client.portal is not None
            client.portal.call(http.aclose)

    assert len(recorder.requests) == 1
    request = recorder.requests[0]
    assert request.url.host == "gateway.test"
    assert request.url.path.endswith(f"/deployments/{option.deploymentName}/audio/transcriptions")
    assert "s7p-key" not in {name.lower() for name in request.headers}
    assert AUDIO in request.content
    assert request.extensions["timeout"]["read"] == 42.5
    assert response.status_code == expected, response.text[:200]
    if expected == 200:
        assert response.json()["text"] == "Synthetic"
    else:
        assert "Synthetic provider detail" not in response.text