"""Provider-free apps-gateway video proof CLI: fakes only, no live calls."""
from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import os
import pathlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import pytest

from ai4ia_api.config import Settings
from ai4ia_api.library.blob_store import InMemoryBlobStore
from ai4ia_api.video_jobs import verify_gateway
from ai4ia_api.video_jobs.idempotency import is_canonical_uuid7
from ai4ia_api.video_jobs.proof_ledger import GATEWAY_PROOF_RUN_PREFIX, GatewayProofRunLedger
from ai4ia_api.video_jobs.verify_gateway import main, packaged_base_url, proof_id
from tests.test_thin_gateway_consumer import _settings as _thin_settings

BASE = packaged_base_url()
TOKEN = "synthetic-proof-bearer"
REQUEST_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
NOW = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)
# The packaged lane caller, read from the manifest rather than copied here.
CALLER = json.loads((verify_gateway.DATA_DIR / "apps_gateway.json").read_text(encoding="utf-8"))["callerClientId"]
SLICE = pathlib.Path(verify_gateway.__file__).resolve().parent


@pytest.fixture(scope="module", autouse=True)
def empty_proof_package(tmp_path_factory):
    """Exercise the pre-issuance protocol; the shipping refusal is in test_apps_video_jobs."""
    path = tmp_path_factory.mktemp("proof-package") / "apps_video_models.json"
    path.write_bytes(b'{"schemaVersion":1,"models":[]}')
    with patch.object(verify_gateway, "ISSUED_VIDEO_MODELS_PATH", path):
        yield


def _apps_settings(**changes) -> Settings:
    return _thin_settings(**{
        "apps_gateway_enabled": True, "AZURE_CLIENT_ID": CALLER,
        "image_blob_account_url": "https://synthetic.blob.core.windows.net",
        **changes,
    })


def _key_at(when: datetime) -> str:
    millis = f"{int(when.timestamp() * 1000):012x}"
    return f"{millis[:8]}-{millis[8:]}-7abc-8def-0123456789ab"


KEY = _key_at(NOW)


async def _token():
    return TOKEN


def test_proof_id_derivation_fixture():
    expected = hashlib.sha256(("ai4ia:video:v1:" + KEY).encode("utf-8")).digest()[:16].hex()
    assert proof_id(KEY) == expected
    assert len(expected) == 32 and expected == expected.lower() and "-" not in expected
    assert proof_id(KEY.upper()) != expected  # the exact key string, not a normalized form


def _ok_step1(request: httpx.Request) -> httpx.Response:
    return httpx.Response(204, headers={
        "x-gw-video-state": "verified", "x-gw-video-proof-id": proof_id(request.headers["Idempotency-Key"]),
        "x-gw-request-id": REQUEST_ID,
    })


def _error(status: int, code: str, *, header: str | None = None, content_type: str = "application/json",
           body: bytes | None = None, request_id: str | None = REQUEST_ID) -> httpx.Response:
    headers = {"Content-Type": content_type, "x-gw-error": code if header is None else header}
    if request_id is not None:
        headers["x-gw-request-id"] = request_id
    content = body if body is not None else json.dumps({"error": {"code": code}}).encode()
    return httpx.Response(status, content=content, headers=headers)


def _duplicate(request):
    return _error(409, "duplicate_submission")


def _missing_key(request):
    return _error(400, "invalid_idempotency_key")


class Gateway:
    def __init__(self, *steps):
        self.steps = list(steps) or [_ok_step1, _duplicate, _missing_key]
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.steps[len(self.requests) - 1](request)


def _run(gateway, capsys, *, argv=("--run-ref", "proof-1", "--confirm"), settings=_apps_settings,
         binding=None, clock=None, ledger=None, mint_key=None):
    times = iter([NOW + timedelta(seconds=n) for n in range(100)])
    code = main(
        list(argv), settings_factory=settings, binding=binding or (BASE, _token),
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(gateway)),
        ledger_factory=lambda settings: ledger, mint_key=mint_key or (lambda: KEY),
        clock=clock or (lambda: next(times)),
    )
    captured = capsys.readouterr()
    assert captured.err == ""
    return code, [json.loads(line) for line in captured.out.splitlines()], captured.out


def _steps(lines):
    return [line for line in lines if "step" in line]


def test_three_serial_steps_pass_with_metadata_only(capsys):
    gateway = Gateway()
    code, lines, out = _run(gateway, capsys, settings=lambda: _apps_settings(
        apps_media_attribution_features="video-create,video-status,video-content",
    ))
    assert code == 0
    assert lines[0] == {"runRef": "proof-1", "result": "started"}
    steps = _steps(lines)
    assert [step["outcome"] for step in steps] == ["pass"] * 3
    assert steps[0]["verifiedHeader"] is True and steps[0]["proofIdMatch"] is True
    assert steps[2]["localMissingKeyRefused"] is True
    assert all(step["requestIdValid"] is True and step["gatewayRequestId"] == REQUEST_ID for step in steps)
    assert all("gatewayErrorCode" not in step for step in steps)
    assert lines[-1] == {"runRef": "proof-1", "result": "pass", "steps": 3, "runRefLedger": "none"}
    assert [request.method for request in gateway.requests] == ["POST"] * 3
    for request in gateway.requests:
        assert str(request.url) == f"{BASE}/video/jobs" and BASE.endswith("/ai4ia/v1")
        assert request.content == b"{}" and request.headers["Content-Length"] == "2"
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert not set(request.headers).intersection({"traceparent", "x-gw-end-user", "x-gw-session", "x-gw-feature"})
    keys = [request.headers.get("Idempotency-Key") for request in gateway.requests]
    assert keys == [KEY, KEY, None] and is_canonical_uuid7(KEY)
    for secret in (KEY, proof_id(KEY), TOKEN, BASE, "{}", "https://"):
        assert secret not in out


