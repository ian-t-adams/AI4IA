"""AI4IA_SPEECH_TRANSPORT: off by default, legacy unchanged, direct is bearer-only with no fallback."""
from __future__ import annotations

import json

import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

from ai4ia_api.config import SpeechTransport, speech_direct_base
from ai4ia_api.main import create_app
from ai4ia_api.photo_avatars.availability import CapabilityProbe
from ai4ia_api.photo_avatars.catalog import load_photo_avatar_catalog
from ai4ia_api.photo_avatars.provider import PhotoAvatarGateway, build_create_body
from ai4ia_api.routers.realtime import DEV_SUBPROTOCOL
from ai4ia_api.voice_provider_catalog import SPEECH_VOICE_LIVE_PROVIDER_ID, load_voice_provider_catalog
from tests.conftest import make_settings
from tests.test_apps_gateway import _apps_settings
from tests.test_realtime_api import FakeRealtimeConnector
from tests.test_thin_gateway_consumer import _settings as _strict_settings

ENDPOINT = "https://synthetic-speech.cognitiveservices.azure.com"
PROJECT = "synthetic-project"
LEGACY_KEYS = {"s7p-key", "api-key", "ocp-apim-subscription-key", "s7pttl", "x-s7p-priority"}
AVATAR_ID = "ai4ia-0123456789abcdef0123"


def _direct(**extra):
    values = dict(
        speech_transport="direct", speech_direct_endpoint=ENDPOINT, speech_direct_project=PROJECT,
        photo_avatars_enabled=True,
        model_gateway_url="https://legacy.example.invalid/openai",
        model_gateway_auth_mode="api_key", model_gateway_api_key="proxy-ingress-key",
        model_gateway_api_key_header="S7P-KEY",
    )
    values.update(extra)
    return make_settings(**values)


class Tokens:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def __call__(self) -> str:
        self.calls += 1
        if self.fail:
            raise RuntimeError("synthetic credential failure")
        return "synthetic-token"


def _recording(status: int = 200, body=None):
    seen: list[httpx.Request] = []

    def send(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body if body is not None else {})

    return seen, httpx.AsyncClient(transport=httpx.MockTransport(send))


# --------------------------------------------------------------------------- #
# Default off.
# --------------------------------------------------------------------------- #


def test_transport_defaults_off_and_refuses_enabled_speech_features():
    assert make_settings().speech_transport == SpeechTransport.off
    make_settings().validate_runtime()
    for feature in ("photo_avatars_enabled", "speech_voice_live_enabled"):
        with pytest.raises(RuntimeError, match="AI4IA_SPEECH_TRANSPORT=legacy_gateway or direct"):
            make_settings(**{feature: True}).validate_speech_transport()
    with pytest.raises(RuntimeError, match="AI4IA_SPEECH_TRANSPORT"):
        PhotoAvatarGateway(make_settings(), token_provider=Tokens())


def test_transport_reads_the_environment(monkeypatch):
    monkeypatch.setenv("AI4IA_SPEECH_TRANSPORT", "direct")
    monkeypatch.setenv("AI4IA_SPEECH_DIRECT_ENDPOINT", ENDPOINT)
    settings = make_settings()
    assert settings.speech_transport == SpeechTransport.direct
    assert settings.speech_direct_origin == ENDPOINT
    monkeypatch.setenv("AI4IA_SPEECH_TRANSPORT", "fallback")
    with pytest.raises(ValueError):
        make_settings()


# --------------------------------------------------------------------------- #
# Legacy gateway: exactly the existing proxy route and credential.
# --------------------------------------------------------------------------- #


async def test_legacy_gateway_keeps_the_proxy_route_and_key():
    settings = _direct(speech_transport="legacy_gateway")
    seen, client = _recording(body=["CustomAvatar"])
    async with client:
        gateway = PhotoAvatarGateway(settings, http_client=client, token_provider=Tokens())
        assert await gateway.features() == frozenset({"CustomAvatar"})
    assert str(seen[0].url) == "https://legacy.example.invalid/ai4ia-photo-avatars-v1/features"
    assert seen[0].headers["S7P-KEY"] == "proxy-ingress-key"
    assert "authorization" not in seen[0].headers


# --------------------------------------------------------------------------- #
# Direct: exact provider URLs, managed identity bearer, never a key.
# --------------------------------------------------------------------------- #


