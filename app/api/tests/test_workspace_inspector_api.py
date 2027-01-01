from __future__ import annotations

from fastapi.testclient import TestClient
import asyncio

from ai4ia_api.main import create_app
from ai4ia_api.library.models import DocumentStatus, UserDocument
from ai4ia_api.memory.models import MemoryRecord
from ai4ia_api.memory.cosmos_store import MemoryConflictError, MemoryNotFoundError
from ai4ia_api.routers.realtime import inject_session_tools, reject_client_system_message
from ai4ia_api.usage.models import UsageRecord
from ai4ia_api.library.chat_capability import build_document_capability
from ai4ia_api.library.compute_capability import build_compute_capability
from ai4ia_api.docprocessing.capability import build_document_processing_capability
from ai4ia_api.agents.tool_exec import ToolContext
from tests.conftest import make_settings


class _AllowAll:
    """Minimal EntitlementService stand-in: this test asserts the *selection*
    guard rejects an unselected id BEFORE any service is touched, so the gate is
    irrelevant here — but it must exist, because the capability refuses to be
    built without one."""

    async def check(self, user_id, *, scope="chat"):
        raise AssertionError(
            "the unselected-id guard must reject before the entitlement gate runs"
        )


class _NoopMetering:
    async def record_completion(self, **kwargs):
        raise AssertionError("nothing may be metered for a rejected selection")


class EnumerableMemory:
    enabled = True

    def __init__(self) -> None:
        self.owner: str | None = None
        self.deleted = False

    async def list_memories(self, user_id: str, *, limit: int = 100):
        if self.owner is None:
            self.owner = user_id
        if user_id != self.owner or self.deleted:
            return []
        return [
            MemoryRecord(id="owned", user_id=user_id, text="Prefers concise answers")
        ][:limit]

    async def delete_memory(self, user_id: str, memory_id: str) -> bool:
        if user_id != self.owner or memory_id != "owned" or self.deleted:
            return False
        self.deleted = True
        return True

    async def close(self) -> None:
        return None


class CrudMemory:
    enabled = True
    supports_create = True
    supports_edit = True
    supports_delete = True

    def __init__(self) -> None:
        self.records: dict[str, dict[str, MemoryRecord]] = {}
        self.receipts: set[tuple[str, str]] = set()

    async def list_memories(self, user_id: str, *, limit: int = 100):
        return list(self.records.get(user_id, {}).values())[:limit]

    async def create_memory(
        self, user_id: str, text: str, *, idempotency_key: str | None = None
    ) -> MemoryRecord:
        memory_id = f"m-{idempotency_key or len(self.records.get(user_id, {}))}"
        existing = self.records.setdefault(user_id, {}).get(memory_id)
        if existing is not None:
            return existing
        record = MemoryRecord(
            id=memory_id,
            user_id=user_id,
            text=text,
            origin="user",
            locked=True,
            etag='"v1"',
        )
        self.records[user_id][memory_id] = record
        return record

    async def update_memory(
        self,
        user_id: str,
        memory_id: str,
        text: str,
        *,
        expected_etag: str,
        idempotency_key: str | None = None,
    ) -> MemoryRecord:
        records = self.records.get(user_id, {})
        record = records.get(memory_id)
        if record is None:
            raise MemoryNotFoundError(memory_id)
        receipt = (user_id, f"update:{idempotency_key}")
        if idempotency_key is not None and receipt in self.receipts:
            return record
        if record.etag != expected_etag:
            raise MemoryConflictError(memory_id)
        record.text = text
        record.version += 1
        record.etag = f'"v{record.version}"'
        self.receipts.add(receipt)
        return record

    async def delete_memory(
        self,
        user_id: str,
        memory_id: str,
        *,
        expected_etag: str | None = None,
        idempotency_key: str | None = None,
    ) -> bool:
        receipt = (user_id, f"delete:{idempotency_key}")
        if idempotency_key is not None and receipt in self.receipts:
            return True
        record = self.records.get(user_id, {}).get(memory_id)
        if record is None:
            raise MemoryNotFoundError(memory_id)
        if expected_etag is not None and record.etag != expected_etag:
            raise MemoryConflictError(memory_id)
        del self.records[user_id][memory_id]
        self.receipts.add(receipt)
        return True


