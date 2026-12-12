"""Production query guards: projections, owner binding, parent proof and keysets."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ai4ia_api.activity import CosmosActivityReader
from ai4ia_api.sessions.repository import SessionNotFoundError


class Container:
    def __init__(self, rows=()):
        self.rows = rows
        self.calls = []

    def query_items(self, **kwargs):
        self.calls.append(kwargs)

        async def values():
            for row in self.rows:
                yield row
        return values()


class Parents:
    def __init__(self):
        self.calls = []

    async def get_session(self, user_id, session_id):
        self.calls.append((user_id, session_id))
        if session_id != "active":
            raise SessionNotFoundError(session_id)


@pytest.mark.asyncio
async def test_production_reader_binds_owner_and_projects_metadata_with_stable_cursor():
    now = datetime.now(timezone.utc)
    trace = {
        "schema": "gwtrace.summary/v1", "traceId": "a" * 32, "rootSpanName": "chat.turn",
        "startedAt": now.isoformat(), "durationMs": 5, "outcome": "success", "spans": [],
    }
    messages = Container([
        {
            "id": "own", "userId": "alice", "sessionId": "active",
            "createdAt": now.isoformat(), "receiptTrace": trace,
            "receiptModel": "model", "receiptCorrelation": "correlation",
        },
        {"id": "foreign", "userId": "bob", "sessionId": "active", "createdAt": now.isoformat()},
        {"id": "deleted", "userId": "alice", "sessionId": "deleted", "createdAt": now.isoformat()},
    ])
    library, ledger, parents = Container(), Container(), Parents()
    reader = object.__new__(CosmosActivityReader)
    reader.containers = {"message": messages, "library": library, "ledger": ledger}
    reader.sessions = parents
    rows = await reader.rows(
        "alice", now - timedelta(days=1), now, before=(now, "message:z"), limit=3,
    )
    assert {row.id for row in rows if row.visible} == {"message:own"}
    assert rows[0].traceSummary.startedAt == now
    assert parents.calls == [("alice", "active"), ("alice", "deleted")]
    assert {row.id for row in rows if not row.visible} == {"message:deleted"}
    for container in (messages, library, ledger):
        call = container.calls[0]
        assert "c.userId = @uid" in call["query"]
        assert "ORDER BY c.createdAt DESC, c.id DESC" in call["query"]
        assert "SELECT TOP 3 " in call["query"]
        assert "SELECT *" not in call["query"]
        assert "c.executionReceipt," not in call["query"]
        assert "prompt" not in call["query"]
        assert "content" not in call["query"]
        parameters = {param["name"]: param["value"] for param in call["parameters"]}
        assert parameters["@uid"] == "alice"
        assert parameters["@before"] == now.isoformat().replace("+00:00", "Z")
        if container is not messages:
            assert call["partition_key"] == "alice"
        else:
            assert "c.traceSummary" not in call["query"]


@pytest.mark.asyncio
async def test_production_reader_returns_voice_and_workflow_message_receipts():
    now = datetime.now(timezone.utc)
    trace = {
        "schema": "gwtrace.summary/v1", "traceId": "c" * 32, "rootSpanName": "voice.session",
        "startedAt": now.isoformat(), "durationMs": 5, "outcome": "success", "spans": [],
    }
    messages = Container([
        {
            "id": "voice", "userId": "alice", "sessionId": "active", "source": "voice",
            "createdAt": now.isoformat(), "receiptModel": "realtime", "receiptTrace": trace,
        },
        {
            "id": "workflow", "userId": "alice", "sessionId": "active",
            "workflowRunId": "run-1", "hasWorkflowSteps": True,
            "createdAt": (now - timedelta(seconds=1)).isoformat(), "receiptModel": "model",
        },
        {
            "id": "scheduled", "userId": "alice", "sessionId": "active",
            "workflowConfigSha256": "a" * 64,
            "createdAt": (now - timedelta(seconds=2)).isoformat(),
        },
    ])
    reader = object.__new__(CosmosActivityReader)
    reader.containers = {"message": messages, "library": Container(), "ledger": Container()}
    reader.sessions = Parents()
    rows = await reader.rows("alice", now - timedelta(days=1), now, limit=5)
    assert [(row.id, row.surface) for row in rows] == [
        ("message:voice", "voice"), ("message:workflow", "workflow"),
        ("message:scheduled", "workflow"),
    ]
    assert rows[0].traceSummary.traceId == "c" * 32
    query = messages.calls[0]["query"]
    assert "c.source" in query and "c.workflowRunId" in query
    assert "IS_ARRAY(c.workflowStepReceipts) AS hasWorkflowSteps" in query
    assert "c.workflowStepReceipts," not in query
    assert "c.steps" not in query


@pytest.mark.asyncio
async def test_detail_and_ledger_queries_never_use_foreign_owner_or_interpolated_id():
    now = datetime.now(timezone.utc)
    reader = object.__new__(CosmosActivityReader)
    reader.containers = {key: Container() for key in ("message", "library", "ledger")}
    reader.sessions = Parents()
    foreign_id = "message:' OR true"
    assert await reader.rows(
        "alice", now - timedelta(days=1), now, lookup=foreign_id, limit=1,
    ) == []
    for container in reader.containers.values():
        call = container.calls[0]
        assert foreign_id not in call["query"]
        assert {"name": "@lookup", "value": foreign_id} in call["parameters"]
        assert {"name": "@uid", "value": "alice"} in call["parameters"]
    await reader.ledger("alice", now - timedelta(days=1), now, correlation="corr")
    call = reader.containers["ledger"].calls[-1]
    assert call["partition_key"] == "alice"
    assert {"name": "@correlationId", "value": "corr"} in call["parameters"]
    assert "TOP 101" in call["query"]
