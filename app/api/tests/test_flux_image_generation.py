"""Apps-lane FLUX.2 generation: optional choices on the shared image route.

FLUX is generation-only. The app sends model, prompt, n=1 and an optional
allowlisted size; the gateway owns every provider field. Only one inline PNG is
accepted. Mocked transports only: no live or billable calls.
"""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from ai4ia_api.catalog import load_catalog
from ai4ia_api.config import Settings
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.images.service import ImageGenerationError, ImageGenerationService
from ai4ia_api.thin_gateway_contract import (
    AppsFluxImageError,
    apps_flux_image_body,
    parse_apps_flux_image,
)
from tests.test_image_api import TINY_PNG_B64 as PNG_B64

FLUX = {"FLUX.2-pro": "flux-2-pro", "FLUX.2-flex": "flux-2-flex"}
JPEG_B64 = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x00" * 32).decode()
FORBIDDEN = {
    "width", "height", "num_images", "output_format", "safety_tolerance",
    "quality", "style", "response_format", "stream",
}


def _settings(**changes):
    return Settings(
        _env_file=None, env="dev", auth_provider="entra",
        AZURE_CLIENT_ID="39f0bdd7-4df0-4862-858c-fd96208d87cc",
        apps_gateway_enabled=True, **changes,
    )


async def _token(scope):
    return "synthetic-bearer"


def _projected():
    return _settings().gateway_consumer_catalog(load_catalog())


def test_both_models_are_optional_callable_generation_choices():
    projected = _projected()
    discovery = {item.id: item for item in projected.gatewayDiscovery}
    for model_id, issued in FLUX.items():
        entry = projected.get(model_id)
        assert entry is not None and entry.category == "image" and entry.api == "bfl"
        assert not entry.imageEditing
        assert projected.resolve_deployment(model_id).deploymentName == issued
        item = discovery[model_id]
        assert item.callable and not item.releaseHolds
        assert [(op.operation, op.callable) for op in item.operations] == [("images/generations", True)]
    # The default image model (first available image model) is unchanged.
    first = next(m for m in projected.models if m.category == "image" and projected.available(m))
    assert first.id == "gpt-image-1.5"


@pytest.mark.parametrize("model_id", sorted(FLUX))
@pytest.mark.parametrize("size", [None, "1024x1024", "1024x1536", "1536x1024"])
async def test_wire_body_is_exactly_model_prompt_n_and_optional_size(model_id, size):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": PNG_B64}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_settings(), http, shared_gateway_token_provider=_token)
        await gateway.generate_image(
            deployment=FLUX[model_id], prompt="a red fox", size=size, api="bfl", model_id=model_id,
        )
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST" and request.url.path.endswith("/images/generations")
    assert not request.url.query
    body = json.loads(request.content)
    expected = {"model": FLUX[model_id], "prompt": "a red fox", "n": 1}
    if size is not None:
        expected["size"] = size
    assert body == expected
    assert not FORBIDDEN & body.keys()


@pytest.mark.parametrize("kwargs", [
    {"size": "2048x2048"}, {"size": "auto"}, {"n": 2},
    {"extra": {"quality": "high"}}, {"extra": {"safety_tolerance": 6}},
])
async def test_out_of_contract_requests_are_refused_before_egress(kwargs):
    requests = []

    async with httpx.AsyncClient(transport=httpx.MockTransport(requests.append)) as http:
        gateway = ModelGatewayClient(_settings(), http, shared_gateway_token_provider=_token)
        with pytest.raises(ModelGatewayError) as error:
            await gateway.generate_image(
                deployment="flux-2-pro", prompt="a red fox", api="bfl", model_id="FLUX.2-pro",
                **kwargs,
            )
    assert error.value.status_code == 400
    assert requests == []


def test_body_builder_control_accepts_the_same_call_in_contract():
    assert apps_flux_image_body(model="flux-2-flex", prompt="x", n=1, size="1536x1024") == {
        "model": "flux-2-flex", "prompt": "x", "n": 1, "size": "1536x1024",
    }


def test_parser_accepts_exactly_one_inline_png():
    assert parse_apps_flux_image({"data": [{"b64_json": PNG_B64}], "usage": {}}) == PNG_B64


@pytest.mark.parametrize("result", [
    {},
    {"data": []},
    {"data": [{}]},
    {"data": [{"b64_json": ""}]},
    {"data": [{"url": "https://example.invalid/image.png"}]},
    {"data": [{"b64_json": PNG_B64}, {"b64_json": PNG_B64}]},
    {"data": [{"b64_json": JPEG_B64}]},
    {"data": [{"b64_json": "not base64!!"}]},
    None,
])
def test_parser_fails_closed(result):
    with pytest.raises(AppsFluxImageError):
        parse_apps_flux_image(result)