def test_inspector_retains_disabled_model_metadata_while_catalog_refuses_selection():
    app = create_app(make_settings())
    with TestClient(app) as client:
        app.state.catalog = app.state.policy.catalog = app.state.catalog.model_copy(deep=True)
        entry = app.state.catalog.get("gpt-6-sol")
        assert entry is not None and entry.contextWindow and entry.maxOutputTokens
        created = client.post("/api/sessions", json={"model": entry.id})
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]
        for enabled in (True, False, True):
            entry.runtimeEnabled = enabled
            inspector = client.get(f"/api/sessions/{session_id}/inspector")
            assert inspector.status_code == 200, inspector.text
            assert inspector.json()["model"] == {
                "id": entry.id, "displayName": entry.displayName,
                "contextWindow": entry.contextWindow, "maxOutputTokens": entry.maxOutputTokens,
            }
            offered = client.get("/api/models")
            assert offered.status_code == 200, offered.text
            assert (entry.id in {row["id"] for row in offered.json()["models"]}) is enabled
            assert (app.state.catalog.resolve_deployment(entry.id) is not None) is enabled
            assert client.get(f"/api/sessions/{session_id}").json()["model"] == entry.id


def test_session_policy_and_inspector_are_server_owned():
    app = create_app(make_settings())
    with TestClient(app) as client:
        created = client.post(
            "/api/sessions",
            json={
                "model": "gpt-5.2",
                "systemPrompt": "Session prompt",
                "agentName": "general",
                "toolOverrides": {"added": ["calculator"], "removed": []},
            },
        )
        assert created.status_code == 201, created.text
        session = created.json()
        assert session["agentName"] == "general"
        assert session["toolOverrides"]["added"] == ["calculator"]

        inspector = client.get(f"/api/sessions/{session['id']}/inspector")
        assert inspector.status_code == 200, inspector.text
        body = inspector.json()
        assert body["instructions"] == {
            "source": "agent",
            "editable": False,
            "value": app.state.agents.get("general").systemPrompt,
            "agentName": "general",
            "agentSource": "curated",
        }
        assert body["tools"]["inherited"] == ["get_current_time"]
        assert body["tools"]["effective"] == ["get_current_time", "calculator"]

        patched_tools = client.patch(
            f"/api/sessions/{session['id']}",
            json={
                "agentName": "general",
                "toolOverrides": {
                    "added": [" calculator ", "calculator"],
                    "removed": ["get_current_time"],
                },
            },
        )
        assert patched_tools.status_code == 200, patched_tools.text
        assert patched_tools.json()["toolOverrides"] == {
            "added": ["calculator"],
            "removed": ["get_current_time"],
        }

        cleared = client.patch(
            f"/api/sessions/{session['id']}",
            json={"agentName": None},
        )
        assert cleared.status_code == 200
        generic = client.get(f"/api/sessions/{session['id']}/inspector").json()
        assert generic["instructions"]["source"] == "session"
        assert generic["instructions"]["value"] == "Session prompt"


def test_inspector_shows_a_user_agents_own_instructions_and_names_the_source():
    """A user-authored persona must be visible and correctly attributed.

    The panel's only guidance used to be "edit the agent in Agents & workflows",
    which is right for a user agent and a dead end for a curated one -- curated
    personas ship in the image and are not editable there. agentSource is what
    lets the UI tell the two apart, so it is asserted for both.
    """
    app = create_app(make_settings())
    with TestClient(app) as client:
        created = client.post(
            "/api/agents",
            json={
                "name": "my-helper",
                "displayName": "My Helper",
                "description": "Mine",
                "systemPrompt": "Answer only in haiku.",
            },
        )
        assert created.status_code == 201, created.text

        session = client.post(
            "/api/sessions", json={"model": "gpt-5.2", "agentName": "my-helper"}
        )
        assert session.status_code == 201, session.text
        body = client.get(f"/api/sessions/{session.json()['id']}/inspector").json()
        assert body["instructions"] == {
            "source": "agent",
            "editable": False,
            "value": "Answer only in haiku.",
            "agentName": "my-helper",
            "agentSource": "user",
        }


def test_session_tool_additions_fail_closed():
    app = create_app(make_settings())
    with TestClient(app) as client:
        response = client.post(
            "/api/sessions",
            json={
                "model": "gpt-5.2",
                "toolOverrides": {"added": ["not_registered"], "removed": []},
            },
        )
        assert response.status_code == 422


