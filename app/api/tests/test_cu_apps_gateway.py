"""Content Understanding over the issued apps gateway route (no direct fallback).

The gateway is faked with ``httpx.MockTransport``; no network, token or model call.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest
from azure.core.credentials import AccessToken

from ai4ia_api.catalog import load_catalog
from ai4ia_api.config import GatewayAuthMode, Settings
from ai4ia_api.content_understanding.client import (
    ContentUnderstandingClient,
    ContentUnderstandingError,
)
from ai4ia_api.content_understanding.models import (
    CU_GATEWAY_MAX_UPLOAD_BYTES,
    GATEWAY_TOO_LARGE_MESSAGE,
)
from ai4ia_api.gateway.client import ModelGatewayClient
from ai4ia_api.library import ingest_factory
from ai4ia_api.library.blob_store import InMemoryBlobStore
from ai4ia_api.shared_gateway_contract import SharedGatewayManifestError
from ai4ia_api.thin_gateway_contract import load_thin_gateway_manifest
from tests.test_thin_gateway_consumer import CALLER, _manifest

PACKAGED = Path(__file__).parents[1] / "src/ai4ia_api/data/apps_gateway.json"
APPS_CALLER = "39f0bdd7-4df0-4862-858c-fd96208d87cc"
APPS_SCOPE = "api://1fbab12a-6526-44b5-ac43-b8dd54a25256/.default"
APPS_BASE = "https://ca-pegw-eus2-s7p-apps.thankfulbay-dd5d4573.eastus2.azurecontainerapps.io/ai4ia/v1"
CU = f"{APPS_BASE}/contentunderstanding"
LEGACY_CU = "https://mf-aiforia-slurmfactory-eastus2-vypvgrncoed2o.cognitiveservices.azure.com"
SUBMIT_URL = f"{CU}/analyzers/prebuilt-documentSearch:analyzeBinary?api-version=2025-11-01"
OP_URL = f"{CU}/analyzerResults/op-1?api-version=2025-11-01"
GW_IDS = {
    "x-gw-request-id": "corr-1", "apim-request-id": "prov-1", "x-gw-partition": "ai4ia",
    "x-gw-model": "content-understanding", "x-gw-operation": "cu-analyze-binary",
    "x-gw-attempts": "1", "x-gw-upstream-content-length": "512",
}


def _settings(**changes) -> Settings:
    """The live posture: apps lane on, legacy direct CU URL and key still in the env."""
    values: dict = {
        "env": "dev", "auth_provider": "entra",
        "AZURE_CLIENT_ID": APPS_CALLER, "apps_gateway_enabled": True,
        "document_understanding_enabled": True, "cu_preview_enabled": True,
        "cu_base_url": LEGACY_CU, "cu_auth_mode": "api_key", "cu_api_key": "legacy-cu-key",
        "cu_poll_interval_seconds": 0.0, "cu_max_poll_seconds": 30.0,
    }
    return Settings(_env_file=None, **{**values, **changes})


class _Tokens:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self) -> str:
        self.calls += 1
        return f"lane-token-{self.calls}"


class _Gateway:
    def __init__(self, routes):
        self.routes = list(routes)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes.pop(0)
        if isinstance(route, Exception):
            raise route
        return route


def _submitted(location: str | None = OP_URL, **headers) -> httpx.Response:
    values = {**GW_IDS, **headers}
    if location is not None:
        values["operation-location"] = location
    return httpx.Response(202, headers=values)


async def _run(routes, call, *, settings=None, tokens=None, sleeps=None):
    gateway = _Gateway(routes)
    tokens = tokens or _Tokens()
    async with httpx.AsyncClient(transport=httpx.MockTransport(gateway)) as http:
        client = ContentUnderstandingClient(
            settings or _settings(), http_client=http, token_provider=tokens,
        )

        async def sleep(seconds: float) -> None:
            if sleeps is not None:
                sleeps.append(seconds)

        try:
            result = await call(client, sleep)
        except ContentUnderstandingError as exc:
            result = exc
    return result, gateway.requests, tokens


def _analyze(data=b"%PDF-1.7 synthetic", content_type="application/pdf"):
    return lambda client, sleep: client.analyze(
        "prebuilt-documentSearch", data, content_type, api_version="2025-11-01", sleep=sleep,
    )


def test_packaged_manifest_overrides_the_retained_direct_cu_configuration():
    settings = _settings()
    assert json.loads(PACKAGED.read_text(encoding="utf-8"))["contentUnderstandingPath"] == (
        "/contentunderstanding"
    )
    assert settings.apps_content_understanding_enabled
    assert settings.cu_base_url == APPS_BASE
    assert settings.cu_api_key is None
    assert settings.cu_auth_mode is GatewayAuthMode.bearer
    assert settings.document_upload_limit_bytes == CU_GATEWAY_MAX_UPLOAD_BYTES == 44_040_192


def test_non_apps_mode_keeps_the_direct_cu_configuration():
    settings = Settings(
        _env_file=None, env="local", cu_base_url=LEGACY_CU,
        cu_auth_mode="api_key", cu_api_key="legacy-cu-key",
    )
    assert not settings.apps_content_understanding_enabled
    assert settings.cu_base_url == LEGACY_CU and settings.cu_api_key == "legacy-cu-key"
    assert settings.document_upload_limit_bytes == 50_000_000


@pytest.mark.parametrize("path", ["/contentunderstanding/", "/documentintelligence", ""])
def test_manifest_requires_the_exact_content_understanding_path(path):
    raw = json.dumps(_manifest(contentUnderstandingPath=path))
    with pytest.raises(SharedGatewayManifestError, match="exact Content Understanding path"):
        load_thin_gateway_manifest(raw, api_identity_client_id=CALLER)


def test_apps_client_never_builds_a_cognitive_services_credential():
    with pytest.raises(RuntimeError, match="apps-lane token provider"):
        ContentUnderstandingClient(_settings())


async def test_lane_token_uses_the_apps_identity_and_scope_and_renews(monkeypatch):
    clients, scopes = [], []

    class Credential:
        def __init__(self, *, client_id):
            clients.append(client_id)

        async def get_token(self, *scope, **_kwargs):
            scopes.append(scope)
            # Inside the refresh window, so every request renews.
            return AccessToken(f"lane-{len(scopes)}", 1)

        async def close(self):
            pass

    monkeypatch.setattr("azure.identity.aio.ManagedIdentityCredential", Credential)
    provider = ModelGatewayClient(_settings()).apps_content_understanding_token_provider()
    assert [await provider(), await provider()] == ["lane-1", "lane-2"]
    assert clients == [APPS_CALLER]
    assert scopes == [(APPS_SCOPE,), (APPS_SCOPE,)]


def test_ingest_factory_wires_the_gateway_route_not_the_legacy_url(monkeypatch):
    tokens = _Tokens()

    class Gateway:
        def apps_content_understanding_token_provider(self):
            return tokens

    settings = _settings()
    monkeypatch.setattr(Settings, "validate_document_search", lambda *_args: None)
    monkeypatch.setattr(ingest_factory, "_build_blob_store", lambda _s: InMemoryBlobStore())
    monkeypatch.setattr(ingest_factory, "_build_chunk_store", lambda _s: None)
    ingestor = ingest_factory.build_document_ingestor(
        settings, library=object(), gateway=Gateway(), catalog=load_catalog(), usage=object(),
    )
    client = ingestor._cu
    assert isinstance(client, ContentUnderstandingClient) and client.gateway
    assert client._token_provider is tokens and client._api_key is None
    assert client.submit_url("prebuilt-documentSearch") == SUBMIT_URL


async def test_submit_and_poll_to_succeeded_with_exact_wire_and_metadata_evidence(caplog):
    caplog.set_level(logging.INFO, logger="ai4ia_api.content_understanding.client")
    data = b"%PDF-1.7 synthetic one-page"
    sleeps: list[float] = []
    running = httpx.Response(
        200, headers={**GW_IDS, "retry-after": "3"}, json={"id": "op-1", "status": "Running"},
    )
    done = httpx.Response(200, headers=GW_IDS, json={
        "id": "op-1", "status": "Succeeded", "usage": {"documentPagesMinimal": 1},
        "result": {"contents": [{"markdown": "secret document text"}]},
    })
    result, requests, tokens = await _run(
        [_submitted(), running, done], _analyze(data), sleeps=sleeps,
    )

    assert result.succeeded and result.markdown == "secret document text"
    submit, *polls = requests
    assert str(submit.url) == SUBMIT_URL and submit.method == "POST"
    assert submit.content == data
    assert submit.headers["content-type"] == "application/pdf"
    assert submit.headers["content-length"] == str(len(data))
    assert "transfer-encoding" not in submit.headers
    assert "content-encoding" not in submit.headers
    assert "ocp-apim-subscription-key" not in submit.headers
    assert submit.headers["authorization"] == "Bearer lane-token-1"
    assert [(p.method, str(p.url)) for p in polls] == [("GET", OP_URL)] * 2
    assert [p.headers["authorization"] for p in polls] == [
        "Bearer lane-token-2", "Bearer lane-token-3",
    ]
    assert all(r.url.host != "mf-aiforia-slurmfactory-eastus2-vypvgrncoed2o.cognitiveservices.azure.com"
               for r in requests)
    assert sleeps == [3.0] and tokens.calls == 3
    logged = " ".join(
        record.getMessage() for record in caplog.records
        if record.name == "ai4ia_api.content_understanding.client"
    )
    for expected in ("'phase': 'submit'", "'phase': 'final_poll'", "'gwRequestId': 'corr-1'",
                     "'apimRequestId': 'prov-1'", "'gwOperation': 'cu-analyze-binary'",
                     f"'bytes': {len(data)}", "'pollCount': 2", "'terminalState': 'Succeeded'",
                     "'usagePresent': True", "'operationLocationOrigin': 'https://ca-pegw"):
        assert expected in logged, expected
    for forbidden in ("secret document text", "lane-token", "synthetic one-page", "analyzerResults"):
        assert forbidden not in logged


async def test_inclusive_upload_cap_sends_the_boundary_and_refuses_one_more_byte():
    boundary = b"\0" * CU_GATEWAY_MAX_UPLOAD_BYTES
    done = httpx.Response(200, json={"id": "op-1", "status": "Succeeded"})
    result, requests, _ = await _run([_submitted(), done], _analyze(boundary))
    assert result.succeeded
    assert requests[0].headers["content-length"] == str(CU_GATEWAY_MAX_UPLOAD_BYTES)

    over, requests, tokens = await _run([], _analyze(boundary + b"\0"))
    assert isinstance(over, ContentUnderstandingError) and over.status_code == 413
    assert over.detail == GATEWAY_TOO_LARGE_MESSAGE
    assert requests == [] and tokens.calls == 0

    empty, requests, tokens = await _run([], _analyze(b""))
    assert isinstance(empty, ContentUnderstandingError) and empty.status_code == 422
    assert requests == [] and tokens.calls == 0


@pytest.mark.parametrize("content_type", ["multipart/form-data; boundary=x", "pdf", "a/b\r\nX: y"])
async def test_non_raw_media_types_are_refused_before_egress(content_type):
    result, requests, tokens = await _run([], _analyze(content_type=content_type))
    assert isinstance(result, ContentUnderstandingError) and result.status_code == 415
    assert requests == [] and tokens.calls == 0


@pytest.mark.parametrize("location", [
    None,
    f"{LEGACY_CU}/contentunderstanding/analyzerResults/op-1?api-version=2025-11-01",
    OP_URL.replace("https://", "http://"),
    OP_URL.replace("https://", "https://user:pw@"),
    OP_URL.replace(".io/", ".io:8443/"),
    OP_URL.replace(".io/", ".io.evil.example/"),
    OP_URL.replace("/ai4ia/v1/", "/docex/v1/"),
    OP_URL.replace("analyzerResults/op-1", "analyzerResults/op-1/files/x"),
    OP_URL.replace("analyzerResults/op-1", "analyzerResults/..%2Fanalyzers"),
    OP_URL + "&api-version=2026-06-01-preview",
    OP_URL + "&x=1",
    OP_URL.replace("2025-11-01", "2024-12-01-preview"),
    OP_URL + "#frag",
    OP_URL.replace("analyzerResults", "analyzerresults"),
])
async def test_missing_or_foreign_operation_location_is_never_polled(location):
    result, requests, tokens = await _run([_submitted(location)], _analyze())
    assert isinstance(result, ContentUnderstandingError) and result.status_code == 502
    assert "not polled" in result.detail
    assert len(requests) == 1 and tokens.calls == 1


async def test_removed_operation_location_marker_is_refused():
    response = _submitted(None, **{"x-gw-operation-location": "removed"})
    result, requests, _ = await _run([response], _analyze())
    assert isinstance(result, ContentUnderstandingError) and "removed" in result.detail
    assert len(requests) == 1


async def test_redirects_are_refused_not_followed():
    redirect = httpx.Response(307, headers={"location": f"{LEGACY_CU}/contentunderstanding/x"})
    result, requests, _ = await _run([redirect], _analyze())
    assert isinstance(result, ContentUnderstandingError) and "redirect" in result.detail
    assert len(requests) == 1


@pytest.mark.parametrize("response", [
    httpx.Response(502, headers={"x-gw-error": "upstream_unavailable", "apim-request-id": "p"}),
    httpx.Response(504, headers={"x-gw-error": "upstream_timeout", "apim-request-id": "p"}),
    httpx.ReadTimeout("synthetic"),
    httpx.RemoteProtocolError("synthetic"),
])
async def test_lost_submit_outcome_is_unknown_and_never_resent(response):
    result, requests, _ = await _run([response], _analyze())
    assert isinstance(result, ContentUnderstandingError) and result.outcome_unknown
    assert "outcome unknown, not resent" in result.detail
    assert len(requests) == 1


@pytest.mark.parametrize(("status", "code", "text"), [
    (503, "content_understanding_disabled", "not enabled on the gateway"),
    (403, "caller_not_authorized", "caller_not_authorized"),
    (404, "operation_not_enabled", "operation_not_enabled"),
    (400, "unsupported_query", "unsupported_query"),
    (411, "length_required", "length_required"),
    (413, "request_too_large", "44,040,192 bytes"),
    (415, "unsupported_content_encoding", "unsupported_content_encoding"),
    (418, "something_new", "code=unrecognized"),
])
async def test_gateway_errors_are_explicit_with_no_direct_fallback(status, code, text):
    response = httpx.Response(status, headers={"x-gw-error": code, "x-gw-request-id": "corr"})
    result, requests, _ = await _run([response], _analyze())
    assert isinstance(result, ContentUnderstandingError) and result.status_code == status
    assert text in result.detail and not result.outcome_unknown
    assert len(requests) == 1 and requests[0].url.host != "mf-aiforia-slurmfactory-eastus2-vypvgrncoed2o.cognitiveservices.azure.com"


async def test_token_rejection_and_provider_errors_pass_through_safely():
    rejected, _, _ = await _run([httpx.Response(401)], _analyze())
    assert rejected.status_code == 401 and "lane token" in rejected.detail
    provider = httpx.Response(
        400, headers={"apim-request-id": "p"},
        json={"error": {"code": "InvalidContent", "message": "echoes secret document text"}},
    )
    result, _, _ = await _run([provider], _analyze())
    assert result.status_code == 400 and "InvalidContent" in result.detail
    assert "secret" not in result.detail


async def test_token_failure_sends_nothing():
    class Broken:
        async def __call__(self):
            raise OSError("imds unavailable")

    result, requests, _ = await _run([], _analyze(), tokens=Broken())
    assert isinstance(result, ContentUnderstandingError) and result.status_code == 503
    assert requests == []


async def test_idempotent_poll_retries_with_a_fresh_token_after_predispatch_503():
    not_ready = httpx.Response(503, headers={"retry-after": "0"})
    done = httpx.Response(200, json={"id": "op-1", "status": "Succeeded"})
    result, requests, _ = await _run([_submitted(), not_ready, done], _analyze())
    assert result.succeeded
    assert [r.method for r in requests] == ["POST", "GET", "GET"]
    assert requests[1].headers["authorization"] != requests[2].headers["authorization"]


async def test_poll_deadline_is_bounded():
    running = httpx.Response(200, json={"id": "op-1", "status": "Running"})
    result, requests, _ = await _run(
        [_submitted(), running], _analyze(), settings=_settings(cu_max_poll_seconds=0.0),
    )
    assert isinstance(result, ContentUnderstandingError) and result.status_code == 408
    assert len(requests) == 2


async def test_inline_and_analyzer_get_use_only_issued_operations():
    inline = httpx.Response(200, json={"status": "Succeeded", "result": {"contents": []}})
    result, requests, _ = await _run([inline], lambda client, _sleep: client.analyze_inline(
        "prebuilt-read", b"%PDF", "application/pdf", allow_input_truncation=False,
    ))
    assert result.succeeded
    assert str(requests[0].url) == (
        f"{CU}/analyzers/prebuilt-read:analyzeBinaryInline"
        "?api-version=2026-06-01-preview&allowInputTruncation=false"
    )
    assert requests[0].headers["content-length"] == "4"

    analyzer = httpx.Response(200, json={"analyzerId": "prebuilt-read"})
    body, requests, _ = await _run([analyzer], lambda client, _sleep: client.get_analyzer(
        "prebuilt-read",
    ))
    assert body == {"analyzerId": "prebuilt-read"}
    assert (requests[0].method, str(requests[0].url)) == (
        "GET", f"{CU}/analyzers/prebuilt-read?api-version=2025-11-01",
    )


async def test_unissued_api_version_or_analyzer_id_never_leaves_the_app():
    result, requests, _ = await _run([], lambda client, sleep: client.analyze(
        "prebuilt-read", b"x", "application/pdf", api_version="2024-12-01-preview", sleep=sleep,
    ))
    assert isinstance(result, ContentUnderstandingError) and result.status_code == 400
    assert requests == []
    with pytest.raises(ValueError):
        ContentUnderstandingClient(_settings(), token_provider=_Tokens()).submit_url(".hidden")
