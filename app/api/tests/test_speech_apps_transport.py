import json
from types import SimpleNamespace

import httpx
import pytest
from aiohttp import ClientConnectionError, web
from aiohttp.test_utils import TestServer

from ai4ia_api.config import SpeechTransport, speech_apps_realtime_base
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.gateway.priority import PRIORITY_HEADER, set_request_priority
from ai4ia_api.photo_avatars.availability import CapabilityProbe
from ai4ia_api.photo_avatars.provider import PhotoAvatarGateway, build_create_body
from ai4ia_api.routers.realtime import AiohttpRealtimeConnector, _resolve_live_voice_provider
from tests.conftest import make_settings
from tests.test_thin_gateway_consumer import AUDIENCE, _manifest, _settings as thin_settings

APPS_BASE = "https://synthetic-apps.example.invalid/ai4ia/v1"
AVATAR_ID = "ai4ia-" + "a" * 20


def avatar_policy(*allowed):
    return json.dumps({"version": 1, "domains": {"avatars": {
        "default": {"allow": []},
        "mappings": [{"claim": "roles", "value": "avatar-tester", "allow": list(allowed)}],
    }}})


def avatar_settings(tmp_path, **overrides):
    from tests.test_video_policy import TENANT

    return apps_settings(tmp_path, **{
        "photo_avatars_enabled": True, "entra_tenant_id": TENANT, "session_store": "cosmos",
        "cosmos_endpoint": "https://synthetic.documents.azure.com:443/",
        "photo_avatar_blob_account_url": "https://synthetic.blob.core.windows.net",
        "group_policy_enabled": True, "group_policy_json": avatar_policy("use"),
        **overrides,
    })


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


@pytest.mark.parametrize("change", [
    {"group_policy_enabled": False}, {"group_policy_json": '{"version":1}'},
    {"group_policy_json": '{"domains":{"avatars":{"default":{"allow":["use"]}}}}'},
    {"group_policy_json": avatar_policy("create")},
    {"group_policy_json": avatar_policy("use").replace("avatar-tester", "*")},
    {"apps_avatar_text_create_enabled": True},
    {"apps_avatar_live_max_seconds": 0}, {"apps_avatar_live_max_seconds": 3601},
])
def test_managed_avatars_require_explicit_policy_and_bounded_live_time(tmp_path, change):
    avatar_settings(tmp_path).validate_runtime()
    with pytest.raises(RuntimeError, match="Apps avatar"):
        avatar_settings(tmp_path, **change).validate_runtime()


@pytest.mark.parametrize("key", ["apps_avatar_text_create_enabled", "apps_avatar_delete_enabled"])
def test_explicit_writes_cannot_be_configured_without_apps_avatars(tmp_path, key):
    with pytest.raises(RuntimeError, match="Apps avatar"):
        apps_settings(tmp_path, **{key: True}).validate_runtime()
    avatar_settings(tmp_path, group_policy_json=avatar_policy("use", "create"), **{key: True}).validate_runtime()


def test_the_admins_selector_needs_existing_admin_subjects(tmp_path):
    admins = avatar_policy("use", "create").replace(
        '"claim": "roles", "value": "avatar-tester"', '"claim": "admins", "value": "AI4IA_ADMIN_SUBJECTS"',
    )
    assert '"admins"' in admins
    configured = {"group_policy_json": admins, "apps_avatar_text_create_enabled": True}
    avatar_settings(tmp_path, admin_subjects="synthetic-admin", **configured).validate_runtime()
    with pytest.raises(RuntimeError, match="admins selector requires"):
        avatar_settings(tmp_path, admin_subjects="", **configured).validate_runtime()


VOICE_ORIGIN = "wss://synthetic-voice.azure-api.net"


def _voice_settings(tmp_path, **overrides):
    return apps_settings(
        tmp_path, **{
            "speech_voice_live_enabled": True, "speech_apps_model": "gpt-realtime",
            "speech_apps_realtime_origin": VOICE_ORIGIN,
            "voice_provider_allowlist": "speech_voice_live", "voice_default_provider": "speech_voice_live",
            "realtime_allowed_origins": "https://web.example.invalid",
            **overrides,
        },
    )


