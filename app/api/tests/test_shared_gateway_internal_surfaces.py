"""Default-off shared routing for internal stateless single-call helpers."""
from __future__ import annotations

import json

import httpx
import pytest

from ai4ia_api.agents.summarization import SummarizationService
from ai4ia_api.gateway.client import ModelGatewayClient, internal_shared_gateway_options
from ai4ia_api.memory.planner import MemoryPlanner
from tests.test_shared_gateway_staging import (
    DEPLOYMENT,
    TOKEN,
    _catalog_manifest,
    _manifest,
    _settings,
    _token,
)

LEGACY_HOST = "existing-gateway.example.invalid"
SHARED_HOST = "gateway.example.invalid"


def _surface_settings(surfaces: str | None, *, manifest=None, deployments=DEPLOYMENT):
    settings = _settings(manifest=manifest, deployments=deployments)
    return settings.model_copy(update={"shared_gateway_internal_surfaces": surfaces})


def test_unknown_internal_surface_refuses_startup():
    with pytest.raises(RuntimeError, match="Unknown AI4IA_SHARED_GATEWAY_INTERNAL_SURFACES"):
        _surface_settings("summarization,tool_loop", manifest=_manifest()).validate_shared_gateway()


def test_internal_surfaces_require_the_deployment_opt_in():
    settings = _settings(enabled=False, manifest=_manifest()).model_copy(
        update={"shared_gateway_internal_surfaces": "summarization"},
    )
    with pytest.raises(RuntimeError, match="requires non-pilot shared routing"):
        settings.validate_shared_gateway()
    # Control: the identical surface list validates with the opt-in present.
    _surface_settings("summarization", manifest=_manifest()).validate_shared_gateway()


def test_internal_options_are_empty_unless_surface_and_deployment_opt_in():
    manifest, deployment = _catalog_manifest("gpt-5.2")
    listed = ModelGatewayClient(
        _surface_settings("memory_planner", manifest=manifest, deployments=deployment)
    )
    unlisted_surface = ModelGatewayClient(
        _surface_settings(None, manifest=manifest, deployments=deployment)
    )
    assert unlisted_surface.internal_shared_options("memory_planner", deployment) == {}
    assert listed.internal_shared_options("summarization", deployment) == {}
    assert listed.internal_shared_options("memory_planner", "unlisted-deployment") == {}
    options = listed.internal_shared_options("memory_planner", deployment)
    assert options["shared_gateway_eligible"] is True
    assert options["shared_gateway_sku"]
    # Test doubles and any non-gateway object never receive shared kwargs.
    assert internal_shared_gateway_options(object(), "memory_planner", deployment) == {}


@pytest.mark.parametrize("surfaces", [None, "memory_planner"])
async def test_memory_planner_routes_shared_only_when_its_surface_is_listed(surfaces):
    manifest, deployment = _catalog_manifest("gpt-5.2")
    requests: list[httpx.Request] = []
    tokens: list[str] = []

    async def token(scope: str) -> str:
        tokens.append(scope)
        return await _token(scope)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        reply = json.dumps({"action": "noop", "memoryId": None, "text": None})
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": reply}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelGatewayClient(
            _surface_settings(surfaces, manifest=manifest, deployments=deployment),
            http_client=http,
            shared_gateway_token_provider=token,
        )
        planner = MemoryPlanner(client, deployment, sku=None)
        plan = await planner.plan("synthetic fact", [])

    assert plan.action == "noop"
    assert len(requests) == 1
    request = requests[0]
    if surfaces:
        assert request.url.host == SHARED_HOST
        assert request.url.path.endswith("/chat/completions")
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        assert len(tokens) == 1
    else:
        assert request.url.host == LEGACY_HOST
        assert "authorization" not in {name.lower() for name in request.headers}
        assert tokens == []


@pytest.mark.parametrize("surfaces", [None, "summarization"])
async def test_summarization_routes_shared_only_when_its_surface_is_listed(surfaces):
    manifest, deployment = _catalog_manifest("gpt-5.2")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "synthetic summary"}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelGatewayClient(
            _surface_settings(surfaces, manifest=manifest, deployments=deployment),
            http_client=http,
            shared_gateway_token_provider=_token,
        )
        text = await SummarizationService()._generate(
            gateway=client, deployment=deployment, to_fold=[],
            prior_summary="synthetic prior",
        )

    assert text == "synthetic summary"
    assert len(requests) == 1
    assert requests[0].url.host == (SHARED_HOST if surfaces else LEGACY_HOST)

@pytest.mark.parametrize("surfaces", [None, "document_processing"])
async def test_document_processing_routes_shared_only_when_its_surface_is_listed(surfaces):
    from ai4ia_api.catalog import DeploymentOption
    from ai4ia_api.docprocessing.service import DocumentProcessingService
    from ai4ia_api.library.blob_store import PARSED_NAME, InMemoryBlobStore, blob_path
    from ai4ia_api.library.memory_repo import InMemoryDocumentLibraryRepository
    from ai4ia_api.library.models import DocumentStatus, UserDocument
    from ai4ia_api.library.retrieval import DocumentRetrievalService

    manifest, deployment = _catalog_manifest("gpt-5.2")
    settings = _surface_settings(surfaces, manifest=manifest, deployments=deployment)
    settings = settings.model_copy(update={"document_understanding_enabled": True})
    sku = ModelGatewayClient(
        settings.model_copy(update={"shared_gateway_internal_surfaces": "document_processing"})
    ).internal_shared_options("document_processing", deployment)["shared_gateway_sku"]
    library, blob = InMemoryDocumentLibraryRepository(), InMemoryBlobStore()
    doc = UserDocument(userId="u1", filename="report.pdf", status=DocumentStatus.ready)
    path = blob_path("u1", doc.id, PARSED_NAME)
    await blob.put(path, b"synthetic parsed text", "text/markdown")
    doc.parsedPath = path
    await library.create_document(doc)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "synthetic result"}}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = ModelGatewayClient(
            settings, http_client=http, shared_gateway_token_provider=_token,
        )
        retrieval = DocumentRetrievalService(
            library=library, blob_store=blob, chunk_store=None, embedder=None,
            settings=settings,
        )
        service = DocumentProcessingService(
            retrieval=retrieval, gateway=client, settings=settings,
        )
        result = await service.process(
            user_id="u1", document_id=doc.id, instruction="Summarize.",
            deployment=DeploymentOption(region="eastus2", sku=sku, deploymentName=deployment),
            model_id="gpt-5.2",
        )

    assert result.text == "synthetic result"
    assert len(requests) == 1
    assert requests[0].url.host == (SHARED_HOST if surfaces else LEGACY_HOST)