def _assert_direct(request: httpx.Request, path: str) -> None:
    version = load_photo_avatar_catalog().apiVersion
    assert request.url.scheme == "https" and request.url.host == "synthetic-speech.cognitiveservices.azure.com"
    assert request.url.raw_path.decode() == f"{path}?api-version={version}"
    assert request.headers["Authorization"] == "Bearer synthetic-token"
    assert LEGACY_KEYS.isdisjoint(name.lower() for name in request.headers)
    assert "proxy-ingress-key" not in request.headers.values()


async def test_direct_photo_avatar_rest_uses_bearer_and_provider_paths():
    project = f"/CustomAvatar/projects/{PROJECT}_PhotoAvatar"
    tokens = Tokens()
    seen, client = _recording(body={"state": "Succeeded"})
    async with client:
        gateway = PhotoAvatarGateway(_direct(), http_client=client, token_provider=tokens)
        await gateway.features()
        assert await gateway.get_project() == "present"
        assert await gateway.create_project() is True
        body = build_create_body("A synthetic portrait.", {"gender": None})
        outcome = await gateway.create_avatar(AVATAR_ID, body)
        assert outcome.kind == "accepted"
        assert (await gateway.get_avatar(AVATAR_ID)).kind == "found"
        assert await gateway.delete_avatar(AVATAR_ID) == "deleted"
    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/customavatar/features/"),
        ("GET", project),
        ("PUT", project),
        ("PUT", f"{project}/photoavatars/{AVATAR_ID}"),
        ("GET", f"{project}/photoavatars/{AVATAR_ID}"),
        ("DELETE", f"{project}/photoavatars/{AVATAR_ID}"),
    ]
    _assert_direct(seen[0], "/customavatar/features/")
    for request in seen[1:3]:
        _assert_direct(request, project)
    for request in seen[3:]:
        _assert_direct(request, f"{project}/photoavatars/{AVATAR_ID}")
    assert json.loads(seen[2].content) == {"kind": "PhotoAvatar", "foundryProjectName": PROJECT}
    assert json.loads(seen[3].content) == body
    assert tokens.calls == len(seen)


async def test_direct_refuses_a_create_body_the_retired_policy_refused():
    seen, client = _recording()
    async with client:
        gateway = PhotoAvatarGateway(_direct(), http_client=client, token_provider=Tokens())
        for body in (
            {"properties": {"prompt": "x"}, "description": "extra"},
            {"properties": {"prompt": "x", "gender": "not-a-catalog-value"}},
            {"properties": {"prompt": "x", "photo": "upload"}},
            {"properties": {"prompt": " "}},
        ):
            assert (await gateway.create_avatar(AVATAR_ID, body)).kind == "rejected"
        # Control: the identical gateway sends a valid body.
        valid = build_create_body("x", {})
        assert (await gateway.create_avatar(AVATAR_ID, valid)).kind == "accepted"
    assert len(seen) == 1


async def test_direct_capability_probe_stays_fail_closed_on_custom_avatar():
    for features, state in ((["CustomAvatar"], "entitled"), (["OtherFeature"], "not_entitled")):
        _, client = _recording(body=features)
        async with client:
            gateway = PhotoAvatarGateway(_direct(), http_client=client, token_provider=Tokens())
            assert await CapabilityProbe(gateway, "CustomAvatar").status() == state
    _, client = _recording(status=503)
    async with client:
        gateway = PhotoAvatarGateway(_direct(), http_client=client, token_provider=Tokens(fail=True))
        assert await CapabilityProbe(gateway, "CustomAvatar").status() == "unknown"


# --------------------------------------------------------------------------- #
# No fallback: a failed direct call never reaches the legacy route.
# --------------------------------------------------------------------------- #


async def test_direct_failure_never_falls_back_to_the_legacy_route():
    tokens = Tokens(fail=True)
    seen, client = _recording()
    async with client:
        gateway = PhotoAvatarGateway(_direct(), http_client=client, token_provider=tokens)
        assert await gateway.features() is None
        assert await gateway.get_project() == "unknown"
        assert await gateway.create_project() is False
        # Token failure precedes admission and egress: nothing was sent.
        assert (await gateway.create_avatar(AVATAR_ID, build_create_body("x", {}))).kind == "not_sent"
        assert (await gateway.get_avatar(AVATAR_ID)).kind == "unknown"
        assert await gateway.delete_avatar(AVATAR_ID) == "failed"
    assert seen == [] and tokens.calls == 6

    seen, client = _recording(status=503)
    async with client:
        gateway = PhotoAvatarGateway(_direct(), http_client=client, token_provider=Tokens())
        assert await gateway.features() is None
        assert (await gateway.create_avatar(AVATAR_ID, build_create_body("x", {}))).kind == "unknown"
    assert seen and {request.url.host for request in seen} == {"synthetic-speech.cognitiveservices.azure.com"}