@pytest.mark.parametrize("origin", [
    "",
    "https://synthetic-voice.example.invalid",
    "ws://synthetic-voice.example.invalid",
    "wss://",
    "wss://synthetic-voice.example.invalid/ai4ia-realtime",
    "wss://synthetic-voice.example.invalid/?",
    "wss://synthetic-voice.example.invalid?api-version=2026-04-10",
    "wss://synthetic-voice.example.invalid#fragment",
    "wss://user@synthetic-voice.example.invalid",
    "wss://user:secret@synthetic-voice.example.invalid",
    "wss://synthetic-voice.example.invalid:8443",
    " wss://synthetic-voice.example.invalid",
    "wss://untrusted.example.invalid",
    "wss://speech.services.ai.azure.com",
    "wss://synthetic-voice.azure-api.net.evil.invalid",
    "wss://synthetic-voice.azure-api.net:443/path",
    "wss://synthetic-voice.azure-api.net?model=other",
])
def test_apps_voice_startup_refuses_a_missing_or_invalid_realtime_origin(tmp_path, origin):
    with pytest.raises(RuntimeError, match="AI4IA_SPEECH_APPS_REALTIME_ORIGIN"):
        _voice_settings(tmp_path, speech_apps_realtime_origin=origin).validate_runtime()


@pytest.mark.parametrize("origin", [VOICE_ORIGIN, VOICE_ORIGIN + "/", VOICE_ORIGIN + ":443"])
def test_apps_voice_realtime_origin_is_independent_of_the_apps_host(tmp_path, origin):
    settings = _voice_settings(tmp_path, speech_apps_realtime_origin=origin)
    settings.validate_runtime()
    assert speech_apps_realtime_base(origin) == VOICE_ORIGIN
    # Control: the apps REST base is a different host and is never consulted.
    assert settings.apps_speech_base == APPS_BASE
    resolution = _resolve_live_voice_provider(
        SimpleNamespace(), settings, "speech_voice_live", model=None, region=None,
    )
    assert resolution.apps_speech_url == (
        f"{VOICE_ORIGIN}/ai4ia-realtime/voice-live/realtime?api-version=2026-04-10&model=gpt-realtime"
    )
    assert "synthetic-apps.example.invalid" not in resolution.apps_speech_url
    # Photo avatars alone do not need the realtime origin.
    apps_settings(tmp_path, photo_avatars_enabled=True).validate_speech_transport()


@pytest.mark.parametrize("model", ["", "not-a-catalog-model", "gpt-realtime"])
def test_apps_voice_startup_model_and_strict_matrix(tmp_path, model):
    settings = _voice_settings(tmp_path, speech_apps_model=model)
    if model != "gpt-realtime":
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


@pytest.mark.parametrize("model", ["gpt-realtime-mini", "gpt-realtime-1.5", "gpt-realtime-2.1"])
def test_apps_avatar_voice_accepts_only_the_issued_model(tmp_path, model):
    # Control: other catalog models stay valid for ordinary apps Voice Live.
    _voice_settings(tmp_path, speech_apps_model=model).validate_runtime()
    voice = {
        "speech_voice_live_enabled": True, "speech_apps_realtime_origin": VOICE_ORIGIN,
        "voice_provider_allowlist": "speech_voice_live", "voice_default_provider": "speech_voice_live",
        "realtime_allowed_origins": "https://web.example.invalid", "apps_speech_avatar_only": True,
    }
    avatar_settings(tmp_path, speech_apps_model="gpt-realtime", **voice).validate_runtime()
    with pytest.raises(RuntimeError, match="AI4IA_SPEECH_APPS_MODEL=gpt-realtime"):
        avatar_settings(tmp_path, speech_apps_model=model, **voice).validate_runtime()


