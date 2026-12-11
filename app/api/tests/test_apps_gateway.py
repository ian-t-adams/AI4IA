"""The apps switch owns every model dispatch, with a reversible legacy posture."""
from __future__ import annotations

import json
from dataclasses import asdict

import httpx
import pytest

from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.response_metadata import (
    capture_gateway_response_metadata, gateway_dispatch_started, gateway_response_received,
)
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.gateway.client import GatewayRequest
from ai4ia_api.thin_gateway_contract import load_thin_gateway_manifest
from ai4ia_api.config import Settings
from tests.test_thin_gateway_consumer import _settings, _token, _manifest


_RESPONSE_HEADERS = {
    "x-gw-request-id": "synthetic-gateway-request",
    "apim-request-id": "synthetic-apim-request",
    "x-gw-partition": "ai4ia",
    "x-gw-model": "synthetic-model",
}


def _apps_settings(tmp_path, **changes):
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
    path = tmp_path / "apps.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return _settings(**{
        "apps_gateway_enabled": True, "apps_gateway_config_path": str(path),
        "realtime_enabled": True, "image_editing_enabled": True, **changes,
    })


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


def test_ocr_large_body_setting_defaults_off_and_reads_environment(tmp_path, monkeypatch):
    assert not _ocr_settings(tmp_path).apps_gateway_document_ocr_large_body_enabled
    monkeypatch.setenv("AI4IA_APPS_GATEWAY_DOCUMENT_OCR_LARGE_BODY_ENABLED", "true")
    assert _ocr_settings(tmp_path).apps_gateway_document_ocr_large_body_enabled


@pytest.mark.parametrize("model", ["mistral-document-ai-2512", "mistral-ocr-4-0"])
@pytest.mark.parametrize("enabled", [False, True])
async def test_issued_ocr_uses_canonical_path_and_body_with_existing_timeout(tmp_path, model, enabled):
    requests = []
    sizes = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"pages": [{"markdown": "# Synthetic"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        settings = _ocr_settings(tmp_path, model, apps_gateway_document_ocr_large_body_enabled=enabled)
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
        validate = gateway._validate_apps_gateway_body_size

        def capture(size, *, scope):
            sizes.append((size, scope))
            validate(size, scope=scope)

        gateway._validate_apps_gateway_body_size = capture
        option = settings.gateway_consumer_catalog(load_catalog()).resolve_deployment(model)
        assert option is not None
        assert option.deploymentName == model
        result = await gateway.analyze_document(
            deployment=option.deploymentName, data=b"%PDF", content_type="application/pdf",
        )
    assert result == {"pages": [{"markdown": "# Synthetic"}]}
    assert len(requests) == 1
    assert requests[0].url.path.endswith(f"/deployments/{model}/document/ocr")
    assert not requests[0].url.query
    assert json.loads(requests[0].content)["model"] == model
    assert requests[0].headers["authorization"] == "Bearer synthetic-bearer"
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


@pytest.mark.parametrize("enabled", [False, True])
async def test_ocr_large_body_gate_is_enforced_at_actual_dispatch(tmp_path, enabled):
    requests = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: requests.append(request) or httpx.Response(200, json={"pages": []}),
    )) as http:
        gateway = ModelGatewayClient(_ocr_settings(
            tmp_path, apps_gateway_document_ocr_large_body_enabled=enabled,
        ), http, shared_gateway_token_provider=_token)
        call = gateway.analyze_document(
            deployment="mistral-ocr-4-0", data=b"x" * (768 * 1024),
            content_type="application/pdf",
        )
        if enabled:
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
])
async def test_apps_ocr_terminal_errors_preserve_completion_without_replay(tmp_path, case, completed):
    requests = []

    def handler(request):
        requests.append(request)
        if case == "timeout":
            raise httpx.ReadTimeout("Synthetic timeout", request=request)
        if case == "malformed":
            return httpx.Response(200, content=b"<html>Synthetic</html>")
        return httpx.Response(
            307 if case == "redirect" else 503,
            headers={"Location": "https://legacy.example.invalid/replay"},
            text="Synthetic provider detail",
        )

    from ai4ia_api.library.mistral_document import MistralDocumentClient, MistralDocumentError

    settings = _ocr_settings(tmp_path, apps_gateway_document_ocr_large_body_enabled=True)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True,
    ) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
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
    )
    projected = settings.gateway_consumer_catalog(load_catalog())
    assert len(projected.models) == len(manifest.models)
    assert all(projected.available(entry) for entry in projected.models)


