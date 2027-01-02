"""Strict thin consumers cannot dispatch to retained legacy model transports."""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from ai4ia_api.auth.base import AuthenticatedUser
from ai4ia_api.auth.dependencies import get_current_user
from ai4ia_api.catalog import ModelCatalog, load_catalog
from ai4ia_api.code_interpreter.client import CodeInterpreterClient, CodeInterpreterError
from ai4ia_api.config import shared_gateway_edit_route
from ai4ia_api.decisions import DecisionExecution, DecisionRequest
from ai4ia_api.gateway.client import GatewayRequest, ModelGatewayClient, ModelGatewayError
from ai4ia_api.images.availability import available_image_edit_model_ids, default_image_edit_model_id
from ai4ia_api.main import create_app
from ai4ia_api.photo_avatars.provider import PhotoAvatarGateway
from ai4ia_api.routers.realtime import LiveVoiceProviderError, _resolve_live_voice_provider
from tests.decision_fixture import write_decision_catalog
from tests.conftest import make_settings
from tests.test_thin_gateway_consumer import BASE, MODELS, _manifest, _no_resolution, _settings, _token


class LegacySend(Exception):
    pass


def _legacy_send(request):
    assert request.url.host == "legacy.example.invalid"
    raise LegacySend


@pytest.mark.parametrize("enabled,mode", [(False, "legacy"), (True, "legacy"), (False, "thin")])
def test_strict_requires_enabled_thin_consumer(enabled, mode):
    settings = _settings(
        shared_gateway_strict=True, shared_gateway_enabled=enabled, shared_gateway_consumer_mode=mode,
    )
    with pytest.raises(RuntimeError, match="STRICT requires"):
        settings.validate_runtime()


@pytest.mark.parametrize("feature", [
    "realtime_enabled", "realtime_ga_enabled", "speech_voice_live_enabled", "claude_enabled",
    "claude_external_enabled", "claude_gateway_enabled", "photo_avatars_enabled",
    "document_compute_enabled", "inline_document_compute_enabled",
])
def test_strict_refuses_independent_legacy_model_features(feature):
    with pytest.raises(RuntimeError, match="STRICT disables legacy model routes"):
        _settings(shared_gateway_strict=True, **{feature: True}).validate_runtime()


@pytest.mark.parametrize("auth", ["none", "api_key"])
def test_strict_startup_needs_no_proxy_url_or_key_and_only_exposes_issued_models(auth):
    settings = _settings(
        shared_gateway_strict=True, model_gateway_url="", model_gateway_auth_mode=auth,
        model_gateway_api_key=None, model_gateway_allowed_hosts=None,
        realtime_base_url="https://unused.invalid/openai",
        realtime_gateway_api_key="unused", realtime_ga_base_url="https://unused.invalid/openai/v1",
        realtime_ga_gateway_api_key="unused",
        speech_voice_live_base_url="https://unused.invalid/voice",
        speech_voice_live_gateway_api_key="unused-speech",
    )
    with TestClient(create_app(settings)) as client:
        catalog = client.app.state.catalog
        assert {entry.id for entry in catalog.models} == set(MODELS)
        assert catalog.resolve_deployment("gpt-5-mini") is None
        assert catalog.get("gpt-5-mini") is None
        assert {o.deploymentName for entry in catalog.models for o in entry.options} == set(MODELS.values())
        assert catalog.conversational_models()


@pytest.mark.parametrize("strict", [False, True])
def test_actual_model_and_feature_options_use_strict_catalog(strict, tmp_path):
    # The shipped catalog has no Decision row; a synthetic one keeps the
    # nonstrict control able to expose a Decision option.
    settings = _settings(shared_gateway_strict=strict)
    settings.model_catalog_path = str(write_decision_catalog(tmp_path))
    app = create_app(settings)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    with TestClient(app) as client:
        response = client.get("/api/models")
        assert response.status_code == 200
        models = {entry["id"] for entry in response.json()["models"]}
        assert models == set(MODELS) if strict else models > set(MODELS)
        response = client.get("/api/decisions/options")
        assert response.status_code == 200
        assert bool(response.json()["models"]) is not strict