async def test_apps_speech_and_video_can_share_a_policy_without_disabling_frame_checks():
    from ai4ia_api.policy.context import bind_authenticated, clear_policy_context
    from ai4ia_api.policy.dispatch import authorize_dispatch
    from ai4ia_api.policy.models import PolicyError
    from ai4ia_api.routers.realtime import _check_voice_frame_policy
    from tests.test_video_policy import ALL_IDS, TENANT, governed, policy_for

    config = policy_for(*ALL_IDS)
    config["domains"]["models"]["default"]["allow"].append("realtime")
    env = governed(config, speech_transport="apps_gateway", speech_voice_live_enabled=True,
                   speech_apps_realtime_origin=VOICE_ORIGIN, speech_apps_model="gpt-realtime",
                   voice_provider_allowlist="speech_voice_live", voice_default_provider="speech_voice_live",
                   realtime_allowed_origins="https://web.example.invalid")
    state = env.app.state
    try:
        assert env.get("/capability").json()["submitAvailable"]
        assert TENANT in state.settings.allowed_tenants
        resolution = _resolve_live_voice_provider(state, state.settings, "speech_voice_live", model=None, region=None)
        bind_authenticated(state.policy, env.user)

        async def open_voice(model):
            await authorize_dispatch(
                "realtime", deployment=None, required=True, expected_owner=env.user.internal_user_id,
                payload={"operation": "session_open", "speechModel": model}, final=True,
            )

        await open_voice(resolution.model_id)
        await _check_voice_frame_policy(resolution, state.policy, avatar=True)
        with pytest.raises(PolicyError):
            await open_voice("other")
        config["domains"]["models"]["default"]["allow"] = ["video"]
        state.settings.group_policy_json = json.dumps(config)
        with pytest.raises(PolicyError):
            await open_voice(resolution.model_id)
        with pytest.raises(PolicyError):
            await _check_voice_frame_policy(resolution, state.policy, avatar=False)
    finally:
        clear_policy_context()
        env.close()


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
    from ai4ia_api.policy.context import bind_authenticated, clear_policy_context
    from ai4ia_api.policy.models import PolicyError
    from tests.test_photo_avatar_live import Rig
    from tests.test_video_policy import pilot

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
        if request.url.path.endswith("/project"):
            return httpx.Response(200, json={"kind": "PhotoAvatar"})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={"state": "Succeeded"})

    settings = avatar_settings(
        tmp_path, speech_voice_live_gateway_api_key="not-used", group_policy_json=avatar_policy("use", "create"),
        apps_avatar_text_create_enabled=True, apps_avatar_delete_enabled=True,
    )
    rig = Rig()
    rig.policy.settings = settings
    user = pilot(roles=["avatar-tester"])
    owner = user.internal_user_id
    bind_authenticated(rig.policy, user)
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
                assert (await avatars.create_avatar(AVATAR_ID, body, owner=owner)).kind == "accepted"
                assert (await avatars.get_avatar(AVATAR_ID, owner=owner)).kind == "found"
                assert await avatars.delete_avatar(AVATAR_ID, owner=owner) == "deleted"
                invalid = {"properties": {"prompt": "Synthetic", "photoUrl": "https://example.invalid"}}
                assert (await avatars.create_avatar(AVATAR_ID, invalid, owner=owner)).kind == "rejected"
                with pytest.raises(PolicyError):
                    await avatars.create_avatar(AVATAR_ID, body, owner="another-owner")
                settings.apps_avatar_text_create_enabled = settings.apps_avatar_delete_enabled = False
                assert (await avatars.create_avatar(AVATAR_ID, body, owner=owner)).kind == "not_sent"
                assert await avatars.delete_avatar(AVATAR_ID, owner=owner) == "rejected"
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
            clear_policy_context()
            await rig.service.close()
            set_request_priority(None)
            await avatars.close()
            await gateway.close()


