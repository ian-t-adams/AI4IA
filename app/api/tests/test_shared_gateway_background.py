"""Offline internal-caller and explicit JSON embeddings route controls."""
from __future__ import annotations

import json

import httpx
import pytest

from ai4ia_api.agents.summarization import SummarizationService
from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.attempts import no_replay_scope
from ai4ia_api.gateway.client import ModelGatewayClient, ModelGatewayError
from ai4ia_api.hard_quota.models import QuotaError
from ai4ia_api.library.blob_store import InMemoryBlobStore
from ai4ia_api.library.memory_repo import InMemoryDocumentLibraryRepository
from ai4ia_api.memory.planner import MemoryPlanner
from ai4ia_api.shared_gateway_contract import SharedGatewayManifestError, load_shared_gateway_manifest
from tests.test_document_processing_tool import _seed_doc, _service
from tests.test_shared_gateway_staging import (
    CALLER_CLIENT_ID, SCOPE, TOKEN, _catalog_manifest, _settings, _token,
)
from tests.test_summarization import _FakeRepo, _msg, _session


@pytest.mark.parametrize("caller", ["summary", "memory", "document"])
@pytest.mark.parametrize("api,model", [("chat", "gpt-5.2"), ("responses", "gpt-5.4-pro")])
@pytest.mark.parametrize("opt_in,scope", [
    (False, "own"), (True, None), (True, "other"), (True, "own"),
])
async def test_internal_callers_use_exact_catalog_binding(caller, api, model, opt_in, scope):
    """Each surface stays legacy unless both its deployment and its own scope are
    opted in; a C3-style deployment list with no scopes changes nothing."""
    manifest, deployment = _catalog_manifest(model)
    other_manifest, other = _catalog_manifest("gpt-5.4" if model == "gpt-5.2" else "gpt-5.2")
    manifest["models"].update(other_manifest["models"])
    own_scope = {"summary": "summarization", "memory": "memory_planner", "document": "document_processing"}[caller]
    scopes = {None: None, "other": "tool_loop,embeddings", "own": own_scope}[scope]
    settings = _settings(manifest=manifest, deployments=deployment if opt_in else other, scopes=scopes)
    shared = opt_in and scope == "own"
    catalog = load_catalog(settings.model_catalog_path)
    option = catalog.resolve_deployment(model)
    assert option is not None
    requests = []
    token_scopes = []

    async def token(audience):
        token_scopes.append(audience)
        return await _token(audience)

    text = '{"action":"noop","memoryId":null,"text":null}' if caller == "memory" else "Synthetic result"

    def handler(request):
        requests.append(request)
        if api == "responses":
            return httpx.Response(200, json={
                "status": "completed",
                "output": [{"type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": text},
                ]}],
            })
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http_client=http, shared_gateway_token_provider=token)
        if caller == "memory":
            assert (await MemoryPlanner(gateway, deployment, api=api).plan("Synthetic", [])).action == "noop"
        elif caller == "summary":
            result = await SummarizationService().summarize_now(
                gateway=gateway, repo=_FakeRepo(), session=_session(), user_id="u",
                deployment=deployment, prior=[_msg("Synthetic")], api=api,
            )
            assert result.summary == text
        else:
            library, blob = InMemoryDocumentLibraryRepository(), InMemoryBlobStore()
            doc = await _seed_doc(library, blob)
            result = await _service(library, blob, gateway, settings).process(
                user_id="u1", document_id=doc.id, instruction="Synthetic",
                deployment=option, model_id=model, api=api,
            )
            assert result.text == text
    assert len(requests) == 1
    request = requests[0]
    assert request.url.host == ("gateway.example.invalid" if shared else "existing-gateway.example.invalid")
    assert token_scopes == ([SCOPE] if shared else [])
    if shared:
        assert request.url.path == "/openai/v1" + ("/responses" if api == "responses" else "/chat/completions")
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        assert json.loads(request.content)["model"] == deployment.lower()


def embedding_settings(*, operation=True, opt_in=True, enabled=True, scopes="embeddings"):
    manifest, chat_deployment = _catalog_manifest("gpt-5.2")
    settings = _settings(enabled=False)
    catalog = load_catalog(settings.model_catalog_path)
    entry = next(entry for entry in catalog.models if entry.category == "embedding" and catalog.eligible_options(entry))
    option = catalog.resolve_deployment(entry.id)
    assert option is not None
    if operation:
        manifest["operations"].append({"method": "POST", "path": "/embeddings", "stream": "forbidden"})
        manifest["models"][option.deploymentName.lower()] = {
            "kind": "deployment-name", "operations": ["/embeddings"],
            "targets": [{"deployment": option.deploymentName, "sku": option.sku}],
        }
    return _settings(
        enabled=enabled, manifest=manifest,
        deployments=option.deploymentName if operation and opt_in else chat_deployment,
        scopes=scopes,
    ), option


@pytest.mark.parametrize("operation,opt_in,enabled", [
    (False, False, True), (True, False, True), (True, True, False), (True, True, True),
])
async def test_embeddings_require_explicit_manifest_and_deployment_opt_in(operation, opt_in, enabled):
    settings, option = embedding_settings(operation=operation, opt_in=opt_in, enabled=enabled)
    settings.validate_shared_gateway_catalog()
    requests = []
    scopes = []

    async def token(scope):
        scopes.append(scope)
        return await _token(scope)

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [
            {"index": 1, "embedding": [0.2]}, {"index": 0, "embedding": [0.1]},
        ]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http_client=http, shared_gateway_token_provider=token)
        assert await gateway.embed(deployment=option.deploymentName, inputs=["one", "two"]) == [[0.1], [0.2]]
    shared = operation and opt_in and enabled
    assert len(requests) == 1
    request = requests[0]
    assert request.url.host == ("gateway.example.invalid" if shared else "existing-gateway.example.invalid")
    assert request.url.path == (
        "/openai/v1/embeddings" if shared else f"/deployments/{option.deploymentName}/embeddings"
    )
    assert scopes == ([SCOPE] if shared else [])
    body = json.loads(request.content)
    assert body["input"] == ["one", "two"]
    assert body.get("model") == (option.deploymentName.lower() if shared else None)