@pytest.mark.parametrize("mode", ["legacy", "thin", "strict"])
def test_image_edit_default_stays_valid_in_model_listing(mode):
    original = load_catalog()
    preferred = next(entry for entry in original.models if entry.imageEditingDefault)
    assert preferred.id.startswith("gpt-image-")
    assert preferred.imageEditing
    editing_ids = available_image_edit_model_ids(original)
    assert preferred.id in editing_ids
    assert default_image_edit_model_id(original) == preferred.id
    assert shared_gateway_edit_route(preferred) is not None
    models = {**MODELS, **{
        model_id: f"issued-image-{index}" for index, model_id in enumerate(editing_ids)
    }}
    settings = make_settings() if mode == "legacy" else _settings(
        shared_gateway_strict=mode == "strict",
        shared_gateway_activation_manifest=json.dumps(_manifest(models=models)),
    )
    app = create_app(settings)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    with TestClient(app) as client:
        response = client.get("/api/models")
        assert response.status_code == 200, response.text
        catalog = app.state.catalog
        rebuilt = ModelCatalog(residencyPolicy=catalog.residencyPolicy, models=catalog.models)
        for checked in (rebuilt, ModelCatalog.model_validate(response.json())):
            entry = checked.get(preferred.id)
            assert entry is not None
            assert entry.imageEditing is (mode == "legacy")
            assert entry.imageEditingDefault is (mode == "legacy")
            assert (shared_gateway_edit_route(entry) is not None) is (mode == "legacy")
            assert available_image_edit_model_ids(checked) == (
                editing_ids if mode == "legacy" else []
            )
            assert default_image_edit_model_id(checked) == (
                preferred.id if mode == "legacy" else None
            )
            if mode != "legacy":
                assert [option.deploymentName for option in entry.options] == [models[entry.id]]


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("operation", [
    "chat", "stream", "responses", "responses_stream", "embeddings", "images", "image_edits",
    "speech", "transcription", "ocr", "anthropic", "anthropic_stream", "decision",
])
async def test_unissued_and_provider_operations_never_send_in_strict_mode(strict, operation, tmp_path):
    catalog_path = str(write_decision_catalog(tmp_path))
    original = load_catalog(catalog_path)
    target = original.resolve_deployment("gpt-5-mini")
    assert target is not None
    deployment = target.deploymentName
    if operation == "decision":
        entry = next(m for m in original.models if m.category == "decision" and original.available(m))
        deployment = original.resolve_deployment(entry.id).deploymentName

    async def invoke(gateway):
        if operation in {"stream", "responses_stream", "anthropic_stream"}:
            api = {"stream": "chat", "responses_stream": "responses",
                   "anthropic_stream": "anthropic"}[operation]
            return [chunk async for chunk in gateway.stream(deployment=deployment, messages=[], api=api)]
        if operation in {"chat", "responses", "anthropic"}:
            return await gateway.complete(
                deployment=deployment, messages=[], api="chat" if operation == "chat" else operation,
            )
        if operation == "embeddings":
            return await gateway.embed(deployment=deployment, inputs=["synthetic"])
        if operation == "images":
            return await gateway.generate_image(deployment=deployment, prompt="synthetic")
        if operation == "image_edits":
            return await gateway.edit_image(
                deployment=deployment, prompt="synthetic", image=b"synthetic", image_content_type="image/png",
            )
        if operation == "speech":
            return await gateway.synthesize_speech(
                deployment=deployment, text="synthetic", voice="synthetic", response_format="wav",
            )
        if operation == "transcription":
            return await gateway.transcribe(
                deployment=deployment, audio=b"synthetic", filename="test.wav", content_type="audio/wav",
            )
        if operation == "ocr":
            return await gateway.analyze_document(
                deployment=deployment, data=b"synthetic", content_type="application/pdf",
            )
        return await gateway.decide(
            deployment=deployment,
            request=DecisionRequest.model_validate({
                "model": entry.id, "input": "synthetic",
                "questions": [{"name": "choice", "type": "noul", "instructions": "Synthetic?"}],
            }),
            execution=DecisionExecution(),
        )

    requests = []

    def handler(request):
        requests.append(request)
        return _legacy_send(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        settings = _settings(shared_gateway_strict=strict)
        settings.model_catalog_path = catalog_path
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_no_resolution)
        with pytest.raises(ModelGatewayError if strict else LegacySend) as error:
            await invoke(gateway)
        if strict:
            assert error.value.status_code == 400
            assert error.value.shared_gateway
            assert not error.value.provider_responded
            assert "not issued" in error.value.detail
    assert len(requests) == (0 if strict else 1)