@pytest.mark.parametrize("case", [
    "ok", "not-entitled", "bad-features", "wrong-project", "missing-project", "oversize",
    "redirect", "auth-failure", "timeout", "off", "override", "bad-arguments",
])
def test_signed_eligibility_uses_only_fixed_gets_without_enabling_speech(case, capsys, monkeypatch):
    from ai4ia_api.photo_avatars import verify_gateway
    from tests.test_video_gateway_proof import BASE, REQUEST_ID, _apps_settings

    settings = _apps_settings(apps_media_attribution_features="video-create")
    if case == "off":
        settings = make_settings()
    if case == "override":
        settings.apps_gateway_config_path = "untrusted"
    assert not settings.photo_avatars_enabled and not settings.speech_voice_live_enabled
    calls = []

    async def token(_self, manifest):
        if case == "auth-failure":
            raise ModelGatewayError(503, "private-error")
        return "private-token"

    def handle(request):
        calls.append(request)
        if case == "timeout":
            raise httpx.ReadTimeout("private-error")
        if case == "redirect":
            return httpx.Response(302, headers={"Location": "https://private.invalid"})
        headers = {"x-gw-request-id": REQUEST_ID, "set-cookie": "hidden=private-text"}
        if request.url.path.endswith("/features"):
            body = {"bad-features": {"CustomAvatar": True}, "not-entitled": ["Other"],
                    "oversize": ["CustomAvatar", "x" * 100000]}.get(case, ["CustomAvatar"])
            return httpx.Response(200, headers=headers, json=body)
        if case == "missing-project":
            return httpx.Response(404, headers=headers, json={"error": {"code": "NotFound"}})
        return httpx.Response(200, headers=headers, json={
            "kind": "Other" if case == "wrong-project" else "PhotoAvatar", "name": "private-text",
        })

    monkeypatch.setattr(ModelGatewayClient, "_shared_token", token)
    args = ["--confirm"] if case != "bad-arguments" else ["--confirm", "--base", "private-text"]
    rc = verify_gateway.main(args, settings_factory=lambda: settings, transport=httpx.MockTransport(handle))
    out, err = capsys.readouterr()
    assert not err and (rc == 0) == (case == "ok")
    assert not any(value in out for value in ("private-", "CustomAvatar", "PhotoAvatar", "https://"))
    count = 2 if case in {"ok", "wrong-project", "missing-project"} else (
        0 if case in {"auth-failure", "off", "override", "bad-arguments"} else 1
    )
    assert [str(r.url) for r in calls] == [f"{BASE}/photo-avatars/{op}" for op in ("features", "project")][:count]
    for request in calls:
        assert request.method == "GET" and not request.content
        assert request.headers["Authorization"] == "Bearer private-token"
        assert not any(k.startswith("x-gw-") or k in {"cookie", "idempotency-key", "traceparent"} for k in request.headers)
    assert not settings.photo_avatars_enabled and not settings.speech_voice_live_enabled
    if case == "ok":
        result = json.loads(out)
        assert result["result"] == "eligible"
        assert [row["gatewayRequestId"] for row in result["checks"]] == [REQUEST_ID, REQUEST_ID]