async def test_embeddings_refuse_no_replay_before_token_or_dispatch():
    settings, option = embedding_settings()
    requests = []

    async def unexpected_token(scope):
        raise AssertionError("no-replay must refuse before authentication")

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: requests.append(request))) as http:
        gateway = ModelGatewayClient(settings, http_client=http, shared_gateway_token_provider=unexpected_token)
        with no_replay_scope("synthetic-owner"), pytest.raises(QuotaError, match="no-replay"):
            await gateway.embed(deployment=option.deploymentName, inputs=["Synthetic"])
    assert requests == []


@pytest.mark.parametrize("failure", ["error", "throttled", "redirect", "transport"])
async def test_shared_embeddings_never_retry_or_follow_redirects(failure):
    settings, option = embedding_settings()
    requests = []

    def handler(request):
        requests.append(request)
        if failure == "transport":
            raise httpx.ReadError("Synthetic uncertain outcome")
        return httpx.Response(
            {"error": 503, "throttled": 429}.get(failure, 307),
            headers={"Location": "https://existing-gateway.example.invalid/replay", "Retry-After": "7"},
            text="Synthetic provider detail",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as http:
        gateway = ModelGatewayClient(settings, http_client=http, shared_gateway_token_provider=_token)
        with pytest.raises(ModelGatewayError) as error:
            await gateway.embed(deployment=option.deploymentName, inputs=["Synthetic"])
    assert len(requests) == 1
    assert requests[0].url.host == "gateway.example.invalid"
    assert error.value.shared_gateway
    assert "Synthetic provider detail" not in error.value.detail
    assert error.value.retry_after_seconds == (7 if failure in {"error", "throttled"} else None)
    if failure == "transport":
        assert isinstance(error.value.__cause__, httpx.ReadError)


def test_embeddings_operation_is_nonstreaming_and_model_scoped():
    settings, option = embedding_settings()
    manifest = json.loads(settings.shared_gateway_activation_manifest)
    manifest["operations"][-1]["stream"] = "allowed"
    with pytest.raises(SharedGatewayManifestError, match="operation allowlist"):
        load_shared_gateway_manifest(json.dumps(manifest), api_identity_client_id=CALLER_CLIENT_ID)
    manifest["operations"][-1]["stream"] = "forbidden"
    manifest["models"][option.deploymentName.lower()]["operations"] = ["/chat/completions"]
    settings = settings.model_copy(update={"shared_gateway_activation_manifest": json.dumps(manifest)})
    with pytest.raises(RuntimeError, match="eligible catalog"):
        settings.validate_shared_gateway_catalog()


def test_chat_pilot_manifest_remains_chat_only():
    settings, _ = embedding_settings()
    with pytest.raises(SharedGatewayManifestError, match="POST /chat/completions only"):
        load_shared_gateway_manifest(
            settings.shared_gateway_activation_manifest, api_identity_client_id=CALLER_CLIENT_ID,
            pilot_mode=True,
        )


@pytest.mark.parametrize("scopes", [None, "summarization,memory_planner"])
async def test_embeddings_stay_legacy_and_refuse_startup_without_their_scope(scopes):
    settings, option = embedding_settings(scopes=scopes)
    with pytest.raises(RuntimeError, match="'embeddings'"):
        settings.validate_shared_gateway_catalog()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(settings, http_client=http, shared_gateway_token_provider=_token)
        assert await gateway.embed(deployment=option.deploymentName, inputs=["one"]) == [[0.1]]
    assert [request.url.host for request in requests] == ["existing-gateway.example.invalid"]


@pytest.mark.parametrize("scopes,enabled,pilot,error", [
    ("tool_loop,unknown_surface", True, False, "unknown scope 'unknown_surface'"),
    ("summarization", False, False, "AI4IA_SHARED_GATEWAY_SCOPES requires"),
    ("summarization", True, True, "AI4IA_SHARED_GATEWAY_SCOPES requires"),
])
def test_scope_opt_in_fails_closed_at_startup(scopes, enabled, pilot, error):
    manifest, deployment = _catalog_manifest("gpt-5.2")
    settings = _settings(manifest=manifest, deployments=deployment).model_copy(update={
        "shared_gateway_enabled": enabled,
        "shared_gateway_deployments": deployment if enabled and not pilot else None,
        "shared_gateway_scopes": scopes,
        "chat_pilot_isolation_enabled": pilot,
    })
    with pytest.raises(RuntimeError, match=error):
        settings.validate_shared_gateway()


def test_every_scope_is_accepted_at_startup():
    manifest, deployment = _catalog_manifest("gpt-5.2")
    settings = _settings(
        manifest=manifest, deployments=deployment,
        scopes="tool_loop,summarization,memory_planner,document_processing,embeddings",
    )
    settings.validate_shared_gateway()
    settings.validate_shared_gateway_catalog()


def test_unknown_callsite_scope_is_a_programming_error():
    manifest, deployment = _catalog_manifest("gpt-5.2")
    gateway = ModelGatewayClient(
        _settings(manifest=manifest, deployments=deployment), shared_gateway_token_provider=_token,
    )
    with pytest.raises(ValueError, match="Unknown shared gateway scope"):
        gateway.shared_gateway_options(deployment, "chat", scope="workflow")