# --------------------------------------------------------------------------- #
# Endpoint and credential validation.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("endpoint", [
    "https://synthetic.cognitiveservices.azure.com",
    "https://synthetic.cognitiveservices.azure.com/",
    "https://Synthetic-1.services.ai.azure.com",
])
def test_direct_endpoint_accepts_an_azure_ai_services_origin(endpoint):
    assert speech_direct_base(endpoint) == endpoint.rstrip("/").lower()


@pytest.mark.parametrize("endpoint", [
    "",
    "http://synthetic.cognitiveservices.azure.com",
    "wss://synthetic.cognitiveservices.azure.com",
    "https://cognitiveservices.azure.com",
    "https://synthetic.openai.azure.com",
    "https://synthetic.azure-api.net",
    "https://synthetic.cognitiveservices.azure.com.example.invalid",
    "https://a.b.cognitiveservices.azure.com",
    "https://synthetic.cognitiveservices.azure.com/voice-live",
    "https://synthetic.cognitiveservices.azure.com?x=1",
    "https://synthetic.cognitiveservices.azure.com/?",
    "https://synthetic.cognitiveservices.azure.com#frag",
    "https://user@synthetic.cognitiveservices.azure.com",
    "https://user:pw@synthetic.cognitiveservices.azure.com",
    "https://synthetic.cognitiveservices.azure.com:8443",
    "https://synthetic.cognitiveservices.azure.com:443",
])
def test_direct_endpoint_refuses_anything_else(endpoint):
    with pytest.raises(RuntimeError, match="AI4IA_SPEECH_DIRECT_ENDPOINT"):
        speech_direct_base(endpoint)
    with pytest.raises(RuntimeError, match="AI4IA_SPEECH_DIRECT_ENDPOINT"):
        _direct(speech_direct_endpoint=endpoint).validate_speech_transport()


def test_direct_refuses_a_speech_key_and_requires_the_avatar_project():
    _direct().validate_speech_transport()
    with pytest.raises(RuntimeError, match="unset AI4IA_SPEECH_VOICE_LIVE_GATEWAY_API_KEY"):
        _direct(speech_voice_live_gateway_api_key="synthetic-key").validate_speech_transport()
    for project in ("", "bad/project", "../x", "x" * 64):
        with pytest.raises(RuntimeError, match="AI4IA_SPEECH_DIRECT_PROJECT"):
            _direct(speech_direct_project=project).validate_speech_transport()
    # Voice Live alone needs no avatar project.
    _direct(photo_avatars_enabled=False, speech_voice_live_enabled=True, speech_direct_project="").validate_speech_transport()


# --------------------------------------------------------------------------- #
# Strict shared-gateway matrix.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("transport", ["off", "legacy_gateway", "direct"])
@pytest.mark.parametrize("feature", ["photo_avatars_enabled", "speech_voice_live_enabled"])
def test_strict_admits_speech_features_only_on_the_direct_transport(transport, feature):
    settings = _strict_settings(
        shared_gateway_strict=True, speech_transport=transport, speech_direct_endpoint=ENDPOINT,
        **{feature: True},
    )
    if transport == "direct":
        settings.validate_shared_gateway()
    else:
        with pytest.raises(RuntimeError, match="STRICT disables legacy model routes"):
            settings.validate_shared_gateway()


@pytest.mark.parametrize("feature", [
    "realtime_enabled", "realtime_ga_enabled", "claude_enabled", "claude_external_enabled",
    "claude_gateway_enabled", "document_compute_enabled", "inline_document_compute_enabled",
])
def test_strict_direct_speech_keeps_other_legacy_features_refused(feature):
    settings = _strict_settings(
        shared_gateway_strict=True, speech_transport="direct", speech_direct_endpoint=ENDPOINT,
        speech_voice_live_enabled=True, **{feature: True},
    )
    with pytest.raises(RuntimeError, match="STRICT disables legacy model routes"):
        settings.validate_shared_gateway()


