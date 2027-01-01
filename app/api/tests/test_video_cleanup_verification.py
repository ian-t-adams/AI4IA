"""The standalone cleanup verification runs against synthetic transports only."""
import ast
import asyncio
import json
import os
import pathlib
import subprocess
import sys
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from azure.core.exceptions import HttpResponseError, ResourceExistsError
from azure.identity.aio import ManagedIdentityCredential
from azure.storage.blob.aio import BlobClient

from ai4ia_api.video_jobs import observe_headers, verify_cleanup
from ai4ia_api.video_jobs.idempotency import is_canonical_uuid7, key_timestamp
from ai4ia_api.video_jobs.transport import HttpVideoJobsTransport, VideoGatewayError
from tests.test_video_gateway_proof import BASE, CALLER, REQUEST_ID
from tests.test_video_header_observation import AVATAR_ROWS

CONFIRM = ["--confirm"]
MARKER = "_ai4ia-control/video-jobs/cleanup-verification/v1.json"
OBSERVATION_MARKER = "_ai4ia-control/video-jobs/header-observation/v1.json"
CLAIM = b'{"claimed":true}'
# Every earlier one-shot namespace, as a prior run would have left it.
SPENT = {
    OBSERVATION_MARKER: CLAIM,
    "_ai4ia-control/video-jobs/gateway-proof-runs/synthetic.json": b"{}",
    "_ai4ia-control/video-jobs/qualification/v1/synthetic.json": b"{}",
    "_ai4ia-control/video-jobs/paid/synthetic.json": b"{}",
}
SENTINEL = "private-synthetic-value"
ACCOUNT = "https://synthetic.blob.core.windows.net/"
OTHER_ID = "1b4e28ba-2fa1-41d2-883f-0016d3cca427"
VERIFIED = b'{"result":"verified"}'
SLICE = pathlib.Path(verify_cleanup.__file__).resolve().parent


def reply(status=200, data=VERIFIED, extra=(), **changes):
    headers = {"Content-Type": "application/json", "Cache-Control": "no-store",
               "x-gw-request-id": REQUEST_ID, "x-other": SENTINEL, **changes}
    pairs = [(name, value) for name, value in headers.items() if value is not None] + list(extra)
    return httpx.Response(status, headers=pairs, stream=httpx.ByteStream(data))