@pytest.mark.parametrize("body,reason", [
    ({"error": {"message": "private-detail"}}, "error_envelope"),
    ({"data": "private-data"}, "invalid_data"),
    ({"data": []}, "empty_data"),
    ({"data": [{}, {}]}, "multiple_images"),
    ({"data": [None]}, "invalid_item"),
    ({"data": [{"url": "https://example.invalid/private-url"}]}, "url_only"),
    ({"data": [{"b64_json": ""}]}, "missing_inline"),
    ({"data": [{"b64_json": PNG_B64[:16] + "private-tail!"}]}, "invalid_base64"),
    ({"data": [{"b64_json": PNG_B64[:16]}]}, "invalid_png"),
    ({"data": [{"b64_json": JPEG_B64}]}, "not_png"),
])
async def test_refusal_logs_only_fixed_reason_and_transport_evidence(caplog, body, reason):
    gateway_id = "01234567-89ab-4cde-8012-3456789abcde"
    raw = json.dumps(body).encode()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, content=raw, headers={
            "content-type": "application/json; private-parameter",
            "x-gw-request-id": gateway_id, "x-gw-error": "private-error",
        })

    caplog.set_level("INFO", logger="ai4ia_api")
    settings = _settings(image_generation_enabled=True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http, shared_gateway_token_provider=_token)
        service = ImageGenerationService(settings=settings, catalog=_projected(), gateway=gateway)
        with pytest.raises(ImageGenerationError) as error:
            await service.generate(
                prompt="private-prompt", model="FLUX.2-pro", size=None, correlation_id="app-id",
            )
    assert error.value.status_code == 502 and error.value.provider_completion is not None
    assert len(requests) == 1
    assert f"reason={reason}, correlation_id=app-id" in caplog.text
    assert f"status=200 bytes={len(raw)} type=application/json gatewayRequestId={gateway_id}" in caplog.text
    assert all(value not in caplog.text for value in ("private-", PNG_B64[:16], JPEG_B64))


async def test_non_json_error_never_logs_free_text_or_unvalidated_headers(caplog):
    def handler(request):
        return httpx.Response(502, content=b"private-error", headers={
            "content-type": "private-type", "x-gw-request-id": "private-id",
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_settings(), http, shared_gateway_token_provider=_token)
        with pytest.raises(ModelGatewayError) as error:
            await gateway.generate_image(deployment="flux-2-pro", prompt="private-prompt", api="bfl")
    assert error.value.status_code == 502
    assert "status=502 bytes=13 type=other gatewayRequestId=None" in caplog.text
    assert "private-" not in caplog.text


def test_oversize_refused_before_base64_decode(monkeypatch):
    from ai4ia_api import thin_gateway_contract as contract

    monkeypatch.setattr(contract, "MAX_TOTAL_B64_CHARS", len(PNG_B64))
    assert parse_apps_flux_image({"data": [{"b64_json": PNG_B64}]}) == PNG_B64
    with pytest.raises(AppsFluxImageError) as error:
        parse_apps_flux_image({"data": [{"b64_json": PNG_B64 + "!"}]})
    assert error.value.reason == "oversize"


class _FakeGateway:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def generate_image(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


@pytest.mark.parametrize("result,ok", [
    ({"data": [{"b64_json": PNG_B64}]}, True),
    ({"data": [{"url": "https://example.invalid/x.png"}]}, False),
    ({"data": [{"b64_json": PNG_B64}, {"b64_json": PNG_B64}]}, False),
    ({"data": [{"b64_json": JPEG_B64}]}, False),
])
async def test_service_meters_and_refuses_invalid_flux_payloads(result, ok):
    projected = _projected()
    gateway = _FakeGateway(result)
    service = ImageGenerationService(
        settings=_settings(image_generation_enabled=True), catalog=projected, gateway=gateway,  # type: ignore[arg-type]
    )
    call = service.generate(prompt="a red fox", model="FLUX.2-flex", size="1024x1536")
    if ok:
        generated = await call
        assert generated.images_b64 == [PNG_B64]
    else:
        with pytest.raises(ImageGenerationError) as error:
            await call
        assert error.value.status_code == 502
        assert "FLUX" in error.value.detail
        # The provider responded, so the call stays accountable.
        assert error.value.provider_completion is not None
    assert gateway.calls[0]["api"] == "bfl" and gateway.calls[0]["n"] == 1
    assert gateway.calls[0]["extra"] is None


async def test_editing_never_routes_to_flux():
    gateway = ModelGatewayClient(_settings(), shared_gateway_token_provider=_token)
    with pytest.raises((ValueError, ModelGatewayError)):
        await gateway.edit_image(
            deployment="flux-2-pro", prompt="x", image=b"\x89PNG\r\n\x1a\n",
            image_content_type="image/png", api="bfl",
        )
    assert all(not _projected().get(model_id).imageEditing for model_id in FLUX)

def test_image_picker_lists_flux_as_optional_choices():
    from fastapi.testclient import TestClient

    from ai4ia_api.auth.base import AuthenticatedUser
    from ai4ia_api.auth.dependencies import get_current_user
    from ai4ia_api.main import create_app

    from tests.test_thin_gateway_consumer import _settings as _app_settings

    app = create_app(_app_settings(
        apps_gateway_enabled=True, AZURE_CLIENT_ID="39f0bdd7-4df0-4862-858c-fd96208d87cc",
        image_generation_enabled=True, image_blob_account_url="https://synthetic.blob.core.windows.net",
    ))
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        internal_user_id="synthetic-owner", subject="synthetic-subject",
        issuer="synthetic-issuer", provider="entra",
    )
    with TestClient(app) as client:
        response = client.get("/api/images/options")
    assert response.status_code == 200, response.text
    ids = [model["id"] for model in response.json()["models"]]
    assert set(FLUX) <= set(ids)
    assert ids[0] == "gpt-image-1.5"


@pytest.mark.parametrize("status", [429, 500, 502, 503])
async def test_flux_is_single_attempt_on_upstream_failure(status):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, json={"error": {"message": "synthetic"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_settings(), http, shared_gateway_token_provider=_token)
        with pytest.raises(ModelGatewayError):
            await gateway.generate_image(
                deployment="flux-2-flex", prompt="a red fox", api="bfl", model_id="FLUX.2-flex",
            )
    assert len(requests) == 1