_STEP1_MISMATCHES = [
    lambda request: httpx.Response(200, headers=_ok_step1(request).headers),
    lambda request: httpx.Response(204, content=b"x", headers=_ok_step1(request).headers),
    lambda request: httpx.Response(204, headers={"x-gw-video-proof-id": proof_id(KEY), "x-gw-request-id": REQUEST_ID}),
    lambda request: httpx.Response(204, headers={"x-gw-video-state": "pending", "x-gw-request-id": REQUEST_ID,
                                                  "x-gw-video-proof-id": proof_id(KEY)}),
    lambda request: httpx.Response(204, headers={"x-gw-video-state": "verified", "x-gw-request-id": REQUEST_ID,
                                                  "x-gw-video-proof-id": "0" * 32}),
    lambda request: httpx.Response(204, headers={"x-gw-video-state": "verified", "x-gw-request-id": REQUEST_ID}),
    lambda request: httpx.Response(302, headers={"Location": "https://cdn.example.invalid/x",
                                                  "x-gw-request-id": REQUEST_ID}),
]


@pytest.mark.parametrize("response", _STEP1_MISMATCHES)
def test_step1_mismatch_stops_without_retry_or_redirect(capsys, response):
    gateway = Gateway(response)
    code, lines, out = _run(gateway, capsys)
    assert code == 1 and len(gateway.requests) == 1
    assert _steps(lines)[0]["outcome"] == "mismatch" and lines[-1]["result"] == "fail" and lines[-1]["steps"] == 1
    assert "gatewayErrorCode" not in _steps(lines)[0]
    assert "cdn.example" not in out and proof_id(KEY) not in out


@pytest.mark.parametrize("category", ["unsupported_video_headers", "state_proof_body_required"])
def test_step1_classifies_only_a_verified_fixed_refusal(capsys, category):
    gateway = Gateway(lambda _: _error(400, category))
    code, lines, out = _run(gateway, capsys)
    assert code == 1 and len(gateway.requests) == 1
    assert _steps(lines)[0]["refusalCategory"] == category
    if category == "state_proof_body_required":
        assert "gatewayErrorCode" not in _steps(lines)[0]
    assert lines[-1]["result"] == "fail" and _steps(lines)[0]["outcome"] == "mismatch"
    assert all(value not in out for value in (TOKEN, BASE, KEY, proof_id(KEY), "x-gw-error"))


@pytest.mark.parametrize("response", [
    _error(400, "private_upstream_text"),
    _error(400, "unsupported_video_headers", header="state_proof_body_required"),
    _error(400, "unsupported_video_headers", request_id=None),
    _error(400, "unsupported_video_headers", content_type="text/plain"),
    _error(400, "unsupported_video_headers", body=b'{"error":{"code":"unsupported_video_headers","extra":1}}'),
    _error(400, "unsupported_video_headers", body=b"[" * 1500 + b"]" * 1500),
    _error(400, "unsupported_video_headers", body=b" " * 4097),
])
def test_step1_untrusted_or_unrecognized_refusal_never_echoes_values(capsys, response):
    gateway = Gateway(lambda _: response)
    code, lines, out = _run(gateway, capsys)
    assert code == 1 and len(gateway.requests) == 1
    assert _steps(lines)[0]["refusalCategory"] == "unknown"
    assert all(value not in out for value in ("private_upstream_text", "unsupported_video_headers",
                                               "state_proof_body_required", "extra"))


def test_no_first_step_classification_for_other_status_or_later_steps(capsys):
    for handlers in (
        (lambda _: _error(403, "unsupported_video_headers"),),
        (_ok_step1, lambda _: _error(400, "state_proof_body_required")),
    ):
        code, lines, _ = _run(Gateway(*handlers), capsys)
        assert code == 1 and all("refusalCategory" not in step for step in _steps(lines))


@pytest.mark.parametrize("request_id", [None, "", "req-0001", REQUEST_ID + "0", "{" + REQUEST_ID + "}"])
@pytest.mark.parametrize("step", [0, 1, 2])
def test_a_missing_or_non_uuid_request_id_fails_that_step(capsys, request_id, step):
    def strip(handler):
        def respond(request):
            response = handler(request)
            headers = {k: v for k, v in response.headers.items() if k.lower() != "x-gw-request-id"}
            if request_id is not None:
                headers["x-gw-request-id"] = request_id
            return httpx.Response(response.status_code, content=response.content, headers=headers)
        return respond

    handlers = [_ok_step1, _duplicate, _missing_key]
    handlers[step] = strip(handlers[step])
    gateway = Gateway(*handlers)
    code, lines, _ = _run(gateway, capsys)
    steps = _steps(lines)
    assert code == 1 and len(gateway.requests) == step + 1
    assert steps[step]["outcome"] == "mismatch" and steps[step]["requestIdValid"] is False
    assert steps[step]["gatewayRequestId"] is None


def test_uppercase_uuid_request_id_is_accepted(capsys):
    def upper(request):
        response = _ok_step1(request)
        response.headers["x-gw-request-id"] = REQUEST_ID.upper()
        return response

    code, _, _ = _run(Gateway(upper, _duplicate, _missing_key), capsys)
    assert code == 0


