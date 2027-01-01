"""Optional GPT-6 chat choices issued by the gateway: exact names, no aliases."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from ai4ia_api.admin_pending import admin_pending_scope
from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.gateway_discovery import load_gateway_consumer_catalog
from tests.test_apps_gateway import _packaged_settings

PACKAGED = Path(__file__).parents[1] / "src/ai4ia_api/data/apps_gateway.json"
OPTIONAL = {
    # catalog id == issued name, residency
    "gpt-6-1-terra": "global",
    "gpt-6-2-sol-dz": "us",
    "gpt-6-2-astra-dz": "us",
    "gpt-6-3-astra": "global",
}
BARE_6_2 = {"gpt-6-2-sol": "gpt-6.2-sol", "gpt-6-2-astra": "gpt-6.2-astra"}
DELTA_SHA256 = "9773c4cd866280d3d54e6ac216fc9e2f29f7bfb263361be3734c164c90b641e8"


async def _token(scope):
    return "synthetic-bearer"


def _projected(settings=None):
    return (settings or _packaged_settings()).gateway_consumer_catalog(load_catalog())


def _without_optional(tmp_path):
    manifest = json.loads(PACKAGED.read_text(encoding="utf-8"))
    for key in OPTIONAL:
        del manifest["models"][key]
        del manifest["modelOperations"][key]
    del manifest["adminPending"]
    path = tmp_path / "apps.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return _packaged_settings(apps_gateway_config_path=str(path))


@pytest.mark.parametrize("model_id,residency", OPTIONAL.items())
async def test_optional_model_dispatches_its_exact_issued_name_statelessly(model_id, residency):
    with admin_pending_scope(True):
        await _dispatch_statelessly(model_id, residency)


async def _dispatch_statelessly(model_id, residency):
    projected = _projected()
    entry = projected.get(model_id)
    assert entry is not None and entry.conversational and entry.api == "responses"
    option = projected.resolve_deployment(model_id)
    assert option is not None and option.deploymentName == model_id
    assert option.residency == residency
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"status": "completed", "output": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(_packaged_settings(), http, shared_gateway_token_provider=_token)
        with pytest.raises(ModelGatewayError):
            await gateway.complete(
                deployment=option.deploymentName, api="responses", messages=[],
                params={"previous_response_id": "synthetic"},
            )
        assert requests == []
        await gateway.complete(
            deployment=option.deploymentName, api="responses",
            messages=[{"role": "user", "content": "synthetic"}],
        )
    request, = requests
    assert request.url.path.endswith("/responses") and not request.url.query
    body = json.loads(request.content)
    assert body["model"] == model_id
    assert body["store"] is False
    assert "previous_response_id" not in body and "background" not in body


@pytest.mark.parametrize("name,display", BARE_6_2.items())
async def test_bare_6_2_names_stay_uncallable_beside_their_data_zone_rows(name, display):
    projected = _projected()
    discovery = {item.id: item for item in projected.gatewayDiscovery}
    source = {model["name"]: model for model in load_gateway_consumer_catalog()["models"]}
    assert source[name]["displayModel"] == source[f"{name}-dz"]["displayModel"] == display
    assert source[name]["ai4ia"]["availability"] == "not-granted"
    assert discovery[display].state == "not-granted" and not discovery[display].callable
    assert discovery[f"{name}-dz"].state == "callable"
    for candidate in (name, display):
        assert projected.get(candidate) is None
        assert projected.resolve_deployment(candidate) is None
    requests = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(requests.append)) as http:
        gateway = ModelGatewayClient(_packaged_settings(), http, shared_gateway_token_provider=_token)
        with pytest.raises(ModelGatewayError):
            await gateway.complete(deployment=name, api="responses", messages=[])
    assert requests == []


def test_snapshot_rows_record_their_owner_delta_and_stay_unqualified():
    source = {model["name"]: model for model in load_gateway_consumer_catalog()["models"]}
    projected = _projected()
    discovery = {item.id: item for item in projected.gatewayDiscovery}
    for name in OPTIONAL:
        row = source[name]
        assert row["runtimeQualification"] == "candidate-not-qualified"
        assert row["operationSource"] == {"sourceStatus": "owner-published-delta", "sha256": DELTA_SHA256}
        assert row["ai4ia"]["enabledOperations"] == ["chat/completions", "responses"]
        item = discovery[name]
        assert item.callable and item.runtimeQualified is False
        assert "candidate-not-qualified" in (item.runtimeNote or "")
        # Only the Responses operation the catalog profile uses is callable.
        assert {op.operation for op in item.operations if op.callable} == {"responses"}
    assert source["gpt-6-3-astra"]["providerCapabilities"]["inferenceDeprecationDate"] is None


@admin_pending_scope(True)
def test_data_zone_and_global_targets_are_distinct_single_targets():
    projected = _projected()
    for model_id in ("gpt-6-2-sol-dz", "gpt-6-2-astra-dz"):
        entry = projected.get(model_id)
        assert entry is not None and [o.deploymentName for o in entry.options] == [model_id]
        assert entry.options[0].sku == "DataZoneStandard" and entry.options[0].dataZone == "US"
    residency_us = _packaged_settings(data_residency="us").gateway_consumer_catalog(
        load_catalog(residency="us"),
    )
    assert residency_us.resolve_deployment("gpt-6-2-sol-dz").deploymentName == "gpt-6-2-sol-dz"
    assert residency_us.resolve_deployment("gpt-6-1-terra") is None
    assert residency_us.resolve_deployment("gpt-6-3-astra") is None


def test_optional_rows_are_text_only_and_cost_unknown():
    from ai4ia_api.usage.pricing import load_pricing

    book = load_pricing()
    for model_id in OPTIONAL:
        entry = _projected().get(model_id)
        assert entry is not None
        assert entry.toolCalling is False and entry.inputModalities == ["text"]
        assert book.rate(model_id) is None
        assert book.estimate(model_id, prompt_tokens=10, completion_tokens=10).known is False


def test_existing_defaults_and_profiles_are_unchanged(tmp_path):
    with_optional, without = _projected(), _projected(_without_optional(tmp_path))
    assert set(OPTIONAL) <= {entry.id for entry in with_optional.models}
    assert not set(OPTIONAL) & {entry.id for entry in without.models}
    retained = [entry.model_dump() for entry in with_optional.models if entry.id not in OPTIONAL]
    assert retained == [entry.model_dump() for entry in without.models]
    assert with_optional.conversational_models()[0].id == without.conversational_models()[0].id == "gpt-6-astra"
    full = load_catalog()
    assert [entry.id for entry in full.models if entry.id not in OPTIONAL] == [
        entry.id for entry in load_catalog().models if entry.chatGatewayPlacement is None
    ]
    assert all(full.resolve_deployment(model_id) is None for model_id in OPTIONAL)
