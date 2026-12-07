"""Production model traffic must enter through server-owned SimpleL7Proxy."""
from __future__ import annotations


import pytest

from tests.conftest import make_settings


def _production_settings(*, gateway_url: str, **overrides):
    values = {
        "env": "prod",
        "auth_provider": "entra",
        "entra_tenant_id": "tenant-1",
        "entra_audience": "api-client",
        "model_gateway_url": gateway_url,
        "model_gateway_auth_mode": "api_key",
        "model_gateway_api_key": "proxy-ingress-secret",
        "model_gateway_api_key_header": "S7P-KEY",
        "model_gateway_allowed_hosts": "proxy.internal.example",
    }
    values.update(overrides)
    return make_settings(**values)


def test_prod_allows_server_owned_simplel7proxy_ingress():
    settings = _production_settings(
        gateway_url="https://proxy.internal.example/openai"
    )

    settings.validate_runtime()


@pytest.mark.parametrize(
    "gateway_url",
    [
        "https://ca-proxy-env.azurecontainerapps.io/openai",
        "https://models.example.com/openai",
    ],
)
def test_prod_allows_each_server_configured_proxy_host(gateway_url: str):
    settings = _production_settings(
        gateway_url=gateway_url,
        model_gateway_allowed_hosts=(
            "ca-proxy-env.azurecontainerapps.io,models.example.com"
        ),
    )

    settings.validate_runtime()


def test_prod_rejects_random_public_https_openai_host():
    settings = _production_settings(
        gateway_url="https://evil.example/openai",
        model_gateway_allowed_hosts="proxy.internal.example",
    )

    with pytest.raises(RuntimeError, match="ALLOWED_HOSTS"):
        settings.validate_runtime()


@pytest.mark.parametrize(
    "gateway_url",
    [
        "https://models.openai.azure.com/openai",
        "https://project.services.ai.azure.com/openai",
        "https://resource.cognitiveservices.azure.com/openai",
        "https://shared-apim.azure-api.net/openai",
    ],
)
def test_prod_rejects_known_direct_model_and_apim_hosts(gateway_url: str):
    host = gateway_url.split("/", 3)[2]
    settings = _production_settings(
        gateway_url=gateway_url,
        model_gateway_allowed_hosts=host,
    )

    with pytest.raises(RuntimeError, match="SimpleL7Proxy"):
        settings.validate_runtime()


@pytest.mark.parametrize(
    ("gateway_url", "overrides"),
    [
        ("http://proxy.internal.example/openai", {}),
        ("https://proxy.internal.example", {}),
        ("https://proxy.internal.example/openai?api-version=preview", {}),
        (
            "https://proxy.internal.example/openai",
            {"model_gateway_api_key_header": "Ocp-Apim-Subscription-Key"},
        ),
        (
            "https://proxy.internal.example/openai",
            {"model_gateway_auth_mode": "bearer"},
        ),
    ],
)
def test_prod_rejects_non_proxy_bypass_shapes(
    gateway_url: str, overrides: dict[str, str]
):
    settings = _production_settings(gateway_url=gateway_url, **overrides)

    with pytest.raises(RuntimeError, match="SimpleL7Proxy"):
        settings.validate_runtime()


def test_non_prod_preserves_local_test_gateway_flexibility():
    settings = make_settings(
        env="local",
        model_gateway_url="https://models.openai.azure.com/openai",
        model_gateway_auth_mode="none",
        model_gateway_api_key_header="Ocp-Apim-Subscription-Key",
    )

    settings.validate_runtime()


def test_deployed_dev_allows_only_the_server_owned_proxy():
    settings = _production_settings(
        gateway_url="https://proxy.internal.example/openai",
        env="dev",
        auth_provider="dev",
        allow_dev_auth=True,
    )

    settings.validate_runtime()


def test_deployed_dev_rejects_direct_foundry_even_with_dev_auth_enabled():
    settings = _production_settings(
        gateway_url="https://project.services.ai.azure.com/openai",
        model_gateway_allowed_hosts="project.services.ai.azure.com",
        env="dev",
        auth_provider="dev",
        allow_dev_auth=True,
    )

    with pytest.raises(RuntimeError, match="SimpleL7Proxy"):
        settings.validate_runtime()


_RETIRED_PROXY_BASE = dict(
    _env_file=None, env="dev", auth_provider="entra",
    entra_tenant_id="00000000-0000-0000-0000-000000000001",
    entra_audience="api://00000000-0000-0000-0000-000000000002",
    AZURE_CLIENT_ID="39f0bdd7-4df0-4862-858c-fd96208d87cc",
)


def test_apps_gateway_off_without_legacy_url_refuses_startup():
    from ai4ia_api.config import Settings

    settings = Settings(**_RETIRED_PROXY_BASE, apps_gateway_enabled=False)

    with pytest.raises(RuntimeError, match="app-local model proxy is retired"):
        settings.validate_runtime()


def test_apps_gateway_on_without_legacy_url_validates():
    from ai4ia_api.config import Settings

    settings = Settings(**_RETIRED_PROXY_BASE, apps_gateway_enabled=True)

    settings.validate_runtime()
    assert "model_gateway_url" not in settings.model_fields_set
