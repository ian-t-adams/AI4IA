"""Default-off, admin-only GR-1 OCR parity receipts (planetexpress-gateway#48)."""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import json
import logging

import httpcore
import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from ai4ia_api.auth.admin import require_admin
from ai4ia_api.auth.base import AuthenticatedUser
from ai4ia_api.catalog import load_catalog
from ai4ia_api.config import Settings
from ai4ia_api.gateway import client as gateway_client
from ai4ia_api.gateway.client import ModelGatewayClient
from ai4ia_api.gateway.response_metadata import gateway_dispatch_started
from ai4ia_api.gateway.transport_recorder import TransportRecorder
from ai4ia_api.main import create_app
from ai4ia_api.routers import ocr_parity
from tests.conftest import make_settings
from tests.test_thin_gateway_consumer import BASE, CALLER, _manifest, _settings, _token

GA = "mistral-document-ai-2512"
OCR4 = "mistral-ocr-4-0"
ROUTE = "/api/admin/ocr-parity/receipt"
ISSUED_HEADERS = {
    "x-gw-request-id": "aaaa-1",
    "apim-request-id": "aaaa-1",
    "x-gw-partition": "ai4ia",
    "x-gw-model": "synthetic-canonical",
}
OWNER_SCHEMA = {
    "schema_version", "fixture_id", "correlation_id", "revision", "caller_app_id", "outcome",
    "model_requested", "deployment", "canonical_model", "input_sha256", "input_bytes",
    "input_media_type", "input_pages", "request_bytes", "request_sha256", "response_status",
    "response_bytes", "response_sha256", "gateway_request_id", "apim_request_id",
    "gateway_partition", "attempts", "pages_count", "pages_markdown_present", "utc_start",
    "utc_end", "e2e_ms_monotonic",
}
EXTRA_SCHEMA = {
    "case", "method", "refusal", "pages_markdown_nonempty", "build_ms", "dispatch_to_headers_ms",
    "body_read_ms", "start_offset_ms", "response_content_encoding", "recovered", "abandoned",
    "expectation_met",
}
SMALL_30 = 64 * 1024


def _pdf(pages: int, size: int) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(72, 72)
    buffer = io.BytesIO()
    writer.write(buffer)
    raw = buffer.getvalue()
    head, rest = raw.split(b"\n", 1)
    return head + b"\n%" + b"A" * (size - len(raw) - 2) + b"\n" + rest


PDF_SMALL = _pdf(1, 4096)
PDF_30 = _pdf(30, SMALL_30)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 120


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _receipt_settings(tmp_path, **changes) -> Settings:
    manifest = _manifest(
        models={GA: GA, OCR4: OCR4},
        modelOperations={
            GA: ["/deployments/{deployment}/document/ocr"],
            OCR4: ["/deployments/{deployment}/document/ocr"],
        },
    )
    path = tmp_path / "ocr.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return _settings(**{
        "apps_gateway_enabled": True, "apps_gateway_config_path": str(path),
        "apps_gateway_document_ocr_large_body_enabled": True,
        "ocr_parity_receipt_enabled": True, **changes,
    })


class _Raw(httpx.AsyncByteStream):
    """An unread transport stream, as a real network response delivers it."""

    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    async def __aiter__(self):
        yield self._raw


def _streaming(response: httpx.Response) -> httpx.Response:
    raw = b"".join(response.stream)  # type: ignore[arg-type]
    return httpx.Response(response.status_code, headers=response.headers, stream=_Raw(raw))


def _ok(request: httpx.Request, pages: int = 1, markdown: str = "# Synthetic") -> httpx.Response:
    return httpx.Response(
        200, json={"pages": [{"index": i, "markdown": markdown} for i in range(pages)]},
        headers=ISSUED_HEADERS,
    )


