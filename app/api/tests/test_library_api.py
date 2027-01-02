"""Per-user document library API: default-OFF refusal, the analyzer
registry CRUD, ownership isolation across users, and document read/delete.

The library has no upload endpoint in 11A (CU ingest lands in 11B), so documents
are seeded directly into the in-memory repo using the dev user's resolved
``internal_user_id`` to exercise the read/delete + ownership paths over HTTP.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from ai4ia_api.auth.base import AuthCredentials
from ai4ia_api.gateway.client import ModelGatewayError
from ai4ia_api.library.ai_search_chunks import SearchIndexQuotaError
from ai4ia_api.library.blob_store import ANALYSIS_NAME, blob_path
from ai4ia_api.library.ingest import EnrichmentNotEntitledError
from ai4ia_api.library.models import (
    BUILTIN_ANALYZERS,
    DocumentAnalysis,
    UserDocument,
)
from ai4ia_api.main import create_app
from tests.conftest import make_settings


def _client(**overrides) -> TestClient:
    app = create_app(make_settings(**overrides))
    c = TestClient(app)
    c.__enter__()
    return c


@pytest.fixture
def client():
    c = _client(document_understanding_enabled=True)
    try:
        yield c
    finally:
        c.__exit__(None, None, None)


def _uid(client: TestClient, sub: str | None = None) -> str:
    headers = {"X-Dev-User": sub} if sub else {}
    provider = client.app.state.auth_provider
    user = asyncio.run(provider.authenticate(AuthCredentials(headers=headers)))
    return user.internal_user_id


# --- default-OFF posture ---
def test_library_disabled_by_default_returns_404():
    c = _client()  # document_understanding_enabled defaults to False
    try:
        assert c.get("/api/library/documents").status_code == 404
        assert c.get("/api/library/analyzers").status_code == 404
        assert c.post("/api/library/analyzers", json={"name": "x"}).status_code == 404
    finally:
        c.__exit__(None, None, None)


# --- documents ---
def test_documents_list_empty_then_seeded(client):
    assert client.get("/api/library/documents").json() == []

    uid = _uid(client)
    seeded = UserDocument(userId=uid, filename="report.pdf", size=10)
    asyncio.run(client.app.state.document_library.create_document(seeded))

    listed = client.get("/api/library/documents")
    assert listed.status_code == 200
    body = listed.json()
    assert [d["id"] for d in body] == [seeded.id]
    assert "acl" not in body[0]  # reserved field not surfaced

    got = client.get(f"/api/library/documents/{seeded.id}")
    assert got.status_code == 200 and got.json()["filename"] == "report.pdf"


def test_get_unknown_document_404(client):
    assert client.get("/api/library/documents/missing").status_code == 404


def test_document_summary_flattens_nested_analysis_provenance(client):
    uid = _uid(client)
    seeded = UserDocument(
        userId=uid,
        filename="scan.png",
        analysis=DocumentAnalysis(
            provider="mistral",
            model="mistral-ocr-4-0",
            version="1",
            pages=1,
            deployment="mistral-deployment",
            region="eastus2",
            sku="GlobalStandard",
            dataZone="us",
            residency="global",
            apiVersion="2026-06-01-preview",
            operation="synchronous",
            workflow="default",
            completionModel="gpt-5.2",
            usage={"documentPagesBasic": 1},
            confidenceCount=2,
            groundedFieldCount=1,
            averageConfidence=0.8,
            minimumConfidence=0.7,
            contentFilterCount=1,
        ),
    )
    asyncio.run(client.app.state.document_library.create_document(seeded))

    body = client.get(f"/api/library/documents/{seeded.id}").json()

    assert body["analysisProvider"] == "mistral"
    assert body["analysisModel"] == "mistral-ocr-4-0"
    assert body["analysisPages"] == 1
    assert body["analysisRegion"] == "eastus2"
    assert body["analysisResidency"] == "global"
    assert body["analysisApiVersion"] == "2026-06-01-preview"
    assert body["analysisOperation"] == "synchronous"
    assert body["analysisWorkflow"] == "default"
    assert body["analysisCompletionModel"] == "gpt-5.2"
    assert body["analysisUsage"] == {"documentPagesBasic": 1}
    assert body["confidenceCount"] == 2
    assert body["groundedFieldCount"] == 1
    assert body["averageConfidence"] == 0.8
    assert body["minimumConfidence"] == 0.7
    assert body["contentFilterCount"] == 1
    assert "analysis" not in body


def test_analysis_details_are_owner_scoped_even_when_document_is_shared(client):
    uid = _uid(client)
    seeded = UserDocument(
        userId=uid,
        filename="contract.pdf",
        status="ready",
        analysisPath=blob_path(uid, "doc-analysis", ANALYSIS_NAME),
        visibility="shared",
        acl=["reader@example.com"],
    )
    seeded.id = "doc-analysis"
    asyncio.run(client.app.state.document_library.create_document(seeded))
    asyncio.run(
        client.app.state.document_ingestor.blob.put(
            seeded.analysisPath,
            b'{"analyzerId":"a","fields":{"amount":{"confidence":0.9}}}',
            "application/json",
        )
    )

    owner = client.get(f"/api/library/documents/{seeded.id}/analysis")
    reader = client.get(
        f"/api/library/documents/{seeded.id}/analysis",
        headers={"X-Dev-User": "reader"},
    )
    stranger = client.get(
        f"/api/library/documents/{seeded.id}/analysis",
        headers={"X-Dev-User": "stranger"},
    )

    assert owner.status_code == 200
    assert reader.status_code == 404
    assert stranger.status_code == 404


def test_document_ownership_isolation_over_http(client):
    uid = _uid(client)
    seeded = UserDocument(userId=uid, filename="secret.pdf")
    asyncio.run(client.app.state.document_library.create_document(seeded))

    other = {"X-Dev-User": "mallory"}
    assert client.get(f"/api/library/documents/{seeded.id}", headers=other).status_code == 404
    assert client.get("/api/library/documents", headers=other).json() == []
    # A non-owner delete is idempotent (the doc is invisible to her, so "already
    # gone" -> 204) and must NOT remove the owner's document.
    assert client.delete(f"/api/library/documents/{seeded.id}", headers=other).status_code == 204
    assert client.get(f"/api/library/documents/{seeded.id}").status_code == 200


def test_delete_document(client):
    uid = _uid(client)
    seeded = UserDocument(userId=uid, filename="d.pdf")
    asyncio.run(client.app.state.document_library.create_document(seeded))
    assert client.delete(f"/api/library/documents/{seeded.id}").status_code == 204
    assert client.get(f"/api/library/documents/{seeded.id}").status_code == 404
    # Idempotent.
    assert client.delete(f"/api/library/documents/{seeded.id}").status_code == 204


# --- analyzers ---
def test_analyzers_list_returns_builtins(client):
    resp = client.get("/api/library/analyzers")
    assert resp.status_code == 200
    ids = {a["id"] for a in resp.json()}
    expected = {
        analyzer.id for analyzer in BUILTIN_ANALYZERS if not analyzer.preview
    }
    assert expected <= ids


def test_mistral_analyzers_reflect_residency_policy():
    """``mistral-document-ai-2512`` has no US Data Zone deployment, so the ``us``
    residency policy still excludes it. ``mistral-ocr-4-0`` gained a
    DataZoneStandard ``mistral-ocr-4-0-dz`` option in US residency, so the same
    policy now resolves and surfaces it (see infra/models.json's 2026-12-14
    retirement decision note on that row).
    """
    client = _client(
        document_understanding_enabled=True,
        data_residency="us",
    )
    try:
        ids = {
            analyzer["id"]
            for analyzer in client.get("/api/library/analyzers").json()
        }
        assert "builtin-document" in ids
        assert "mistral-document-ai" not in ids
        assert "mistral-ocr" in ids
        assert (
            client.get("/api/library/analyzers/mistral-document-ai").status_code
            == 404
        )
        assert (
            client.get("/api/library/analyzers/mistral-ocr").status_code == 200
        )
    finally:
        client.__exit__(None, None, None)


def test_mistral_ocr_is_excluded_under_eu_residency():
    """Control for the ``us`` inclusion above: ``mistral-ocr-4-0`` only has a
    US Data Zone deployment, so an ``eu`` policy must still exclude it.
    """
    client = _client(
        document_understanding_enabled=True,
        data_residency="eu",
        # gpt-5.2 (the default) has no EU-bounded deployment; swap in one that
        # does so validate_runtime's unrelated CU-completion check does not
        # fail before this test ever reaches the analyzer list.
        cu_completion_model="gpt-6.1-sol",
    )
    try:
        ids = {
            analyzer["id"]
            for analyzer in client.get("/api/library/analyzers").json()
        }
        assert "mistral-ocr" not in ids
        assert (
            client.get("/api/library/analyzers/mistral-ocr").status_code == 404
        )
    finally:
        client.__exit__(None, None, None)


def test_create_get_delete_custom_analyzer(client):
    created = client.post(
        "/api/library/analyzers",
        json={"name": "Invoices", "description": "vendor invoices", "modalities": ["document"]},
    )
    assert created.status_code == 201, created.text
    aid = created.json()["id"]
    assert created.json()["kind"] == "custom"

    assert client.get(f"/api/library/analyzers/{aid}").status_code == 200
    assert aid in {a["id"] for a in client.get("/api/library/analyzers").json()}

    assert client.delete(f"/api/library/analyzers/{aid}").status_code == 204
    assert client.get(f"/api/library/analyzers/{aid}").status_code == 404


def test_custom_analyzer_isolated_by_user(client):
    created = client.post("/api/library/analyzers", json={"name": "Mine"})
    aid = created.json()["id"]
    other = {"X-Dev-User": "stranger"}
    assert client.get(f"/api/library/analyzers/{aid}", headers=other).status_code == 404
    other_ids = {a["id"] for a in client.get("/api/library/analyzers", headers=other).json()}
    assert aid not in other_ids
    expected = {
        analyzer.id for analyzer in BUILTIN_ANALYZERS if not analyzer.preview
    }
    assert expected <= other_ids


def test_builtin_analyzer_not_deletable_over_http(client):
    builtin_id = next(
        analyzer.id for analyzer in BUILTIN_ANALYZERS if not analyzer.preview
    )
    assert client.delete(f"/api/library/analyzers/{builtin_id}").status_code == 404
    assert client.get(f"/api/library/analyzers/{builtin_id}").status_code == 200


def test_create_analyzer_accepts_valid_base_analyzer_id(client):
    resp = client.post(
        "/api/library/analyzers",
        json={"name": "Invoices", "baseAnalyzerId": "prebuilt-documentSearch"},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["baseAnalyzerId"] == "prebuilt-documentSearch"


@pytest.mark.parametrize(
    "bad_id",
    [
        "../secrets",
        "foo/bar",
        "foo?x=1",
        "foo#frag",
        "foo bar",
        "a" * 129,
        "",
    ],
)
def test_create_analyzer_rejects_unsafe_base_analyzer_id(client, bad_id):
    # baseAnalyzerId is interpolated directly into the Content Understanding
    # request URL, so path/query-breaking characters must be rejected at the
    # API boundary (422) rather than reaching the CU client.
    resp = client.post(
        "/api/library/analyzers",
        json={"name": "Invoices", "baseAnalyzerId": bad_id},
    )
    assert resp.status_code == 422


def test_create_analyzer_accepts_base_analyzer_id_with_dot_and_at_64_chars(client):
    # The analyzer-id contract allows dots and up to 64 characters
    # (ai4ia_api.content_understanding.models.GATEWAY_ANALYZER_ID_RE).
    value = "a" * 63 + "."
    resp = client.post(
        "/api/library/analyzers",
        json={"name": "Invoices", "baseAnalyzerId": value},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["baseAnalyzerId"] == value


def test_create_analyzer_rejects_base_analyzer_id_over_64_chars(client):
    resp = client.post(
        "/api/library/analyzers",
        json={"name": "Invoices", "baseAnalyzerId": "a" * 65},
    )
    assert resp.status_code == 422


def test_create_analyzer_rejects_base_analyzer_id_with_trailing_newline(client):
    # Regression: a validator built on ``match(pattern + "$")`` instead of
    # ``fullmatch`` would incorrectly accept this, because "$" alone matches
    # just before a trailing newline.
    resp = client.post(
        "/api/library/analyzers",
        json={"name": "Invoices", "baseAnalyzerId": "prebuilt-invoice\n"},
    )
    assert resp.status_code == 422


@pytest.mark.parametrize("value", ["-custom.analyzer_v2", "_custom", ".custom"])
def test_create_analyzer_rejects_base_analyzer_id_not_starting_with_alnum(client, value):
    # docs-data B7: the apps gateway only issues analyzer ids whose first
    # character is a letter or digit, and a stored analyzer outlives the lane
    # selection, so creation must refuse an id the gateway client would refuse
    # on every later upload.
    resp = client.post(
        "/api/library/analyzers",
        json={"name": "Invoices", "baseAnalyzerId": value},
    )
    assert resp.status_code == 422

    from ai4ia_api.content_understanding.models import is_valid_gateway_analyzer_id

    assert not is_valid_gateway_analyzer_id(value)

# --- index CRUD surface ---------------------------------------------------------


def _seed(client: TestClient, uid: str, **fields) -> UserDocument:
    doc = UserDocument(userId=uid, filename="report.pdf", size=10, **fields)
    asyncio.run(client.app.state.document_library.create_document(doc))
    return doc


def test_index_endpoints_are_absent_when_the_library_is_disabled():
    """Default-OFF posture covers the new routes too, not just the old ones."""
    c = _client()
    try:
        assert c.get("/api/library/documents/x/index").status_code == 404
        assert c.post("/api/library/documents/x/reindex").status_code == 404
        assert c.post("/api/library/documents/reindex").status_code == 404
        assert c.delete("/api/library/documents/x/chunks").status_code == 404
    finally:
        c.__exit__(None, None, None)


def test_index_state_is_owner_only(client):
    """A stranger must not learn anything about another user's document.

    Reported as 404, not 403: a 403 would confirm the document exists.

    Note what actually enforces this, because the endpoint's `require_owner`
    call looks like the gate and is not: `get_document(user_id, ...)` is
    partitioned by user in both repo implementations and raises
    DocumentNotFoundError for a document outside the caller's partition, so
    `require_owner` is belt-and-braces (kept for consistency with the sibling
    endpoints, and in case the repo contract ever widens). Mutating it out does
    NOT fail this test -- verified -- so read this as covering the observable
    404, not that guard.
    """
    owner = _uid(client)
    doc = _seed(client, owner, chunkCount=4)

    mine = client.get(f"/api/library/documents/{doc.id}/index")
    assert mine.status_code == 200
    assert mine.json()["chunkCount"] == 4

    theirs = client.get(
        f"/api/library/documents/{doc.id}/index",
        headers={"X-Dev-User": "stranger"},
    )
    assert theirs.status_code == 404


def test_reindex_is_owner_only(client):
    owner = _uid(client)
    doc = _seed(client, owner)

    theirs = client.post(
        f"/api/library/documents/{doc.id}/reindex",
        headers={"X-Dev-User": "stranger"},
    )
    # The stranger's own library has no such document.
    assert theirs.status_code == 404


def _partial_batch_error() -> Exception:
    from ai4ia_api.library.ai_search_chunks import _validated_batch_count

    try:
        _validated_batch_count("indexed", [{"succeeded": True}], 2)
    except RuntimeError as exc:
        return exc
    raise AssertionError("a short batch must raise")


@pytest.mark.parametrize(
    ("make_error", "status_code", "code", "retry_after"),
    [
        (
            lambda: ModelGatewayError(429, "upstream body", retry_after_seconds=17),
            503,
            "service_unavailable",
            "17",
        ),
        (lambda: ModelGatewayError(503, "upstream body"), 503, "service_unavailable", "5"),
        (lambda: ModelGatewayError(413, "upstream body"), 413, "payload_too_large", None),
        (lambda: ModelGatewayError(500, "upstream body"), 502, "bad_gateway", None),
        (lambda: SearchIndexQuotaError("out of index slots"), 409, "conflict", None),
        (_partial_batch_error, 503, "service_unavailable", "5"),
        (lambda: EnrichmentNotEntitledError("account disabled"), 403, "forbidden", None),
    ],
    ids=[
        "gateway-429",
        "gateway-503",
        "gateway-413",
        "gateway-500",
        "index-quota",
        "partial-batch",
        "not-entitled",
    ],
)
def test_reindex_maps_embedding_and_index_failures_to_standard_errors(
    client, monkeypatch, make_error, status_code, code, retry_after
):
    """docs-data B2: rebuild failures from the embedder, the search index, or the
    entitlement re-check must not surface as an unhandled 500."""
    error = make_error()

    class _FailingIngestor:
        async def reindex(self, user_id: str, document_id: str) -> int:
            raise error

    monkeypatch.setattr(client.app.state, "document_ingestor", _FailingIngestor())
    doc = _seed(client, _uid(client))

    resp = client.post(f"/api/library/documents/{doc.id}/reindex")

    assert resp.status_code == status_code, resp.text
    body = resp.json()
    assert body["code"] == code
    assert "upstream body" not in body["detail"]
    assert resp.headers.get("Retry-After") == retry_after
    if isinstance(error, SearchIndexQuotaError):
        assert "quota" in body["detail"].lower()


@pytest.mark.parametrize("failure", ["timeout", "base64"])
def test_reindex_maps_what_the_real_gateway_embedder_raises(client, monkeypatch, failure):
    """The mapping must hold for the real embedder, not only hand-built errors: a
    transport timeout or a non-float payload is a 502, never a 500 or a stored
    string posing as a vector."""
    import httpx

    from ai4ia_api.gateway.client import ModelGatewayClient
    from ai4ia_api.memory.embedder import GatewayEmbedder

    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "timeout":
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": "AACAPw=="}]})

    class _GatewayIngestor:
        async def reindex(self, user_id: str, document_id: str) -> int:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                gateway = ModelGatewayClient(
                    make_settings(model_gateway_url="http://gw.test/openai"), http_client=http,
                )
                return len(await GatewayEmbedder(gateway, "dep-1").embed(["chunk"]))

    monkeypatch.setattr(client.app.state, "document_ingestor", _GatewayIngestor())
    doc = _seed(client, _uid(client))

    resp = client.post(f"/api/library/documents/{doc.id}/reindex")

    assert resp.status_code == 502, resp.text
    assert resp.json()["code"] == "bad_gateway"


def test_purge_chunks_is_owner_only_and_keeps_the_document(client):
    owner = _uid(client)
    doc = _seed(client, owner, chunkCount=7)

    theirs = client.delete(
        f"/api/library/documents/{doc.id}/chunks",
        headers={"X-Dev-User": "stranger"},
    )
    # Idempotent for a document the caller does not have: no 500, no leak.
    assert theirs.status_code in (204, 404)
    # And the owner's document is untouched by the stranger's attempt.
    still = client.get(f"/api/library/documents/{doc.id}")
    assert still.status_code == 200


def test_purge_chunks_drops_the_count_but_not_the_document(client):
    """Control for the owner-only test: the owner's purge really does work.

    Without this, "the stranger changed nothing" could be true simply because
    the endpoint changes nothing for anyone.
    """
    owner = _uid(client)
    doc = _seed(client, owner, chunkCount=7)

    purged = client.delete(f"/api/library/documents/{doc.id}/chunks")
    assert purged.status_code == 204

    after = client.get(f"/api/library/documents/{doc.id}/index")
    assert after.status_code == 200
    assert after.json()["chunkCount"] == 0
    # The document itself survives -- that is what makes this different from
    # deleting it, and what makes reindex able to bring it back.
    assert client.get(f"/api/library/documents/{doc.id}").status_code == 200


def test_reindex_all_skips_documents_that_are_not_ready(client):
    owner = _uid(client)
    _seed(client, owner)  # stored, not ready -> skipped

    body = client.post("/api/library/documents/reindex")
    assert body.status_code == 200
    payload = body.json()
    assert payload["rebuiltCount"] == 0
    assert payload["failedCount"] == 0
    assert payload["rebuilt"] == []