_BAD_ERRORS = [
    lambda request: httpx.Response(201, headers={"x-gw-request-id": REQUEST_ID}),
    lambda request: _error(409, "other_error"),
    lambda request: _error(409, "duplicate_submission", header="other_error"),
    lambda request: _error(409, "duplicate_submission", header=""),
    lambda request: _error(409, "duplicate_submission", body=b'{"error":"duplicate_submission"}'),
    lambda request: _error(409, "duplicate_submission",
                           body=b'{"error":{"code":"duplicate_submission"},"detail":"x"}'),
    lambda request: _error(409, "duplicate_submission",
                           body=b'{"error":{"code":"duplicate_submission","message":"x"}}'),
    lambda request: _error(409, "duplicate_submission",
                           body=b'{"error":{"code":"x","code":"duplicate_submission"}}'),
    lambda request: _error(409, "duplicate_submission", content_type="application/problem+json"),
    lambda request: _error(409, "duplicate_submission", content_type="text/plain"),
    lambda request: _error(409, "duplicate_submission", content_type="application/json; charset=latin-1"),
    lambda request: _error(409, "duplicate_submission", content_type="application/json; charset=utf-8; x=y"),
    lambda request: _ok_step1(request),
]


@pytest.mark.parametrize("response", _BAD_ERRORS)
def test_step2_requires_the_exact_gateway_error_and_stops_before_step3(capsys, response):
    gateway = Gateway(_ok_step1, response)
    code, lines, _ = _run(gateway, capsys)
    assert code == 1 and len(gateway.requests) == 2
    assert [step["outcome"] for step in _steps(lines)] == ["pass", "mismatch"]


@pytest.mark.parametrize("content_type", ["application/json; charset=utf-8", "Application/JSON;Charset=UTF-8"])
def test_error_content_type_may_carry_only_the_utf8_charset(capsys, content_type):
    gateway = Gateway(_ok_step1, lambda request: _error(409, "duplicate_submission", content_type=content_type),
                      _missing_key)
    assert _run(gateway, capsys)[0] == 0


@pytest.mark.parametrize("response", [
    lambda request: httpx.Response(401, headers={"x-gw-request-id": REQUEST_ID}),
    lambda request: _error(400, "duplicate_submission"),
    lambda request: httpx.Response(204, headers={"x-gw-request-id": REQUEST_ID}),
])
def test_step3_mismatch_fails(capsys, response):
    gateway = Gateway(_ok_step1, _duplicate, response)
    code, lines, _ = _run(gateway, capsys)
    assert code == 1 and len(gateway.requests) == 3 and _steps(lines)[2]["outcome"] == "mismatch"


def test_step3_stops_before_egress_unless_the_key_gate_refuses_a_missing_key_locally(capsys, monkeypatch):
    def accepts(clock):
        return False

    monkeypatch.setattr(verify_gateway, "local_missing_key_refused", accepts)
    gateway = Gateway()
    code, lines, _ = _run(gateway, capsys)
    assert code == 1 and len(gateway.requests) == 2
    assert _steps(lines)[2] | {"startedAt": None, "completedAt": None} == {
        "runRef": "proof-1", "step": 3, "outcome": "mismatch", "httpStatus": None, "verifiedHeader": None,
        "proofIdMatch": None, "requestIdValid": None, "gatewayRequestId": None, "localMissingKeyRefused": False,
        "startedAt": None, "completedAt": None,
    }


def test_local_missing_key_precheck_uses_the_shared_key_gate():
    assert verify_gateway.local_missing_key_refused(lambda: NOW) is True


def test_local_missing_key_precheck_fails_if_the_key_gate_accepts_a_missing_key(monkeypatch):
    monkeypatch.setattr(verify_gateway, "require_fresh", lambda value, now: None)
    assert verify_gateway.local_missing_key_refused(lambda: NOW) is False


def test_transport_error_is_reported_never_retried(capsys):
    def fail(request):
        raise httpx.ReadTimeout("synthetic", request=request)

    gateway = Gateway(fail)
    code, lines, _ = _run(gateway, capsys)
    assert code == 1 and len(gateway.requests) == 1 and _steps(lines)[0]["outcome"] == "error"


def test_key_older_than_120s_before_step2_is_refused_and_never_replaced(capsys):
    gateway = Gateway()
    # The key is fresh for step 1 and 121 seconds old once step 1 has been sent.
    code, lines, _ = _run(gateway, capsys, clock=lambda: NOW + timedelta(seconds=121 if gateway.requests else 0))
    assert code == 1 and len(gateway.requests) == 1
    assert [step["outcome"] for step in _steps(lines)] == ["pass", "not_sent"]
    assert lines[-1]["result"] == "fail"


class _DelayedToken:
    """A fake workload token whose await advances a fake clock on chosen calls."""

    def __init__(self, delays):
        self.now = NOW
        self.delays = list(delays)
        self.calls = 0

    def clock(self):
        return self.now

    async def __call__(self):
        delay = self.delays[self.calls] if self.calls < len(self.delays) else 0
        self.calls += 1
        self.now += timedelta(seconds=delay)
        return TOKEN


@pytest.mark.parametrize(("delays", "sent", "outcomes"), [
    ([121], 0, ["not_sent"]),
    ([0, 121], 1, ["pass", "not_sent"]),
])
def test_key_that_goes_stale_while_awaiting_the_token_is_never_sent_or_rekeyed(capsys, delays, sent, outcomes):
    token = _DelayedToken(delays)
    minted = []

    def mint():
        minted.append(KEY)
        return KEY

    gateway = Gateway()
    code, lines, _ = _run(gateway, capsys, binding=(BASE, token), clock=token.clock, mint_key=mint)
    assert code == 1 and len(gateway.requests) == sent and len(minted) == 1
    assert [step["outcome"] for step in _steps(lines)] == outcomes
    assert all(request.headers.get("Idempotency-Key") == KEY for request in gateway.requests)