class Rig:
    def __init__(self, tmp_path, monkeypatch, handler, *, admin: bool = True, **changes) -> None:
        monkeypatch.setitem(
            ocr_parity.FIXTURES, "pdf-30m",
            ocr_parity._Fixture("application/pdf", 30, exact_bytes=SMALL_30),
        )
        self.requests: list[httpx.Request] = []

        async def capture(request: httpx.Request) -> httpx.Response:
            await request.aread()
            self.requests.append(request)
            result = handler(request)
            return _streaming(await result if asyncio.iscoroutine(result) else result)

        self.app = create_app(_receipt_settings(tmp_path, **changes))
        if admin:
            self.app.dependency_overrides[require_admin] = lambda: AuthenticatedUser(
                internal_user_id="owner-admin", subject="admin", issuer="https://issuer.invalid", provider="entra",
            )
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.app.state.gateway = ModelGatewayClient(
            self.app.state.settings,
            httpx.AsyncClient(transport=httpx.MockTransport(capture)),
            shared_gateway_token_provider=_token,
        )

    def close(self) -> None:
        self.client.__exit__(None, None, None)

    def post(self, fields: dict[str, str], data: bytes | None = None, *, headers=None) -> httpx.Response:
        files = {"file": ("fixture", data, "application/octet-stream")} if data is not None else None
        return self.client.post(ROUTE, data=fields, files=files, headers=headers or {})


@pytest.fixture
def rig(tmp_path, monkeypatch):
    rigs: list[Rig] = []

    def build(handler=_ok, **kwargs) -> Rig:
        made = Rig(tmp_path, monkeypatch, handler, **kwargs)
        rigs.append(made)
        return made

    yield build
    for made in rigs:
        made.close()


def _model(case: str, fixture: str, data: bytes, **extra) -> tuple[dict[str, str], bytes]:
    return {"case": case, "fixture_id": fixture, "expected_sha256": _sha(data), **extra}, data


# --- flag, startup and authorization ----------------------------------------


def test_setting_defaults_off_reads_environment_and_route_is_absent(tmp_path, monkeypatch):
    assert Settings(_env_file=None).ocr_parity_receipt_enabled is False
    monkeypatch.setenv("AI4IA_OCR_PARITY_RECEIPT_ENABLED", "true")
    assert Settings(_env_file=None).ocr_parity_receipt_enabled is True
    monkeypatch.delenv("AI4IA_OCR_PARITY_RECEIPT_ENABLED")
    app = create_app(_receipt_settings(tmp_path, ocr_parity_receipt_enabled=False))
    app.dependency_overrides[require_admin] = lambda: None
    with TestClient(app) as client:
        assert client.post(ROUTE, data={"case": "small"}).status_code == 404
    assert all(getattr(route, "path", "") != ROUTE for route in app.routes)


@pytest.mark.parametrize(("changes", "allowed"), [
    ({}, True),
    ({"apps_gateway_enabled": False, "apps_gateway_config_path": None}, False),
    ({"env": "dev", "auth_provider": "dev"}, False),
    ({"api_identity_client_id": ""}, False),
])
def test_startup_requires_apps_gateway_trusted_auth_and_client_id(tmp_path, changes, allowed):
    # model_copy skips construction validators, so the flag's own startup check is reached
    # even for prerequisites the thin consumer contract would also refuse.
    settings = _receipt_settings(tmp_path).model_copy(update=changes)
    if allowed:
        settings.validate_runtime()
    else:
        with pytest.raises(RuntimeError, match="AI4IA_OCR_PARITY_RECEIPT_ENABLED"):
            settings.validate_runtime()
    # Control: the same settings minus the flag pass the flag's check.
    unflagged = settings.model_copy(update={"ocr_parity_receipt_enabled": False})
    if allowed:
        unflagged.validate_runtime()
    else:
        try:
            unflagged.validate_runtime()
        except RuntimeError as error:
            assert "AI4IA_OCR_PARITY_RECEIPT_ENABLED" not in str(error)


def test_non_admin_is_refused_before_any_dispatch(rig):
    env = rig(admin=False)
    fields, data = _model("small", "pdf-small", PDF_SMALL)
    response = env.post(fields, data)
    assert response.status_code in {401, 403}
    assert env.requests == []
    env.app.dependency_overrides[require_admin] = lambda: AuthenticatedUser(
        internal_user_id="owner-admin", subject="admin", issuer="https://issuer.invalid", provider="entra",
    )
    assert env.post(fields, data).status_code == 200
    assert len(env.requests) == 1