@pytest.fixture
def verifier(monkeypatch):
    state = SimpleNamespace(events=[], claims=[], blobs={}, failure=None, drift=None, response=reply(),
                            requests=[], submits=[], keys=[])
    credential_init = ManagedIdentityCredential.__init__

    # pytest.fail is a BaseException: the command's failure handling cannot swallow a broken fake expectation.
    def workload_only(credential, **kwargs):
        if kwargs != {"client_id": CALLER}:
            pytest.fail("Only the caller managed identity")
        credential_init(credential, **kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("No default credentials, storage reads or deletes, or network connections")

    async def upload(client, data, **kwargs):
        if client.container_name != "images" or data != CLAIM or kwargs.get("overwrite") is not False or (
            kwargs.get("retry_total") != 0
        ):
            pytest.fail("Only one create-only, single-attempt claim in the private images store")
        state.events.append("claim")
        state.claims.append(client.blob_name)
        if client.blob_name in state.blobs:
            raise ResourceExistsError(SENTINEL)
        if state.failure == "claim_denied":
            raise HttpResponseError(SENTINEL)
        state.blobs[client.blob_name] = data
        if state.failure == "claim":
            raise TimeoutError(SENTINEL)

    async def token():
        state.events.append("token")
        if state.failure == "token":
            raise RuntimeError(SENTINEL)
        if state.failure == "drift":
            os.environ[state.drift[0]] = state.drift[1]
        return SENTINEL

    async def send(transport, request):
        state.events.append("post")
        state.requests.append(request)
        if state.failure == "send":
            raise httpx.ReadTimeout(SENTINEL)
        if state.failure == "connect":
            raise httpx.ConnectError(SENTINEL)
        if state.failure == "hang":
            await asyncio.sleep(5)
        return state.response

    submit_response = HttpVideoJobsTransport.submit_response

    def spy_submit(transport, content, **kwargs):
        state.submits.append((transport._base, content, sorted(kwargs)))
        return submit_response(transport, content, **kwargs)

    mint = verify_cleanup.mint_idempotency_key

    def spy_mint():
        state.keys.append(mint())
        return state.keys[-1]

    monkeypatch.setattr("azure.identity.aio.DefaultAzureCredential", forbidden)
    monkeypatch.setattr("azure.core.pipeline.transport.AioHttpTransport.send", forbidden)
    monkeypatch.setattr(ManagedIdentityCredential, "__init__", workload_only)
    monkeypatch.setattr(BlobClient, "upload_blob", upload)
    for name in ("download_blob", "delete_blob", "undelete_blob", "get_blob_properties", "set_blob_metadata",
                 "start_copy_from_url", "set_blob_tags"):
        monkeypatch.setattr(BlobClient, name, forbidden)
    monkeypatch.setattr("azure.identity.aio.get_bearer_token_provider", lambda *_: token)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.setattr(HttpVideoJobsTransport, "submit_response", spy_submit)
    monkeypatch.setattr(verify_cleanup, "mint_idempotency_key", spy_mint)
    with patch.dict(os.environ, {
        "AI4IA_ENV": "prod", "AI4IA_AUTH_PROVIDER": "entra", "AI4IA_APPS_GATEWAY_ENABLED": "true",
        "AZURE_CLIENT_ID": CALLER, "AI4IA_IMAGE_BLOB_ACCOUNT_URL": ACCOUNT,
    }, clear=True):
        yield state
    if state.blobs.keys() - SPENT.keys() - {MARKER, OBSERVATION_MARKER}:
        pytest.fail("No other control object is written")


def run(capsys, args=CONFIRM, module=verify_cleanup):
    rc = module.main(args)
    captured = capsys.readouterr()
    assert not captured.err
    assert all(value not in captured.out for value in (SENTINEL, BASE, CALLER, MARKER, ACCOUNT, "synthetic.blob"))
    return rc, json.loads(captured.out)


def spent(capsys, state, before):
    """A second invocation stops at the create-only claim: no token, key or POST."""
    keys = len(state.keys)
    assert run(capsys) == (1, {"result": "not_verified"})
    assert state.events == [*before, "claim"] and len(state.keys) == keys


def test_one_claim_then_one_empty_submit_with_the_paid_header_shape(verifier, capsys):
    started = datetime.now(timezone.utc)
    assert run(capsys) == (0, {"result": "verified", "gatewayRequestId": REQUEST_ID})
    assert verifier.events == ["claim", "token", "post"]
    assert verifier.claims == [MARKER] and verifier.blobs == {MARKER: CLAIM}
    # Exactly one call through the bound submit transport, with the literal two bytes.
    assert verifier.submits == [(BASE, b"{}", ["before_send", "idempotency_key"])]
    [request] = verifier.requests
    assert request.method == "POST" and str(request.url) == f"{BASE}/video/jobs" and not request.url.query
    assert request.content == b"{}" and request.headers["Content-Length"] == "2"
    assert request.headers["Content-Type"] == "application/json" and request.headers["Accept"] == "application/json"
    assert request.headers["Authorization"] == f"Bearer {SENTINEL}"
    [key] = verifier.keys
    assert request.headers["Idempotency-Key"] == key and is_canonical_uuid7(key)
    assert abs((key_timestamp(key) - started).total_seconds()) < 5
    # No attribution, correlation or caller-chosen header.
    assert not [name for name in request.headers if name.startswith("x-") or name in {"traceparent", "baggage"}]
    spent(capsys, verifier, ["claim", "token", "post"])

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


def test_the_admin_text_avatar_revision_is_still_verified(verifier, capsys):
    from ai4ia_api.video_jobs.issuance import PACKAGED_PATH, load_issued_profiles

    # The packaged grant stays nonempty; only video/media/manifest-override rows disqualify the revision.
    assert PACKAGED_PATH.is_file() and len(load_issued_profiles()) == 5
    assert AVATAR_ROWS["AI4IA_APPS_AVATAR_LIVE_MAX_SECONDS"] == "60"
    assert AVATAR_ROWS["AI4IA_APPS_AVATAR_TEXT_CREATE_ENABLED"] == "true"
    with patch.dict(os.environ, {**AVATAR_ROWS, "AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES": "avatar-create"}):
        assert run(capsys) == (1, {"result": "not_verified"})
    assert not verifier.events
    with patch.dict(os.environ, AVATAR_ROWS):
        assert run(capsys) == (0, {"result": "verified", "gatewayRequestId": REQUEST_ID})
    assert verifier.events == ["claim", "token", "post"]


@pytest.mark.parametrize("args", [
    [], ["--confirm", "--confirm"], ["--confirm", "--slot", "2"], ["--confirm", "--marker", SENTINEL],
    ["--confirm", "--mode", "cleanup"], ["--confirm", "--reset"], ["--confirm=yes"], ["--CONFIRM"],
    ["confirm"], ["--confirm", ""], ["--confirm", "--run-ref", SENTINEL],
])
def test_there_is_no_selector_slot_or_rekey_surface(verifier, capsys, args):
    assert run(capsys, args) == (2, {"result": "refused"})
    assert not verifier.events and not verifier.keys


def test_process_arguments_are_the_only_input(verifier, capsys):
    with patch.object(sys, "argv", ["verify_cleanup", "--confirm", "--slot", "2"]):
        assert run(capsys, None) == (2, {"result": "refused"})
    assert not verifier.events
    with patch.object(sys, "argv", ["verify_cleanup", "--confirm"]):
        assert run(capsys, None) == (0, {"result": "verified", "gatewayRequestId": REQUEST_ID})
    assert verifier.events == ["claim", "token", "post"]


def test_the_source_fixes_every_value_and_reads_no_selector():
    tree = ast.parse(pathlib.Path(verify_cleanup.__file__).read_text(encoding="utf-8"))
    # The one public entry point takes only the process arguments, which must be exactly --confirm.
    public = [node for node in tree.body if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef)
              and not node.name.startswith("_")]
    assert [(node.name, [arg.arg for arg in node.args.args]) for node in public] == [("main", ["argv"])]
    # Environment names are inspected only to refuse; no value selects a target, slot or payload.
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not {"getenv", "environb", "PAID_VIDEO_PROCESSING_NOTICE", "prompt", "model", "status"} & names
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Subscript)
                and ast.unparse(node.value) == "os.environ"]
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                and ast.unparse(node.func) in {"os.environ.get", "os.environ.pop", "os.environ.setdefault"}]
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert [ast.unparse(call.args[0]) for call in calls if ast.unparse(call.func).endswith(".submit_response")] == [
        "_BODY"]
    assert [ast.unparse(call.args[0]) for call in calls if ast.unparse(call.func).endswith(".create")] == ["_MARKER"]
    assert verify_cleanup._BODY == b"{}" and verify_cleanup._MARKER == MARKER and verify_cleanup._CLAIM == CLAIM
    assert verify_cleanup._VERIFIED == VERIFIED and MARKER != observe_headers._MARKER
    assert verify_cleanup._MARKER not in SPENT
    # Independent of the observation, proof and paid pilot modules.
    imported = {(node.module or "") for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imported |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names}
    assert not imported & {
        "observe_headers", "verify_gateway", "proof_ledger", "qualification", "service", "store", "allowance",
        "issuance", "profiles", "media",
    }