@pytest.mark.parametrize("delays", [[120], [0, 120]])
def test_token_await_within_the_key_age_limit_still_sends(capsys, delays):
    token = _DelayedToken(delays)
    gateway = Gateway()
    code, _, _ = _run(gateway, capsys, binding=(BASE, token), clock=token.clock)
    assert code == 0 and len(gateway.requests) == 3


def test_key_exactly_120s_old_before_step2_is_still_sent(capsys):
    gateway = Gateway()
    code, _, _ = _run(gateway, capsys, clock=lambda: NOW + timedelta(seconds=120 if gateway.requests else 0))
    assert code == 0 and [request.headers.get("Idempotency-Key") for request in gateway.requests] == [KEY, KEY, None]


# --- Allowlisted gateway error diagnostics on a final mismatch ---------------

_DETAIL = "synthetic_gateway_detail_5c2a"
_STEP_KEYS = {
    "runRef", "step", "outcome", "httpStatus", "verifiedHeader", "proofIdMatch", "requestIdValid",
    "gatewayRequestId", "localMissingKeyRefused", "startedAt", "completedAt",
}
_REPORTABLE = [(400, "unsupported_video_headers"), (400, "invalid_idempotency_key"), (409, "duplicate_submission")]
_EXPECTED_BY_INDEX = {1: (409, "duplicate_submission"), 2: (400, "invalid_idempotency_key")}


def _gateway_with(index, response):
    handlers = [_ok_step1, _duplicate, _missing_key]
    handlers[index] = response
    return Gateway(*handlers)


@pytest.mark.parametrize(("status", "code"), _REPORTABLE)
@pytest.mark.parametrize("index", [0, 1, 2])
def test_a_final_mismatch_names_only_an_allowlisted_gateway_error(capsys, index, status, code):
    gateway = _gateway_with(index, lambda request: _error(status, code))
    run, lines, out = _run(gateway, capsys)
    steps = _steps(lines)
    if _EXPECTED_BY_INDEX.get(index) == (status, code):
        # Control: the same response is the expected one for this step, so it passes and names nothing.
        assert run == 0 and len(gateway.requests) == 3
        assert [step["outcome"] for step in steps] == ["pass"] * 3
        assert all("gatewayErrorCode" not in step for step in steps)
        return
    assert run == 1 and len(gateway.requests) == index + 1 and len(steps) == index + 1
    assert all(step["outcome"] == "pass" and "gatewayErrorCode" not in step for step in steps[:index])
    expected = {
        "runRef": "proof-1", "step": index + 1, "outcome": "mismatch", "httpStatus": status,
        "verifiedHeader": False if index == 0 else None, "proofIdMatch": False if index == 0 else None,
        "requestIdValid": True, "gatewayRequestId": REQUEST_ID,
        "localMissingKeyRefused": True if index == 2 else None, "gatewayErrorCode": code,
    }
    if index == 0 and status == 400:
        expected["refusalCategory"] = code if code == "unsupported_video_headers" else "unknown"
    assert {key: value for key, value in steps[index].items() if key not in ("startedAt", "completedAt")} == expected
    assert lines[-1] == {"runRef": "proof-1", "result": "fail", "steps": index + 1, "runRefLedger": "none"}
    assert KEY not in out and proof_id(KEY) not in out and TOKEN not in out and BASE not in out


@pytest.mark.parametrize(("status", "code"), _REPORTABLE)
def test_step1_never_names_an_uncorrelated_error(capsys, status, code):
    gateway = Gateway(lambda _: _error(status, code, request_id="invalid"))
    run, lines, out = _run(gateway, capsys)
    step = _steps(lines)[0]
    assert run == 1 and step["outcome"] == "mismatch" and step["requestIdValid"] is False
    assert "gatewayErrorCode" not in step and code not in out
    if status == 400:
        assert step["refusalCategory"] == "unknown"


def test_a_step2_request_id_mismatch_on_an_allowlisted_error_still_names_it(capsys):
    gateway = Gateway(_ok_step1, lambda request: _error(409, "duplicate_submission", request_id=None))
    run, lines, _ = _run(gateway, capsys)
    step = _steps(lines)[1]
    assert run == 1 and step["outcome"] == "mismatch" and step["requestIdValid"] is False
    assert step["gatewayErrorCode"] == "duplicate_submission"


def _headerless(request):
    return httpx.Response(400, headers={"Content-Type": "application/json", "x-gw-request-id": REQUEST_ID},
                          content=b'{"error":{"code":"unsupported_video_headers"}}')


def _duplicated_header(request):
    return httpx.Response(400, headers=[
        ("Content-Type", "application/json"), ("x-gw-error", "unsupported_video_headers"),
        ("x-gw-error", "unsupported_video_headers"), ("x-gw-request-id", REQUEST_ID),
    ], content=b'{"error":{"code":"unsupported_video_headers"}}')


