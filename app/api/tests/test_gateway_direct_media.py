"""Offline controls for the default-off direct gateway-owned image path."""
from __future__ import annotations

import json

import httpx
import pytest

from ai4ia_api.catalog import load_catalog
from ai4ia_api.config import (
    GATEWAY_DIRECT_MEDIA_SCOPE,
    GatewayDirectBinding,
    GatewayDirectVideoTarget,
)
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from tests.conftest import make_settings

CATALOG_DEPLOYMENT = "gpt-image-2-slurmfactory-eastus2-glbl"
BINDING = (
    f"{CATALOG_DEPLOYMENT}=pegw-models-slurmfactory-eastus2/gpt-image-2/"
    "gpt-image-2/eastus2/GlobalStandard"
)
DIRECT_URL = (
    "https://pegw-models-slurmfactory-eastus2.cognitiveservices.azure.com"
    "/openai/deployments/gpt-image-2/images/generations"
)


def _settings(**overrides):
    base = dict(
        image_generation_enabled=True,
        gateway_direct_image_enabled=True,
        gateway_direct_image_bindings=BINDING,
        model_gateway_auth_mode="api_key",
        model_gateway_api_key="legacy-proxy-key",
    )
    base.update(overrides)
    return make_settings(**base)


def _catalog(settings):
    return load_catalog(
        settings.model_catalog_path, settings.data_residency, settings.claude_runtime_enabled,
    )


class Recorder:
    def __init__(self, response: httpx.Response | None = None, exc: Exception | None = None):
        self.response = response
        self.exc = exc
        self.requests: list[httpx.Request] = []
        self.scopes: list[str] = []

    async def token(self, scope: str) -> str:
        self.scopes.append(scope)
        return "synthetic-entra-token"

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.exc is not None:
            raise self.exc
        if self.response is not None:
            return self.response
        return httpx.Response(200, json={"data": [{"b64_json": "AA=="}]})


async def _generate(settings, recorder: Recorder, deployment: str = CATALOG_DEPLOYMENT):
    async with httpx.AsyncClient(transport=httpx.MockTransport(recorder.handle)) as http:
        gateway = ModelGatewayClient(
            settings, http, direct_media_token_provider=recorder.token,
        )
        return await gateway.generate_image(
            deployment=deployment, prompt="Synthetic", size="1024x1024",
        )


# ---- binding parsing / startup validation ----


def test_binding_parses_one_explicit_tuple():
    assert _settings().gateway_direct_image_binding_map == {
        CATALOG_DEPLOYMENT: GatewayDirectBinding(
            "pegw-models-slurmfactory-eastus2", "gpt-image-2", "gpt-image-2",
            "eastus2", "GlobalStandard",
        ),
    }
    assert GatewayDirectBinding(
        "pegw-models-slurmfactory-eastus2", "d", "m", "r", "Standard",
    ).endpoint == "https://pegw-models-slurmfactory-eastus2.cognitiveservices.azure.com"


@pytest.mark.parametrize("bindings", [
    "no-equals-sign",
    f"{CATALOG_DEPLOYMENT}=acct/dep/model/eastus2",
    f"{CATALOG_DEPLOYMENT}=Acct-Upper/dep/model/eastus2/GlobalStandard",
    f"{CATALOG_DEPLOYMENT}=acct.evil.example/dep/model/eastus2/GlobalStandard",
    f"{CATALOG_DEPLOYMENT}=acct/dep/model/eastus2/ProvisionedManaged",
    f"{CATALOG_DEPLOYMENT}=acct/../model/eastus2/GlobalStandard",
    f"{BINDING},{BINDING}",
])
def test_malformed_or_duplicate_bindings_refuse(bindings):
    with pytest.raises(RuntimeError, match="BINDINGS"):
        _ = _settings(gateway_direct_image_bindings=bindings).gateway_direct_image_binding_map


def test_default_off_and_accepting_control():
    make_settings().validate_gateway_direct_media()
    assert make_settings().gateway_direct_image_enabled is False
    _settings().validate_gateway_direct_media()


@pytest.mark.parametrize(("overrides", "message"), [
    ({"gateway_direct_image_bindings": None}, "requires AI4IA_GATEWAY_DIRECT_IMAGE_BINDINGS"),
    ({"image_generation_enabled": False}, "requires AI4IA_IMAGE_GENERATION_ENABLED"),
    ({"gateway_direct_image_timeout_seconds": 0}, "TIMEOUT"),
    ({"gateway_direct_image_timeout_seconds": 301}, "TIMEOUT"),
    ({"shared_gateway_scopes": "images"}, "'images'"),
])
def test_unsafe_direct_image_posture_refuses(overrides, message):
    with pytest.raises(RuntimeError, match=message):
        _settings(**overrides).validate_gateway_direct_media()