@pytest.mark.parametrize(("name", "value"), [
    ("AI4IA_ENV", "local"), ("AI4IA_ENV", "dev"), ("AI4IA_APPS_GATEWAY_ENABLED", "false"),
    ("AI4IA_APPS_GATEWAY_ENABLED", "maybe"),
    ("AI4IA_APPS_GATEWAY_CONFIG_PATH", SENTINEL), ("ai4ia_apps_gateway_config_path", ""),
    ("AZURE_CLIENT_ID", "11111111-2222-4333-8444-555555555555"),
    ("AI4IA_IMAGE_BLOB_ACCOUNT_URL", ""), ("AI4IA_IMAGE_BLOB_ACCOUNT_URL", "https://other.example.invalid/"),
    ("AI4IA_IMAGE_BLOB_CONTAINER", "documents"), ("AI4IA_APPS_VIDEO_JOBS_MODE", "paid"),
    ("AI4IA_APPS_VIDEO_JOBS_MODE", "off"), ("AI4IA_APPS_VIDEO_JOBS_MODE", ""),
    ("AI4IA_APPS_VIDEO_JOBS_PILOT_PRINCIPALS", SENTINEL), ("AI4IA_APPS_VIDEO_JOBS_PAID_MODELS", SENTINEL),
    ("ai4ia_apps_video_qualification_release", SENTINEL), ("AI4IA_APPS_VIDEO_QUALIFICATION_WINDOW", ""),
    ("AI4IA_APPS_VIDEO_CLEANUP", "true"), ("AI4IA_APPS_MEDIA_ATTRIBUTION_FEATURES", "video-create"),
    ("ai4ia_apps_media_approval", ""),
])
def test_non_workload_pilot_or_override_rows_refuse_before_claim(verifier, capsys, name, value):
    with patch.dict(os.environ, {name: value}):
        assert run(capsys) == (1, {"result": "not_verified"})
    assert not verifier.events and not verifier.keys