_UNREPORTED = [
    # An allowlisted code or status is not enough: the pair must match exactly.
    lambda request: _error(409, "unsupported_video_headers"),
    lambda request: _error(400, "duplicate_submission"),
    lambda request: _error(409, "invalid_idempotency_key"),
    lambda request: _error(422, "invalid_idempotency_key"),
    lambda request: _error(500, "unsupported_video_headers"),
    # Unknown, near-miss and arbitrary valid-shaped codes are never echoed.
    lambda request: _error(400, "other_error"),
    lambda request: _error(409, "other_error"),
    lambda request: _error(400, _DETAIL),
    lambda request: _error(409, _DETAIL),
    lambda request: _error(400, "unsupported_video_header"),
    lambda request: _error(400, "unsupported_video_headers_"),
    lambda request: _error(400, "Unsupported_Video_Headers"),
    # An allowlisted pair that is not an exact gateway error.
    lambda request: _error(400, "unsupported_video_headers", header="other_error"),
    lambda request: _error(400, "unsupported_video_headers", header=""),
    lambda request: _error(400, "unsupported_video_headers", header=_DETAIL),
    lambda request: _error(400, "unsupported_video_headers", header="Unsupported_Video_Headers"),
    _headerless,
    _duplicated_header,
    lambda request: _error(400, "unsupported_video_headers", body=b'{"error":"unsupported_video_headers"}'),
    lambda request: _error(400, "unsupported_video_headers", body=b'["unsupported_video_headers"]'),
    lambda request: _error(400, "unsupported_video_headers", body=b'{"error":{"code":400}}'),
    lambda request: _error(400, "unsupported_video_headers",
                           body=b'{"error":{"code":"unsupported_video_headers"},"detail":"' + _DETAIL.encode() + b'"}'),
    lambda request: _error(400, "unsupported_video_headers",
                           body=b'{"error":{"code":"unsupported_video_headers","message":"' + _DETAIL.encode() + b'"}}'),
    lambda request: _error(400, "unsupported_video_headers",
                           body=b'{"error":{"code":"x","code":"unsupported_video_headers"}}'),
    lambda request: _error(400, "unsupported_video_headers", body=b'{"error":{"code":"unsupported_video_headers"}'),
    lambda request: _error(400, "unsupported_video_headers", body=b"\xff"),
    lambda request: _error(400, "unsupported_video_headers", body=b""),
    lambda request: _error(400, "unsupported_video_headers",
                           body=b'{"error":{"code":"unsupported_video_headers"}}' + b" " * 5000),
    lambda request: _error(400, "unsupported_video_headers", content_type="application/problem+json"),
    lambda request: _error(400, "unsupported_video_headers", content_type="text/plain"),
    lambda request: _error(400, "unsupported_video_headers", content_type="application/json; charset=latin-1"),
    lambda request: _error(400, "unsupported_video_headers", content_type="application/json; charset=utf-8; x=y"),
]


@pytest.mark.parametrize("response", _UNREPORTED)
@pytest.mark.parametrize("index", [0, 1, 2])
def test_anything_not_an_exact_allowlisted_error_omits_the_field_and_echoes_nothing(capsys, index, response):
    gateway = _gateway_with(index, response)
    run, lines, out = _run(gateway, capsys)
    steps = _steps(lines)
    assert run == 1 and len(gateway.requests) == index + 1 and len(steps) == index + 1
    assert steps[index]["outcome"] == "mismatch"
    if index == 0 and steps[0]["httpStatus"] == 400:
        assert set(steps[0]) == _STEP_KEYS | {"refusalCategory"}
        assert steps[0]["refusalCategory"] == "unknown"
    else:
        assert all(set(step) == _STEP_KEYS for step in steps)
    assert _DETAIL not in out and "unsupported_video_headers" not in out and "other_error" not in out


@pytest.mark.parametrize("index", [0, 1, 2])
def test_non_mismatch_failures_never_carry_a_gateway_error_code(capsys, index):
    def fail(request):
        raise httpx.ReadTimeout(_DETAIL, request=request)

    run, lines, out = _run(_gateway_with(index, fail), capsys)
    steps = _steps(lines)
    assert run == 1 and steps[index]["outcome"] == "error" and set(steps[index]) == _STEP_KEYS
    assert _DETAIL not in out


@pytest.mark.parametrize("delays", [[121], [0, 121]])
def test_a_stale_key_step_never_carries_a_gateway_error_code(capsys, delays):
    token = _DelayedToken(delays)
    run, lines, _ = _run(Gateway(), capsys, binding=(BASE, token), clock=token.clock)
    steps = _steps(lines)
    assert run == 1 and steps[-1]["outcome"] == "not_sent"
    assert all("gatewayErrorCode" not in step for step in steps)


def test_the_local_missing_key_refusal_never_carries_a_gateway_error_code(capsys, monkeypatch):
    monkeypatch.setattr(verify_gateway, "local_missing_key_refused", lambda clock: False)
    run, lines, _ = _run(Gateway(), capsys)
    step = _steps(lines)[2]
    assert run == 1 and step["outcome"] == "mismatch" and step["localMissingKeyRefused"] is False
    assert "gatewayErrorCode" not in step


# --- Gate ------------------------------------------------------------------