def test_session_tool_patch_rejects_malformed_overlap_and_stale_values():
    app = create_app(make_settings())
    with TestClient(app) as client:
        session = client.post(
            "/api/sessions", json={"model": "gpt-5.2"}
        ).json()
        session_url = f"/api/sessions/{session['id']}"

        malformed = client.patch(
            session_url,
            json={"toolOverrides": {"added": "calculator", "removed": []}},
        )
        assert malformed.status_code == 422

        overlap = client.patch(
            session_url,
            json={
                "toolOverrides": {
                    "added": ["calculator"],
                    "removed": ["calculator"],
                }
            },
        )
        assert overlap.status_code == 422
        assert "both added and removed" in overlap.text

        stale = client.patch(
            session_url,
            json={"toolOverrides": {"added": ["removed_tool"], "removed": []}},
        )
        assert stale.status_code == 422
        assert "not available" in stale.text


def test_unrelated_session_patch_survives_stale_optional_selections():
    app = create_app(make_settings())
    with TestClient(app) as client:
        created = client.post(
            "/api/sessions",
            json={"model": "gpt-5.2", "agentName": "general"},
        ).json()
        # Simulate a previously valid agent becoming stale in the schemaless record.
        stored = client.app.state.session_repo._sessions[created["id"]]
        stored.agentName = "removed-agent"
        response = client.patch(
            f"/api/sessions/{created['id']}", json={"title": "Renamed"}
        )
        assert response.status_code == 200
        assert response.json()["title"] == "Renamed"
        assert response.json()["agentName"] == "removed-agent"


def test_tool_catalog_is_display_safe():
    app = create_app(make_settings())
    with TestClient(app) as client:
        response = client.get("/api/tools")
        assert response.status_code == 200
        body = response.json()
        calculator = next(item for item in body["tools"] if item["name"] == "calculator")
        assert calculator["risk"] == "safe"
        assert calculator["selectable"] is True
        assert calculator["typed"] is True
        assert calculator["voice"] is True
        generated = next(
            item for item in body["tools"] if item["name"] == "generate_image"
        )
        assert generated["typed"] is True
        assert generated["voice"] is False
        assert "secret_refs" not in calculator
        assert "egress_allowlist" not in calculator


def test_tool_catalog_previews_selected_agent_inherited_tools():
    app = create_app(make_settings())
    with TestClient(app) as client:
        response = client.get("/api/tools?agentName=analyst")
        assert response.status_code == 200
        body = response.json()
        agent = app.state.agents.get("analyst")
        assert agent is not None
        expected = agent.tools
        assert body["inheritedTools"] == expected
        assert {item["name"] for item in body["tools"]}.issuperset(expected)


def test_tool_catalog_rejects_stale_agent_preview():
    app = create_app(make_settings())
    with TestClient(app) as client:
        response = client.get("/api/tools?agentName=missing")
        assert response.status_code == 422
        assert response.json()["detail"] == "The selected agent is unavailable."


def test_effective_tool_without_catalog_metadata_is_explicitly_unknown():
    app = create_app(make_settings())
    with TestClient(app) as client:
        session = client.post("/api/sessions", json={"model": "gpt-5.2"}).json()
        stored = client.app.state.session_repo._sessions[session["id"]]
        stored.toolOverrides.added = ["removed_tool"]
        response = client.get(f"/api/tools?sessionId={session['id']}")
        assert response.status_code == 200
        unknown = next(
            item for item in response.json()["tools"] if item["name"] == "removed_tool"
        )
        assert unknown["source"] == "unknown"
        assert unknown["risk"] is None
        assert unknown["requiresApproval"] is None
        assert unknown["scopes"] is None
        assert unknown["typed"] is None
        assert unknown["voice"] is None
        assert unknown["available"] is False


def test_memory_list_and_delete_are_user_scoped(monkeypatch):
    events: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        "ai4ia_api.routers.memories.emit_memory_operation",
        lambda operation, status, source, _started, count=None: events.append(
            (operation, status, source)
        ),
    )
    app = create_app(make_settings())
    with TestClient(app) as client:
        client.app.state.memory = EnumerableMemory()
        alice = {"X-Dev-User": "alice"}
        bob = {"X-Dev-User": "bob"}
        listed = client.get("/api/memories", headers=alice).json()
        assert listed["items"][0]["id"] == "owned"
        # A backend that genuinely implements per-item delete (no explicit
        # supports_delete override) still advertises delete support.
        assert listed["supportsDelete"] is True
        assert client.get("/api/memories", headers=bob).json()["items"] == []
        assert client.delete("/api/memories/owned", headers=bob).status_code == 404
        assert client.delete("/api/memories/owned", headers=alice).status_code == 204
    assert ("list", "ok", "api") in events
    assert ("delete", "not_found", "api") in events
    assert ("delete", "ok", "api") in events


