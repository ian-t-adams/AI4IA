"""The apps switch owns every model dispatch, with a reversible legacy posture."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict

import httpx
import pytest

from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.response_metadata import (
    capture_gateway_response_metadata, gateway_dispatch_started, gateway_response_received,
)
from ai4ia_api.gateway.client import ClaudeMessagesError, ModelGatewayClient, ModelGatewayError
from ai4ia_api.gateway.client import GatewayRequest
from ai4ia_api.thin_gateway_contract import load_thin_gateway_manifest
from ai4ia_api.config import Settings
from ai4ia_api import gateway_discovery
from ai4ia_api.gateway_discovery import RELEASE_HOLDS, load_gateway_consumer_catalog
from ai4ia_api.admin_pending import admin_pending_scope
from tests.test_thin_gateway_consumer import AUDIENCE, BASE, _settings, _token, _manifest


_RESPONSE_HEADERS = {
    "x-gw-request-id": "synthetic-gateway-request",
    "apim-request-id": "synthetic-apim-request",
    "x-gw-partition": "ai4ia",
    "x-gw-model": "synthetic-model",
}
_CLAUDE_MODEL = "claude-sonnet-5"
_CLAUDE_GLOBAL = "claude-sonnet-5--global"
_CLAUDE_PLACEMENTS = {
    "claude-sonnet-5": {"global", "us-data-zone"},
    "claude-sonnet-5-5": {"global", "us-data-zone"},
    "claude-opus-5-5": {"global", "us-data-zone"},
    "claude-haiku-5-5": {"global", "us-data-zone"},
    "claude-opus-5": {"us-data-zone"},
}
# Packaged placements: Sonnet 5 Global is qualified; four more are pending proof
# (admin-only). Exactly one placement per model, never a fallback pair.
_CLAUDE_QUALIFIED = {("claude-sonnet-5", "global")}
_CLAUDE_PENDING = {
    ("claude-sonnet-5-5", "global"), ("claude-opus-5-5", "global"),
    ("claude-haiku-5-5", "global"), ("claude-opus-5", "us-data-zone"),
}
_CLAUDE_PROJECTED = _CLAUDE_QUALIFIED | _CLAUDE_PENDING
_CLAUDE_REPLY = {
    "type": "message",
    "model": _CLAUDE_MODEL,
    "content": [
        {"type": "thinking", "thinking": "synthetic hidden provider content"},
        {"type": "text", "text": "synthetic answer"},
    ],
    "usage": {"input_tokens": 12, "output_tokens": 4},
    "stop_reason": "max_tokens",
}


def _apps_settings(tmp_path, *, manifest_changes=None, **changes):
    manifest = _manifest(
        models={
            "gpt-5.4": "gpt-5-4", "gpt-6-astra": "gpt-6-astra",
            "gpt-image-2": "gpt-image-2", "MAI-Image-2.6": "mai-image-2-6",
            "text-embedding-3-large": "text-embedding-3-large",
        },
        modelOperations={
            "gpt-5.4": ["/chat/completions"], "gpt-6-astra": ["/responses"],
            "gpt-image-2": ["/images/generations"], "MAI-Image-2.6": ["/mai/images/generations"],
            "text-embedding-3-large": ["/embeddings"],
        },
    )
    manifest.update(manifest_changes or {})
    path = tmp_path / "apps.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return _settings(**{
        "apps_gateway_enabled": True, "apps_gateway_config_path": str(path),
        "realtime_enabled": True, "image_editing_enabled": True, **changes,
    })


def _claude_settings(tmp_path, **changes):
    return _apps_settings(tmp_path, manifest_changes={
        "claudeMessages": {_CLAUDE_MODEL: {"global": True, "us-data-zone": False}},
    }, **changes)


@pytest.mark.parametrize("streaming,placement,max_cap", [
    (False, "global", None), (True, "global", None), (False, "us-data-zone", 2048),
])
async def test_claude_messages_wire_contract_and_stream_facade(tmp_path, streaming, placement, max_cap):
    requests = []
    scopes = []

    async def token(scope):
        scopes.append(scope)
        return "synthetic-app-identity"

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=_CLAUDE_REPLY)

    settings = _claude_settings(
        tmp_path, apps_gateway_claude_unqualified_placements_enabled=placement == "us-data-zone",
        **({"apps_gateway_claude_max_tokens": max_cap} if max_cap is not None else {}),
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), timeout=0.1, follow_redirects=True,
    ) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=token)
        options = {
            "deployment": f"{_CLAUDE_MODEL}--{placement}",
            "messages": [{"role": "user", "content": "synthetic café"}],
            "params": {"model": "forged-model", "stream": True, "max_tokens": 5000},
            "api": "anthropic",
        }
        if streaming:
            chunks = [chunk async for chunk in gateway.stream(**options)]
            assert chunks[0].delta == "synthetic answer"
            assert json.loads(chunks[0].raw)["choices"][0]["finish_reason"] == "length"
            assert chunks[-1].done and chunks[-1].incomplete
            usage = chunks[-1].usage
            assert "hidden provider content" not in chunks[0].raw
        else:
            result = await gateway.complete(**options)
            assert result["choices"] == [{
                "message": {"role": "assistant", "content": "synthetic answer"},
                "finish_reason": "length",
            }]
            assert result["_responses_status"] == "incomplete"
            usage = result["usage"]
    assert usage is not None and usage["total_tokens"] == 16
    assert scopes == [f"{AUDIENCE}/.default"]
    request, = requests
    assert request.method == "POST" and str(request.url) == f"{BASE}/messages"
    assert request.headers.get_list("x-claude-placement") == [placement]
    assert request.headers["authorization"] == "Bearer synthetic-app-identity"
    assert request.headers["anthropic-version"] == "2023-06-01"
    assert request.headers["content-type"] == "application/json"
    assert int(request.headers["content-length"]) == len(request.content)
    assert not ({"s7p-key", "x-api-key", "transfer-encoding", "content-encoding"} & set(request.headers))
    assert request.extensions["timeout"] == {"connect": 150.0, "read": 240.0, "write": 150.0, "pool": 150.0}
    body = json.loads(request.content)
    assert body["model"] == _CLAUDE_MODEL and body["stream"] is False
    assert body["max_tokens"] == (1024 if max_cap is None else max_cap)
    assert body["messages"] == [{"role": "user", "content": [{"type": "text", "text": "synthetic café"}]}]


@pytest.mark.parametrize("status,reason,detail", [
    (400, "explicit_placement_required", "requires an explicit model placement"),
    (403, "model_placement_not_granted", "model and placement are not available"),
    (403, "bridge_caller_or_operation_not_authorized", "not authorized for this application"),
    (403, "quota_exceeded", "gateway quota has been exhausted"),
    (403, "synthetic-secret-denial", "not authorized for this model"),
    (408, None, "timed out; the outcome is unknown"),
    (411, None, "request framing"),
    (413, None, "size limit"),
    (415, None, "request format"),
    (429, None, "request failed"),
    (503, "claude_bridge_disabled", "disabled at the gateway"),
    (503, None, "outcome is unknown"),
    (307, None, "outcome is unknown"),
    (200, None, "outcome is unknown"),
    ("timeout", None, "timed out; the outcome is unknown"),
    ("dropped", None, "outcome is unknown"),
])
async def test_claude_errors_are_terminal_and_body_independent(tmp_path, caplog, status, reason, detail):
    requests = []

    class Unreadable(httpx.AsyncByteStream):
        async def __aiter__(self):
            pytest.fail("A Claude error body must not be read.")
            yield b"unreachable"

    def handler(request):
        requests.append(request)
        if status == "timeout":
            raise httpx.ReadTimeout("synthetic-secret-transport", request=request)
        if status == "dropped":
            raise httpx.ReadError("synthetic-secret-transport", request=request)
        headers = {
            **_RESPONSE_HEADERS, "request-id": "synthetic-provider-request",
            "location": "https://redirect.example.invalid/v1/messages", "retry-after": "9",
        }
        if reason is not None:
            headers["x-bridge-deny-reason"] = reason
        if status == 200:
            return httpx.Response(status, headers=headers, json={
                "type": "error", "error": {"message": "synthetic-secret-body"},
            })
        return httpx.Response(status, headers=headers, stream=Unreadable())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as http:
        gateway = ModelGatewayClient(_claude_settings(tmp_path), http, shared_gateway_token_provider=_token)
        with pytest.raises(ClaudeMessagesError, match=detail) as exc:
            await gateway.complete(
                deployment=_CLAUDE_GLOBAL, messages=[{"role": "user", "content": "synthetic-secret-prompt"}],
            )
    assert len(requests) == 1
    assert exc.value.shared_gateway
    assert exc.value.status_code == {307: 502, 200: 502, "timeout": 504, "dropped": 502}.get(status, status)
    if "outcome is unknown" in detail:
        assert "may have been billed" in exc.value.detail
    assert "synthetic-secret" not in str(exc.value) + caplog.text
    if isinstance(status, int) and status != 200:
        assert "synthetic-gateway-request" in caplog.text
        assert "synthetic-apim-request" in caplog.text
        assert "synthetic-provider-request" in caplog.text
    if reason is not None:
        expected = "unrecognized" if reason == "synthetic-secret-denial" else reason
        assert f"bridge_deny_reason={expected}" in caplog.text
    if status == 429:
        assert exc.value.retry_after_seconds == 9
        assert "9 seconds" in exc.value.shared_throttling_message


@pytest.mark.parametrize("denied", [False, True])
async def test_claude_size_guard_checks_exact_serialized_bytes(tmp_path, denied):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=_CLAUDE_REPLY)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_claude_settings(tmp_path), http, shared_gateway_token_provider=_token)
        message = {"role": "user", "content": "a"}
        request = gateway.build_anthropic_request(deployment=_CLAUDE_GLOBAL, messages=[message])
        overhead = len(json.dumps(request.json, separators=(",", ":"), ensure_ascii=False).encode())
        message["content"] += "a" * (1024 * 1024 - overhead - 2) + "é" + "a" * denied
        call = gateway.complete(deployment=_CLAUDE_GLOBAL, messages=[message])
        if denied:
            with pytest.raises(ModelGatewayError, match="1 MiB"):
                await call
            assert not requests
        else:
            await call
            assert len(requests[0].content) == 1024 * 1024


@pytest.mark.parametrize("placement,settings_override,admitted", [
    ("global", {}, True),
    ("global", {"apps_gateway_claude_messages_enabled": False}, False),
    ("us-data-zone", {}, False),
    ("us-data-zone", {"apps_gateway_claude_unqualified_placements_enabled": True}, True),
    ("global", {"data_residency": "us"}, False),
    ("us-data-zone", {"data_residency": "us", "apps_gateway_claude_unqualified_placements_enabled": True}, True),
    ("", {}, False),
])
async def test_claude_placement_and_residency_gates(tmp_path, placement, settings_override, admitted):
    sent = []

    async def token(scope):
        sent.append(scope)
        return await _token(scope)

    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=_CLAUDE_REPLY),
    )) as http:
        settings = _claude_settings(tmp_path, **settings_override)
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=token)
        deployment = f"{_CLAUDE_MODEL}--{placement}" if placement else _CLAUDE_MODEL
        call = gateway.complete(deployment=deployment, messages=[])
        if admitted:
            await call
        else:
            with pytest.raises(ModelGatewayError, match="not available|strict mode"):
                await call
    assert len(sent) == int(admitted)


@pytest.mark.parametrize("bad_grants", [
    {"claude-sonnet-5": {"Global": True}},
    {"claude-sonnet-5": {"global": 1}},
    {"claude-sonnet-5": {}},
    {"claude-sonnet-5-dz": {"us-data-zone": True}},
    {"claude-opus-4-8": {"global": True}},
    {"claude-opus-5": {"global": True}},
])
def test_claude_manifest_refuses_invalid_or_unissued_placements(tmp_path, bad_grants):
    with pytest.raises((RuntimeError, ValueError), match="Claude Messages"):
        settings = _apps_settings(tmp_path, manifest_changes={"claudeMessages": bad_grants})
        settings.validate_shared_gateway_catalog()


@pytest.mark.parametrize("kind,size,admitted", [
    ("depth", 60, True), ("depth", 61, False),
    ("tokens", 32_700, True), ("tokens", 33_000, False),
])
async def test_claude_bounds_tool_schema_json_before_sending(tmp_path, kind, size, admitted):
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json=_CLAUDE_REPLY)

    schema = {"type": "object"}
    if kind == "depth":
        for _ in range(size):
            schema = {"not": schema}
    else:
        schema["enum"] = [0] * size
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        gateway = ModelGatewayClient(_claude_settings(tmp_path), http, shared_gateway_token_provider=_token)
        call = gateway.complete(
            deployment=_CLAUDE_GLOBAL, messages=[], params={
                "tools": [{"type": "function", "function": {"name": "synthetic", "parameters": schema}}],
            },
        )
        if admitted:
            await call
        else:
            with pytest.raises(ClaudeMessagesError) as error:
                await call
            assert error.value.status_code == (400 if kind == "depth" else 413)
    assert len(seen) == int(admitted)


async def test_claude_default_transport_does_not_retry_connect_failure(tmp_path, monkeypatch):
    from httpcore import AnyIOBackend, ConnectError

    addresses = []

    async def fail_connect(self, host, port, **kwargs):
        addresses.append((host, port))
        raise ConnectError("synthetic transport failure")

    monkeypatch.setattr(AnyIOBackend, "connect_tcp", fail_connect)
    gateway = ModelGatewayClient(_claude_settings(tmp_path), shared_gateway_token_provider=_token)
    with pytest.raises(ClaudeMessagesError, match="outcome is unknown"):
        await gateway.complete(deployment=_CLAUDE_GLOBAL, messages=[])
    assert addresses == [("gateway.example.invalid", 443)]


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("bridge_status,tools", [(200, False), (429, False), (429, True)])
async def test_chat_route_keeps_claude_receipt_usage_stop_and_safe_throttle(
    tmp_path, streaming, bridge_status, tools,
):
    from ai4ia_api.auth.base import AuthenticatedUser
    from ai4ia_api.auth.dependencies import get_current_user
    from ai4ia_api.main import create_app

    calls = []

    def handle(request):
        calls.append(request)
        if bridge_status == 429:
            return httpx.Response(429, text="synthetic private denial", headers={"retry-after": "9"})
        return httpx.Response(200, json=_CLAUDE_REPLY)

    app = create_app(_claude_settings(tmp_path))
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(handle)) as native,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as browser,
    ):
        gateway = app.state.gateway
        gateway._http = native
        gateway._shared_token_provider = _token
        created = await browser.post("/api/sessions", json={"model": _CLAUDE_MODEL})
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        response = await browser.post("/api/chat", json={
            "sessionId": sid, "content": "@analyst Calculate 6*7" if tools else "synthetic message",
            "stream": streaming, "allowTools": tools, "allowAutomaticMemory": False,
        })
        assert len(calls) == 1
        wire = json.loads(calls[0].content)
        assert wire["stream"] is False and ("tools" in wire) is tools
        if bridge_status == 429:
            assert "synthetic private denial" not in response.text
            assert "9 seconds" in response.text
            if streaming:
                assert response.status_code == 200 and '"retryAfterSeconds": 9' in response.text
            else:
                assert response.status_code == 429 and response.headers["retry-after"] == "9"
            return
        assert response.status_code == 200, response.text
        assert "synthetic answer" in response.text
        messages = await browser.get(f"/api/sessions/{sid}/messages")
        assert messages.status_code == 200, messages.text
        saved = next(
            message["executionReceipt"] for message in messages.json() if message["role"] == "assistant"
        )
        call, = saved["runtime"]["modelCalls"]
        assert call["responseModel"]["status"] == "reported"
        assert call["responseModel"]["modelId"] == _CLAUDE_MODEL
        assert call["parameters"]["maxOutputTokens"] == 1024
        assert call["promptTokens"] == 12 and call["completionTokens"] == 4
        assert call["cost"]["estCostMicroUsd"] is None


@pytest.mark.parametrize("flag", [
    "claude_enabled", "claude_external_enabled", "claude_gateway_enabled",
    "shared_gateway_claude_messages_enabled",
])
def test_strict_gateway_refuses_legacy_claude_flags(flag):
    settings = _settings(shared_gateway_strict=True, **{flag: True})
    with pytest.raises(RuntimeError, match="legacy"):
        settings.validate_shared_gateway()


def _ocr_settings(tmp_path, model="mistral-ocr-4-0", **changes):
    manifest = _manifest(
        models={model: model},
        modelOperations={model: ["/deployments/{deployment}/document/ocr"]},
    )
    path = tmp_path / "ocr.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return _settings(**{
        "apps_gateway_enabled": True, "apps_gateway_config_path": str(path), **changes,
    })


async def _packaged_ocr_token(scope):
    assert scope == "api://1fbab12a-6526-44b5-ac43-b8dd54a25256/.default"
    return "synthetic-bearer"


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("scope", [None, "chat", "images", "embeddings", "document_processing", "document_ocr"])
@pytest.mark.parametrize("size", [1_048_576, 1_048_577, 44_040_192, 44_040_193])
def test_ocr_body_size_exact_boundaries_without_large_allocations(tmp_path, enabled, scope, size):
    gateway = ModelGatewayClient(_ocr_settings(
        tmp_path, apps_gateway_document_ocr_large_body_enabled=enabled,
    ), shared_gateway_token_provider=_token)
    limit = 44_040_192 if enabled and scope == "document_ocr" else 1_048_576
    if size <= limit:
        gateway._validate_apps_gateway_body_size(size, scope=scope)
    else:
        with pytest.raises(ModelGatewayError) as error:
            gateway._validate_apps_gateway_body_size(size, scope=scope)
        assert error.value.status_code == 413
        assert error.value.shared_gateway
        assert not error.value.provider_responded
        assert error.value.detail == (
            f"Apps gateway request exceeds the {'42' if limit == 44_040_192 else '1'} MiB limit."
        )


@pytest.mark.parametrize("configured", [None, False, True])
@pytest.mark.parametrize("issued", [False, True])
def test_ocr_large_body_setting_follows_issuance_with_explicit_override(tmp_path, configured, issued):
    settings_factory = _ocr_settings if issued else _apps_settings
    overrides = {} if configured is None else {"apps_gateway_document_ocr_large_body_enabled": configured}
    settings = settings_factory(tmp_path, **overrides)
    assert settings.apps_gateway_document_ocr_large_body_enabled is (
        issued if configured is None else configured
    )


@pytest.mark.parametrize("configured", ["false", "true"])
def test_ocr_large_body_setting_reads_environment(tmp_path, monkeypatch, configured):
    monkeypatch.setenv("AI4IA_APPS_GATEWAY_DOCUMENT_OCR_LARGE_BODY_ENABLED", configured)
    assert _ocr_settings(tmp_path).apps_gateway_document_ocr_large_body_enabled is (configured == "true")


@pytest.mark.parametrize("model", ["mistral-document-ai-2512", "mistral-ocr-4-0"])
@pytest.mark.parametrize("enabled", [None, False, True])
@pytest.mark.parametrize("content_type,url_key", [
    ("application/pdf", "document_url"), ("image/png", "image_url"),
])
async def test_packaged_ocr_uses_canonical_path_and_body_with_existing_timeout(
    model, enabled, content_type, url_key,
):
    from ai4ia_api.library.mistral_document import MistralDocumentClient

    requests = []
    sizes = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"pages": [{"markdown": "# Synthetic"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        overrides = {} if enabled is None else {"apps_gateway_document_ocr_large_body_enabled": enabled}
        settings = _packaged_settings(**overrides)
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_packaged_ocr_token)
        validate = gateway._validate_apps_gateway_body_size

        def capture(size, *, scope):
            sizes.append((size, scope))
            validate(size, scope=scope)

        gateway._validate_apps_gateway_body_size = capture
        client = MistralDocumentClient(gateway, settings.gateway_consumer_catalog(load_catalog()))
        result, option = await client.analyze(model, b"%PDF", content_type)
        assert option.deploymentName == model
    assert result.raw == {"pages": [{"markdown": "# Synthetic"}]}
    assert len(requests) == 1
    manifest = json.loads(settings.shared_gateway_activation_manifest)
    assert str(requests[0].url) == f"{manifest['baseUrl']}/deployments/{model}/document/ocr"
    assert requests[0].method == "POST"
    assert not requests[0].url.query
    assert json.loads(requests[0].content) == {
        "model": model,
        "document": {"type": url_key, url_key: f"data:{content_type};base64,JVBERg=="},
        "include_image_base64": False, "table_format": "markdown",
    }
    assert requests[0].headers["authorization"] == "Bearer synthetic-bearer"
    assert requests[0].headers["content-type"] == "application/json"
    assert int(requests[0].headers["content-length"]) == len(requests[0].content)
    assert "transfer-encoding" not in requests[0].headers
    assert "content-encoding" not in requests[0].headers
    assert set(requests[0].extensions["timeout"].values()) == {180.0}
    assert sizes == [(len(requests[0].content), "document_ocr")]


@pytest.mark.parametrize("missing", ["model", "operation", "allowlist", "legacy_name"])
async def test_ocr_large_body_setting_cannot_admit_an_unissued_route(tmp_path, missing):
    requests = []
    settings = _ocr_settings(tmp_path, apps_gateway_document_ocr_large_body_enabled=True)
    if missing == "model":
        settings = _apps_settings(tmp_path, apps_gateway_document_ocr_large_body_enabled=True)
    elif missing in {"operation", "allowlist"}:
        path = tmp_path / "ocr.json"
        manifest = json.loads(path.read_text())
        if missing == "operation":
            manifest["modelOperations"]["mistral-ocr-4-0"] = ["/chat/completions"]
        else:
            del manifest["modelOperations"]
        settings = settings.model_copy(update={
            "shared_gateway_activation_manifest": json.dumps(manifest),
        })
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: requests.append(request) or httpx.Response(200, json={"pages": []}),
    )) as http:
        with pytest.raises((ModelGatewayError, RuntimeError)):
            gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
            await gateway.analyze_document(
                deployment=(
                    "mistral-ocr-4-0-slurmfactory-eastus2-glbl" if missing == "legacy_name"
                    else "mistral-ocr-4-0"
                ),
                data=b"%PDF", content_type="application/pdf",
            )
    assert requests == []


@pytest.mark.parametrize("enabled", [None, False, True])
async def test_ocr_large_body_gate_is_enforced_at_actual_dispatch(enabled):
    requests = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: requests.append(request) or httpx.Response(200, json={"pages": []}),
    )) as http:
        overrides = {} if enabled is None else {"apps_gateway_document_ocr_large_body_enabled": enabled}
        gateway = ModelGatewayClient(
            _packaged_settings(**overrides), http, shared_gateway_token_provider=_packaged_ocr_token,
        )
        call = gateway.analyze_document(
            deployment="mistral-ocr-4-0", data=b"x" * (768 * 1024),
            content_type="application/pdf",
        )
        if enabled is not False:
            await call
            assert len(requests) == 1
            assert len(requests[0].content) > 1024 * 1024
        else:
            with pytest.raises(ModelGatewayError) as error:
                await call
            assert error.value.status_code == 413
            assert not error.value.provider_responded
            assert requests == []


async def test_ocr_full_30_mib_source_reaches_offline_transport(tmp_path, record_property):
    sizes = []

    def handler(request):
        sizes.append(len(request.content))
        return httpx.Response(200, json={"pages": [{"markdown": "# Synthetic"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_ocr_settings(
            tmp_path, apps_gateway_document_ocr_large_body_enabled=True,
        ), http, shared_gateway_token_provider=_token)
        await gateway.analyze_document(
            deployment="mistral-ocr-4-0", data=b"x" * (30 * 1024 * 1024),
            content_type="application/pdf",
        )
    assert len(sizes) == 1
    assert sizes == [41_943_203]
    record_property("encoded_request_bytes", sizes[0])
    print(f"30 MiB source: transport received {sizes[0]} JSON bytes")


@pytest.mark.parametrize("enabled,size,accepted", [
    (True, 44_040_192, True),
    (True, 44_040_193, False),
    (False, 44_040_192, False),
])
async def test_ocr_serialized_post_exact_large_boundary(tmp_path, enabled, size, accepted):
    payload = {"model": "mistral-ocr-4-0", "document": {"document_url": ""}}
    overhead = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
    payload["document"]["document_url"] = "x" * (size - overhead)
    sizes = []

    def handler(request):
        sizes.append(len(request.content))
        return httpx.Response(200, json={"pages": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_ocr_settings(
            tmp_path, apps_gateway_document_ocr_large_body_enabled=enabled,
        ), http, shared_gateway_token_provider=_token)
        call = gateway._post(
            http, "https://gateway.example.invalid/issued/v1/deployments/mistral-ocr-4-0/document/ocr",
            surface="document", deployment="mistral-ocr-4-0", payload=payload,
            gateway_url="https://gateway.example.invalid/issued/v1",
            scope="document_ocr", json=payload,
        )
        if accepted:
            await call
            assert sizes == [44_040_192]
        else:
            with pytest.raises(ModelGatewayError) as error:
                await call
            assert error.value.status_code == 413
            assert not error.value.provider_responded
            assert error.value.detail == (
                f"Apps gateway request exceeds the {'42' if enabled else '1'} MiB limit."
            )
            assert sizes == []


@pytest.mark.parametrize("case,completed", [
    ("timeout", False), ("redirect", False), ("unavailable", False), ("malformed", True),
    ("bad-gateway", False), ("gateway-timeout", False),
])
async def test_apps_ocr_terminal_errors_preserve_completion_without_replay(case, completed):
    requests = []

    def handler(request):
        requests.append(request)
        if case == "timeout":
            raise httpx.ReadTimeout("Synthetic timeout", request=request)
        if case == "malformed":
            return httpx.Response(200, content=b"<html>Synthetic</html>")
        return httpx.Response(
            {"redirect": 307, "bad-gateway": 502, "gateway-timeout": 504}.get(case, 503),
            headers={"Location": "https://legacy.example.invalid/replay"},
            text="Synthetic provider detail",
        )

    from ai4ia_api.library.mistral_document import MistralDocumentClient, MistralDocumentError

    settings = _packaged_settings()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True,
    ) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_packaged_ocr_token)
        client = MistralDocumentClient(gateway, settings.gateway_consumer_catalog(load_catalog()))
        with pytest.raises(MistralDocumentError) as error:
            await client.analyze("mistral-ocr-4-0", b"%PDF", "application/pdf")
    assert error.value.provider_completed is completed
    assert "Synthetic" not in str(error.value)
    assert len(requests) == 1
    assert requests[0].url.host != "legacy.example.invalid"


async def test_apps_ocr_ingest_keeps_page_billing(tmp_path):
    from tests.test_shared_gateway_provider_routes import _ingest_ocr

    requests, call = await _ingest_ocr(
        _ocr_settings(tmp_path, apps_gateway_document_ocr_large_body_enabled=True),
        lambda request: httpx.Response(200, json={
            "pages": [{"index": 0, "markdown": "# First"}, {"index": 1, "markdown": "# Second"}],
        }),
        _token,
    )
    assert len(requests) == 1
    assert call["status"] == "complete"
    assert call["provider_completed"] is True
    assert call["billable_units"] == 2
    assert call["billing_unit"] == "page"


async def test_apps_ocr_raw_result_and_parsing_match_legacy_byte_for_byte(tmp_path):
    from ai4ia_api.library.mistral_document import MistralDocumentClient

    raw = {"pages": [
        {"index": 0, "markdown": "  # First  ", "images": [{"id": "retained"}]},
        {"index": 1, "markdown": "# Second"},
    ], "usage_info": {"pages_processed": 2}, "native_extra": {"retained": True}}
    serialized = []
    for settings in (_settings(shared_gateway_enabled=False, shared_gateway_consumer_mode="legacy"),
                     _ocr_settings(tmp_path, apps_gateway_document_ocr_large_body_enabled=True)):
        catalog = settings.gateway_consumer_catalog(load_catalog())
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=raw),
        )) as http:
            gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
            result, _ = await MistralDocumentClient(gateway, catalog).analyze(
                "mistral-ocr-4-0", b"%PDF", "application/pdf",
            )
        assert result.raw == raw
        assert result.contents == raw["pages"]
        assert result.markdown == "# First\n\n# Second"
        assert result.page_count == 2
        serialized.append(json.dumps(asdict(result), ensure_ascii=False).encode())
    assert serialized[0] == serialized[1]


@pytest.mark.parametrize("operation", ["chat", "responses", "embedding", "image", "mai"])
async def test_native_response_metadata_is_request_local_for_every_operation(tmp_path, operation):
    def handler(request):
        if operation == "embedding":
            body = {"data": [{"embedding": [0.1]}]}
        elif operation in {"image", "mai"}:
            body = {"data": [{"b64_json": "synthetic"}]}
        elif operation == "responses":
            body = {"status": "completed", "output": []}
        else:
            body = {"choices": []}
        return httpx.Response(200, json=body, headers=_RESPONSE_HEADERS)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _apps_settings(tmp_path), http, shared_gateway_token_provider=_token,
        )
        with capture_gateway_response_metadata() as metadata:
            if operation == "embedding":
                await gateway.embed(deployment="text-embedding-3-large", inputs=["synthetic"])
            elif operation in {"image", "mai"}:
                await gateway.generate_image(
                    deployment="gpt-image-2" if operation == "image" else "mai-image-2-6",
                    api="chat" if operation == "image" else "mai", prompt="synthetic",
                )
            else:
                await gateway.complete(
                    deployment="gpt-5-4" if operation == "chat" else "gpt-6-astra",
                    api="chat" if operation == "chat" else "responses", messages=[],
                )
    assert metadata.response_headers() == {
        **_RESPONSE_HEADERS, "x-ai4ia-gateway-status": "200",
        "x-ai4ia-gateway-call-count": "1", "x-ai4ia-gateway-evidence": "complete",
    }
    with capture_gateway_response_metadata() as unrelated:
        assert unrelated.response_headers() == {}


@pytest.mark.parametrize("second_dispatch", [False, True])
def test_metadata_never_selects_an_earlier_call_when_later_dispatch_is_unknown(second_dispatch):
    with capture_gateway_response_metadata() as metadata:
        gateway_dispatch_started()
        gateway_response_received(200, _RESPONSE_HEADERS)
        if second_dispatch:
            gateway_dispatch_started()
    result = metadata.response_headers()
    if second_dispatch:
        assert result == {
            "x-ai4ia-gateway-call-count": "multiple", "x-ai4ia-gateway-evidence": "multiple",
        }
    else:
        assert result["x-gw-request-id"] == _RESPONSE_HEADERS["x-gw-request-id"]
        assert result["x-ai4ia-gateway-evidence"] == "complete"


@pytest.mark.parametrize("value", [None, "x" * 129, "bad\r\nheader", "non ascii \u00e9"])
def test_missing_or_unsafe_native_headers_remain_explicitly_unavailable(value):
    headers = dict(_RESPONSE_HEADERS)
    if value is None:
        headers.pop("x-gw-request-id")
    else:
        headers["x-gw-request-id"] = value
    with capture_gateway_response_metadata() as metadata:
        gateway_dispatch_started()
        gateway_response_received(403, headers)
    result = metadata.response_headers()
    assert "x-gw-request-id" not in result
    assert result["x-ai4ia-gateway-status"] == "403"
    assert result["apim-request-id"] == _RESPONSE_HEADERS["apim-request-id"]
    assert result["x-ai4ia-gateway-evidence"] == "unavailable"


async def test_actual_app_middleware_exports_only_completed_native_evidence(tmp_path):
    from ai4ia_api.main import create_app

    settings = _apps_settings(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"choices": []}, headers=_RESPONSE_HEADERS),
    )) as native:
        gateway = ModelGatewayClient(settings, native, shared_gateway_token_provider=_token)
        app = create_app(settings)

        async def probe():
            await gateway.complete(deployment="gpt-5-4", messages=[])
            return {"ok": True}

        app.add_api_route("/metadata-probe", probe)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as browser:
            response = await browser.get("/metadata-probe", headers={
                "x-gw-request-id": "caller-must-not-supply-evidence",
            })
            unrelated = await browser.get("/health/live")
    assert response.status_code == 200
    assert response.headers["x-gw-request-id"] == _RESPONSE_HEADERS["x-gw-request-id"]
    assert response.headers["x-ai4ia-gateway-status"] == "200"
    assert response.headers["x-ai4ia-gateway-evidence"] == "complete"
    assert "x-gw-request-id" not in unrelated.headers


@pytest.mark.parametrize("api,model", [("chat", "gpt-5-4"), ("responses", "gpt-6-astra")])
async def test_stream_facade_sends_one_nonstreaming_request_and_keeps_tools_usage(
    tmp_path, api, model,
):
    requests = []

    def handler(request):
        requests.append(request)
        usage = {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
        if api == "responses":
            return httpx.Response(200, json={
                "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
                "usage": usage, "output": [
                    {"type": "function_call", "id": "item", "call_id": "call",
                     "name": "synthetic", "arguments": "{}"},
                ],
            })
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "ok", "tool_calls": [{
                "id": "call", "type": "function",
                "function": {"name": "synthetic", "arguments": "{}"},
            }]}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _apps_settings(tmp_path), http, shared_gateway_token_provider=_token,
        )
        chunks = [chunk async for chunk in gateway.stream(
            deployment=model, api=api, messages=[], params={
                "tools": [{"type": "function", "function": {"name": "synthetic"}}],
            },
        )]
    assert len(requests) == 1
    body = json.loads(requests[0].content)
    assert body.get("stream", False) is False
    assert body["model"] == model
    assert "api-version" not in requests[0].url.params
    assert json.loads(chunks[0].raw)["choices"][0]["delta"]["tool_calls"][0]["index"] == 0
    assert chunks[-1].done
    assert chunks[-1].usage["total_tokens"] == 5
    if api == "responses":
        assert body["store"] is False
        assert chunks[-1].response_output_items[0]["call_id"] == "call"
        assert chunks[-1].incomplete


@pytest.mark.parametrize("api,model,model_id,path", [
    ("chat", "gpt-image-2", "gpt-image-2", "/images/generations"),
    ("mai", "mai-image-2-6", "MAI-Image-2.6", "/mai/images/generations"),
])
async def test_images_are_canonical_json_without_native_query_or_direct_escape(
    tmp_path, api, model, model_id, path,
):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": "synthetic"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _apps_settings(tmp_path), http, shared_gateway_token_provider=_token,
        )
        await gateway.generate_image(
            deployment=model, prompt="synthetic", api=api, model_id=model_id,
        )
    assert len(requests) == 1
    assert str(requests[0].url).endswith(path)
    assert not requests[0].url.query
    assert json.loads(requests[0].content)["model"] == model
    assert requests[0].headers["authorization"] == "Bearer synthetic-bearer"
    assert "S7P-KEY" not in requests[0].headers


async def test_switch_disables_unsupported_capabilities_and_dispatches(tmp_path):
    settings = _apps_settings(tmp_path)
    assert not settings.realtime_enabled
    assert not settings.image_editing_enabled
    catalog = settings.gateway_consumer_catalog(load_catalog())
    assert catalog.get("gpt-realtime") is None
    assert catalog.get("FLUX.2-pro") is None
    assert not catalog.get("gpt-image-2").imageEditing
    gateway = ModelGatewayClient(settings, shared_gateway_token_provider=_token)
    with pytest.raises(ModelGatewayError):
        await gateway.complete(deployment="gpt-realtime", messages=[])
    with pytest.raises(ModelGatewayError):
        await gateway._shared_provider_target(deployment="gpt-image-2", scope="image_edits", edit=True)


async def test_switch_off_restores_exact_legacy_transport(tmp_path):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": []})

    settings = _apps_settings(tmp_path, apps_gateway_enabled=False,
                              shared_gateway_enabled=False, shared_gateway_consumer_mode="legacy")
    assert settings.realtime_enabled
    assert settings.image_editing_enabled
    physical = load_catalog().resolve_deployment("gpt-5.4").deploymentName
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
        await gateway.complete(deployment=physical, messages=[])
    assert len(requests) == 1
    assert str(requests[0].url).startswith("https://legacy.example.invalid/openai/deployments/")
    assert requests[0].headers["S7P-KEY"] == "synthetic-legacy-key"


@pytest.mark.parametrize("failure", [429, 403, 404, 503, 307])
async def test_images_never_retry_fallback_or_follow_redirect(tmp_path, failure):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(failure, headers={
            "Retry-After": "9", "Location": "https://legacy.example.invalid/",
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as http:
        gateway = ModelGatewayClient(
            _apps_settings(tmp_path), http, shared_gateway_token_provider=_token,
        )
        with pytest.raises(ModelGatewayError) as error:
            await gateway.generate_image(deployment="gpt-image-2", prompt="synthetic")
        assert error.value.shared_gateway
        if failure == 429:
            assert error.value.retry_after_seconds == 9
    assert len(requests) == 1


@pytest.mark.parametrize("apim_response", [False, True])
@pytest.mark.parametrize("operation", ["chat", "responses", "embedding", "image", "mai"])
async def test_plain_text_denials_use_status_and_apim_header_only(tmp_path, apim_response, operation):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            403, text="Synthetic admission denial, not JSON.",
            headers={"apim-request-id": "synthetic-apim-id"} if apim_response else {},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _apps_settings(tmp_path), http, shared_gateway_token_provider=_token,
        )
        with pytest.raises(ModelGatewayError) as error:
            if operation == "embedding":
                await gateway.embed(deployment="text-embedding-3-large", inputs=["synthetic"])
            elif operation in {"image", "mai"}:
                await gateway.generate_image(
                    deployment="gpt-image-2" if operation == "image" else "mai-image-2-6",
                    api="chat" if operation == "image" else "mai", prompt="synthetic",
                )
            else:
                await gateway.complete(
                    deployment="gpt-5-4" if operation == "chat" else "gpt-6-astra",
                    api="chat" if operation == "chat" else "responses",
                    messages=[{"role": "user", "content": "synthetic"}],
                )
        assert error.value.status_code == 403
        assert error.value.gateway_error_source == ("apim" if apim_response else "s7p")
        assert error.value.detail == "Model gateway request failed."
        assert error.value.shared_gateway
    assert len(requests) == 1


async def test_final_apps_dispatch_refuses_streaming_before_auth(tmp_path):
    gateway = ModelGatewayClient(
        _apps_settings(tmp_path),
        shared_gateway_token_provider=lambda _: pytest.fail("Must not acquire a token"),
    )
    with pytest.raises(ModelGatewayError, match="streaming"):
        await gateway._shared_request(
            GatewayRequest("https://unused.invalid", {}, {"stream": True}),
            deployment="gpt-5-4", api="chat", eligible=False, sku=None,
        )


def test_apps_lane_neutralizes_retained_realtime_and_voice_selectors():
    settings = Settings(
        _env_file=None, env="dev", auth_provider="entra",
        entra_tenant_id="00000000-0000-0000-0000-000000000001",
        entra_audience="api://00000000-0000-0000-0000-000000000002",
        AZURE_CLIENT_ID="39f0bdd7-4df0-4862-858c-fd96208d87cc",
        apps_gateway_enabled=True, realtime_protocol="ga",
        voice_provider_allowlist="azure_openai,speech_voice_live",
        voice_default_provider="speech_voice_live",
    )
    settings.validate_runtime()
    assert settings.realtime_protocol == "preview"
    assert settings.voice_provider_allowlist_list == ["azure_openai"]


def test_packaged_allowlist_matches_catalog_protocol_and_real_caller():
    settings = Settings(
        _env_file=None, env="dev", auth_provider="entra",
        AZURE_CLIENT_ID="39f0bdd7-4df0-4862-858c-fd96208d87cc",
        apps_gateway_enabled=True,
    )
    manifest = load_thin_gateway_manifest(
        settings.shared_gateway_activation_manifest,
        api_identity_client_id=settings.api_identity_client_id,
        allow_transcription=True,
    )
    projected = settings.gateway_consumer_catalog(load_catalog())
    assert len(projected.models) == len(manifest.models) + len(_CLAUDE_PROJECTED)
    pending = {entry.id for entry in projected.models if any(o.adminPending for o in entry.options)}
    assert pending == set(manifest.admin_pending) | {model for model, _ in _CLAUDE_PENDING}
    assert {entry.id for entry in projected.models if projected.available(entry)} == (
        {entry.id for entry in projected.models} - pending
    )
    with admin_pending_scope(True):
        assert all(projected.available(entry) for entry in projected.models)


@pytest.mark.parametrize("unqualified", [False, True])
def test_packaged_claude_catalog_is_exactly_the_qualified_or_opted_in_set(unqualified):
    settings = _packaged_settings(apps_gateway_claude_unqualified_placements_enabled=unqualified)
    manifest = settings.validate_shared_gateway()
    assert manifest is not None
    expected = {(model, place) for model, places in _CLAUDE_PLACEMENTS.items() for place in places}
    assert {(binding.model, binding.placement) for binding in manifest.claude_messages} == expected

    projected, discovery = _discovery(settings)

    def offered():
        return {
            (entry.id, option.deploymentName.split("--", 1)[1])
            for entry in projected.conversational_models() if entry.api == "anthropic"
            for option in projected.eligible_options(entry)
        }

    with admin_pending_scope(True):
        actual = offered()
    assert actual == (expected if unqualified else _CLAUDE_PROJECTED)
    # Without admin admission the pending placements are never offered.
    assert offered() == actual - _CLAUDE_PENDING
    assert {model for model in _CLAUDE_PLACEMENTS if discovery[model].callable} == {
        model for model, _ in actual
    }
    assert projected.get("claude-opus-4-8") is None


def test_incorrect_operation_allowlist_refuses_before_dispatch(tmp_path):
    path = tmp_path / "wrong.json"
    path.write_text(json.dumps(_manifest(modelOperations={
        key: ["/images/generations"] for key in _manifest()["models"]
    })), encoding="utf-8")
    settings = _settings(apps_gateway_enabled=True, apps_gateway_config_path=str(path))
    with pytest.raises(RuntimeError, match="operation"):
        ModelGatewayClient(settings, shared_gateway_token_provider=_token)


@pytest.mark.parametrize("overflow", [False, True])
@pytest.mark.parametrize("ocr_enabled", [False, True])
async def test_exact_gateway_body_limit(tmp_path, overflow, ocr_enabled):
    payload = {"model": "gpt-5-4", "messages": [{"role": "user", "content": ""}]}
    overhead = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
    payload["messages"][0]["content"] = "x" * (1024 * 1024 - overhead + int(overflow))
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_apps_settings(
            tmp_path, apps_gateway_document_ocr_large_body_enabled=ocr_enabled,
        ), http, shared_gateway_token_provider=_token)
        call = gateway._post(
            http, "https://gateway.example.invalid/issued/v1/chat/completions",
            surface="chat", deployment="gpt-5-4", payload=payload,
            gateway_url="https://gateway.example.invalid/issued/v1",
            headers={"Authorization": "Bearer synthetic"}, json=payload,
        )
        if overflow:
            with pytest.raises(ModelGatewayError) as error:
                await call
            assert error.value.status_code == 413
            assert requests == []
        else:
            await call
            assert len(requests) == 1
            assert len(requests[0].content) == 1024 * 1024

def test_open_requirements_distinguish_callable_candidates_from_unissued_operations():
    from pathlib import Path

    doc = json.loads((Path(__file__).resolve().parents[3] / "docs" / "apps-gateway-requirements.json").read_text())
    ids = [entry["catalogId"] for entry in doc["requirements"]]
    assert len(ids) == len(set(ids)) == 14
    full = load_catalog()
    settings = _packaged_settings()
    catalog = settings.gateway_consumer_catalog(full)
    manifest = settings.validate_shared_gateway()
    assert manifest is not None
    candidates = {
        entry["catalogId"] for entry in doc["requirements"]
        if entry.get("runtimeQualification") == "candidate-not-qualified"
    }
    assert candidates == {
        "mistral-ocr-4-0", "mistral-document-ai-2512", "gpt-transcribe", "whisper", "gpt-4o-mini-tts",
        "FLUX.2-pro", "FLUX.2-flex", "embed-v-4-0",
    }
    assert [entry["catalogId"] for entry in doc["retiredRequirements"]] == ["tts-hd", "MAI-Thinking-1"]
    assert "tts-hd" not in ids and "tts-hd" not in manifest.models
    assert "MAI-Thinking-1" not in ids and "MAI-Thinking-1" not in manifest.models
    for model in ids:
        assert full.get(model) is not None, model
        assert (model in manifest.models) is (model in candidates), model
        assert (catalog.get(model) is not None) is (
            model in {name for name, _ in _CLAUDE_PROJECTED} or model in candidates
        ), model


def test_code_interpreter_is_a_separate_unserved_requirement(tmp_path):
    from pathlib import Path

    doc = json.loads((Path(__file__).resolve().parents[3] / "docs" / "apps-gateway-requirements.json").read_text())
    separate = {entry["id"]: entry for entry in doc["separateRequirements"]}
    entry = separate["code-interpreter"]
    assert entry["status"] == "not-served" and entry["supported"] is False
    assert "code-interpreter" not in {e["catalogId"] for e in doc["requirements"]}
    assert {step["step"] for step in entry["lifecycle"]} >= {"execute (session create + run)", "cleanup"}
    settings = _apps_settings(tmp_path)
    assert not settings.document_compute_enabled and not settings.inline_document_compute_enabled
    from ai4ia_api.code_interpreter.client import CodeInterpreterClient, CodeInterpreterError

    with pytest.raises(CodeInterpreterError):
        CodeInterpreterClient(settings)



_SNAPSHOT_SHA256 = "1d41f2d86347e32c2257dffbef8f81d972aa0f1867cd47aca21345185ff4f8e0"
# Rows merged from the owner-published GPT-6 delta; every other row is unchanged.
_GPT6_DELTA = frozenset({"gpt-6-1-terra", "gpt-6-2-sol-dz", "gpt-6-2-astra-dz", "gpt-6-3-astra"})


def _packaged_settings(**changes):
    return Settings(
        _env_file=None, env="dev", auth_provider="entra",
        AZURE_CLIENT_ID="39f0bdd7-4df0-4862-858c-fd96208d87cc",
        apps_gateway_enabled=True,
        **changes,
    )


def _discovery(settings=None):
    projected = (settings or _packaged_settings()).gateway_consumer_catalog(load_catalog())
    return projected, {item.id: item for item in projected.gatewayDiscovery}


def test_vendored_consumer_catalog_is_reduced_and_opaque():
    snapshot = load_gateway_consumer_catalog()
    assert snapshot["source"]["sha256"] == _SNAPSHOT_SHA256
    assert snapshot["source"]["contractVersion"] == "2"
    assert len(snapshot["models"]) == 110
    text = json.dumps(snapshot)
    for forbidden in ("baseUrl", "deploymentName", "region", "eastus", "swedencentral", "retry"):
        assert forbidden not in text, forbidden


def test_operation_snapshot_refresh_preserves_every_other_model():
    retained = [
        model for model in load_gateway_consumer_catalog()["models"]
        if model["name"] not in {
            "mistral-ocr-4-0", "mistral-document-ai-2512", "gpt-transcribe", "whisper", *_GPT6_DELTA,
        }
    ]
    assert hashlib.sha256(
        json.dumps(retained, sort_keys=True, separators=(",", ":")).encode(),
    ).hexdigest() == "52a570558881a9bc9ea92b998758d0ce4a8fbc839041464773fa7b49682168e8"


def test_every_snapshot_model_and_catalog_model_is_annotated():
    full = load_catalog()
    projected, discovery = _discovery()
    snapshot = load_gateway_consumer_catalog()
    assert len(projected.gatewayDiscovery) == len(discovery) == 115
    # Existing display ids are preserved: every catalog row keeps its id.
    assert {entry.id for entry in full.models} <= set(discovery)
    represented = {item.id for item in discovery.values() if item.state != "not-issued"}
    assert len(represented) == len(snapshot["models"]) + len(_CLAUDE_PLACEMENTS)
    assert {model for model in _CLAUDE_PLACEMENTS if discovery[model].state == "callable"} == (
        _CLAUDE_PLACEMENTS.keys()
    )
    for item in discovery.values():
        assert item.callable is (item.state == "callable")
        assert item.reason


def test_packaged_mappings_are_listed_in_the_consumer_catalog():
    manifest = load_thin_gateway_manifest(
        _packaged_settings().shared_gateway_activation_manifest,
        api_identity_client_id="39f0bdd7-4df0-4862-858c-fd96208d87cc",
        allow_transcription=True,
    )
    listed = {model["name"] for model in load_gateway_consumer_catalog()["models"]}
    assert set(manifest.models.values()) <= listed


def test_callable_is_exactly_the_projected_allowlist():
    projected, discovery = _discovery()
    callable_ids = {item.id for item in discovery.values() if item.callable}
    assert callable_ids == {entry.id for entry in projected.models}
    assert len(callable_ids) == 46
    counts = {}
    for item in discovery.values():
        counts[item.state] = counts.get(item.state, 0) + 1
    assert counts == {
        "callable": 46, "not-granted": 4, "operation-not-enabled": 58,
        "not-integrated": 6, "unsupported-operation": 1,
    }


def test_name_grant_alone_or_unsupported_operation_is_never_callable():
    projected, discovery = _discovery()
    for item in discovery.values():
        if item.state in {"operation-not-enabled", "not-granted", "not-integrated",
                          "unsupported-operation", "not-issued"}:
            assert projected.resolve_deployment(item.id) is None, item.id
    audio = discovery["gpt-audio-1.5"]
    assert audio.state == "unsupported-operation"
    assert [(op.operation, op.enabled, op.appSupported) for op in audio.operations
            if op.enabled] == [("chat/completions", True, False)]
    # Secondary gateway-enabled operations are recorded, not used.
    newer = {op.operation: op for op in discovery["gpt-5.5"].operations}
    assert newer["chat/completions"].enabled and not newer["chat/completions"].appSupported
    assert not newer["chat/completions"].callable and newer["responses"].callable
    assert discovery["gpt-5.1"].state == "not-integrated"
    assert discovery["gpt-5.1"].operations[0].enabled


def test_gpt_6_2_is_discovery_only_with_version_matched_capabilities():
    projected, discovery = _discovery()
    for model_id in ("gpt-6.2-astra", "gpt-6.2-sol"):
        item = discovery[model_id]
        assert item.state == "not-granted" and not item.modelNameGranted and not item.operations
        assert projected.resolve_deployment(model_id) is None
        caps = item.providerCapabilities
        assert caps is not None
        assert (caps["contextWindow"], caps["maxOutputTokens"]) == (1050000, 128000)
        assert caps["inputModalities"] == "text,image" and caps["outputModalities"] == "text"
        assert caps["reasoningEfforts"] is None


def test_unmatched_or_existing_capabilities_are_never_copied():
    _, discovery = _discovery()
    by_name = {model["name"]: model for model in load_gateway_consumer_catalog()["models"]}
    mismatched = [model for model in by_name.values() if not model["capabilitiesVersionMatched"]]
    assert mismatched and all(model["providerCapabilities"] is None for model in mismatched)
    for item in discovery.values():
        if item.category is not None:
            assert item.providerCapabilities is None, item.id


def test_runtime_and_default_annotations():
    projected, discovery = _discovery()
    mistral = discovery["Mistral-Large-3"]
    assert mistral.callable and mistral.runtimeQualified is False and mistral.runtimeNote
    router = discovery["model-router"]
    assert router.callable and router.pickerDefault is False
    first_chat = next(entry for entry in projected.models if entry.conversational and entry.category == "chat")
    assert first_chat.id != "model-router"


@pytest.mark.parametrize("model_id", ["mistral-ocr-4-0", "mistral-document-ai-2512"])
def test_packaged_ocr_is_callable_but_not_runtime_qualified(model_id):
    projected, discovery = _discovery()
    item = discovery[model_id]
    assert item.callable and item.state == "callable" and not item.releaseHolds
    assert item.runtimeQualified is False and "candidate-not-qualified" in item.runtimeNote
    assert [(op.operation, op.callable) for op in item.operations] == [
        ("deployments/{deployment}/document/ocr", True),
    ]
    assert projected.resolve_deployment(model_id).deploymentName == model_id
    source = next(model for model in load_gateway_consumer_catalog()["models"] if model["name"] == model_id)
    assert source["runtimeQualification"] == "candidate-not-qualified"
    assert source["operationSource"] == {
        "gatewaySourceCommit": "1814098236eb81e713479058785d1760cace0590",
        "path": "infra/generated/gr1-ocr-candidate/ai4ia/manifest-delta.json",
        "sha256": "7edb5fa0f2e7f0a0a0e02ade759bab2332db44b8ca10b1ba028d10e7a3f48b7e",
    }


@pytest.mark.parametrize("change", ["control", "disable-operation", "hold"])
@pytest.mark.parametrize("model_id,name", [
    ("gpt-5.4", "gpt-5-4"),
    ("mistral-ocr-4-0", "mistral-ocr-4-0"),
    ("mistral-document-ai-2512", "mistral-document-ai-2512"),
    ("gpt-transcribe", "gpt-transcribe"),
    ("whisper", "whisper"),
    ("gpt-4o-mini-tts", "gpt-4o-mini-tts"),
    ("embed-v-4-0", "embed-v-4-0"),
])
def test_snapshot_intersection_controls_invocation(monkeypatch, change, model_id, name):
    snapshot = json.loads(json.dumps(load_gateway_consumer_catalog()))
    model = next(item for item in snapshot["models"] if item["name"] == name)
    if change == "disable-operation":
        model["ai4ia"]["enabledOperations"] = []
        model["ai4ia"]["availability"] = "operation-not-enabled"
    elif change == "hold":
        monkeypatch.setitem(RELEASE_HOLDS, name, ("#synthetic",))
    monkeypatch.setattr(gateway_discovery, "load_gateway_consumer_catalog", lambda: snapshot)
    projected, discovery = _discovery()
    reachable = projected.resolve_deployment(model_id) is not None
    assert reachable is (change == "control")
    assert discovery[model_id].callable is (change == "control")
    assert discovery[model_id].state == {
        "control": "callable", "disable-operation": "operation-not-enabled", "hold": "release-held",
    }[change]


def test_models_endpoint_exposes_annotated_discovery(monkeypatch):
    from fastapi.testclient import TestClient

    from ai4ia_api.auth.base import AuthenticatedUser
    from ai4ia_api.auth.dependencies import get_current_user
    from ai4ia_api.main import create_app

    app = create_app(_settings(
        apps_gateway_enabled=True, AZURE_CLIENT_ID="39f0bdd7-4df0-4862-858c-fd96208d87cc",
    ))
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    with TestClient(app) as client:
        body = client.get("/api/models").json()
    listed = {entry["id"] for entry in body["models"]}
    discovery = {item["id"]: item for item in body["gatewayDiscovery"]}
    assert len(discovery) == len(load_gateway_consumer_catalog()["models"]) + len(_CLAUDE_PLACEMENTS)
    assert {entry["id"] for entry in body["models"] if entry["api"] == "anthropic"} == {
        model for model, _ in _CLAUDE_QUALIFIED
    }
    assert {key for key, item in discovery.items() if item["callable"]} == listed
    # A non-admin sees every admin-pending choice as a release hold, never callable.
    pending = {key for key, item in discovery.items() if "admin-pending" in item["releaseHolds"]}
    assert pending == {
        "gpt-6-1-terra", "gpt-6-2-sol-dz", "gpt-6-2-astra-dz", "gpt-6-3-astra",
        *(model for model, _ in _CLAUDE_PENDING),
    }
    assert all(discovery[key]["state"] == "release-held" for key in pending)
    assert not pending & listed
    assert discovery["whisper"]["state"] == "callable" and "whisper" in listed


async def test_configurable_cohere_embedding_uses_float_gateway_response():
    from ai4ia_api.memory.embedder import GatewayEmbedder

    projected, discovery = _discovery()
    assert discovery["embed-v-4-0"].runtimeQualified is False
    option = projected.resolve_deployment("embed-v-4-0")
    assert option is not None
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_packaged_settings(), http, shared_gateway_token_provider=_packaged_ocr_token)
        embedder = GatewayEmbedder(gateway=gateway, deployment=option.deploymentName)
        assert await embedder.embed(["synthetic"]) == [[0.1, 0.2]]
    assert len(requests) == 1
    assert requests[0].url.path.endswith("/v1/embeddings")
    assert not requests[0].url.query
    assert json.loads(requests[0].content) == {
        "model": "embed-v-4-0", "input": ["synthetic"], "encoding_format": "float",
    }


async def test_product_embedding_space_dispatches_only_the_3072_float_binding():
    """Memory and the library share one stored embedding space: both factories
    bind text-embedding-3-large at 3072 with float encoding, never the callable
    but unqualified embed-v-4-0 candidate."""
    from ai4ia_api.library.ingest_factory import build_document_ingestor
    from ai4ia_api.library.memory_repo import InMemoryDocumentLibraryRepository
    from ai4ia_api.memory.factory import build_memory_service
    from tests.conftest import FakeUsage

    settings = _packaged_settings(
        memory_store="in_memory", document_understanding_enabled=True,
        search_endpoint="https://example.search.windows.net",
    )
    projected, discovery = _discovery(settings)
    assert discovery["embed-v-4-0"].callable and discovery["embed-v-4-0"].runtimeQualified is False
    # validate_embedding_binding checks qualification by catalog id, so every
    # embedding row must be issued under that same name.
    assert {
        entry.id: projected.resolve_deployment(entry.id).deploymentName
        for entry in projected.models if entry.category == "embedding"
    } == {"text-embedding-3-large": "text-embedding-3-large", "embed-v-4-0": "embed-v-4-0"}
    requests = []

    def handler(request):
        requests.append(request)
        count = len(json.loads(request.content)["input"])
        return httpx.Response(200, json={"data": [
            {"index": index, "embedding": [0.5] * 3072} for index in range(count)
        ]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_packaged_ocr_token)
        memory = build_memory_service(settings, gateway=gateway, catalog=projected)
        ingestor = build_document_ingestor(
            settings, library=InMemoryDocumentLibraryRepository(), gateway=gateway,
            catalog=projected, usage=FakeUsage(),
        )
        assert ingestor is not None and ingestor.embedder is not None
        assert memory._store._expected_dim == ingestor.chunks._expected_dim == 3072
        vectors = [
            *await memory._embedder.embed(["memory"]),
            *await ingestor.embedder.embed(["chunk", "chunk"]),
        ]
    assert [len(vector) for vector in vectors] == [3072] * 3
    assert [json.loads(request.content) for request in requests] == [
        {"model": "text-embedding-3-large", "input": ["memory"], "encoding_format": "float"},
        {"model": "text-embedding-3-large", "input": ["chunk", "chunk"], "encoding_format": "float"},
    ]
    assert all(
        request.url.path.endswith("/v1/embeddings") and not request.url.query for request in requests
    )


@pytest.mark.parametrize("failure", ["throttled", "unavailable", "timeout"])
async def test_product_embedding_failures_are_single_attempt_gateway_errors(failure):
    projected, _ = _discovery()
    option = projected.resolve_deployment("text-embedding-3-large")
    assert option is not None
    requests = []

    def handler(request):
        requests.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        return httpx.Response(429 if failure == "throttled" else 503, headers={"Retry-After": "9"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_packaged_settings(), http, shared_gateway_token_provider=_packaged_ocr_token)
        with pytest.raises(ModelGatewayError) as error:
            await gateway.embed(deployment=option.deploymentName, inputs=["synthetic"])
    assert len(requests) == 1
    assert error.value.shared_gateway
    assert error.value.status_code == {"throttled": 429, "unavailable": 503}.get(failure, 502)
    assert error.value.retry_after_seconds == (None if failure == "timeout" else 9)
    if failure == "timeout":
        assert isinstance(error.value.__cause__, httpx.ReadTimeout)


# ---- Apps-lane speech (gateway workstream C remap) ----


def test_packaged_speech_is_callable_and_tts_hd_is_retired():
    projected, discovery = _discovery()
    item = discovery["gpt-4o-mini-tts"]
    assert item.callable and item.state == "callable" and not item.releaseHolds
    assert item.runtimeQualified is False and "candidate-not-qualified" in item.runtimeNote
    assert [(op.operation, op.callable) for op in item.operations] == [("audio/speech", True)]
    assert projected.resolve_deployment("gpt-4o-mini-tts").deploymentName == "gpt-4o-mini-tts"
    assert not discovery["tts-hd"].callable and projected.resolve_deployment("tts-hd") is None
    assert load_catalog().get("tts-hd").runtimeEnabled is False


async def _packaged_speech(requests, **kwargs):
    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=b"ID3\x04synthetic-mp3", headers={"content-type": "audio/mpeg"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _packaged_settings(), http, shared_gateway_token_provider=_packaged_ocr_token,
        )
        return await gateway.synthesize_speech(deployment="gpt-4o-mini-tts", text="Hello.", **kwargs)


@pytest.mark.parametrize("fmt", ["aac", "flac", "mp3", "opus", "wav"])
async def test_packaged_speech_sends_exactly_the_allowlisted_body(fmt):
    requests = []
    audio = await _packaged_speech(requests, voice="cedar", response_format=fmt, extra={"stream": False})
    assert audio == b"ID3\x04synthetic-mp3"
    assert len(requests) == 1
    manifest = json.loads(_packaged_settings().shared_gateway_activation_manifest)
    assert str(requests[0].url) == f"{manifest['baseUrl']}/audio/speech"
    assert requests[0].method == "POST" and not requests[0].url.query
    assert json.loads(requests[0].content) == {
        "model": "gpt-4o-mini-tts", "input": "Hello.", "voice": "cedar", "response_format": fmt,
    }
    assert requests[0].headers["authorization"] == "Bearer synthetic-bearer"


@pytest.mark.parametrize("voice,fmt,extra", [
    ("darth-vader", "mp3", None),
    ("alloy", "pcm", None),
    ("alloy", "mp3", {"instructions": "Speak softly."}),
    ("alloy", "mp3", {"speed": 1.25}),
    ("alloy", "mp3", {"stream_format": "sse"}),
    ("alloy", "mp3", {"stream": True}),
])
async def test_packaged_speech_refuses_unsupported_requests_before_egress(voice, fmt, extra):
    requests = []
    with pytest.raises(ModelGatewayError) as error:
        await _packaged_speech(requests, voice=voice, response_format=fmt, extra=extra)
    assert error.value.status_code == 400 and error.value.shared_gateway
    assert error.value.detail.startswith("invalid_speech_request")
    assert requests == []


async def test_packaged_speech_makes_one_attempt_without_retry():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(503, json={"error": {"code": "synthetic"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _packaged_settings(), http, shared_gateway_token_provider=_packaged_ocr_token,
        )
        with pytest.raises(ModelGatewayError) as error:
            await gateway.synthesize_speech(
                deployment="gpt-4o-mini-tts", text="Hello.", voice="alloy", response_format="mp3",
            )
    assert error.value.status_code == 503
    assert len(requests) == 1
