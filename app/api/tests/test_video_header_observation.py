"""The standalone workload observation runs against synthetic transports only."""
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from azure.core.exceptions import ResourceExistsError
from azure.identity.aio import ManagedIdentityCredential
from azure.storage.blob.aio import BlobClient

from ai4ia_api.video_jobs import observe_headers
from ai4ia_api.video_jobs.idempotency import is_canonical_uuid7
from tests.test_video_gateway_proof import BASE, CALLER, REQUEST_ID

CONFIRM = ["--confirm"]
MARKER = "_ai4ia-control/video-jobs/header-observation/v1.json"
SENTINEL = "private-synthetic-value"


def reply(status=200, data=b'{"result":"observed"}', **changes):
    headers = {"Content-Type": "application/json", "Cache-Control": "no-store",
               "x-gw-request-id": REQUEST_ID, "x-other": SENTINEL, **changes}
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(data))


@pytest.fixture
def observer(monkeypatch):
    state = SimpleNamespace(events=[], claimed=False, failure=None, response=reply(), requests=[])
    credential_init = ManagedIdentityCredential.__init__

    def workload_only(credential, **kwargs):
        assert kwargs == {"client_id": CALLER}
        credential_init(credential, **kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("No default credentials, storage reads or network connections")

    async def upload(client, data, **kwargs):
        assert client.container_name == "images" and client.blob_name == MARKER
        assert kwargs["overwrite"] is False and kwargs["retry_total"] == 0
        assert data == b'{"claimed":true}'
        state.events.append("claim")
        if state.claimed:
            raise ResourceExistsError(SENTINEL)
        state.claimed = True
        if state.failure == "claim":
            raise TimeoutError(SENTINEL)

    async def token():
        state.events.append("token")
        if state.failure == "token":
            raise RuntimeError(SENTINEL)
        if state.failure == "drift":
            os.environ["AI4IA_APPS_VIDEO_JOBS_MODE"] = "paid"
        return SENTINEL

    async def send(transport, request):
        state.events.append("post")
        state.requests.append(request)
        if state.failure == "send":
            raise httpx.ReadTimeout(SENTINEL)
        return state.response

    monkeypatch.setattr("azure.identity.aio.DefaultAzureCredential", forbidden)
    monkeypatch.setattr("azure.core.pipeline.transport.AioHttpTransport.send", forbidden)
    monkeypatch.setattr(ManagedIdentityCredential, "__init__", workload_only)
    monkeypatch.setattr(BlobClient, "upload_blob", upload)
    monkeypatch.setattr("azure.identity.aio.get_bearer_token_provider", lambda *_: token)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    with patch.dict(os.environ, {
        "AI4IA_ENV": "prod", "AI4IA_AUTH_PROVIDER": "entra", "AI4IA_APPS_GATEWAY_ENABLED": "true",
        "AZURE_CLIENT_ID": CALLER, "AI4IA_IMAGE_BLOB_ACCOUNT_URL": "https://synthetic.blob.core.windows.net/",
    }, clear=True):
        yield state


def run(capsys, args=CONFIRM):
    rc = observe_headers.main(args)
    captured = capsys.readouterr()
    assert not captured.err
    assert all(value not in captured.out for value in (SENTINEL, BASE, CALLER, MARKER))
    return rc, json.loads(captured.out)


def test_one_claim_and_empty_submit_with_the_paid_header_shape(observer, capsys):
    assert run(capsys) == (0, {"result": "observed", "gatewayRequestId": REQUEST_ID})
    assert observer.events == ["claim", "token", "post"]
    [request] = observer.requests
    assert request.method == "POST" and str(request.url) == f"{BASE}/video/jobs"
    assert request.content == b"{}" and request.headers["Content-Length"] == "2"
    assert request.headers["Authorization"] == f"Bearer {SENTINEL}"
    assert is_canonical_uuid7(request.headers["Idempotency-Key"])
    assert run(capsys)[0] != 0 and observer.events == ["claim", "token", "post", "claim"]

    from tests.test_video_media import OPEN, START, browser_env, pilot_submit

    # The comparison app must not bind the process root logger to this test's temporary stdout.
    with patch("ai4ia_api.main.configure_logging"):
        env = browser_env()
    try:
        assert env.client.post(START, json=OPEN).status_code == 204
        assert pilot_submit(env).status_code == 202
        [paid] = env.gateway.requests
        assert list(request.headers) == list(paid.headers)
        for name, value in request.headers.items():
            if name not in {"host", "authorization", "content-length", "idempotency-key"}:
                assert value == paid.headers[name]
    finally:
        env.close()


# Every row the reviewed avatar-text-v1 admins target adds or changes (scripts/apps_gateway_release.py
# project_avatar; test_apps_gateway_steady_env checks the names), plus the explicit policy it
# requires. None is a video or media row.
AVATAR_ROWS = {
    "AI4IA_SPEECH_TRANSPORT": "apps_gateway", "AI4IA_SPEECH_APPS_REALTIME_ORIGIN": "wss://synthetic.azure-api.net",
    "AI4IA_SPEECH_APPS_MODEL": "gpt-realtime", "AI4IA_SPEECH_VOICE_LIVE_ENABLED": "true",
    "AI4IA_REALTIME_ALLOWED_ORIGINS": "https://web.example.invalid", "AI4IA_PHOTO_AVATARS_ENABLED": "true",
    "AI4IA_APPS_SPEECH_AVATAR_ONLY": "true", "AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS": "60",
    "AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED": "true", "AI4IA_APPS_AVATAR_DELETE_ENABLED": "false",
    "AI4IA_VOICE_PROVIDER_ALLOWLIST": "speech_voice_live", "AI4IA_VOICE_DEFAULT_PROVIDER": "speech_voice_live",
    "AI4IA_GROUP_POLICY_ENABLED": "true", "AI4IA_GROUP_POLICY_JSON": json.dumps({"version": 1, "domains": {
        "avatars": {"default": {"allow": []}, "mappings": [
            {"claim": "admins", "value": "AI4IA_ADMIN_SUBJECTS", "allow": ["use", "create"]},
        ]},
    }}),
}


def test_an_avatar_revision_with_the_packaged_video_catalog_is_still_observed(observer, capsys):
    from ai4ia_api.video_jobs.issuance import PACKAGED_PATH, load_issued_profiles

    # The packaged grant stays nonempty; only video/media rows disqualify the revision.
    assert PACKAGED_PATH.is_file() and len(load_issued_profiles()) == 5
    with patch.dict(os.environ, AVATAR_ROWS):
        assert run(capsys) == (0, {"result": "observed", "gatewayRequestId": REQUEST_ID})
    assert observer.events == ["claim", "token", "post"]
    # Control: one media row beside the same avatar rows refuses before any claim.
    with patch.dict(os.environ, {**AVATAR_ROWS, "AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES": "avatar-create"}):
        assert run(capsys)[0] != 0
    assert observer.events == ["claim", "token", "post"]


@pytest.mark.parametrize("args", [[], ["--confirm", "--confirm"], ["--confirm", "--run-ref", SENTINEL]])
def test_observation_has_no_parameter_or_rekey_surface(observer, capsys, args):
    assert run(capsys, args) == (2, {"result": "refused"})
    assert not observer.events


@pytest.mark.parametrize(("name", "value"), [
    ("AI4IA_ENV", "local"), ("AI4IA_APPS_GATEWAY_ENABLED", "false"),
    ("AI4IA_APPS_GATEWAY_CONFIG_PATH", SENTINEL), ("AZURE_CLIENT_ID", "11111111-2222-4333-8444-555555555555"),
    ("AI4IA_IMAGE_BLOB_ACCOUNT_URL", ""), ("AI4IA_IMAGE_BLOB_ACCOUNT_URL", "https://other.example.invalid/"),
    ("AI4IA_IMAGE_BLOB_CONTAINER", "documents"), ("AI4IA_APPS_VIDEO_JOBS_MODE", "paid"),
    ("AI4IA_APPS_VIDEO_JOBS_PILOT_PRINCIPALS", SENTINEL), ("AI4IA_APPS_VIDEO_JOBS_PAID_MODELS", SENTINEL),
    ("ai4ia_apps_video_qualification_release", SENTINEL), ("AI4IA_APPS_VIDEO_QUALIFICATION_WINDOW", ""),
    ("AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES", "video-create"),
])
def test_observation_refuses_non_workload_or_pilot_before_claim(observer, capsys, name, value):
    with patch.dict(os.environ, {name: value}):
        assert run(capsys)[0] != 0
    assert not observer.events


def test_observation_rejects_a_different_bound_origin_before_claim(observer, capsys, monkeypatch):
    monkeypatch.setattr(
        observe_headers.ModelGatewayClient, "apps_video_jobs_binding",
        lambda _: ("https://other.example.invalid/ai4ia/v1", None),
    )
    assert run(capsys) == (1, {"result": "not_verified"})
    assert not observer.events


@pytest.mark.parametrize("failure", ["claim", "token", "drift", "stale_key", "send"])
def test_unconfirmed_step_consumes_the_marker_without_replay(observer, capsys, monkeypatch, failure):
    observer.failure = failure
    if failure == "stale_key":
        monkeypatch.setattr(observe_headers, "mint_idempotency_key", lambda: "00000000-0000-7000-8000-000000000001")
    with patch.dict(os.environ):
        assert run(capsys) == (1, {"result": "not_verified"})
    before = ["claim", "token", "post"][:{"claim": 1, "send": 3}.get(failure, 2)]
    assert observer.events == before
    observer.failure = None
    assert run(capsys)[0] != 0 and observer.events == [*before, "claim"]


@pytest.mark.parametrize("response", [
    reply(307, Location="https://other.example.invalid/"), reply(204), reply(400), reply(429), reply(503),
    reply(data=b'{"result":"observed","extra":"private-synthetic-value"}'), reply(data=b'{"result":"other"}'),
    reply(**{"Content-Type": "text/plain"}), reply(**{"Cache-Control": "no-store, public"}),
    reply(**{"x-gw-request-id": SENTINEL}), reply(**{"Content-Length": "22"}),
    reply(**{"X-Gw-Request-Id": REQUEST_ID}), reply(**{"Content-Encoding": "identity"}),
    reply(**{"x-gw-error": "unsupported_video_headers"}), reply(Link=SENTINEL),
])
def test_observation_accepts_only_the_exact_receipt(observer, capsys, response):
    observer.response = response
    assert run(capsys) == (1, {"result": "not_verified"})
    assert observer.events == ["claim", "token", "post"]