def test_video_is_reserved_and_refuses():
    with pytest.raises(RuntimeError, match="VIDEO"):
        make_settings(gateway_direct_video_enabled=True).validate_gateway_direct_media()


VIDEO_ENDPOINT = "https://pegw-models-slurmfactory-eastus2.cognitiveservices.azure.com/"


def test_video_target_is_staged_default_off():
    assert make_settings().gateway_direct_video_target is None
    settings = make_settings(
        gateway_direct_video_endpoint=VIDEO_ENDPOINT,
        gateway_direct_video_deployment="fal-ltx-2-5-fast",
    )
    settings.validate_gateway_direct_media()
    assert settings.gateway_direct_video_enabled is False
    target = settings.gateway_direct_video_target
    assert target == GatewayDirectVideoTarget(
        "pegw-models-slurmfactory-eastus2", "fal-ltx-2-5-fast",
    )
    assert target is not None and target.endpoint == VIDEO_ENDPOINT.rstrip("/")
    with pytest.raises(RuntimeError, match="VIDEO_ENABLED is reserved"):
        make_settings(
            gateway_direct_video_enabled=True,
            gateway_direct_video_endpoint=VIDEO_ENDPOINT,
            gateway_direct_video_deployment="fal-ltx-2-5-fast",
        ).validate_gateway_direct_media()


@pytest.mark.parametrize(("endpoint", "deployment"), [
    (VIDEO_ENDPOINT, None),
    (None, "fal-ltx-2-5-fast"),
    ("http://pegw-models-slurmfactory-eastus2.cognitiveservices.azure.com", "d"),
    ("https://acct.cognitiveservices.azure.com.evil.example", "d"),
    ("https://acct.openai.azure.com", "d"),
    ("https://acct.cognitiveservices.azure.com/openai", "d"),
    (VIDEO_ENDPOINT, "../d"),
])
def test_malformed_or_partial_video_target_refuses(endpoint, deployment):
    with pytest.raises(RuntimeError, match="VIDEO_ENDPOINT"):
        make_settings(
            gateway_direct_video_endpoint=endpoint,
            gateway_direct_video_deployment=deployment,
        ).validate_gateway_direct_media()


@pytest.mark.parametrize("timeout", [0, 601])
def test_video_timeout_is_bounded(timeout):
    with pytest.raises(RuntimeError, match="VIDEO_TIMEOUT"):
        make_settings(
            gateway_direct_video_timeout_seconds=timeout,
        ).validate_gateway_direct_media()


def test_catalog_accepts_exact_gpt_image_binding():
    settings = _settings()
    settings.validate_gateway_direct_media_catalog(_catalog(settings))


@pytest.mark.parametrize("bindings", [
    # Wrong region, SKU and provider model for the same catalog deployment.
    f"{CATALOG_DEPLOYMENT}=pegw-models-slurmfactory-eastus2/gpt-image-2/gpt-image-2/"
    "swedencentral/GlobalStandard",
    f"{CATALOG_DEPLOYMENT}=pegw-models-slurmfactory-eastus2/gpt-image-2/gpt-image-2/"
    "eastus2/DataZoneStandard",
    f"{CATALOG_DEPLOYMENT}=pegw-models-slurmfactory-eastus2/gpt-image-2/gpt-image-1.5/"
    "eastus2/GlobalStandard",
])
def test_catalog_mismatch_refuses(bindings):
    settings = _settings(gateway_direct_image_bindings=bindings)
    with pytest.raises(RuntimeError, match="exactly"):
        settings.validate_gateway_direct_media_catalog(_catalog(settings))


@pytest.mark.parametrize("model", ["MAI-Image-2.6", "FLUX.2-pro"])
def test_non_openai_image_families_refuse(model):
    probe = _settings()
    option = _catalog(probe).resolve_deployment(model)
    assert option is not None
    settings = _settings(gateway_direct_image_bindings=(
        f"{option.deploymentName}=pegw-models-slurmfactory-{option.region}/opaque/"
        f"{model}/{option.region}/{option.sku}"
    ))
    with pytest.raises(RuntimeError, match="provider protocol"):
        settings.validate_gateway_direct_media_catalog(_catalog(settings))


