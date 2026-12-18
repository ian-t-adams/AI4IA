import json

import httpx
import pytest
from aiohttp import ClientConnectionError, web
from aiohttp.test_utils import TestServer

from ai4ia_api.config import SpeechTransport
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.gateway.priority import PRIORITY_HEADER, set_request_priority
from ai4ia_api.photo_avatars.availability import CapabilityProbe
from ai4ia_api.photo_avatars.provider import PhotoAvatarGateway, build_create_body
from ai4ia_api.routers.realtime import AiohttpRealtimeConnector
from tests.conftest import make_settings
from tests.test_thin_gateway_consumer import AUDIENCE, _manifest, _settings as thin_settings

APPS_BASE = "https://synthetic-apps.example.invalid/ai4ia/v1"
AVATAR_ID = "ai4ia-" + "a" * 20


def apps_settings(tmp_path, **overrides):
    manifest = _manifest(
        baseUrl=APPS_BASE, models={"gpt-5.4": "synthetic-chat"},
        modelOperations={"gpt-5.4": ["/chat/completions"]},
    )
    config = tmp_path / "synthetic-apps.json"
    config.write_text(json.dumps(manifest), encoding="utf-8")
    return thin_settings(
        **{
            "apps_gateway_enabled": True, "apps_gateway_config_path": str(config),
            "speech_transport": "apps_gateway",
            **overrides,
        },
    )


def test_speech_is_off_unless_transport_is_selected():
    settings = make_settings()
    settings.validate_runtime()
    assert settings.speech_transport == SpeechTransport.off
    with pytest.raises(RuntimeError, match="require an enabled"):
        make_settings(photo_avatars_enabled=True).validate_runtime()
    with pytest.raises(RuntimeError, match="transport is disabled"):
        PhotoAvatarGateway(settings)
    with pytest.raises(RuntimeError, match="requires the existing apps gateway lane"):
        make_settings(speech_transport="apps_gateway").validate_runtime()


@pytest.mark.parametrize("model", ["", "not-a-catalog-model", "gpt-4.1"])
def test_apps_voice_startup_model_and_strict_matrix(tmp_path, model):
    settings = apps_settings(
        tmp_path, speech_voice_live_enabled=True, speech_apps_model=model,
        voice_provider_allowlist="speech_voice_live", voice_default_provider="speech_voice_live",
        realtime_allowed_origins="https://web.example.invalid",
    )
    if model != "gpt-4.1":
        with pytest.raises(RuntimeError, match="AI4IA_SPEECH_APPS_MODEL"):
            settings.validate_runtime()
        return
    assert settings.shared_gateway_strict
    assert settings.speech_voice_live_enabled
    settings.validate_runtime()
    for flag in (
        "realtime_enabled", "realtime_ga_enabled", "claude_enabled", "claude_external_enabled",
        "claude_gateway_enabled", "document_compute_enabled", "inline_document_compute_enabled",
    ):
        with pytest.raises(RuntimeError, match="STRICT disables legacy model routes"):
            settings.model_copy(update={flag: True}).validate_runtime()


@pytest.mark.parametrize("transport", [SpeechTransport.off, SpeechTransport.legacy_gateway])
@pytest.mark.parametrize("feature", ["photo_avatars_enabled", "speech_voice_live_enabled"])
def test_strict_refuses_legacy_speech_transport(transport, feature):
    with pytest.raises(RuntimeError, match="STRICT disables legacy model routes"):
        thin_settings(shared_gateway_strict=True, speech_transport=transport, **{feature: True}).validate_runtime()


