"""Thin consumer routing uses issued names, not Azure deployment/SKU selection."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.client import GatewayRequest, ModelGatewayClient, ModelGatewayError
from ai4ia_api.main import create_app
from ai4ia_api.shared_gateway_contract import SharedGatewayManifest
from ai4ia_api.usage.pricing import load_pricing
from tests.conftest import make_settings

CALLER = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
AUDIENCE = "api://synthetic-gateway"
BASE = "https://gateway.example.invalid/issued/v1"
MODELS = {
    "gpt-5.4": "gpt-5-4",
    "gpt-6-astra": "gpt-6-astra",
    "text-embedding-3-large": "text-embedding-3-large",
}


def _manifest(**changes):
    return {
        "baseUrl": BASE,
        "audience": AUDIENCE,
        "scope": f"{AUDIENCE}/.default",
        "callerClientId": CALLER,
        "models": dict(MODELS),
        **changes,
    }


def _settings(**changes):
    return make_settings(
        **{
            "env": "dev",
            "auth_provider": "entra",
            "entra_tenant_id": "11111111-2222-4333-8444-555555555555",
            "entra_audience": "api://synthetic-app",
            "AZURE_CLIENT_ID": CALLER,
            "shared_gateway_enabled": True,
            "shared_gateway_consumer_mode": "thin",
            "shared_gateway_activation_manifest": json.dumps(_manifest()),
            "model_gateway_url": "https://legacy.example.invalid/openai",
            "model_gateway_allowed_hosts": "legacy.example.invalid",
            "model_gateway_auth_mode": "api_key",
            "model_gateway_api_key_header": "S7P-KEY",
            "model_gateway_api_key": "synthetic-legacy-key",
            **changes,
        }
    )


async def _token(scope):
    assert scope == f"{AUDIENCE}/.default"
    return "synthetic-bearer"


def _no_resolution(*args, **kwargs):
    raise AssertionError("Provider deployment/SKU resolution must not run")


@pytest.mark.parametrize("streaming", [False, True])
async def test_canonical_name_endpoint_identity_and_no_sku_resolution(monkeypatch, streaming):
    requests = []

    def handler(request):
        requests.append(request)
        if streaming:
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(SharedGatewayManifest, "resolve_shared_model_key", _no_resolution)
    monkeypatch.setattr(SharedGatewayManifest, "resolve_model_key", _no_resolution)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_settings(), http, shared_gateway_token_provider=_token)
        monkeypatch.setattr(gateway, "shared_gateway_options", _no_resolution)
        if streaming:
            chunks = [chunk async for chunk in gateway.stream(
                deployment="gpt-5-4", messages=[{"role": "user", "content": "test"}],
            )]
            assert chunks[-1].done
        else:
            await gateway.complete(
                deployment="gpt-5-4", messages=[{"role": "user", "content": "test"}],
                params={"tools": [{"type": "function", "function": {"name": "synthetic"}}]},
            )
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == f"{BASE}/chat/completions"
    assert json.loads(request.content)["model"] == "gpt-5-4"
    assert request.headers["authorization"] == "Bearer synthetic-bearer"
    for header in ("S7P-KEY", "api-key", "x-LLMModel", "x-S7PPriority", "x-correlation-id"):
        assert header not in request.headers


async def test_issued_name_is_not_normalized_or_derived():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content)["model"])
        return httpx.Response(200, json={"choices": []})

    settings = _settings(shared_gateway_activation_manifest=json.dumps(
        _manifest(models={"gpt-5.4": "gpt-5-4-reviewed-version"})
    ))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
        await gateway.complete(deployment="gpt-5-4-reviewed-version", messages=[])
    assert seen == ["gpt-5-4-reviewed-version"]


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("api,deployment,path", [
    ("chat", "gpt-5-4", "/chat/completions"),
    ("responses", "gpt-6-astra", "/responses"),
])
@pytest.mark.parametrize("failure", [400, 429, 503, "transport", "redirect"])
async def test_selected_failure_is_terminal_without_retry_or_legacy_escape(
    streaming, api, deployment, path, failure,
):
    requests = []

    def handler(request):
        requests.append(request)
        if failure == "transport":
            raise httpx.ReadError("synthetic transport failure", request=request)
        if failure == "redirect":
            return httpx.Response(307, headers={"location": "https://legacy.example.invalid/openai"})
        return httpx.Response(failure, text="synthetic provider body")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as http:
        gateway = ModelGatewayClient(_settings(), http, shared_gateway_token_provider=_token)
        with pytest.raises(ModelGatewayError) as error:
            if streaming:
                _ = [chunk async for chunk in gateway.stream(deployment=deployment, api=api, messages=[])]
            else:
                await gateway.complete(deployment=deployment, api=api, messages=[])
        assert error.value.shared_gateway
    assert len(requests) == 1
    assert str(requests[0].url) == f"{BASE}{path}"


@pytest.mark.parametrize("field,value", [
    ("store", True), ("previous_response_id", "synthetic"), ("background", False),
    ("conversation", "synthetic"),
])
async def test_stateful_responses_fail_before_token_or_http(field, value):
    gateway = ModelGatewayClient(
        _settings(), shared_gateway_token_provider=_no_resolution,
    )
    with pytest.raises(ModelGatewayError, match="stateless"):
        await gateway.complete(
            deployment="gpt-6-astra", api="responses", messages=[], params={field: value},
        )
    request = GatewayRequest("https://unused.invalid", {}, {"store": False, field: value})
    with pytest.raises(ModelGatewayError, match="stateless"):
        await gateway._shared_request(
            request, deployment="gpt-6-astra", api="responses", eligible=False, sku=None,
        )


async def test_stateless_responses_and_embeddings_use_existing_shared_transport():
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 2.0]}]})
        return httpx.Response(200, json={"output": [], "status": "completed"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_settings(), http, shared_gateway_token_provider=_token)
        await gateway.complete(deployment="gpt-6-astra", api="responses", messages=[])
        assert await gateway.embed(deployment="text-embedding-3-large", inputs=["test"]) == [[1.0, 2.0]]
    assert [str(request.url) for request in requests] == [f"{BASE}/responses", f"{BASE}/embeddings"]
    assert json.loads(requests[0].content)["store"] is False
    assert [json.loads(request.content)["model"] for request in requests] == [
        MODELS["gpt-6-astra"], MODELS["text-embedding-3-large"],
    ]


async def test_responses_smoke_bound_is_reduction_only_and_keeps_production_floor():
    from ai4ia_api.request_constraints import (
        automatic_memory_allowed,
        constrain_request,
        constrain_responses_smoke,
        responses_smoke_output_bound,
        tools_allowed,
    )

    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"status": "completed", "output": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_settings(), http, shared_gateway_token_provider=_token)

        async def send(maximum):
            await gateway.complete(
                deployment="gpt-6-astra", api="responses", messages=[],
                params={"max_output_tokens": maximum, "reasoning_effort": "none"},
            )
            return json.loads(requests[-1].content)

        assert (await send(128))["max_output_tokens"] == 16384
        with constrain_request(tools=False, automatic_memory=False), constrain_responses_smoke(128):
            bounded = await send(128)
            assert bounded["max_output_tokens"] == 128
            assert bounded["reasoning"] == {"effort": "none"}
            assert bounded["store"] is False
            assert not tools_allowed() and not automatic_memory_allowed()
            with constrain_responses_smoke(64):
                assert (await send(64))["max_output_tokens"] == 64
                with constrain_responses_smoke(128):
                    assert responses_smoke_output_bound() == 64
                    before = len(requests)
                    with pytest.raises(ValueError, match="within its bound"):
                        await send(128)
                    assert len(requests) == before
            assert responses_smoke_output_bound() == 128
            for params in ({}, {"max_output_tokens": None}, {"max_tokens": 129},
                           {"max_tokens": True}, {"max_tokens": 0},
                           {"max_tokens": 128, "max_output_tokens": 128}):
                before = len(requests)
                with pytest.raises(ValueError, match="explicit output maximum"):
                    await gateway.complete(
                        deployment="gpt-6-astra", api="responses", messages=[], params=params,
                    )
                assert len(requests) == before
        assert responses_smoke_output_bound() is None
        assert (await send(128))["max_output_tokens"] == 16384
        for bound in (None, True, 0, 129, "128"):
            with pytest.raises(ValueError, match="positive output bound"), constrain_responses_smoke(bound):
                pytest.fail("invalid bound entered the context")


def test_managed_identity_is_the_issued_workload_not_default_credentials(monkeypatch):
    created = []
    monkeypatch.setattr(
        "azure.identity.aio.ManagedIdentityCredential",
        lambda **kwargs: created.append(kwargs),
    )
    ModelGatewayClient(_settings())
    assert created == [{"client_id": CALLER}]


def test_prepared_app_caller_binding_is_accepted_only_for_its_workload_identity():
    # Non-secret staging preparation only; caller reachability/ingress is unqualified.
    caller = "39f0bdd7-4df0-4862-858c-fd96208d87cc"
    audience = "api://1fbab12a-6526-44b5-ac43-b8dd54a25256"
    settings = _settings(
        AZURE_CLIENT_ID=caller,
        shared_gateway_activation_manifest=json.dumps(_manifest(
            baseUrl=(
                "https://ca-pegw-eus2-s7p-candidate.thankfulbay-dd5d4573."
                "eastus2.azurecontainerapps.io/ai4ia-prod/v1"
            ),
            callerClientId=caller, audience=audience, scope=f"{audience}/.default",
        )),
    )
    settings.validate_shared_gateway()
    with pytest.raises(RuntimeError, match="identity"):
        settings.model_copy(update={"api_identity_client_id": CALLER}).validate_shared_gateway()


@pytest.mark.parametrize("changes", [
    {"shared_gateway_activation_manifest": None},
    {"shared_gateway_activation_manifest": "{}"},
    {"shared_gateway_enabled": False},
    {"shared_gateway_scopes": "tool_loop"},
    {"shared_gateway_deployments": "synthetic-provider"},
    {"AZURE_CLIENT_ID": "11111111-2222-4333-8444-555555555555"},
])
def test_missing_or_conflicting_configuration_refuses_startup(changes):
    with pytest.raises(RuntimeError):
        ModelGatewayClient(_settings(**changes))


@pytest.mark.parametrize("changes", [
    {"baseUrl": "https://provider.openai.azure.com/openai/v1"},
    {"baseUrl": "https://gateway.example.invalid/v1?redirect=legacy"},
    {"scope": "api://different/.default"},
    {"models": {}},
    {"models": {"gpt-5.4": "GPT-5.4"}},
    {"models": {"not-an-app-model": "synthetic-model"}},
    {"models": {"gpt-realtime": "gpt-realtime"}},
    {"models": {"gpt-realtime-2": "gpt-realtime-2"}},
])
def test_unresolved_or_unsupported_bindings_refuse_startup(changes):
    with pytest.raises(RuntimeError):
        ModelGatewayClient(_settings(shared_gateway_activation_manifest=json.dumps(_manifest(**changes))))


async def test_old_provider_target_and_wrong_operation_cannot_escape_thin_mode():
    original = load_catalog()
    physical = original.resolve_deployment("gpt-5.4")
    assert physical is not None
    gateway = ModelGatewayClient(_settings(), shared_gateway_token_provider=_no_resolution)
    for deployment, api in [(physical.deploymentName, "chat"), ("gpt-5-4", "responses")]:
        with pytest.raises(ModelGatewayError):
            await gateway.complete(deployment=deployment, api=api, messages=[])
    with pytest.raises(ModelGatewayError):
        await gateway._shared_provider_target(deployment="gpt-5-4", scope="images")


def test_catalog_projection_preserves_policy_and_makes_no_region_or_sku_promise():
    settings = _settings()
    original = load_catalog()
    projected = settings.gateway_consumer_catalog(original)
    entry = projected.get("gpt-5.4")
    assert entry is not None
    assert entry.supportsTools == original.get("gpt-5.4").supportsTools
    target = projected.resolve_deployment("gpt-5.4")
    assert target is not None
    assert (target.deploymentName, target.region, target.sku, target.dataZone) == (
        "gpt-5-4", "gateway", "gateway", None,
    )
    assert projected.resolve_deployment("gpt-5.4", region="eastus2") is None
    assert projected.resolve_deployment("gpt-5.4", data_zone="eu") is None
    assert projected.model_copy(update={"residencyPolicy": "eu"}).resolve_deployment("gpt-5.4") is None
    assert original.resolve_deployment("gpt-5.4").sku != "gateway"
    assert projected.resolve_deployment("gpt-5-mini") == original.resolve_deployment("gpt-5-mini")


def test_application_startup_binds_logical_catalog_and_unknown_gateway_tariff():
    with TestClient(create_app(_settings())) as client:
        state = client.app.state
        assert state.catalog.resolve_deployment("gpt-5.4").deploymentName == "gpt-5-4"
        assert state.usage.pricing.rate("gpt-5.4") is None
        assert state.usage.pricing.rate("gpt-5-mini") == load_pricing().rate("gpt-5-mini")


def test_legacy_startup_keeps_physical_catalog_and_full_pricing():
    # Same fixture as the thin startup test with only the consumer mode flipped.
    settings = _settings(shared_gateway_enabled=False, shared_gateway_consumer_mode="legacy")
    original = load_catalog()
    pricing = load_pricing()
    assert pricing.without_models(set()) is pricing
    with TestClient(create_app(settings)) as client:
        state = client.app.state
        assert not any(
            option.sku == "gateway" for entry in state.catalog.models for option in entry.options
        )
        assert state.catalog.resolve_deployment("gpt-5.4") == original.resolve_deployment("gpt-5.4")
        assert state.usage.pricing.rate("gpt-5.4") == pricing.rate("gpt-5.4")
        assert state.usage.pricing.rate("gpt-5.4") is not None


async def test_rollback_flag_restores_dedicated_path_without_reinterpreting_thin_config():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": []})

    settings = _settings(shared_gateway_enabled=False, shared_gateway_consumer_mode="legacy")
    assert make_settings().shared_gateway_consumer_mode == "legacy"
    original = load_catalog()
    assert settings.gateway_consumer_catalog(original) is original
    physical = original.resolve_deployment("gpt-5.4")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_no_resolution)
        await gateway.complete(deployment=physical.deploymentName, messages=[])
    assert len(requests) == 1
    assert requests[0].url.host == "legacy.example.invalid"
    assert requests[0].headers["S7P-KEY"] == "synthetic-legacy-key"
    assert "authorization" not in requests[0].headers
