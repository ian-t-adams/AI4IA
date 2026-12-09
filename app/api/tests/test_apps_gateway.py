"""The apps switch owns every model dispatch, with a reversible legacy posture."""
from __future__ import annotations

import json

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
            "MAI-Thinking-1": "mai-thinking-1",
            "FLUX.2-pro": "flux-2-pro", "FLUX.2-flex": "flux-2-flex",
            "gpt-4o-mini-tts": "gpt-4o-mini-tts", "embed-v-4-0": "embed-v-4-0",
        },
        modelOperations={
            "gpt-5.4": ["/chat/completions"], "gpt-6-astra": ["/responses"],
            "gpt-image-2": ["/images/generations"], "MAI-Image-2.6": ["/mai/images/generations"],
            "text-embedding-3-large": ["/embeddings"],
            "MAI-Thinking-1": ["/mai/chat/completions"],
            "FLUX.2-pro": ["/images/generations"], "FLUX.2-flex": ["/images/generations"],
            "gpt-4o-mini-tts": ["/audio/speech"], "embed-v-4-0": ["/embeddings"],
        },
    )
    path = tmp_path / "apps.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return _settings(**{
        "apps_gateway_enabled": True, "apps_gateway_config_path": str(path),
        "realtime_enabled": True, "image_editing_enabled": True, **changes,
    })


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
    assert catalog.get("gpt-audio-1.5") is None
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


def test_incorrect_operation_allowlist_refuses_before_dispatch(tmp_path):
    path = tmp_path / "wrong.json"
    path.write_text(json.dumps(_manifest(modelOperations={
        key: ["/images/generations"] for key in _manifest()["models"]
    })), encoding="utf-8")
    settings = _settings(apps_gateway_enabled=True, apps_gateway_config_path=str(path))
    with pytest.raises(RuntimeError, match="operation"):
        ModelGatewayClient(settings, shared_gateway_token_provider=_token)


@pytest.mark.parametrize("overflow", [False, True])
async def test_exact_gateway_body_limit(tmp_path, overflow):
    payload = {"model": "gpt-5-4", "messages": [{"role": "user", "content": ""}]}
    overhead = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
    payload["messages"][0]["content"] = "x" * (1024 * 1024 - overhead + int(overflow))
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_apps_settings(tmp_path), http, shared_gateway_token_provider=_token)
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

def test_open_requirements_are_unmapped_and_fail_closed(tmp_path):
    from pathlib import Path

    doc = json.loads((Path(__file__).resolve().parents[3] / "docs" / "apps-gateway-requirements.json").read_text())
    ids = [entry["catalogId"] for entry in doc["requirements"]]
    assert len(ids) == len(set(ids)) == 15
    ready = {
        entry["catalogId"] for entry in doc["requirements"]
        if entry.get("status") == "source-ready-awaiting-app-qualification"
    }
    assert len(ready) == 5
    full = load_catalog()
    catalog = _apps_settings(tmp_path).gateway_consumer_catalog(full)
    mapped = json.dumps(json.loads(
        (Path(__file__).resolve().parents[1] / "src" / "ai4ia_api" / "data" / "apps_gateway.json").read_text()
    ))
    for model in ids:
        assert full.get(model) is not None, model
        if model in ready:
            assert catalog.get(model) is not None, model
            assert f'"{model}"' in mapped, model
        else:
            assert catalog.get(model) is None, model
            assert f'"{model}"' not in mapped, model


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


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("apps", [False, True])
async def test_mai_text_uses_exact_native_path_and_buffered_nonstreaming_delivery(tmp_path, stream, apps):
    settings = _apps_settings(tmp_path) if apps else _settings(
        shared_gateway_activation_manifest=json.dumps(_manifest(
            models={"MAI-Thinking-1": "mai-thinking-1"},
            modelOperations={"MAI-Thinking-1": ["/mai/chat/completions"]},
        )),
    )
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={
            "model": "MAI-Thinking-1",
            "choices": [{"message": {"role": "assistant", "content": "synthetic answer"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        }, headers=_RESPONSE_HEADERS)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
        assert gateway.shared_gateway_options(
            "mai-thinking-1", "mai", scope="mai_chat", streaming=stream,
        ) == {"shared_gateway_eligible": True}
        with capture_gateway_response_metadata() as metadata:
            kwargs = dict(
                deployment="mai-thinking-1", api="mai",
                messages=[{"role": "user", "content": "synthetic prompt"}],
                params={"max_tokens": 256},
            )
            if stream:
                chunks = [chunk async for chunk in gateway.stream(**kwargs)]
                assert len(chunks) == 2
                assert chunks[0].delta == "synthetic answer"
                assert chunks[-1].done and chunks[-1].usage["total_tokens"] == 5
            else:
                result = await gateway.complete(**kwargs)
                assert result["choices"][0]["message"]["content"] == "synthetic answer"
    assert len(requests) == 1
    assert requests[0].url.path.endswith("/v1/mai/chat/completions")
    assert not requests[0].url.query
    assert requests[0].headers["authorization"] == "Bearer synthetic-bearer"
    assert "S7P-KEY" not in requests[0].headers
    assert json.loads(requests[0].content) == {
        "model": "mai-thinking-1", "messages": kwargs["messages"],
        "max_tokens": 256, "stream": False,
    }
    if apps:
        assert metadata.response_headers().get("x-ai4ia-gateway-delivery") == (
            "buffered-nonstreaming" if stream else None
        )


@pytest.mark.parametrize("params,messages", [
    ({"tools": [{"type": "function", "function": {"name": "synthetic"}}]}, []),
    ({"tool_choice": "auto"}, []),
    ({"temperature": 0.5}, []),
    ({"response_format": {"type": "json_object"}}, []),
    ({}, [{"role": "tool", "content": "synthetic"}]),
    ({}, [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "synthetic"}}]}]),
])
async def test_mai_unqualified_shapes_refuse_before_auth_or_dispatch(tmp_path, params, messages):
    gateway = ModelGatewayClient(
        _apps_settings(tmp_path),
        shared_gateway_token_provider=lambda _: pytest.fail("Must not acquire a token"),
    )
    with pytest.raises((ModelGatewayError, ValueError), match="text|tools"):
        await gateway.complete(
            deployment="mai-thinking-1", api="mai", messages=messages, params=params,
        )


