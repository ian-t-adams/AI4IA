"""Image-generation endpoint contract + governance.

Covers the happy path, input validation, catalog/category rejection, entitlement
gating (disabled + admin rate limit), upstream-error sanitization, and the core
governance guarantee that a successful image request is metered into the usage
ledger (so rolling rate/budget windows account for image traffic, not just chat).
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ai4ia_api.catalog import ModelCatalog, _transform_infra_models, load_catalog
from ai4ia_api.gateway.client import ModelGatewayError
from ai4ia_api.main import create_app
from tests.conftest import make_settings
from tests.image_edit_fixtures import png_bytes
from tests.test_apps_gateway import _packaged_settings

ADMIN = {"X-Dev-User": "alice"}
TINY_PNG_B64 = base64.b64encode(png_bytes(1, 1)).decode()


class FakeImageGateway:
    """Stand-in gateway for image tests: returns canned data or raises."""

    def __init__(self) -> None:
        self.error: ModelGatewayError | None = None
        self.usage: dict | None = {"input_tokens": 10, "output_tokens": 100, "total_tokens": 110}
        self.empty = False
        self.calls: list[dict] = []

    async def generate_image(
        self,
        *,
        deployment,
        prompt,
        size=None,
        n=1,
        extra=None,
        api="chat",
        correlation_id=None,
        model_id=None,
    ):
        self.calls.append(
            {
                "deployment": deployment,
                "prompt": prompt,
                "size": size,
                "n": n,
                "extra": extra,
                "api": api,
                "model_id": model_id,
            }
        )
        if self.error is not None:
            raise self.error
        data = [] if self.empty else [{"b64_json": TINY_PNG_B64} for _ in range(n)]
        return {"data": data, "usage": self.usage}


def _client(**settings_overrides) -> TestClient:
    settings_overrides.setdefault("image_generation_enabled", True)
    app = create_app(make_settings(admin_subjects="alice", **settings_overrides))
    c = TestClient(app)
    c.__enter__()
    c.app.state.gateway = FakeImageGateway()
    return c


@pytest.fixture
def client():
    c = _client()
    try:
        yield c
    finally:
        c.__exit__(None, None, None)


def _internal_id(client, headers) -> str:
    return client.get("/api/entitlement", headers=headers).json()["userId"]


# ---- happy path ----


def test_generate_success(client):
    r = client.post(
        "/api/images/generations",
        json={"prompt": "an orange cyberpunk skyline", "model": "gpt-image-2"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["model"] == "gpt-image-2"
    assert body["deployment"].startswith("gpt-image-2")
    assert body["size"] == "1024x1024"
    assert len(body["images"]) == 1
    assert body["images"][0]["b64"] == TINY_PNG_B64
    assert body["provider"] == "openai"
    assert body["region"]
    assert body["dataZone"]
    assert body["residency"]
    assert body["costKnown"] is False


def test_image_options_expose_compatible_controls_and_honest_prices(client):
    response = client.get(
        "/api/images/options", headers={"X-Dev-User": "ian"}
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["maxSelectedModels"] == 3
    by_id = {model["id"]: model for model in body["models"]}
    flux = by_id["FLUX.2-pro"]
    flux_price = next(
        price
        for price in flux["prices"]
        if price["size"] == "1024x1024" and price["quality"] == "auto"
    )
    assert flux_price["costKnown"] is True
    assert flux_price["estimatedCostUsd"] == 0.030729
    mai_price = by_id["MAI-Image-2.6"]["prices"][0]
    assert mai_price["costKnown"] is False
    assert mai_price["estimatedCostUsd"] is None


def test_retirement_advisories_follow_catalog_versions_not_prices_or_eligibility(client):
    source = Path(__file__).resolve().parents[3] / "infra" / "models.json"
    dev = ModelCatalog.model_validate(_transform_infra_models(json.loads(source.read_text(encoding="utf-8"))))
    packaged = load_catalog()
    projected = _packaged_settings().gateway_consumer_catalog(packaged)

    def notices(catalog):
        client.app.state.catalog = catalog
        response = client.get("/api/images/options", headers=ADMIN)
        assert response.status_code == 200
        return {m["id"]: m.get("retirementNotice") for m in response.json()["models"]}

    for catalog in (dev, packaged, projected):
        rows = notices(catalog)
        for model in ("FLUX.2-pro", "FLUX.2-flex"):
            assert rows[model] == "Azure lists retirement on 20 Jan 2027 for version 1. No replacement listed."
        for model, version in (
            ("gpt-image-1.5", "2025-12-16"), ("gpt-image-1-mini", "2025-10-06"), ("gpt-image-2", "2026-04-21"),
        ):
            assert rows[model] == f"Azure lists retirement on 1 Mar 2027 for version {version}."
        assert rows["MAI-Image-2.6"] is None
        assert rows["gpt-image-2.5-flare"] is None

    changed = dev.get("FLUX.2-pro")
    assert changed is not None
    changed.options[0].modelVersion = "2"
    assert notices(dev)["FLUX.2-pro"] is None
    assert projected.gatewayDiscovery is not None
    for version in ("2", None):
        discovery = [
            item.model_copy(update={"modelVersion": version}) if item.id == "FLUX.2-pro" else item
            for item in projected.gatewayDiscovery
        ]
        rows = notices(projected.model_copy(update={"gatewayDiscovery": discovery}))
        assert rows["FLUX.2-pro"] is None
        assert rows["FLUX.2-flex"]


@pytest.mark.parametrize("policy", ["us", "eu", "zonal"])
def test_image_options_hide_models_excluded_by_residency_policy(policy):
    client = _client(data_residency=policy)
    try:
        response = client.get(
            "/api/images/options", headers={"X-Dev-User": "ian"}
        )
        assert response.status_code == 200, response.text
        advertised = {model["id"] for model in response.json()["models"]}
        assert advertised == {"gpt-image-1.5"}
        assert all(
            client.app.state.catalog.resolve_deployment(model_id) is not None
            for model_id in advertised
        )
    finally:
        client.__exit__(None, None, None)


def test_default_model_used_when_omitted(client):
    r = client.post(
        "/api/images/generations",
        json={"prompt": "a logo"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 200, r.text
    # The default is the first image-category model in the catalog.
    first_image = next(
        model for model in client.app.state.catalog.models
        if model.category == "image" and client.app.state.catalog.available(model)
    )
    assert r.json()["model"] == first_image.id


def test_size_passthrough(client):
    r = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2", "size": "1536x1024"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["size"] == "1536x1024"
    assert client.app.state.gateway.calls[-1]["size"] == "1536x1024"


def test_auto_size_sends_none_to_gateway(client):
    r = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2", "size": "auto"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 200, r.text
    assert client.app.state.gateway.calls[-1]["size"] is None


def test_flux_uses_bfl_protocol_and_server_owned_controls(client):
    r = client.post(
        "/api/images/generations",
        json={
            "prompt": "a red fox",
            "model": "FLUX.2-pro",
            "size": "1536x1024",
            "quality": "auto",
        },
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 200, r.text
    call = client.app.state.gateway.calls[-1]
    assert call["api"] == "bfl"
    assert call["size"] == "1536x1024"
    assert call["extra"] is None


@pytest.mark.parametrize("model", ["MAI-Image-2.6", "MAI-Image-2.6-Flash"])
def test_mai_26_generation_and_controls(client, model):
    headers = {"X-Dev-User": "ian"}
    body = {"prompt": "an orange square", "model": model}
    options = client.get("/api/images/options", headers=headers).json()
    option = next(item for item in options["models"] if item["id"] == model)
    assert option["sizes"] == ["1024x1024"]
    assert option["qualities"] == ["auto"]

    response = client.post("/api/images/generations", json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["provider"] == "microsoft"
    assert response.json()["region"] == "westus"
    assert response.json()["residency"] == "global"
    assert response.json()["images"][0]["b64"] == TINY_PNG_B64
    assert client.app.state.gateway.calls[-1]["api"] == "mai"
    assert client.app.state.gateway.calls[-1]["size"] == "1024x1024"

    calls = len(client.app.state.gateway.calls)
    for overrides in ({"size": "1536x1024"}, {"quality": "high"}, {"n": 2}):
        rejected = client.post(
            "/api/images/generations", json={**body, **overrides}, headers=headers
        )
        assert rejected.status_code == 422, rejected.text
        assert len(client.app.state.gateway.calls) == calls


@pytest.mark.parametrize("model", ["gpt-image-2.5-flare", "gpt-image-2.5-sunburst"])
def test_gpt_image_25_uses_the_governed_openai_image_contract(client, model):
    headers = {"X-Dev-User": "ian"}
    options = client.get("/api/images/options", headers=headers).json()
    option = next(item for item in options["models"] if item["id"] == model)
    assert option["provider"] == "openai"
    assert option["residencies"] == ["global"]
    assert option["prices"] and all(
        price["costKnown"] is False and price["estimatedCostUsd"] is None
        for price in option["prices"]
    )

    body = {"prompt": "an orange square", "model": model, "size": "1536x1024", "quality": "high"}
    response = client.post("/api/images/generations", json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["provider"] == "openai"
    assert response.json()["costKnown"] is False
    call = client.app.state.gateway.calls[-1]
    assert call["api"] == "chat"
    assert call["deployment"] == response.json()["deployment"]
    assert call["deployment"].startswith(f"{model}-") and call["deployment"].endswith("-glbl")
    assert (call["size"], call["extra"], call["n"]) == ("1536x1024", {"quality": "high"}, 1)

    # Paired control: Learn's additional xhigh/max qualities are not a governed
    # application control, so the same request is refused before any provider call.
    calls = len(client.app.state.gateway.calls)
    for quality in ("xhigh", "max"):
        rejected = client.post(
            "/api/images/generations", json={**body, "quality": quality}, headers=headers,
        )
        assert rejected.status_code == 422, rejected.text
    assert len(client.app.state.gateway.calls) == calls


@pytest.mark.parametrize(
    ("retired", "retained"),
    [
        ("MAI-Image-2.5", "MAI-Image-2.6"),
        ("MAI-Image-2.5-Pro", "MAI-Image-2.6"),
        ("MAI-Image-2.5-Flash", "MAI-Image-2.6-Flash"),
        ("FLUX.1-Kontext-pro", "FLUX.2-pro"),
        ("FLUX-1.1-pro", "FLUX.2-flex"),
    ],
)
def test_retired_image_model_is_rejected_without_substitution(client, retired, retained):
    headers = {"X-Dev-User": "ian"}
    body = {"prompt": "a red fox", "model": retired, "size": "1024x1024"}
    rejected = client.post(
        "/api/images/generations",
        json=body,
        headers=headers,
    )
    assert rejected.status_code == 400, rejected.text
    assert retired in rejected.json()["detail"]
    assert client.app.state.gateway.calls == []

    allowed = client.post(
        "/api/images/generations",
        json={**body, "model": retained},
        headers=headers,
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["model"] == retained
    assert len(client.app.state.gateway.calls) == 1


def test_flux_2_enforces_catalog_sizes_with_valid_control(client):
    rejected = client.post(
        "/api/images/generations",
        json={
            "prompt": "a red fox",
            "model": "FLUX.2-pro",
            "size": "1024x1440",
        },
        headers={"X-Dev-User": "ian"},
    )
    assert rejected.status_code == 422
    assert client.app.state.gateway.calls == []
    allowed = client.post(
        "/api/images/generations",
        json={
            "prompt": "a red fox",
            "model": "FLUX.2-pro",
            "size": "1024x1536",
        },
        headers={"X-Dev-User": "ian"},
    )

    assert allowed.status_code == 200, allowed.text
    assert client.app.state.gateway.calls[-1]["size"] == "1024x1536"


def test_flux_rejects_unsupported_quality_instead_of_ignoring_it(client):
    r = client.post(
        "/api/images/generations",
        json={"prompt": "a red fox", "model": "FLUX.2-flex", "quality": "high"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 422
    assert "Allowed: auto" in r.json()["detail"]


# ---- validation ----


def test_empty_prompt_rejected(client):
    r = client.post(
        "/api/images/generations",
        json={"prompt": "   ", "model": "gpt-image-2"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 422


def test_n_above_cap_rejected(client):
    r = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2", "n": 2},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 422


def test_bad_size_rejected(client):
    r = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2", "size": "999x999"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 422


def test_unknown_model_rejected(client):
    r = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "no-such-model"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 400


def test_non_image_model_rejected(client):
    r = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-5.2"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 400
    assert "not an image model" in r.json()["detail"]


# ---- entitlement gating ----


def test_disabled_user_forbidden(client):
    headers = {"X-Dev-User": "banned"}
    uid = _internal_id(client, headers)
    client.put(f"/api/admin/entitlements/{uid}", json={"disabled": True}, headers=ADMIN)
    r = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2"},
        headers=headers,
    )
    assert r.status_code == 403


def test_rate_limited_user_gets_429_with_retry_after(client):
    headers = {"X-Dev-User": "capped"}
    uid = _internal_id(client, headers)
    client.put(
        f"/api/admin/entitlements/{uid}", json={"requestsPerMinute": 0}, headers=ADMIN
    )
    r = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2"},
        headers=headers,
    )
    assert r.status_code == 429
    assert r.headers.get("Retry-After") == "60"


# ---- upstream error sanitization ----


def test_upstream_content_policy_400_surfaced(client):
    client.app.state.gateway.error = ModelGatewayError(400, "content_policy_violation: blocked")
    r = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 400
    assert "content_policy" in r.json()["detail"]


def test_upstream_500_mapped_to_generic_502(client):
    client.app.state.gateway.error = ModelGatewayError(500, "internal stack trace leak")
    r = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2"},
        headers={"X-Dev-User": "ian"},
    )
    assert r.status_code == 502
    assert r.json()["detail"] == "Image generation failed."
    assert "stack trace" not in r.json()["detail"]


# ---- governance: image requests are metered ----


def test_successful_image_is_metered(client):
    headers = {"X-Dev-User": "meterme"}
    client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2"},
        headers=headers,
    )
    summary = client.get("/api/usage", headers=headers).json()
    assert summary["totalRequests"] >= 1
    # Token usage from the image response is captured (input+output mapped).
    assert summary["totalTokens"] >= 110


def test_provider_completed_empty_image_is_metered_once_as_error(client):
    headers = {"X-Dev-User": "empty-image"}
    client.app.state.gateway.empty = True

    response = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2"},
        headers=headers,
    )
    summary = client.get("/api/usage", headers=headers).json()

    assert response.status_code == 502
    assert response.json()["detail"] == "Image generation returned no image."
    assert summary["totalRequests"] == 1
    assert summary["totalTokens"] == 110
    assert summary["billableRequests"] == 1


def test_pre_provider_image_failure_is_not_metered(client):
    headers = {"X-Dev-User": "rejected-image"}
    client.app.state.gateway.error = ModelGatewayError(400, "request rejected")

    response = client.post(
        "/api/images/generations",
        json={"prompt": "x", "model": "gpt-image-2"},
        headers=headers,
    )
    summary = client.get("/api/usage", headers=headers).json()

    assert response.status_code == 400
    assert summary["totalRequests"] == 0