def test_unknown_catalog_deployment_refuses():
    settings = _settings(gateway_direct_image_bindings=(
        "not-a-catalog-deployment=pegw-models-slurmfactory-eastus2/gpt-image-2/"
        "gpt-image-2/eastus2/GlobalStandard"
    ))
    with pytest.raises(RuntimeError, match="not an eligible"):
        settings.validate_gateway_direct_media_catalog(_catalog(settings))


# ---- dispatch ----


async def test_flag_off_keeps_the_legacy_gateway_route():
    recorder = Recorder()
    await _generate(_settings(gateway_direct_image_enabled=False), recorder)
    (request,) = recorder.requests
    assert str(request.url).startswith("http://gateway.test/")
    assert request.headers.get("Ocp-Apim-Subscription-Key") == "legacy-proxy-key"
    assert recorder.scopes == []


async def test_bound_deployment_calls_the_gateway_account_with_entra():
    recorder = Recorder()
    result = await _generate(_settings(), recorder)
    assert result == {"data": [{"b64_json": "AA=="}]}
    (request,) = recorder.requests
    assert str(request.url).split("?")[0] == DIRECT_URL
    assert request.url.params["api-version"] == "2024-10-21"
    assert request.headers["Authorization"] == "Bearer synthetic-entra-token"
    assert "Ocp-Apim-Subscription-Key" not in request.headers
    assert recorder.scopes == [GATEWAY_DIRECT_MEDIA_SCOPE]
    assert json.loads(request.content) == {"prompt": "Synthetic", "n": 1, "size": "1024x1024"}


async def test_unbound_deployment_stays_on_the_legacy_route():
    recorder = Recorder()
    await _generate(_settings(), recorder, deployment="gpt-image-1.5-slurmfactory-eastus2-glbl")
    (request,) = recorder.requests
    assert str(request.url).startswith("http://gateway.test/")
    assert recorder.scopes == []


async def test_direct_429_surfaces_retry_after_without_retry():
    recorder = Recorder(httpx.Response(429, headers={"Retry-After": "7"}, text="busy"))
    with pytest.raises(ModelGatewayError) as raised:
        await _generate(_settings(), recorder)
    assert raised.value.status_code == 429
    assert raised.value.retry_after_seconds == 7
    assert raised.value.provider_responded is True
    assert len(recorder.requests) == 1


async def test_direct_5xx_is_sanitized_and_single_attempt():
    recorder = Recorder(httpx.Response(503, text="internal provider detail"))
    with pytest.raises(ModelGatewayError) as raised:
        await _generate(_settings(), recorder)
    assert raised.value.status_code == 503
    assert "internal provider detail" not in raised.value.detail
    assert len(recorder.requests) == 1


async def test_direct_redirect_is_refused():
    recorder = Recorder(httpx.Response(302, headers={"Location": "https://elsewhere.example/x"}))
    with pytest.raises(ModelGatewayError) as raised:
        await _generate(_settings(), recorder)
    assert raised.value.status_code == 502
    assert len(recorder.requests) == 1


async def test_direct_transport_failure_is_unknown_outcome():
    recorder = Recorder(exc=httpx.ReadTimeout("synthetic"))
    with pytest.raises(ModelGatewayError) as raised:
        await _generate(_settings(), recorder)
    assert raised.value.status_code == 502
    assert "unknown" in raised.value.detail
    assert len(recorder.requests) == 1


async def test_direct_token_failure_refuses_before_egress():
    recorder = Recorder()

    async def broken(scope: str) -> str:
        raise RuntimeError("no identity")

    async with httpx.AsyncClient(transport=httpx.MockTransport(recorder.handle)) as http:
        gateway = ModelGatewayClient(_settings(), http, direct_media_token_provider=broken)
        with pytest.raises(ModelGatewayError) as raised:
            await gateway.generate_image(deployment=CATALOG_DEPLOYMENT, prompt="Synthetic")
    assert raised.value.status_code == 503
    assert recorder.requests == []


# ---- MAI safety flags key on the catalog model, not the opaque deployment ----


def test_mai_flags_follow_the_catalog_model_id():
    gateway = ModelGatewayClient(make_settings())
    flagged = gateway.build_image_request(
        deployment="mai-image-2-6", prompt="Synthetic", api="mai", model_id="MAI-Image-2.6",
    )
    assert flagged.json["web_grounding"] is False
    assert flagged.json["auto_aspect_ratio"] is False
    unflagged = gateway.build_image_request(
        deployment="mai-image-2-6", prompt="Synthetic", api="mai", model_id="MAI-Image-2.7",
    )
    assert "web_grounding" not in unflagged.json