def test_require_admin_rejects_an_authenticated_non_admin(monkeypatch, tmp_path):
    from tests.test_admin_unrestricted import EntraApp, ORDINARY, ROLE_ADMIN

    manifest = _manifest(
        models={GA: GA}, modelOperations={GA: ["/deployments/{deployment}/document/ocr"]},
    )
    path = tmp_path / "ocr.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    env = EntraApp(
        monkeypatch, policy=False, ocr_parity_receipt_enabled=True, apps_gateway_enabled=True,
        apps_gateway_config_path=str(path), env="dev", AZURE_CLIENT_ID=CALLER,
        shared_gateway_enabled=True, shared_gateway_consumer_mode="thin",
        shared_gateway_activation_manifest=json.dumps(manifest),
    )
    try:
        fields = {"case": "unknown-case", "fixture_id": "x"}
        ordinary = env.client.post(ROUTE, data=fields, headers=env.headers(ORDINARY))
        assert ordinary.status_code == 403
        admin = env.client.post(ROUTE, data=fields, headers=env.headers(ROLE_ADMIN, "admin"))
        assert admin.status_code == 422
        assert admin.json()["receipts"][0]["refusal"] == "unknown_case"
        assert env.calls == []
    finally:
        env.close()


# --- predispatch refusals ---------------------------------------------------