@pytest.mark.parametrize("tagged", [False, True])
def test_owner_avatar_tags_follow_the_record_not_the_provider_or_inbound_headers(tmp_path, tagged, caplog):
    import hashlib
    import logging

    from tests.test_photo_avatar_api import BODY, Harness
    from tests.test_video_gateway_proof import REQUEST_ID
    from tests.test_video_policy import pilot

    owner = pilot(roles=["avatar-tester"])
    settings = avatar_settings(
        tmp_path, apps_avatar_text_create_enabled=True, apps_avatar_delete_enabled=True,
        group_policy_json=avatar_policy("use", "create"),
        apps_media_attribution_features="avatar-create,avatar-read,avatar-delete" if tagged else "",
    )
    settings.validate_runtime()
    requests = []

    class Auth:
        async def authenticate(self, credentials):
            return owner

    async def token():
        return "synthetic-token"

    def handle(request):
        requests.append(request)
        if request.url.path.endswith("/features"):
            return httpx.Response(200, json=["CustomAvatar"])
        if request.url.path.endswith("/project"):
            return httpx.Response(200, json={"kind": "PhotoAvatar"})
        return httpx.Response(200, json={"state": "Running"}, headers={"x-gw-request-id": REQUEST_ID})

    harness = Harness()
    client = harness.client
    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    logging.getLogger().addHandler(caplog.handler)
    try:
        harness.app.state.auth_provider = Auth()
        harness.app.state.policy.settings = settings
        harness.app.state.settings = settings
        service = harness.service
        service._settings = settings
        service._gateway = PhotoAvatarGateway(settings, http_client=http, apps_token_provider=token)
        service._capability = CapabilityProbe(service._gateway, "CustomAvatar")
        caplog.set_level(logging.INFO)
        spoof = {"x-gw-end-user": "attacker", "x-gw-feature": "other", "x-gw-session": "av." + "1" * 32}
        reply = client.post("/api/photo-avatars", json=BODY, headers=spoof)
        assert reply.status_code == 202
        record = reply.json()["id"]
        service._clock.advance(6)
        assert client.get(f"/api/photo-avatars/{record}", headers=spoof).status_code == 200
        assert client.delete(f"/api/photo-avatars/{record}", headers=spoof).status_code == 204
        checks = [r for r in requests if r.url.path.endswith(("/features", "/project"))]
        assert checks and all(not set(spoof).intersection(r.headers) for r in checks)
        operations = [r for r in requests if r not in checks]
        assert [r.method for r in operations] == ["PUT", "GET", "DELETE"]
        pseudo = hashlib.sha256(f"ai4ia:user:{owner.internal_user_id}".encode()).hexdigest()[:24]
        for request, action in zip(operations, ("create", "read", "delete"), strict=True):
            if tagged:
                assert request.headers["x-gw-end-user"] == pseudo
                assert request.headers["x-gw-session"] == f"av.{record}"
                assert request.headers["x-gw-feature"] == f"avatar-{action}"
                assert request.headers["traceparent"].startswith("00-")
            else:
                assert not set(spoof).intersection(request.headers)
            assert record not in str(request.url)
        assert BODY["displayName"] not in operations[0].content.decode()
        assert operations[0].url.path.rsplit("/", 1)[1] not in caplog.text
        assert all(value not in caplog.text for value in (pseudo, BODY["prompt"], "synthetic-token", record))
    finally:
        logging.getLogger().removeHandler(caplog.handler)
        client.portal.call(http.aclose)
        harness.close()