@pytest.mark.parametrize("model", ["mistral-document-ai-2512", "mistral-ocr-4-0"])
@pytest.mark.parametrize("enabled", [None, False, True])
async def test_packaged_ocr_mapping_dispatch_and_default_body_cap(model, enabled, monkeypatch):
    monkeypatch.delenv("AI4IA_APPS_GATEWAY_DOCUMENT_OCR_LARGE_BODY_ENABLED", raising=False)
    changes = {} if enabled is None else {"apps_gateway_document_ocr_large_body_enabled": enabled}
    settings = _settings(
        apps_gateway_enabled=True, AZURE_CLIENT_ID="39f0bdd7-4df0-4862-858c-fd96208d87cc",
        **changes,
    )
    manifest = load_thin_gateway_manifest(
        settings.shared_gateway_activation_manifest,
        api_identity_client_id=settings.api_identity_client_id,
    )
    operation = "/deployments/{deployment}/document/ocr"
    assert manifest.model_operations is not None
    assert {
        key: paths for key, paths in manifest.model_operations.items() if operation in paths
    } == {
        "mistral-document-ai-2512": frozenset({operation}),
        "mistral-ocr-4-0": frozenset({operation}),
    }
    catalog = settings.gateway_consumer_catalog(load_catalog())
    option = catalog.resolve_deployment(model)
    assert option is not None and option.deploymentName == model
    requests = []

    async def token(scope):
        assert scope == manifest.scope
        return "synthetic-bearer"

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"pages": [{"markdown": "# Synthetic"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=token)
        result = await gateway.analyze_document(
            deployment=option.deploymentName, data=b"%PDF", content_type="application/pdf",
        )
        assert result == {"pages": [{"markdown": "# Synthetic"}]}
        oversized = gateway.analyze_document(
            deployment=option.deploymentName, data=b"x" * (768 * 1024),
            content_type="application/pdf",
        )
        if enabled:
            await oversized
            assert len(requests) == 2 and len(requests[-1].content) > 1_048_576
        else:
            with pytest.raises(ModelGatewayError) as error:
                await oversized
            assert error.value.status_code == 413
            assert not error.value.provider_responded
            assert len(requests) == 1
    for request in requests:
        assert str(request.url) == f"{manifest.base_url}/deployments/{model}/document/ocr"
        assert json.loads(request.content)["model"] == model
        assert request.headers["authorization"] == "Bearer synthetic-bearer"
        assert set(request.extensions["timeout"].values()) == {180.0}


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

def test_open_requirements_are_unmapped_and_fail_closed():
    from pathlib import Path

    doc = json.loads((Path(__file__).resolve().parents[3] / "docs" / "apps-gateway-requirements.json").read_text())
    requirements = doc["requirements"]
    ids = [entry["catalogId"] for entry in requirements]
    assert len(ids) == len(set(ids)) == 15
    staged = {
        entry["catalogId"] for entry in requirements
        if entry.get("status") == "source-mapped-release-held"
    }
    assert staged == {"mistral-document-ai-2512", "mistral-ocr-4-0"}
    full = load_catalog()
    settings = _settings(
        apps_gateway_enabled=True, AZURE_CLIENT_ID="39f0bdd7-4df0-4862-858c-fd96208d87cc",
    )
    catalog = settings.gateway_consumer_catalog(full)
    mapped = json.loads(settings.shared_gateway_activation_manifest)["models"]
    for model in ids:
        assert full.get(model) is not None, model
        if model in staged:
            option = catalog.resolve_deployment(model)
            assert option is not None and option.deploymentName == mapped[model] == model
            continue
        assert catalog.get(model) is None, model
        assert model not in mapped, model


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