@pytest.mark.parametrize(("fields", "data", "status", "reason"), [
    ({"case": "everything", "fixture_id": "pdf-small"}, PDF_SMALL, 422, "unknown_case"),
    ({"case": "small", "fixture_id": "pdf-10m"}, PDF_SMALL, 422, "fixture_mismatch"),
    ({"case": "small", "fixture_id": "pdf-small", "model": OCR4}, PDF_SMALL, 422, "model_is_fixed"),
    ({"case": "small", "fixture_id": "pdf-small", "expected_sha256": "0" * 64}, PDF_SMALL, 422,
     "sha256_mismatch"),
    ({"case": "small", "fixture_id": "pdf-small", "expected_sha256": "ABC"}, PDF_SMALL, 422,
     "expected_sha256_invalid"),
    ({"case": "small", "fixture_id": "pdf-small", "expected_sha256": _sha(PDF_SMALL)}, None, 422,
     "file_required"),
    ({"case": "small", "fixture_id": "pdf-small", "expected_sha256": _sha(PDF_SMALL[:-1])},
     PDF_SMALL[:-1], 422, "size_mismatch"),
    ({"case": "near-limit", "fixture_id": "pdf-30m", "expected_sha256": _sha(_pdf(29, SMALL_30))},
     _pdf(29, SMALL_30), 422, "page_mismatch"),
    ({"case": "image", "fixture_id": "image", "expected_sha256": _sha(PDF_SMALL)}, PDF_SMALL, 422,
     "media_type_mismatch"),
    ({"case": "image", "fixture_id": "image", "expected_sha256": _sha(b"GIF89a" + b"\0" * 64)},
     b"GIF89a" + b"\0" * 64, 422, "media_type_mismatch"),
    ({"case": "image", "fixture_id": "image", "expected_sha256": _sha(PNG + b"\0" * 4096)},
     PNG + b"\0" * 4096, 422, "size_mismatch"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_predispatch_refusals_dispatch_nothing(rig, fields, data, status, reason):
    env = rig()
    response = env.post(fields, data)
    assert response.status_code == status, response.text
    (receipt,) = response.json()["receipts"]
    assert receipt["outcome"] == "refused_predispatch"
    assert receipt["refusal"] == reason
    assert receipt["attempts"] == 0
    assert env.requests == []
    assert env.app.state.ocr_parity_guard.model_dispatches == 0


def test_oversized_upload_is_refused_before_reading_or_dispatch(rig):
    env = rig()
    body = b"x" * (ocr_parity.MAX_MISTRAL_DOCUMENT_BYTES + ocr_parity._MULTIPART_OVERHEAD + 1)
    response = env.client.post(ROUTE, content=body, headers={"content-type": "multipart/form-data; boundary=b"})
    assert response.status_code == 413
    assert response.json()["receipts"][0]["refusal"] == "too_large"
    assert env.requests == []


def test_route_refuses_when_the_shared_ocr_route_is_not_selected(rig):
    env = rig()
    env.app.state.gateway._thin_manifest = None
    fields, data = _model("small", "pdf-small", PDF_SMALL)
    response = env.post(fields, data)
    assert response.status_code == 409
    assert response.json()["receipts"][0]["refusal"] == "shared_route_unavailable"
    assert env.requests == []


# --- model receipts ---------------------------------------------------------


def test_receipt_hashes_the_exact_bytes_and_captures_gateway_ids(rig, monkeypatch):
    monkeypatch.setenv("CONTAINER_APP_REVISION", "ai4ia-api--ocrparity")
    env = rig()
    fields, data = _model("small", "pdf-small", PDF_SMALL)
    # create_app's logging setup clears root handlers, so listen on the router logger.
    records: list[logging.LogRecord] = []
    handler = logging.Handler(logging.INFO)
    handler.emit = records.append  # type: ignore[method-assign]
    receipt_logger = logging.getLogger(ocr_parity.__name__)
    receipt_logger.addHandler(handler)
    try:
        response = env.post(fields, data, headers={
            "x-ms-client-principal-id": "spoofed", "x-caller-app-id": "spoofed",
        })
    finally:
        receipt_logger.removeHandler(handler)
    assert response.status_code == 200, response.text
    (receipt,) = response.json()["receipts"]
    (sent,) = env.requests
    assert sent.method == "POST"
    assert sent.url.path == f"/issued/v1/deployments/{GA}/document/ocr"
    assert receipt["request_sha256"] == _sha(sent.content)
    assert receipt["request_bytes"] == len(sent.content)
    raw = _ok(sent).content
    assert receipt["response_sha256"] == _sha(raw)
    assert receipt["response_bytes"] == len(raw)
    assert set(receipt) <= OWNER_SCHEMA | EXTRA_SCHEMA
    assert OWNER_SCHEMA - set(receipt) == set()
    assert receipt | {"correlation_id": None, "utc_start": None, "utc_end": None} == receipt | {
        "schema_version": "ai4ia.ocr_parity.receipt/v1", "case": "small", "fixture_id": "pdf-small",
        "revision": "ai4ia-api--ocrparity", "caller_app_id": CALLER, "outcome": "ok",
        "model_requested": GA, "deployment": GA, "canonical_model": "synthetic-canonical",
        "input_sha256": _sha(PDF_SMALL), "input_bytes": 4096, "input_media_type": "application/pdf",
        "input_pages": 1, "method": "POST", "response_status": 200,
        "gateway_request_id": "aaaa-1", "apim_request_id": "aaaa-1",
        "gateway_partition": "ai4ia", "attempts": 1, "pages_count": 1,
        "pages_markdown_present": 1, "pages_markdown_nonempty": 1,
        "response_content_encoding": "identity",
        "correlation_id": None, "utc_start": None, "utc_end": None,
    }
    assert receipt["correlation_id"].startswith("ocrparity-pdf-small-")
    assert "start_offset_ms" not in receipt
    for key in ("e2e_ms_monotonic", "build_ms", "dispatch_to_headers_ms", "body_read_ms"):
        assert isinstance(receipt[key], int) and receipt[key] >= 0
    assert receipt["e2e_ms_monotonic"] >= receipt["build_ms"]
    # One structured log event, metadata only.
    events = [r for r in records if r.getMessage().startswith("ocr_parity_receipt ")]
    assert len(events) == 1
    logged = events[0].getMessage()
    encoded = json.loads(sent.content)["document"]["document_url"].split(",", 1)[1]
    for forbidden in ("Synthetic", "synthetic-bearer", "Bearer", "spoofed", "%PDF", encoded[:40], encoded[-40:]):
        assert forbidden not in logged
        assert forbidden not in response.text
    assert json.loads(logged.split(" ", 1)[1]) == receipt


def test_raw_compressed_response_bytes_are_hashed_before_decoding(rig):
    body = json.dumps({"pages": [{"markdown": "x"}]}).encode()
    compressed = gzip.compress(body)
    env = rig(lambda request: httpx.Response(
        200, content=compressed,
        headers={**ISSUED_HEADERS, "content-encoding": "gzip", "content-type": "application/json"},
    ))
    fields, data = _model("small", "pdf-small", PDF_SMALL)
    (receipt,) = env.post(fields, data).json()["receipts"]
    assert receipt["outcome"] == "ok"
    assert receipt["response_sha256"] == _sha(compressed) != _sha(body)
    assert receipt["response_bytes"] == len(compressed)
    assert receipt["response_content_encoding"] == "gzip"


def test_empty_markdown_strings_are_present_but_not_nonempty(rig):
    env = rig(lambda request: _ok(request, markdown=""))
    fields, data = _model("small", "pdf-small", PDF_SMALL)
    (receipt,) = env.post(fields, data).json()["receipts"]
    assert receipt["outcome"] == "ok"
    assert (receipt["pages_count"], receipt["pages_markdown_present"], receipt["pages_markdown_nonempty"]) == (
        1, 1, 0,
    )


@pytest.mark.parametrize(("response", "outcome", "status"), [
    (httpx.Response(500, content=b"upstream-error-body", headers=ISSUED_HEADERS), "gateway_error", 500),
    (httpx.Response(200, content=b"not json", headers=ISSUED_HEADERS), "malformed", 200),
    (httpx.Response(200, json={"pages": "nope"}, headers=ISSUED_HEADERS), "malformed", 200),
])
def test_error_and_malformed_responses_still_produce_hashed_receipts(rig, response, outcome, status):
    raw = response.content
    env = rig(lambda request: httpx.Response(response.status_code, content=raw, headers=response.headers))
    fields, data = _model("small", "pdf-small", PDF_SMALL)
    reply = env.post(fields, data)
    assert reply.status_code == 200
    (receipt,) = reply.json()["receipts"]
    assert receipt["outcome"] == outcome
    assert receipt["response_status"] == status
    assert receipt["response_sha256"] == _sha(raw)
    assert receipt["response_bytes"] == len(raw)
    assert receipt["attempts"] == 1
    assert len(env.requests) == 1
    assert "upstream-error-body" not in reply.text


def test_a_second_dispatch_marks_attempts_multiple_and_hides_ids(rig):
    def twice(request):
        gateway_dispatch_started()
        return _ok(request)

    env = rig(twice)
    fields, data = _model("small", "pdf-small", PDF_SMALL)
    (receipt,) = env.post(fields, data).json()["receipts"]
    assert receipt["attempts"] == "multiple"
    assert receipt["gateway_request_id"] is None
    assert receipt["canonical_model"] is None


def test_four_cases_run_concurrently_with_start_offsets(rig):
    inflight = 0
    peak = 0

    async def handler(request):
        nonlocal inflight, peak
        inflight += 1
        peak = max(peak, inflight)
        await asyncio.sleep(0.05)
        inflight -= 1
        return _ok(request, pages=30)

    env = rig(handler)
    fields, data = _model("four", "pdf-30m", PDF_30)
    response = env.post(fields, data)
    assert response.status_code == 200, response.text
    receipts = response.json()["receipts"]
    assert [r["case"] for r in receipts] == ["four-1", "four-2", "four-3", "four-4"]
    assert [r["model_requested"] for r in receipts] == [GA, GA, OCR4, OCR4]
    assert peak == 4
    assert sorted(r.url.path.split("/")[-3] for r in env.requests) == [GA, GA, OCR4, OCR4]
    for receipt in receipts:
        assert receipt["outcome"] == "ok"
        assert receipt["pages_count"] == receipt["pages_markdown_present"] == 30
        assert isinstance(receipt["start_offset_ms"], int) and receipt["start_offset_ms"] >= 0
    assert len({r["correlation_id"] for r in receipts}) == 4


def test_each_case_runs_once_and_model_dispatches_are_capped_at_eight(rig, monkeypatch):
    env = rig()
    small = _model("small", "pdf-small", PDF_SMALL)
    assert env.post(*small).status_code == 200
    again = env.post(*small)
    assert again.status_code == 409
    assert again.json()["receipts"][0]["refusal"] == "case_already_run"
    assert len(env.requests) == 1
    env.app.state.ocr_parity_guard.model_dispatches = 5
    four = env.post(*_model("four", "pdf-30m", PDF_30))
    assert four.status_code == 409
    assert four.json()["receipts"][0]["refusal"] == "model_dispatch_cap"
    assert len(env.requests) == 1
    env.app.state.ocr_parity_guard.model_dispatches = 4
    assert env.post(*_model("four", "pdf-30m", PDF_30)).status_code == 200
    assert env.app.state.ocr_parity_guard.model_dispatches == 8
    assert len(env.requests) == 5


def test_image_case_uses_ocr4_with_png_media(rig):
    env = rig()
    response = env.post(*_model("image", "image", PNG))
    (receipt,) = response.json()["receipts"]
    assert receipt["model_requested"] == OCR4
    assert receipt["input_media_type"] == "image/png"
    assert json.loads(env.requests[0].content)["document"]["type"] == "image_url"


# --- fixed probes -----------------------------------------------------------


def _probe(case: str, fixture: str = "synthetic", **extra) -> dict[str, str]:
    return {"case": case, "fixture_id": fixture, **extra}


@pytest.mark.parametrize(("case", "op"), [
    ("g4_metered", "document-ocr-fixture-metered"), ("g4_skipped", "document-ocr-fixture-skipped"),
])
def test_g4_get_has_no_body_json_content_type_and_a_fixed_path(rig, case, op):
    stored = b'{"stored":"metadata-only"}'
    env = rig(lambda request: httpx.Response(200, content=stored, headers=ISSUED_HEADERS))
    fixture = "response-metered" if case == "g4_metered" else "response-skipped"
    response = env.post(_probe(case, fixture, model=OCR4))
    assert response.status_code == 200, response.text
    (sent,) = env.requests
    assert sent.method == "GET"
    assert str(sent.url) == f"{BASE}/gr1-ocr-trial/{op}/{OCR4}"
    assert sent.content == b""
    assert sent.headers["content-length"] == "0"
    assert sent.headers["content-type"] == "application/json"
    assert sent.headers["authorization"] == "Bearer synthetic-bearer"
    (receipt,) = response.json()["receipts"]
    assert receipt["method"] == "GET"
    assert receipt["request_bytes"] == 0 and receipt["request_sha256"] == _sha(b"")
    assert receipt["response_sha256"] == _sha(stored)
    assert receipt["expectation_met"] is True
    assert env.app.state.ocr_parity_guard.model_dispatches == 0


@pytest.mark.parametrize("fields", [
    _probe("g4_metered", "response-metered", model="gpt-5.4"),
    _probe("g4_metered", "response-metered", model="https://evil.example/x"),
    _probe("g4_metered", "response-metered"),
    _probe("valid_model_413", model="ai4ia-gr1-unknown-ocr-model"),
    _probe("unknown_model_404", model=GA),
    _probe("unknown_model_404", "pdf-small"),
    _probe("unknown_model_404", expected_sha256="0" * 64),
])
def test_probes_cannot_target_an_arbitrary_model_url_or_input(rig, fields):
    env = rig()
    response = env.post(fields)
    assert response.status_code == 422
    assert response.json()["receipts"][0]["outcome"] == "refused_predispatch"
    assert env.requests == []


@pytest.mark.parametrize(("case", "model", "target", "status", "extra"), [
    ("unknown_model_404", None, "ai4ia-gr1-unknown-ocr-model", 404, 0),
    ("valid_model_413", GA, GA, 413, 1),
])
def test_size_probes_send_synthetic_padding_at_the_fixed_boundary(
    rig, monkeypatch, case, model, target, status, extra,
):
    monkeypatch.setattr(gateway_client, "OCR_PARITY_REQUEST_BYTES", 4096)
    env = rig(lambda request: httpx.Response(status, content=b"refused", headers=ISSUED_HEADERS))
    response = env.post(_probe(case, **({"model": model} if model else {})))
    (sent,) = env.requests
    assert sent.url.path == f"/issued/v1/deployments/{target}/document/ocr"
    assert len(sent.content) == 4096 + extra
    assert set(json.loads(sent.content)) == {"model", "padding"}
    (receipt,) = response.json()["receipts"]
    assert receipt["request_bytes"] == 4096 + extra
    assert receipt["request_sha256"] == _sha(sent.content)
    assert receipt["response_status"] == status
    assert receipt["expectation_met"] is True
    assert receipt["outcome"] == "gateway_error"
    assert env.app.state.ocr_parity_guard.model_dispatches == 0


def test_the_real_probe_boundary_is_one_over_the_apps_lane_limit():
    assert gateway_client.OCR_PARITY_REQUEST_BYTES == 44_040_192
    body = gateway_client._synthetic_ocr_body(GA, 44_040_193)
    assert len(body) == 44_040_193 and json.loads(body)["model"] == GA


class _EarlyRejectStream(httpcore.AsyncNetworkStream):
    """A scripted socket: the peer stops accepting the upload, then replies (or not)."""

    def __init__(self, reply: bytes | None, accept: int) -> None:
        self.reply, self.accept, self.written, self.reads = reply, accept, 0, 0

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if self.written + len(buffer) > self.accept:
            raise httpcore.WriteError("broken pipe")
        self.written += len(buffer)

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        self.reads += 1
        if self.reply is None:
            raise httpcore.ReadError("connection reset")
        return self.reply if self.reads == 1 else b""

    async def aclose(self) -> None:
        return None

    def get_extra_info(self, info: str):
        return None


def _early_reject_transport(stream: _EarlyRejectStream) -> httpx.AsyncHTTPTransport:
    """httpx's real transport over httpcore's real HTTP/1.1 connection and this stream."""
    transport = httpx.AsyncHTTPTransport(retries=0)
    base = httpx.URL(BASE)
    connection = httpcore.AsyncHTTP11Connection(
        origin=httpcore.Origin(base.raw_scheme, base.raw_host, base.port or 443), stream=stream,
    )
    transport._pool = connection  # type: ignore[assignment]
    return transport


_EARLY_413 = (
    b"HTTP/1.1 413 Payload Too Large\r\nContent-Length: 7\r\nConnection: close\r\n"
    b"x-gw-request-id: aaaa-1\r\napim-request-id: aaaa-1\r\nx-gw-partition: ai4ia\r\n\r\n"
)


@pytest.mark.parametrize(("reply", "outcome", "status", "body"), [
    (_EARLY_413 + b"refused", "gateway_error", 413, b"refused"),
    # Status line read, then the close truncates the body: still the gateway's 413.
    (_EARLY_413 + b"ref", "gateway_error", 413, None),
    # A reset with no status line is never guessed.
    (None, "unknown_outcome", None, None),
])
def test_an_early_413_during_the_upload_is_recorded_once(
    rig, monkeypatch, reply, outcome, status, body,
):
    monkeypatch.setattr(gateway_client, "OCR_PARITY_REQUEST_BYTES", 256 * 1024)
    env = rig()
    stream = _EarlyRejectStream(reply, accept=64 * 1024)
    env.app.state.gateway = ModelGatewayClient(
        env.app.state.settings,
        httpx.AsyncClient(transport=_early_reject_transport(stream)),
        shared_gateway_token_provider=_token,
    )
    response = env.post(_probe("valid_model_413", model=GA))
    assert response.status_code == 200, response.text
    (receipt,) = response.json()["receipts"]
    assert 0 < stream.written < 256 * 1024 + 1  # the upload really was cut short
    assert stream.reads >= 1  # exactly one dispatch; nothing was resent
    assert receipt["outcome"] == outcome
    assert receipt["response_status"] == status
    assert receipt["expectation_met"] is (status == 413)
    assert receipt["abandoned"] is False
    assert receipt["attempts"] == 1
    # request_* describe the exact body handed to the transport, not wire progress.
    assert receipt["request_bytes"] == 256 * 1024 + 1
    assert receipt["response_sha256"] == (_sha(body) if body is not None else None)
    second = env.post(_probe("valid_model_413", model=GA))
    assert second.status_code == 409


@pytest.mark.parametrize("case", ["slow_upload", "client_abort"])
def test_transport_probes_run_once_abandon_and_recover(rig, monkeypatch, case):
    monkeypatch.setattr(gateway_client, "OCR_PARITY_REQUEST_BYTES", 8192)
    monkeypatch.setattr(gateway_client, "OCR_PARITY_SLOW_CHUNK_BYTES", 1024)
    monkeypatch.setattr(gateway_client, "OCR_PARITY_SLOW_CAP_SECONDS", 0.3)
    monkeypatch.setattr(gateway_client, "OCR_PARITY_ABORT_BYTES", 2048)
    monkeypatch.setattr(gateway_client, "OCR_PARITY_ABORT_SECONDS", 0.2)
    env = rig()
    first = env.post(_probe(case))
    assert first.status_code == 200, first.text
    (receipt,) = first.json()["receipts"]
    assert receipt["abandoned"] is True
    assert receipt["outcome"] == "unknown_outcome"
    assert receipt["recovered"] is True
    assert receipt["expectation_met"] is True
    assert receipt["attempts"] == 1
    assert receipt["request_bytes"] > 0
    second = env.post(_probe(case))
    assert second.status_code == 409
    assert second.json()["receipts"][0]["refusal"] == "case_already_run"
    # The app still serves a normal case afterwards.
    assert env.post(*_model("small", "pdf-small", PDF_SMALL)).json()["receipts"][0]["outcome"] == "ok"


# --- the shared client seam -------------------------------------------------


@pytest.mark.parametrize("recorded", [False, True])
async def test_analyze_document_is_unchanged_without_a_recorder(tmp_path, recorded):
    seen: list[bytes] = []

    def handler(request):
        seen.append(request.content)
        return _streaming(_ok(request))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_receipt_settings(tmp_path), http, shared_gateway_token_provider=_token)
        recorder = TransportRecorder() if recorded else None
        result = await gateway.analyze_document(
            deployment=GA, data=PDF_SMALL, content_type="application/pdf",
            **({"recorder": recorder} if recorded else {}),
        )
    assert result == {"pages": [{"index": 0, "markdown": "# Synthetic"}]}
    assert len(seen) == 1
    if recorder is not None:
        assert recorder.request_sha256 == _sha(seen[0])
        assert recorder.sends == 1


async def test_recorder_hashes_the_attempt_envelope_body(tmp_path, monkeypatch):
    seen: list[bytes] = []
    marker = b'{"attempt":"envelope"}'

    class Attempt:
        body = marker

    original = ModelGatewayClient._post

    async def with_attempt(self, client, url, **kwargs):
        kwargs["content"] = Attempt.body
        kwargs.pop("json", None)
        return await original(self, client, url, **kwargs)

    monkeypatch.setattr(ModelGatewayClient, "_post", with_attempt)
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: seen.append(request.content) or _streaming(_ok(request)),
    )) as http:
        gateway = ModelGatewayClient(_receipt_settings(tmp_path), http, shared_gateway_token_provider=_token)
        recorder = TransportRecorder()
        await gateway.analyze_document(
            deployment=GA, data=PDF_SMALL, content_type="application/pdf", recorder=recorder,
        )
    assert seen == [marker]
    assert recorder.request_sha256 == _sha(marker)
    assert recorder.request_bytes == len(marker)