@pytest.mark.parametrize(("create", "pause_on_status"), [(False, False), (True, False), (True, True)])
def test_apps_owned_library_needs_no_provider_writes_and_text_is_separate(tmp_path, create, pause_on_status):
    from tests.test_photo_avatar_api import BODY, HOST, TOKEN, Harness, png
    from tests.test_photo_avatar_live import Rig
    from tests.test_video_policy import pilot

    owner = pilot(roles=["avatar-tester"])
    settings = avatar_settings(
        tmp_path, apps_avatar_text_create_enabled=create, group_policy_json=avatar_policy("use", "create"),
    )
    settings.validate_runtime()
    requests = []

    class Auth:
        async def authenticate(self, credentials):
            return owner

    async def token():
        return "synthetic-token"

    def handle(request):
        requests.append(request)
        if request.url.path.endswith("/features"):
            return httpx.Response(200, json=["CustomAvatar"])
        if request.url.path.endswith("/project"):
            return httpx.Response(200, json={"kind": "PhotoAvatar"})
        if request.method == "PUT":
            return httpx.Response(202, json={"state": "Running"})
        if pause_on_status:
            settings.group_policy_enabled = False
        return httpx.Response(200, json={
            "state": "Succeeded", "promptImageUri": f"https://{HOST}/avatars/x/y/z?sv=2025&sp=r&sig={TOKEN}",
        })

    h = Harness()
    client = h.client
    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        state = h.app.state
        state.settings = state.policy.settings = settings
        state.auth_provider = Auth()
        service = h.service
        service._settings = settings
        service._gateway = PhotoAvatarGateway(settings, http_client=http, apps_token_provider=token)
        service._capability = CapabilityProbe(service._gateway, "CustomAvatar")
        rig = Rig()
        rig.store = service._store
        try:
            record = client.portal.call(rig.seed, owner.internal_user_id)
            pending = client.portal.call(lambda: rig.seed(
                owner.internal_user_id, "f" * 32, status="generating", preview=None, readyAt=None, metered=True,
            ))
        finally:
            client.portal.call(rig.service.close)
        client.portal.call(service._artifacts.put, owner.internal_user_id, record.id, png())
        path = f"/api/photo-avatars/{record.id}"
        config = h.call("GET", "/config").json()
        assert config["creationEnabled"] is create and config["canCreate"] is create
        assert config["useAvailable"] and config["canDelete"] is False
        assert {row["id"] for row in h.call("GET").json()["avatars"]} == {record.id, pending.id}
        assert client.get(path).json()["usable"]
        preview = client.get(path + "/preview")
        assert preview.content == png() and "no-store" in preview.headers["cache-control"]
        assert client.delete(path).status_code == 403
        assert client.get(path).json()["status"] == "ready"
        assert client.get(path + "/preview").content == png()
        reply = client.post("/api/photo-avatars", json=BODY)
        assert reply.status_code == (202 if create else 403)
        assert [r.method for r in requests if r.method != "GET"] == (["PUT"] if create else [])
        assert len(h.usage_rows()) == int(create)
        assert not h.blob.requests
        # A pre-existing unfinished record may be checked but must never
        # trigger the temporary preview-fetch exception in use-only mode.
        polled = client.get(f"/api/photo-avatars/{pending.id}")
        if pause_on_status:
            assert polled.status_code == 503
            settings.group_policy_enabled = True
        else:
            assert polled.json()["status"] == ("ready" if create else "generating")
        assert requests[-1].method == "GET" and requests[-1].url.path.endswith("/" + pending.providerAvatarId)
        assert len(h.blob.requests) == int(create and not pause_on_status)
        assert TOKEN not in h.stored_bodies() and TOKEN not in polled.text
        before = len(requests)
        owner = pilot(roles=[])
        assert not h.call("GET", "/config").json()["enabled"]
        assert h.call("GET").status_code == 403
        assert client.get(path).status_code == 403
        assert client.get(path + "/preview").status_code == 403
        assert client.post("/api/photo-avatars", json=BODY).status_code == 403
        owner = pilot(roles=["avatar-tester"])
        settings.group_policy_json = '{"version":1}'
        assert client.get(path).status_code == 503
        settings.group_policy_enabled = False
        assert client.get(path).status_code == 503
        assert len(requests) == before
    finally:
        client.portal.call(http.aclose)
        h.close()