@pytest.mark.parametrize("apps", [True, False])
@pytest.mark.parametrize("failure", ["redirect", "disconnect"])
async def test_real_websocket_connector_allows_one_apps_attempt(apps, failure):
    reached = []

    async def initial(request):
        reached.append("initial")
        if failure == "redirect":
            raise web.HTTPTemporaryRedirect("/target")
        if reached == ["initial"]:
            request.transport.abort()
            return web.Response()
        return await target(request)

    async def target(request):
        reached.append("target")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.close()
        return ws

    app = web.Application()
    app.router.add_get("/initial", initial)
    app.router.add_get("/target", target)
    async with TestServer(app) as server:
        connector = AiohttpRealtimeConnector(single_attempt=apps)
        connect = connector.connect(
            url=str(server.make_url("/initial")), headers={"Authorization": "Bearer synthetic-token"}, timeout=2,
        )
        if apps:
            message = "cannot redirect" if failure == "redirect" else "cannot retry"
            with pytest.raises(ClientConnectionError, match=message):
                async with connect:
                    pytest.fail("A redirected apps handshake must not connect.")
        else:
            async with connect:
                pass
        expected_legacy = ["initial", "target"] if failure == "redirect" else ["initial", "initial", "target"]
        assert reached == (["initial"] if apps else expected_legacy)


@pytest.mark.parametrize("failure", [None, "missing-project", "redirect", "provider", "credential"])
async def test_apps_avatar_scoped_routes_and_one_attempt(tmp_path, failure):
    tokens = []
    requests = []

    async def token(scope):
        tokens.append(scope)
        if failure == "credential":
            raise ModelGatewayError(503, "Mock token refusal")
        return "synthetic-token"

    def handle(request):
        requests.append(request)
        if failure == "redirect":
            return httpx.Response(307, headers={"Location": "https://elsewhere.example.invalid"})
        if failure == "provider":
            return httpx.Response(503)
        if request.url.path.endswith("/features"):
            return httpx.Response(200, json=["CustomAvatar"])
        if failure == "missing-project":
            return httpx.Response(404, json={"error": {"code": "NotFound"}})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={"state": "Succeeded"})

    settings = apps_settings(tmp_path, photo_avatars_enabled=True, speech_voice_live_gateway_api_key="not-used")
    assert settings.photo_avatars_enabled
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=True) as client:
        gateway = ModelGatewayClient(settings, client, shared_gateway_token_provider=token)
        avatars = PhotoAvatarGateway(settings, http_client=client, apps_token_provider=gateway.apps_speech_token_provider())
        probe = CapabilityProbe(avatars, "CustomAvatar")
        set_request_priority(7)
        try:
            with pytest.raises(RuntimeError, match="never creates or replaces"):
                await avatars.create_project()
            with pytest.raises(ValueError, match="Not an AI4IA-issued"):
                await avatars.get_avatar(AVATAR_ID + "?model=alternate")
            body = build_create_body("A synthetic description", {"gender": "Female"})
            if failure is None:
                assert await probe.status() == "entitled"
                assert (await avatars.create_avatar(AVATAR_ID, body)).kind == "accepted"
                assert (await avatars.get_avatar(AVATAR_ID)).kind == "found"
                assert await avatars.delete_avatar(AVATAR_ID) == "deleted"
                invalid = {"properties": {"prompt": "Synthetic", "photoUrl": "https://example.invalid"}}
                assert (await avatars.create_avatar(AVATAR_ID, invalid)).kind == "rejected"
                assert [(req.method, str(req.url)) for req in requests] == [
                    ("GET", f"{APPS_BASE}/photo-avatars/features"),
                    ("GET", f"{APPS_BASE}/photo-avatars/project"),
                    ("PUT", f"{APPS_BASE}/photo-avatars/{AVATAR_ID}"),
                    ("GET", f"{APPS_BASE}/photo-avatars/{AVATAR_ID}"),
                    ("DELETE", f"{APPS_BASE}/photo-avatars/{AVATAR_ID}"),
                ]
                assert json.loads(requests[2].content) == body
            else:
                assert await probe.status() == "unknown"
                count = {"missing-project": 2, "credential": 0}.get(failure, 1)
                assert [req.method for req in requests] == ["GET"] * count
            assert tokens == [f"{AUDIENCE}/.default"] * (len(requests) if failure != "credential" else 1)
            for request in requests:
                assert request.url.host == "synthetic-apps.example.invalid"
                assert not request.url.query
                assert request.headers["Authorization"] == "Bearer synthetic-token"
                assert "not-used" not in request.headers.values()
                assert "S7PTTL" not in request.headers
                assert PRIORITY_HEADER not in request.headers
        finally:
            set_request_priority(None)
            await avatars.close()
            await gateway.close()