def test_memory_list_reports_supports_delete_false_for_fail_closed_backend():
    """A backend whose ``delete_memory`` method exists but always fails closed
    must set ``supports_delete = False`` so the list response never advertises
    a delete affordance the API cannot honor. This guards the fix in
    ``routers/memories.py`` where ``supportsDelete`` previously fell back to a
    bare ``hasattr(memory, "delete_memory")`` check that couldn't tell a real
    deletable backend from a fail-closed one exposing the same method name.
    """

    class FailClosedMemory:
        enabled = True
        supports_delete = False

        async def list_memories(self, user_id: str, *, limit: int = 100):
            return [MemoryRecord(id="owned", user_id=user_id, text="Some note")]

        async def delete_memory(self, user_id: str, memory_id: str) -> bool:
            raise RuntimeError("deletion is unsupported by this backend")

    app = create_app(make_settings())
    with TestClient(app) as client:
        client.app.state.memory = FailClosedMemory()
        resp = client.get("/api/memories", headers={"X-Dev-User": "alice"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["supportsDelete"] is False


def test_memory_crud_uses_owner_scope_etags_and_idempotency():
    app = create_app(make_settings())
    with TestClient(app) as client:
        client.app.state.memory = CrudMemory()
        alice = {"X-Dev-User": "alice", "Idempotency-Key": "create-1"}
        created = client.post(
            "/api/memories",
            headers=alice,
            json={"text": "Prefers concise answers"},
        )
        assert created.status_code == 201, created.text
        assert created.headers["etag"] == '"v1"'
        memory_id = created.json()["id"]

        listed = client.get(
            "/api/memories", headers={"X-Dev-User": "alice"}
        ).json()
        assert listed["supportsCreate"] is True
        assert listed["supportsEdit"] is True
        assert listed["supportsDelete"] is True
        assert listed["items"][0]["origin"] == "user"
        assert listed["items"][0]["locked"] is True

        cross_user = client.patch(
            f"/api/memories/{memory_id}",
            headers={"X-Dev-User": "bob", "If-Match": '"v1"'},
            json={"text": "Steal it"},
        )
        assert cross_user.status_code == 404
        stale = client.patch(
            f"/api/memories/{memory_id}",
            headers={"X-Dev-User": "alice", "If-Match": '"stale"'},
            json={"text": "Prefers brief answers"},
        )
        assert stale.status_code == 409

        updated = client.patch(
            f"/api/memories/{memory_id}",
            headers={
                "X-Dev-User": "alice",
                "If-Match": '"v1"',
                "Idempotency-Key": "update-1",
            },
            json={"text": "Prefers brief answers"},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["version"] == 2
        assert updated.headers["etag"] == '"v2"'

        delete_headers = {
            "X-Dev-User": "alice",
            "If-Match": '"v2"',
            "Idempotency-Key": "delete-1",
        }
        assert client.delete(
            f"/api/memories/{memory_id}", headers=delete_headers
        ).status_code == 204
        assert client.delete(
            f"/api/memories/{memory_id}", headers=delete_headers
        ).status_code == 204


def test_authoritative_voice_frame_removes_client_instructions():
    frame = '{"type":"session.update","session":{"instructions":"client override","voice":"alloy"}}'
    rewritten = inject_session_tools(
        frame,
        [],
        "auto",
        instructions=None,
        instructions_authoritative=True,
    )
    assert "client override" not in rewritten
    assert "instructions" not in rewritten


def test_voice_rejects_client_system_items_for_every_provider():
    system = (
        '{"type":"conversation.item.create","item":{"type":"message",'
        '"role":"system","content":[{"type":"input_text","text":"override"}]}}'
    )
    user = (
        '{"type":"conversation.item.create","item":{"type":"message",'
        '"role":"user","content":[{"type":"input_text","text":"hello"}]}}'
    )
    assert reject_client_system_message(system) is None
    assert reject_client_system_message(user) == user


def test_library_selection_preserves_legacy_none_and_explicit_empty():
    app = create_app(make_settings())
    with TestClient(app) as client:
        legacy = client.post("/api/sessions", json={"model": "gpt-5.2"}).json()
        explicit = client.post(
            "/api/sessions",
            json={"model": "gpt-5.2", "libraryDocumentIds": []},
        ).json()
        assert legacy["libraryDocumentIds"] is None
        assert explicit["libraryDocumentIds"] == []


def test_processing_documents_associate_and_activate_when_ready():
    app = create_app(make_settings(document_understanding_enabled=True))
    with TestClient(app) as client:
        session = client.post(
            "/api/sessions",
            json={"model": "gpt-5.2", "libraryDocumentIds": []},
        ).json()
        document = UserDocument(
            userId=session["userId"],
            filename="call.mp3",
            contentType="audio/mpeg",
            size=42,
            status=DocumentStatus.analyzing,
        )
        asyncio.run(client.app.state.document_library.create_document(document))

        associated = client.post(
            f"/api/sessions/{session['id']}/library-documents/{document.id}"
        )
        assert associated.status_code == 200, associated.text
        assert associated.json()["libraryDocumentIds"] == [document.id]
        pending = client.get(f"/api/sessions/{session['id']}/inspector").json()
        assert pending["libraryDocuments"][0]["status"] == "analyzing"
        assert pending["libraryDocuments"][0]["citationReady"] is False

        document.status = DocumentStatus.ready
        document.chunkCount = 3
        awaitable = client.app.state.document_library.update_document(document)
        asyncio.run(awaitable)
        ready = client.get(f"/api/sessions/{session['id']}/inspector").json()
        assert ready["libraryDocuments"][0]["status"] == "ready"
        assert ready["libraryDocuments"][0]["citationReady"] is True

        removed = client.delete(
            f"/api/sessions/{session['id']}/library-documents/{document.id}"
        )
        assert removed.status_code == 200
        assert removed.json()["libraryDocumentIds"] == []


def test_inspector_omits_one_transient_document_failure(monkeypatch):
    app = create_app(make_settings(document_understanding_enabled=True))
    with TestClient(app) as client:
        user_id = client.post("/api/sessions", json={"model": "gpt-5.2"}).json()[
            "userId"
        ]
        document = UserDocument(userId=user_id, filename="transient.pdf")
        asyncio.run(client.app.state.document_library.create_document(document))
        session = client.post(
            "/api/sessions",
            json={"model": "gpt-5.2", "libraryDocumentIds": [document.id]},
        ).json()

        async def fail_lookup(_user_id: str, _document_id: str):
            raise RuntimeError("temporary store failure")

        monkeypatch.setattr(
            client.app.state.document_library, "get_document", fail_lookup
        )
        response = client.get(f"/api/sessions/{session['id']}/inspector")
        assert response.status_code == 200
        assert response.json()["libraryDocuments"] == []


def test_multiple_associations_do_not_drop_prior_ids():
    app = create_app(make_settings(document_understanding_enabled=True))
    with TestClient(app) as client:
        session = client.post(
            "/api/sessions",
            json={"model": "gpt-5.2", "libraryDocumentIds": []},
        ).json()
        documents = [
            UserDocument(userId=session["userId"], filename=f"{index}.pdf")
            for index in range(3)
        ]
        for document in documents:
            asyncio.run(client.app.state.document_library.create_document(document))
            response = client.post(
                f"/api/sessions/{session['id']}/library-documents/{document.id}"
            )
            assert response.status_code == 200
        stored = client.get(f"/api/sessions/{session['id']}").json()
        assert stored["libraryDocumentIds"] == [document.id for document in documents]


def test_association_preserves_legacy_all_documents_sentinel():
    app = create_app(make_settings(document_understanding_enabled=True))
    with TestClient(app) as client:
        session = client.post(
            "/api/sessions", json={"model": "gpt-5.2"}
        ).json()
        document = UserDocument(userId=session["userId"], filename="legacy.pdf")
        asyncio.run(client.app.state.document_library.create_document(document))
        response = client.post(
            f"/api/sessions/{session['id']}/library-documents/{document.id}"
        )
        assert response.status_code == 200
        assert response.json()["libraryDocumentIds"] is None


def test_association_beyond_session_cap_is_refused_without_breaking_later_updates():
    """docs-data B9: the per-session cap applies to the associate route too, so a
    21st document cannot be added and every later PATCH that resends the list
    keeps working."""
    from ai4ia_api.sessions.models import MAX_LIBRARY_DOCUMENTS_PER_SESSION

    app = create_app(make_settings(document_understanding_enabled=True))
    with TestClient(app) as client:
        user_id = client.post("/api/sessions", json={"model": "gpt-5.2"}).json()["userId"]
        documents = [
            UserDocument(userId=user_id, filename=f"{index}.pdf")
            for index in range(MAX_LIBRARY_DOCUMENTS_PER_SESSION + 1)
        ]
        for document in documents:
            asyncio.run(client.app.state.document_library.create_document(document))
        full = [document.id for document in documents[:-1]]
        session = client.post(
            "/api/sessions",
            json={"model": "gpt-5.2", "libraryDocumentIds": full},
        ).json()
        route = f"/api/sessions/{session['id']}/library-documents"

        refused = client.post(f"{route}/{documents[-1].id}")
        assert refused.status_code == 409, refused.text
        assert refused.json()["code"] == "conflict"
        assert str(MAX_LIBRARY_DOCUMENTS_PER_SESSION) in refused.json()["detail"]
        assert client.get(f"/api/sessions/{session['id']}").json()["libraryDocumentIds"] == full

        again = client.post(f"{route}/{full[0]}")
        assert again.status_code == 200, again.text
        assert again.json()["libraryDocumentIds"] == full

        resent = client.patch(
            f"/api/sessions/{session['id']}",
            json={"title": "Still editable", "libraryDocumentIds": full},
        )
        assert resent.status_code == 200, resent.text


def test_attachment_capabilities_are_server_advertised():
    app = create_app(make_settings(document_understanding_enabled=True))
    with TestClient(app) as client:
        body = client.get("/api/attachments/capabilities").json()
        assert body["ingestPath"] == "library"
        assert "audio" in body["modalities"]
        assert body["maxBytes"] > 0
        assert body["maxPerUserDocuments"] > body["maxPerSessionDocuments"]


def test_session_usage_reports_explicit_coverage_when_truncated():
    app = create_app(make_settings())
    with TestClient(app) as client:
        session = client.post(
            "/api/sessions", json={"model": "gpt-5.2"}
        ).json()
        repo = client.app.state.usage._repo
        for index in range(1002):
            asyncio.run(
                repo.record(
                    UsageRecord(
                        id=f"usage-{index}",
                        userId=session["userId"],
                        sessionId=session["id"],
                        model="gpt-5.2",
                    )
                )
            )
        summary = client.get(f"/api/usage/sessions/{session['id']}").json()
        assert summary["truncated"] is True
        assert summary["coveredRequests"] == 1000
        assert summary["totalRequests"] == 1000


def test_document_tools_reject_unselected_ids_before_service_access():
    context = ToolContext()
    _, fetch_handlers = build_document_capability(
        service=None,
        user_id="u1",
        nonce="n",
        allowed_document_ids=set(),
    )
    fetch = asyncio.run(
        fetch_handlers["fetch_document"]({"document_id": "doc"}, context)
    )
    assert fetch["error"] == "document is not selected for this conversation."

    _, compute_handlers = build_compute_capability(
        retrieval=None,
        code_interpreter=None,
        export=None,
        entitlements=_AllowAll(),
        metering=_NoopMetering(),
        settings=make_settings(),
        user_id="u1",
        session_id="s1",
        nonce="n",
        allowed_document_ids=set(),
    )
    run_code = asyncio.run(
        compute_handlers["run_code"](
            {"document_id": "doc", "task": "sum values"}, context
        )
    )
    export = asyncio.run(
        compute_handlers["export_document"](
            {"document_id": "doc", "content": "x"}, context
        )
    )
    assert run_code["error"] == "document is not selected for this conversation."
    assert export["error"] == "document is not selected for this conversation."

    _, process_handlers = build_document_processing_capability(
        processing_service=None,
        artifact_store=None,
        entitlements=None,
        metering=None,
        deployment=None,
        model_id="gpt-5.2",
        user_id="u1",
        session_id="s1",
        settings=make_settings(),
        sink=[],
        allowed_document_ids=set(),
    )
    processed = asyncio.run(
        process_handlers["process_document"](
            {"document_id": "doc", "instruction": "summarize"}, context
        )
    )
    assert processed["error"] == "document is not selected for this conversation."


def test_voice_effective_tools_exclude_typed_only_synthetic_tools():
    app = create_app(make_settings(image_generation_enabled=True))
    with TestClient(app) as client:
        session = client.post(
            "/api/sessions",
            json={
                "model": "gpt-5.2",
                "toolOverrides": {
                    "added": ["calculator", "generate_image"],
                    "removed": [],
                },
            },
        ).json()
        inspector = client.get(f"/api/sessions/{session['id']}/inspector").json()
        assert inspector["tools"]["effective"] == ["calculator", "generate_image"]
        assert inspector["tools"]["voiceEffective"] == ["calculator"]