@pytest.mark.parametrize(("blocked", "how"), [
    (None, None),
    ("api", "apim-404"), ("api", "apim-403"), ("api", "unreachable"),
    ("features", "apim-404"), ("project", "apim-404"),
    ("create", "apim-404"), ("create", "apim-403"), ("create", "unreachable"),
])
def test_a_blocked_apps_avatar_route_leaves_nothing_usable_or_billable(tmp_path, blocked, how):
    from tests.test_photo_avatar_api import BODY, HOST, TOKEN, Harness, png
    from tests.test_photo_avatar_live import Rig
    from tests.test_video_policy import pilot

    owner = pilot(roles=["avatar-tester"])
    settings = avatar_settings(
        tmp_path, apps_avatar_text_create_enabled=True, group_policy_json=avatar_policy("use", "create"),
        photo_avatar_max_creations_per_day=2,  # the seeded avatar uses one of today's two
    )
    settings.validate_runtime()
    route = {"blocked": blocked}
    requests = []

    class Auth:
        async def authenticate(self, credentials):
            return owner

    async def token():
        return "synthetic-token"

    def handle(request):
        requests.append(request)
        kind = (
            "features" if request.url.path.endswith("/features")
            else "project" if request.url.path.endswith("/project")
            else "create" if request.method == "PUT" else "status"
        )
        if route["blocked"] in ("api", kind):
            if how == "unreachable":
                raise httpx.ConnectError("Synthetic gateway route unreachable")
            status = 404 if how == "apim-404" else 403
            # The gateway's own refusal shape, never the provider's NotFound error.
            return httpx.Response(status, json={"statusCode": status, "message": "Synthetic gateway refusal"})
        if kind == "features":
            return httpx.Response(200, json=["CustomAvatar"])
        if kind == "project":
            return httpx.Response(200, json={"kind": "PhotoAvatar"})
        if kind == "create":
            return httpx.Response(202, json={"state": "Running"})
        return httpx.Response(200, json={
            "state": "Succeeded", "promptImageUri": f"https://{HOST}/avatars/x/y/z?sv=2025&sp=r&sig={TOKEN}",
        })

    h = Harness()
    client = h.client
    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        state = h.app.state
        state.settings = state.policy.settings = settings
        state.auth_provider = Auth()
        service = h.service
        service._settings = settings
        service._gateway = PhotoAvatarGateway(settings, http_client=http, apps_token_provider=token)
        service._capability = CapabilityProbe(service._gateway, "CustomAvatar")
        rig = Rig()
        rig.store = service._store
        try:
            existing = client.portal.call(rig.seed, owner.internal_user_id)
        finally:
            client.portal.call(rig.service.close)
        client.portal.call(service._artifacts.put, owner.internal_user_id, existing.id, png())

        def puts():
            return [r for r in requests if r.method == "PUT"]

        def listed():
            return {row["id"] for row in client.get("/api/photo-avatars").json()["avatars"]}

        reply = client.post("/api/photo-avatars", json=BODY)
        if blocked in ("api", "features", "project"):
            # Without both the entitlement and the project proof nothing is
            # reserved or sent, and an existing avatar is not usable until the
            # route answers again.
            assert reply.status_code == 503
            assert puts() == [] and h.usage_rows() == [] and listed() == {existing.id}
            assert client.get(f"/api/photo-avatars/{existing.id}").json()["usable"] is False
            assert not h.blob.requests
            return
        assert len(puts()) == 1
        assert client.get(f"/api/photo-avatars/{existing.id}").json()["usable"] is True
        if how == "unreachable":
            # Never sent: no record, no meter, and the daily creation is returned.
            assert reply.status_code == 503 and reply.json()["code"] == "photo_avatar_gateway_unavailable"
            assert h.usage_rows() == [] and listed() == {existing.id}
            route["blocked"] = None
            reply = client.post("/api/photo-avatars", json=BODY)
            assert reply.status_code == 202 and len(h.usage_rows()) == 1
            assert client.post("/api/photo-avatars", json=BODY).status_code == 429
            return
        created = reply.json()
        path = f"/api/photo-avatars/{created['id']}"
        if blocked == "create":
            # A refusal by the gateway itself is final and never billable.
            assert reply.status_code == 202 and created["status"] == "failed"
            assert created["failure"]["code"] == ("project_unavailable" if how == "apim-404" else "provider_forbidden")
            assert h.usage_rows() == []
            polled = client.get(path).json()
            assert polled["status"] == "failed" and polled["usable"] is False
            assert client.get(path + "/preview").status_code != 200
            assert not h.blob.requests and len(puts()) == 1
            return
        # Control: the same open route creates, meters once and becomes usable.
        assert reply.status_code == 202 and created["status"] == "generating"
        assert len(h.usage_rows()) == 1
        polled = client.get(path).json()
        assert polled["status"] == "ready" and polled["usable"] is True
        assert len(h.blob.requests) == 1
        assert client.post("/api/photo-avatars", json=BODY).status_code == 429
    finally:
        client.portal.call(http.aclose)
        h.close()