def test_a_different_bound_origin_refuses_before_claim(verifier, capsys, monkeypatch):
    monkeypatch.setattr(
        verify_cleanup.ModelGatewayClient, "apps_video_jobs_binding",
        lambda _: ("https://other.example.invalid/ai4ia/v1", None),
    )
    assert run(capsys) == (1, {"result": "not_verified"})
    assert not verifier.events


@pytest.mark.parametrize("failure", ["exists", "claim_denied"])
def test_no_token_or_post_without_a_confirmed_claim(verifier, capsys, failure):
    if failure == "exists":
        verifier.blobs[MARKER] = CLAIM
    else:
        verifier.failure = failure
    assert run(capsys) == (1, {"result": "not_verified"})
    assert verifier.events == ["claim"] and not verifier.keys and not verifier.submits


@pytest.mark.parametrize(("failure", "drift"), [
    ("claim", None), ("token", None), ("stale_key", None), ("send", None), ("connect", None), ("hang", None),
    ("drift", ("AI4IA_APPS_VIDEO_JOBS_MODE", "paid")), ("drift", ("ai4ia_apps_media_attribution_features", "")),
    ("drift", ("AI4IA_APPS_GATEWAY_CONFIG_PATH", "")),
])
def test_unconfirmed_step_consumes_the_slot_without_replay(verifier, capsys, monkeypatch, failure, drift):
    verifier.failure, verifier.drift = failure, drift
    if failure == "stale_key":
        monkeypatch.setattr(verify_cleanup, "mint_idempotency_key", lambda: "00000000-0000-7000-8000-000000000001")
    if failure == "hang":
        monkeypatch.setattr(verify_cleanup, "_TIMEOUT_SECONDS", 0.2)
    with patch.dict(os.environ):
        assert run(capsys) == (1, {"result": "not_verified"})
    before = ["claim", "token", "post"][:{"claim": 1, "send": 3, "connect": 3, "hang": 3}.get(failure, 2)]
    assert verifier.events == before and len(verifier.requests) == before.count("post")
    assert verifier.blobs == {MARKER: CLAIM}
    verifier.failure = None
    spent(capsys, verifier, before)