def test_the_cli_reads_no_environment_variable_for_gating():
    tree = ast.parse((SLICE / "verify_gateway.py").read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not {"os", "os.path"} & imported
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not names & {"environ", "environb", "getenv", "putenv"}


def test_an_old_gate_variable_neither_opens_nor_closes_the_cli(capsys, monkeypatch):
    for name in ("AI4IA_VIDEO_PROOF_ONCE", "AI4IA_APPS_VIDEO_JOBS_PROOF_MODE_ENABLED"):
        monkeypatch.setenv(name, "1")
    refused = Gateway()
    code, lines, _ = _run(refused, capsys, argv=("--run-ref", "proof-1"))
    assert code == 2 and lines[-1]["reason"] == "confirm_required" and refused.requests == []
    for name in ("AI4IA_VIDEO_PROOF_ONCE", "AI4IA_APPS_VIDEO_JOBS_PROOF_MODE_ENABLED"):
        monkeypatch.delenv(name)
    assert _run(Gateway(), capsys)[0] == 0


_SYNTHETIC_VALUE = "synthetic-unknown-value-7f3e"


@pytest.mark.parametrize("argv", [
    ["--run-ref", "proof-1", "--confirm", "--live"],
    ["--run-ref", "proof-1", "--confirm", "--enable"],
    ["--run-ref", "proof-1", "--confirm", "--token", _SYNTHETIC_VALUE],
    ["--run-ref", "proof-1", "--confirm", "--key", _SYNTHETIC_VALUE],
    ["--run-ref", "proof-1", "--confirm", "--base", "https://other.example.invalid"],
    ["--run-ref", "proof-1", "--confirm", f"--{_SYNTHETIC_VALUE}"],
    ["--run-ref", "proof-1", "--confirm", _SYNTHETIC_VALUE],
    ["--run-ref", "proof-1", "--c"],
    ["--run-ref", "proof-1", "--conf"],
    ["--run", "proof-1", "--confirm"],
    ["--run-r", "proof-1", "--confirm"],
    ["--run-ref", "proof-1", "--confirm=yes"],
    ["--run-ref", "proof-1", "--CONFIRM"],
    ["--run-ref", "proof-1", "--confirm", "--confirm"],
    ["--run-ref", "proof-1", "--run-ref", "proof-2", "--confirm"],
    ["--run-ref=proof-1", "--run-ref", "proof-2", "--confirm"],
    ["--run-ref", "proof-1", "-h"],
    ["--help"],
    ["--confirm", "--run-ref"],
])
def test_bad_arguments_get_one_fixed_refusal_with_no_echo_and_no_egress(capsys, argv):
    gateway = Gateway()
    code, lines, out = _run(gateway, capsys, argv=argv)
    assert code == 2 and lines == [{"runRef": None, "result": "refused", "reason": "invalid_arguments"}]
    assert gateway.requests == [] and _SYNTHETIC_VALUE not in out and "other.example" not in out


@pytest.mark.parametrize("argv", [
    ["--run-ref", "proof-1", "--confirm"], ["--confirm", "--run-ref", "proof-1"],
    ["--run-ref=proof-1", "--confirm"],
])
def test_exact_argument_forms_are_accepted(capsys, argv):
    assert _run(Gateway(), capsys, argv=argv)[0] == 0


def test_a_missing_run_ref_is_refused_before_egress(capsys):
    gateway = Gateway()
    code, lines, _ = _run(gateway, capsys, argv=["--confirm"])
    assert code == 2 and lines == [{"runRef": None, "result": "refused", "reason": "invalid_run_ref"}]
    assert gateway.requests == []


@pytest.mark.parametrize(("argv", "settings", "reason"), [
    (("--run-ref", "proof-1"), _apps_settings, "confirm_required"),
    (("--run-ref", "proof-1", "--confirm"), lambda: (_ for _ in ()).throw(RuntimeError("x")), "configuration_invalid"),
])
def test_confirm_and_valid_configuration_are_required(capsys, argv, settings, reason):
    gateway = Gateway()
    code, lines, _ = _run(gateway, capsys, argv=argv, settings=settings)
    assert code == 2 and lines == [{"runRef": "proof-1", "result": "refused", "reason": reason}]
    assert gateway.requests == []


def test_strict_apps_lane_is_required(capsys):
    from tests.conftest import make_settings

    gateway = Gateway()
    code, lines, _ = _run(gateway, capsys, settings=make_settings)
    assert code == 2 and lines[-1]["reason"] == "apps_lane_unavailable" and gateway.requests == []


def test_no_video_or_proof_setting_exists():
    # Pre-existing, unrelated: the legacy shared-gateway flag and the staged-proof owner.
    # Pre-existing, unrelated: the legacy shared-gateway flag and the staged-proof owner.
    # The separate text-to-video pilot owns exactly its three settings; none gates the proof.
    pilot = {"apps_video_jobs_mode", "apps_video_jobs_pilot_principals", "apps_video_jobs_paid_models"}
    names = set(Settings.model_fields) - {"shared_gateway_video_jobs_enabled", "proof_owner_oid"}
    assert {name for name in names if "video_jobs" in name} == pilot
    assert not any("proof" in name for name in names)
    source = (SLICE / "verify_gateway.py").read_text(encoding="utf-8")
    assert not any(name in source for name in pilot)


def test_no_proof_gate_variable_exists_anywhere_in_the_api():
    for path in SLICE.parent.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "AI4IA_VIDEO_PROOF_ONCE" not in text and "PROOF_MODE" not in text, path.name


@pytest.mark.parametrize("run_ref", ["", "a b", "x" * 65, "../x", "tok\n", "-flag", "ref;rm", "a/b"])
def test_bad_run_ref_is_refused(capsys, run_ref):
    gateway = Gateway()
    code, lines, _ = _run(gateway, capsys, argv=(f"--run-ref={run_ref}", "--confirm"))
    assert code == 2 and lines == [{"runRef": None, "result": "refused", "reason": "invalid_run_ref"}]
    assert gateway.requests == []


@pytest.mark.parametrize("base", [
    BASE.replace("/ai4ia/v1", "/ai4ia/v2"), BASE + "/", "https://other.example.invalid/ai4ia/v1",
])
def test_base_must_exactly_match_the_packaged_issued_base(capsys, base):
    gateway = Gateway()
    code, lines, _ = _run(gateway, capsys, binding=(base, _token))
    assert code == 2 and lines[-1]["reason"] == "base_not_issued" and gateway.requests == []


def test_no_credential_argument_is_accepted(capsys):
    gateway = Gateway()
    code, lines, out = _run(gateway, capsys, argv=["--run-ref", "proof-1", "--confirm", "--token", TOKEN])
    assert code == 2 and lines[-1]["reason"] == "invalid_arguments" and TOKEN not in out
    assert gateway.requests == []


# --- One run per run-ref ---------------------------------------------------


def test_durable_ledger_claims_the_run_ref_before_egress_and_refuses_reuse(capsys):
    blob = InMemoryBlobStore()
    gateway = Gateway()
    code, lines, _ = _run(gateway, capsys, ledger=GatewayProofRunLedger(blob))
    assert code == 0 and lines[-1]["runRefLedger"] == "claimed"
    assert asyncio.run(blob.get(f"{GATEWAY_PROOF_RUN_PREFIX}proof-1.json"))
    again = Gateway()
    code, lines, _ = _run(again, capsys, ledger=GatewayProofRunLedger(blob))
    assert code == 2 and lines[-1] == {"runRef": "proof-1", "result": "refused", "reason": "run_ref_used"}
    assert again.requests == []
    other = Gateway()
    assert _run(other, capsys, argv=("--run-ref", "proof-2", "--confirm"), ledger=GatewayProofRunLedger(blob))[0] == 0


def test_ledger_failure_or_no_atomic_create_refuses_before_egress(capsys):
    class Broken(InMemoryBlobStore):
        async def create(self, path, data, content_type=None):
            raise OSError("synthetic")

    class OverwriteOnly(InMemoryBlobStore):
        create = None  # type: ignore[assignment]

    for blob, reason in ((Broken(), "run_ref_ledger_unavailable"), (OverwriteOnly(), "run_ref_used")):
        gateway = Gateway()
        code, lines, _ = _run(gateway, capsys, ledger=GatewayProofRunLedger(blob))
        assert code == 2 and lines[-1]["reason"] == reason and gateway.requests == []


def test_default_ledger_uses_only_existing_durable_image_storage():
    assert verify_gateway._default_ledger(_apps_settings(image_blob_account_url=None)) is None
    ledger = verify_gateway._default_ledger(_apps_settings())
    assert isinstance(ledger, GatewayProofRunLedger)
    asyncio.run(ledger.close())


@pytest.mark.parametrize(("outcome", "reason"), [
    ("created", None), ("duplicate", "run_ref_used"), ("denied", "run_ref_ledger_denied"),
    ("identity", "run_ref_ledger_authentication"), ("transport", "run_ref_ledger_transport"),
])
def test_cli_default_binding_and_ledger_refuse_before_send(capsys, monkeypatch, outcome, reason):
    from azure.core.exceptions import ClientAuthenticationError, HttpResponseError, ResourceExistsError, ServiceRequestError
    from azure.storage.blob.aio import BlobClient

    calls = []
    gateway = Gateway()

    async def upload(self, data, **kwargs):
        calls.append((kwargs["overwrite"], kwargs["retry_total"], len(gateway.requests)))
        if outcome == "duplicate":
            raise ResourceExistsError(TOKEN)
        if outcome == "denied":
            error = HttpResponseError(TOKEN)
            error.status_code = 403
            raise error
        if outcome == "identity":
            raise ClientAuthenticationError(TOKEN)
        if outcome == "transport":
            raise ServiceRequestError(TOKEN)

    monkeypatch.setattr(BlobClient, "upload_blob", upload)
    monkeypatch.setattr("azure.identity.aio.get_bearer_token_provider", lambda *_: _token)
    with patch.dict(os.environ, {
        "AI4IA_ENV": "prod", "AI4IA_AUTH_PROVIDER": "entra", "AI4IA_GROUP_POLICY_ENABLED": "true",
        "AI4IA_APPS_GATEWAY_ENABLED": "true", "AZURE_CLIENT_ID": CALLER,
        "AI4IA_IMAGE_BLOB_ACCOUNT_URL": "https://synthetic.blob.core.windows.net",
        "AI4IA_IMAGE_BLOB_CONTAINER": "images",
    }, clear=True):
        code = main(["--run-ref", "synthetic", "--confirm"],
                    http_client=httpx.AsyncClient(transport=httpx.MockTransport(gateway)))
    captured = capsys.readouterr()
    assert not captured.err and TOKEN not in captured.out and CALLER not in captured.out
    lines = [json.loads(line) for line in captured.out.splitlines()]
    assert calls == [(False, 0, 0)]
    assert lines[0] == {"runRef": "synthetic", "result": "started"}
    if reason:
        assert code == 2 and not gateway.requests
        assert lines[1:] == [{"runRef": "synthetic", "result": "refused", "reason": reason}]
    else:
        assert code == 0 and lines[-1]["runRefLedger"] == "claimed" and len(gateway.requests) == 3


def test_cli_has_no_http_route():
    from ai4ia_api.main import create_app

    app = create_app(_apps_settings())
    paths = [getattr(route, "path", "") for route in app.routes]
    assert not any("verify" in path or "proof" in path for path in paths)
    assert verify_gateway.__name__ == "ai4ia_api.video_jobs.verify_gateway"

# --- Inert, default-off and unpaid ----------------------------------------


def test_video_is_not_an_ordinary_model_manifest_route():
    manifest = (verify_gateway.DATA_DIR / "apps_gateway.json").read_text(encoding="utf-8")
    assert "video" not in manifest.lower()


@pytest.mark.parametrize(("content", "reason"), [
    (b'{"schemaVersion":1,"models":[{"id":"synthetic-model"}]}', "video_issuance_not_empty"),
    (b'{"schemaVersion":1,"models":[{}]}', "video_issuance_not_empty"),
    (b'{"schemaVersion":1,"models":[],"extra":true}', "video_issuance_invalid"),
    (b'{"schemaVersion":true,"models":[]}', "video_issuance_invalid"),
    (b'{"schemaVersion":2,"models":[]}', "video_issuance_invalid"),
    (b'{"schemaVersion":1,"models":{}}', "video_issuance_invalid"),
    (b'{"schemaVersion":1,"models":[],"models":[]}', "video_issuance_invalid"),
    (b'{"schemaVersion":1}', "video_issuance_invalid"),
    (b"[]", "video_issuance_invalid"),
    (b"not json", "video_issuance_invalid"),
    (b"\xff", "video_issuance_invalid"),
    (None, "video_issuance_invalid"),
])
def test_issuance_that_is_not_exactly_empty_refuses_before_claim_or_egress(capsys, monkeypatch, tmp_path,
                                                                          content, reason):
    path = tmp_path / "apps_video_models.json"
    if content is not None:
        path.write_bytes(content)
    monkeypatch.setattr(verify_gateway, "ISSUED_VIDEO_MODELS_PATH", path)
    blob = InMemoryBlobStore()
    gateway = Gateway()
    code, lines, _ = _run(gateway, capsys, ledger=GatewayProofRunLedger(blob))
    assert code == 2 and lines == [{"runRef": "proof-1", "result": "refused", "reason": reason}]
    assert gateway.requests == []
    # Nothing claimed: the same run-ref is still free once the issuance is empty.
    assert asyncio.run(blob.create(f"{GATEWAY_PROOF_RUN_PREFIX}proof-1.json", b"{}")) is True


def test_exact_empty_issuance_in_another_file_still_passes(capsys, monkeypatch, tmp_path):
    path = tmp_path / "apps_video_models.json"
    path.write_bytes(b'{ "models": [], "schemaVersion": 1 }')
    monkeypatch.setattr(verify_gateway, "ISSUED_VIDEO_MODELS_PATH", path)
    assert _run(Gateway(), capsys)[0] == 0


def test_only_the_proof_cli_sends_and_it_sends_only_an_empty_object():
    senders = sorted(
        path.name for path in SLICE.glob("*.py")
        if any(token in path.read_text(encoding="utf-8") for token in ("import httpx", ".post(", ".stream("))
    )
    # The separate, one-shot header observer reuses the submit transport, not the proof.
    assert senders == ["transport.py", "verify_gateway.py"]
    assert "PROOF_BODY" not in (SLICE / "transport.py").read_text(encoding="utf-8")
    tree = ast.parse((SLICE / "verify_gateway.py").read_text(encoding="utf-8"))
    contents = [kw.value for node in ast.walk(tree) if isinstance(node, ast.Call)
                for kw in node.keywords if kw.arg == "content"]
    assert [ast.unparse(value) for value in contents] == ["contract.PROOF_BODY"]
    assert verify_gateway.contract.PROOF_BODY == b"{}"
    # The proof depends on none of the paid pilot modules.
    pilot_modules = {"allowance", "issuance", "profiles", "service", "store", "transport"}
    imported = {
        (node.module or "").rpartition(".")[2] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    } | {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names}
    assert not imported & pilot_modules
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert "PAID_VIDEO_PROCESSING_NOTICE" not in names and "prompt" not in names


def test_nothing_imports_the_proof_and_app_startup_leaves_it_unloaded():
    # Chat callers may import draft logic and settings only, never the submit or proof modules.
    service_importers = {"config.py", "main.py", "routers/video_jobs.py"}
    draft_imports = {
        "agents/consent_service.py": "video_jobs.capability",
        "routers/chat.py": "video_jobs.capability",
        "routers/inspector.py": "video_jobs.capability",
        "routers/tools.py": "video_jobs.capability",
        "sessions/models.py": "video_jobs.profiles",
    }
    for path in SLICE.parent.rglob("*.py"):
        if SLICE in path.parents:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            modules = [alias.name for alias in node.names] if isinstance(node, ast.Import) else (
                [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            )
            names = [alias.name for alias in node.names] if isinstance(node, ast.ImportFrom) else []
            if any("video_jobs" in module for module in modules):
                relative = path.relative_to(SLICE.parent).as_posix()
                if relative not in service_importers:
                    assert relative in draft_imports and modules == [draft_imports[relative]], relative
                assert not any(
                    "verify_gateway" in m or "proof_ledger" in m or "observe_headers" in m for m in modules + names
                ), path.name
    root = pathlib.Path(__file__).resolve().parents[1]
    code = (
        "import sys; from ai4ia_api.main import create_app; from tests.conftest import make_settings; "
        "create_app(make_settings()); "
        "print(sorted(m for m in sys.modules if m.startswith('ai4ia_api.video_jobs.') "
        "and m.rpartition('.')[2] in {'verify_gateway', 'proof_ledger', 'observe_headers'}))"
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root / "src"), str(root)])}
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=True, env=env)
    assert out.stdout.strip().splitlines()[-1] == "[]"


def test_a_nonempty_pinned_price_package_leaves_the_proof_unchanged(capsys, monkeypatch, tmp_path):
    from ai4ia_api.video_jobs import issuance

    data = json.dumps({"schemaVersion": 1, "models": [{"id": "fal-ltx-2-5-pro", "price": {
        "usd": 9.99, "validFrom": "2031-01-01T00:00:00Z", "validUntil": "2031-02-01T00:00:00Z",
        "priceId": "synthetic-price",
    }}]}).encode()
    path = tmp_path / "apps_video_prices.json"
    path.write_bytes(data)
    monkeypatch.setattr(issuance, "PRICES_PATH", path)
    monkeypatch.setattr(issuance, "PRICES_SHA256", hashlib.sha256(data).hexdigest())
    assert set(issuance.load_video_prices()) == {"fal-ltx-2-5-pro"}
    assert verify_gateway.video_issuance_state() == "empty"
    gateway = Gateway()
    code, lines, _ = _run(gateway, capsys)
    assert code == 0 and len(gateway.requests) == 3
    assert "apps_video_prices" not in (SLICE / "verify_gateway.py").read_text(encoding="utf-8")