@pytest.mark.parametrize("scope", [
    "images", "image_edits", "speech", "transcription", "document_ocr", "decision", "video",
])
async def test_issued_name_does_not_authorize_provider_operation(scope):
    async with httpx.AsyncClient(transport=httpx.MockTransport(_legacy_send)) as http:
        gateway = ModelGatewayClient(
            _settings(shared_gateway_strict=True), http, shared_gateway_token_provider=_no_resolution,
        )
        with pytest.raises(ModelGatewayError, match="not supported"):
            await gateway._shared_provider_target(deployment="gpt-5-4", scope=scope)


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("streaming", [False, True])
async def test_final_transport_boundary_refuses_legacy_even_without_selection(strict, streaming):
    async with httpx.AsyncClient(transport=httpx.MockTransport(_legacy_send)) as http:
        gateway = ModelGatewayClient(
            _settings(shared_gateway_strict=strict), http, shared_gateway_token_provider=_no_resolution,
        )
        request = GatewayRequest("https://legacy.example.invalid/openai/test", {}, {})
        with pytest.raises(ModelGatewayError if strict else LegacySend):
            if streaming:
                async with gateway._stream_request(http, request, deployment="synthetic", evidence=None):
                    pytest.fail("Legacy stream must not open")
            else:
                await gateway._post(http, request.url, surface="chat", deployment="synthetic", payload={})


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("api,deployment,path", [
    ("chat", "gpt-5-4", "/chat/completions"),
    ("responses", "gpt-6-astra", "/responses"),
    ("embedding", "text-embedding-3-large", "/embeddings"),
])
async def test_issued_operations_remain_shared_only_without_proxy_credentials(strict, api, deployment, path):
    requests = []

    def handler(request):
        requests.append(request)
        assert str(request.url) == BASE + path
        assert request.headers["authorization"] == "Bearer synthetic-bearer"
        assert "S7P-KEY" not in request.headers
        if path == "/embeddings":
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})
        return httpx.Response(200, json={"data": [], "output": [], "choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _settings(shared_gateway_strict=strict, model_gateway_url="", model_gateway_api_key=None),
            http, shared_gateway_token_provider=_token,
        )
        if api == "embedding":
            await gateway.embed(deployment=deployment, inputs=["synthetic"])
        else:
            await gateway.complete(deployment=deployment, api=api, messages=[])
    assert len(requests) == 1


@pytest.mark.parametrize("provider", ["azure_openai", "speech_voice_live"])
@pytest.mark.parametrize("strict", [False, True])
def test_separate_realtime_transports_cannot_resolve_in_strict_mode(provider, strict):
    settings = _settings(
        shared_gateway_strict=strict, speech_voice_live_enabled=True,
        speech_transport="legacy_gateway",
        speech_voice_live_base_url="https://legacy.example.invalid/voice",
        speech_voice_live_gateway_api_key="unused",
        voice_provider_allowlist="azure_openai,speech_voice_live",
    )
    state = SimpleNamespace(catalog=load_catalog())
    if strict:
        with pytest.raises(LiveVoiceProviderError, match="strict shared gateway"):
            _resolve_live_voice_provider(state, settings, provider, model=None, region=None)
    else:
        assert _resolve_live_voice_provider(state, settings, provider, model=None, region=None).base_url


@pytest.mark.parametrize("strict", [False, True])
async def test_separate_legacy_clients_cannot_be_constructed_in_strict_mode(strict):
    settings = _settings(shared_gateway_strict=strict, speech_transport="legacy_gateway")
    async with httpx.AsyncClient(transport=httpx.MockTransport(_legacy_send)) as http:
        if strict:
            with pytest.raises(CodeInterpreterError, match="strict shared gateway"):
                CodeInterpreterClient(settings, http_client=http)
            with pytest.raises(RuntimeError, match="strict shared gateway"):
                PhotoAvatarGateway(settings, http_client=http)
        else:
            assert CodeInterpreterClient(settings, http_client=http).responses_url()
            assert PhotoAvatarGateway(settings, http_client=http).root


def test_shipped_catalog_has_no_decision_options():
    app = create_app(_settings(shared_gateway_strict=False))
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    assert not any(entry.category == "decision" for entry in load_catalog().models)
    with TestClient(app) as client:
        response = client.get("/api/decisions/options")
        assert response.status_code == 200
        assert response.json()["models"] == []