@pytest.mark.parametrize("response", [
    reply(307, Location="https://other.example.invalid/"), reply(201), reply(202), reply(204, data=b""),
    reply(400, data=b'{"error":{"code":"unsupported_video_headers"}}', **{"x-gw-error": "unsupported_video_headers"}),
    reply(409), reply(429), reply(500), reply(503),
    reply(data=b'{"result":"observed"}'), reply(data=b'{"result": "verified"}'), reply(data=VERIFIED + b"\n"),
    reply(data=b'{"result":"verified","extra":"private-synthetic-value"}'), reply(data=b'{"result":"VERIFIED"}'),
    reply(data=b""), reply(data=VERIFIED + b" " * 8192),
    reply(**{"Content-Type": "application/json; charset=utf-8"}), reply(**{"Content-Type": "text/plain"}),
    reply(**{"Content-Type": None}), reply(extra=[("Content-Type", "application/json")]),
    reply(**{"Cache-Control": "no-store, public"}), reply(**{"Cache-Control": "no-cache"}),
    reply(**{"Cache-Control": None}), reply(extra=[("Cache-Control", "no-store")]),
    reply(**{"x-gw-request-id": None}), reply(**{"x-gw-request-id": SENTINEL}),
    reply(**{"x-gw-request-id": REQUEST_ID.replace("-", "")}), reply(extra=[("x-gw-request-id", REQUEST_ID)]),
    reply(extra=[("X-Gw-Request-Id", OTHER_ID)]),
    reply(**{"x-gw-error": ""}), reply(**{"x-gw-error": "unsupported_video_headers"}),
    reply(**{"Content-Encoding": "gzip"}), reply(**{"Content-Encoding": "identity"}),
    reply(**{"Content-Length": "22"}), reply(**{"Content-Length": "21", "Transfer-Encoding": "chunked"}),
    reply(Link=SENTINEL), reply(Location="https://other.example.invalid/"),
])
def test_only_the_exact_verified_reply_is_accepted(verifier, capsys, response):
    verifier.response = response
    assert run(capsys) == (1, {"result": "not_verified"})
    assert verifier.events == ["claim", "token", "post"] and len(verifier.requests) == 1
    spent(capsys, verifier, ["claim", "token", "post"])


class _Unread(httpx.AsyncByteStream):
    async def __aiter__(self):
        pytest.fail("The body is read only after the status, every header and the framing qualify")
        yield b""


def unread(status=200, extra=(), **changes):
    headers = {"Content-Type": "application/json", "Cache-Control": "no-store", "x-gw-request-id": REQUEST_ID,
               **changes}
    pairs = [(name, value) for name, value in headers.items() if value is not None] + list(extra)
    return httpx.Response(status, headers=pairs, stream=_Unread())


@pytest.mark.parametrize("changes", [
    pytest.param({"status": 202}, id="202"), pytest.param({"status": 307}, id="307"),
    pytest.param({"status": 500}, id="500"), pytest.param({"x-gw-request-id": None}, id="no-request-id"),
    pytest.param({"x-gw-request-id": SENTINEL}, id="bad-request-id"),
    pytest.param({"x-gw-error": "unsupported_video_headers"}, id="gateway-error"),
    pytest.param({"Content-Type": "text/plain"}, id="content-type"), pytest.param({"Cache-Control": None}, id="cache"),
    # Ambiguous or unsupported framing, without relying on an HTTP parser to have refused it.
    *(pytest.param({"Transfer-Encoding": value}, id=f"te-{value or 'empty'}") for value in (
        "gzip", "gzip, chunked", "chunked, gzip", "chunked, chunked", "identity", "",
    )),
    pytest.param({"extra": [("Transfer-Encoding", "chunked"), ("Transfer-Encoding", "chunked")]}, id="te-repeated"),
    pytest.param({"extra": [("Transfer-Encoding", "gzip"), ("Transfer-Encoding", "chunked")]}, id="te-split"),
    *(pytest.param({"Content-Length": value}, id=f"cl-{value or 'empty'}") for value in (
        "0", "", "021", "+21", "20", "22", "21, 21", "abc",
    )),
    pytest.param({"extra": [("Content-Length", "21"), ("Content-Length", "21")]}, id="cl-repeated"),
    pytest.param({"Content-Length": "21", "Transfer-Encoding": "chunked"}, id="cl-and-te"),
    pytest.param({"Content-Length": "0", "Transfer-Encoding": "chunked"}, id="cl0-and-te"),
])
def test_a_disqualified_reply_is_never_read(verifier, capsys, changes):
    verifier.response = unread(**changes)
    assert run(capsys) == (1, {"result": "not_verified"})
    assert verifier.events == ["claim", "token", "post"]
    spent(capsys, verifier, ["claim", "token", "post"])