@pytest.mark.parametrize("transport", ["off", "legacy_gateway", "direct"])
def test_apps_lane_keeps_speech_features_only_for_direct(tmp_path, transport):
    settings = _apps_settings(
        tmp_path, speech_transport=transport, speech_direct_endpoint=ENDPOINT,
        speech_direct_project=PROJECT, photo_avatars_enabled=True, speech_voice_live_enabled=True,
        voice_provider_allowlist="speech_voice_live", voice_default_provider="speech_voice_live",
    )
    kept = transport == "direct"
    assert (settings.photo_avatars_enabled, settings.speech_voice_live_enabled) == (kept, kept)
    assert settings.realtime_enabled is False and settings.realtime_ga_enabled is False
    assert settings.voice_provider_allowlist == ("speech_voice_live" if kept else "azure_openai")
    settings.validate_shared_gateway()


# --------------------------------------------------------------------------- #
# Direct Voice Live relay.
# --------------------------------------------------------------------------- #


class FakeDirect:
    def __init__(self, tokens: Tokens) -> None:
        self.token_provider = tokens

    async def close(self) -> None:
        return None


def _voice_client(tokens: Tokens, **extra):
    from fastapi.testclient import TestClient

    settings = _direct(
        photo_avatars_enabled=False, speech_voice_live_enabled=True,
        voice_provider_allowlist="speech_voice_live", voice_default_provider="speech_voice_live",
        # A retained legacy Speech URL is ignored on the direct transport.
        speech_voice_live_base_url="https://legacy.example.invalid/speech/voice-live",
        **extra,
    )
    client = TestClient(create_app(settings))
    client.__enter__()
    client.app.state.speech_direct = FakeDirect(tokens)
    client.app.state.realtime_connector = FakeRealtimeConnector(fail=True)
    return client


def _open(client) -> None:
    with client.websocket_connect(
        f"/api/voice/live?provider={SPEECH_VOICE_LIVE_PROVIDER_ID}",
        subprotocols=[DEV_SUBPROTOCOL, "u"], headers={"origin": "http://localhost:3000"},
    ) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()


def test_direct_voice_live_connects_to_the_endpoint_with_a_bearer_only():
    tokens = Tokens()
    client = _voice_client(tokens)
    try:
        assert client.app.state.settings.realtime_enabled is False
        _open(client)
        connects = client.app.state.realtime_connector.connects
    finally:
        client.__exit__(None, None, None)
    speech = load_voice_provider_catalog().get(SPEECH_VOICE_LIVE_PROVIDER_ID)
    model = speech.get_managed_model(speech.defaultManagedModelId)
    assert [c["url"] for c in connects] == [
        "wss://synthetic-speech.cognitiveservices.azure.com/voice-live/realtime"
        f"?api-version={model.apiVersion}&model={model.id}"
    ]
    headers = connects[0]["headers"]
    assert headers["Authorization"] == "Bearer synthetic-token"
    assert LEGACY_KEYS.isdisjoint(name.lower() for name in headers)
    assert tokens.calls == 1


def test_direct_voice_live_token_failure_never_connects_or_falls_back():
    tokens = Tokens(fail=True)
    client = _voice_client(tokens)
    try:
        _open(client)
        assert client.app.state.realtime_connector.connects == []
    finally:
        client.__exit__(None, None, None)
    assert tokens.calls == 1


def test_direct_voice_live_does_not_admit_azure_openai_realtime():
    tokens = Tokens()
    client = _voice_client(tokens)
    try:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(
                "/api/voice/live?provider=azure_openai",
                subprotocols=[DEV_SUBPROTOCOL, "u"], headers={"origin": "http://localhost:3000"},
            ) as ws:
                ws.receive_text()
        assert client.app.state.realtime_connector.connects == []
    finally:
        client.__exit__(None, None, None)
    assert tokens.calls == 0


def test_direct_voice_live_without_realtime_needs_a_speech_only_allowlist():
    with pytest.raises(RuntimeError, match="AI4IA_VOICE_PROVIDER_ALLOWLIST=speech_voice_live"):
        _direct(
            photo_avatars_enabled=False, speech_voice_live_enabled=True,
            voice_provider_allowlist="azure_openai,speech_voice_live",
        ).validate_runtime()