@pytest.mark.parametrize("api", ["chat", "responses", "embedding"])
def test_mai_cannot_use_another_thin_operation(tmp_path, api):
    gateway = ModelGatewayClient(
        _apps_settings(tmp_path),
        shared_gateway_token_provider=lambda _: pytest.fail("Must not acquire a token"),
    )
    with pytest.raises(ModelGatewayError, match="operation"):
        gateway._require_thin_operation("mai-thinking-1", api)


@pytest.mark.parametrize("status", [403, 429, 503, 307, "timeout"])
async def test_mai_buffered_facade_never_retries_or_falls_back(tmp_path, status):
    requests = []

    def handler(request):
        requests.append(request)
        if status == "timeout":
            raise httpx.ReadTimeout("synthetic", request=request)
        return httpx.Response(status, headers={"Location": "https://unused.invalid", "Retry-After": "9"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as http:
        gateway = ModelGatewayClient(_apps_settings(tmp_path), http, shared_gateway_token_provider=_token)
        with pytest.raises(ModelGatewayError) as error:
            _ = [chunk async for chunk in gateway.stream(
                deployment="mai-thinking-1", api="mai", messages=[], params={"max_tokens": 256},
            )]
        assert error.value.shared_gateway
    assert len(requests) == 1


@pytest.mark.parametrize("with_tools", [False, True])
async def test_final_mai_request_guard_pairs_tool_refusal_with_text_dispatch(tmp_path, with_tools):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_apps_settings(tmp_path), http, shared_gateway_token_provider=_token)
        body = {"messages": [{"role": "user", "content": "synthetic"}], "max_tokens": 256}
        if with_tools:
            body["tools"] = [{"type": "function", "function": {"name": "synthetic"}}]

        async def dispatch():
            request, base = await gateway._shared_request(
                GatewayRequest("https://unused.invalid", {}, body),
                deployment="mai-thinking-1", api="mai", eligible=True, sku=None,
            )
            await gateway._post(
                http, request.url, surface="chat", deployment="mai-thinking-1",
                payload=request.json, api="mai", gateway_url=base,
                headers=request.headers, json=request.json,
            )

        if with_tools:
            with pytest.raises(ModelGatewayError, match="tools"):
                await dispatch()
        else:
            await dispatch()
    assert len(requests) == (0 if with_tools else 1)


@pytest.mark.parametrize("model", ["flux-2-pro", "flux-2-flex"])
async def test_flux_thin_lane_sends_gateway_owned_openai_shape(tmp_path, model):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": "synthetic"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_apps_settings(tmp_path), http, shared_gateway_token_provider=_token)
        await gateway.generate_image(deployment=model, api="bfl", prompt="synthetic", size="1024x1024")
    assert len(requests) == 1
    assert requests[0].url.path.endswith("/v1/images/generations")
    assert not requests[0].url.query
    assert json.loads(requests[0].content) == {
        "model": model, "prompt": "synthetic", "n": 1, "size": "1024x1024",
    }


async def test_speech_thin_lane_preserves_binary_and_audio_timeout(tmp_path):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=b"ID3synthetic", headers={"Content-Type": "audio/mpeg"})

    settings = _apps_settings(tmp_path, gateway_audio_timeout_seconds=37)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
        result = await gateway.synthesize_speech(
            deployment="gpt-4o-mini-tts", text="synthetic", voice="alloy", response_format="mp3",
        )
    assert result == b"ID3synthetic"
    assert len(requests) == 1
    assert requests[0].url.path.endswith("/v1/audio/speech")
    assert not requests[0].url.query
    assert requests[0].extensions["timeout"]["read"] == 37
    assert json.loads(requests[0].content) == {
        "model": "gpt-4o-mini-tts", "input": "synthetic", "voice": "alloy", "response_format": "mp3",
    }


async def test_configurable_cohere_embedding_uses_float_gateway_response(tmp_path):
    from ai4ia_api.memory.embedder import GatewayEmbedder

    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_apps_settings(tmp_path), http, shared_gateway_token_provider=_token)
        embedder = GatewayEmbedder(gateway=gateway, deployment="embed-v-4-0")
        assert await embedder.embed(["synthetic"]) == [[0.1, 0.2]]
    assert len(requests) == 1
    assert requests[0].url.path.endswith("/v1/embeddings")
    assert not requests[0].url.query
    assert json.loads(requests[0].content) == {
        "model": "embed-v-4-0", "input": ["synthetic"], "encoding_format": "float",
    }