@pytest.mark.parametrize("framing", [
    pytest.param({}, id="absent"), pytest.param({"Content-Length": "21"}, id="exact-length"),
    pytest.param({"Transfer-Encoding": "chunked"}, id="chunked"),
    pytest.param({"Transfer-Encoding": "Chunked"}, id="chunked-case"),
])
def test_only_unambiguous_framing_reaches_the_bounded_read(verifier, capsys, framing):
    # Control for the refusals above: the same unread stream is now read, failing the test.
    verifier.response = unread(**framing)
    with pytest.raises(pytest.fail.Exception):
        verify_cleanup.main(CONFIRM)
    capsys.readouterr()
    verifier.blobs.clear()
    verifier.response = reply(**framing)
    assert run(capsys) == (0, {"result": "verified", "gatewayRequestId": REQUEST_ID})


def test_spent_earlier_markers_are_untouched_and_slots_stay_independent(verifier, capsys):
    verifier.blobs.update(SPENT)
    assert run(capsys) == (0, {"result": "verified", "gatewayRequestId": REQUEST_ID})
    assert verifier.claims == [MARKER] and verifier.blobs == {**SPENT, MARKER: CLAIM}
    # The spent observation stays spent: this check neither reset nor reused its slot.
    assert run(capsys, module=observe_headers) == (1, {"result": "not_verified"})
    assert verifier.claims == [MARKER, OBSERVATION_MARKER] and verifier.events == ["claim", "token", "post", "claim"]
    assert verifier.blobs == {**SPENT, MARKER: CLAIM}


def test_an_unspent_observation_slot_is_not_consumed_by_this_check(verifier, capsys):
    assert run(capsys)[0] == 0
    # Control: the observation still claims its own, separate slot, and its reply cannot satisfy this check.
    verifier.response = reply(data=b'{"result":"observed"}')
    assert run(capsys, module=observe_headers) == (0, {"result": "observed", "gatewayRequestId": REQUEST_ID})
    assert verifier.claims == [MARKER, OBSERVATION_MARKER] and set(verifier.blobs) == {MARKER, OBSERVATION_MARKER}


@pytest.mark.parametrize("name", [
    "AI4IA_APPS_VIDEO_JOBS_MODE", "ai4ia_apps_video_x", "AI4IA_APPS_MEDIA_", "AI4IA_APPS_MEDIA_APPROVAL",
    "AI4IA_APPS_GATEWAY_CONFIG_PATH", "ai4ia_apps_gateway_config_path", "AI4IA_APPS_GATEWAY_CONFIG_PATHS",
    "AI4IA_APPS_VIDEOS", "AI4IA_APPS_GATEWAY_ENABLED", "AI4IA_PHOTO_AVATARS_ENABLED", "AI4IA_SPEECH_TRANSPORT",
])
def test_isolation_matches_the_observation_rule(name):
    def refused(module):
        with patch.dict(os.environ, {name: ""}, clear=True):
            try:
                asyncio.run(module._require_isolation())
            except VideoGatewayError as exc:
                assert exc.kind == "not_sent"
                return True
        return False

    assert refused(verify_cleanup) is refused(observe_headers)


def test_nothing_imports_the_check_and_app_startup_leaves_it_unloaded():
    for path in SLICE.parent.rglob("*.py"):
        if path == pathlib.Path(verify_cleanup.__file__).resolve():
            continue
        text = path.read_text(encoding="utf-8")
        assert "verify_cleanup" not in text and "cleanup-verification" not in text, path.name
    root = pathlib.Path(__file__).resolve().parents[1]
    code = (
        "import sys; from ai4ia_api.main import create_app; from tests.conftest import make_settings; "
        "app = create_app(make_settings()); "
        "print(sorted(m for m in sys.modules if m.endswith('verify_cleanup'))); "
        "print(sorted(r.path for r in app.routes if 'verif' in getattr(r, 'path', '') "
        "and 'cleanup' in getattr(r, 'path', '')))"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root / "src"), str(root)])}
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=True, env=env)
    assert out.stdout.strip().splitlines()[-2:] == ["[]", "[]"]