async def test_probes_refuse_under_hard_quota_without_dispatch(tmp_path):
    seen: list[str] = []

    def handler(request):
        seen.append(request.url.path)
        return _streaming(httpx.Response(200, json={}, request=request))

    async def probe(enforced: bool):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            gateway = ModelGatewayClient(_receipt_settings(tmp_path), http, shared_gateway_token_provider=_token)
            gateway._hard_quota_enabled = enforced
            return await gateway.ocr_parity_probe(
                kind="g4_metered", canonical=GA, recorder=TransportRecorder(),
            )

    with pytest.raises(gateway_client.QuotaError):
        await probe(True)
    assert seen == []
    assert (await probe(False)) is not None
    assert len(seen) == 1


async def test_recorder_refuses_a_legacy_route(tmp_path):
    settings = make_settings(model_gateway_url="https://legacy.example.invalid/openai")
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: pytest.fail("legacy dispatch"),
    )) as http:
        gateway = ModelGatewayClient(settings, http)
        with pytest.raises(gateway_client.ModelGatewayError, match="shared gateway"):
            await gateway.analyze_document(
                deployment=GA, data=PDF_SMALL, content_type="application/pdf", recorder=TransportRecorder(),
            )


def test_catalog_resolves_ocr_models_to_their_canonical_names(tmp_path):
    catalog = _receipt_settings(tmp_path).gateway_consumer_catalog(load_catalog())
    assert {catalog.resolve_deployment(m).deploymentName for m in (GA, OCR4)} == {GA, OCR4}
