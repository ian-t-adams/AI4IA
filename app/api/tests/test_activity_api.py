from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker

from ai4ia_api.activity import ledger_values, project_trace, receipt_row
from ai4ia_api.gateway_tracing import record_decision, request_trace
from ai4ia_api.main import create_app
from ai4ia_api.library.memory_repo import InMemoryDocumentLibraryRepository
from ai4ia_api.library.models import UserDocument
from ai4ia_api.receipts import (
    ExecutionReceipt, ReceiptPromptMessage, ReceiptRuntime, text_payload, with_trace_summary,
)
from ai4ia_api.sessions.models import Message, MessageRole
from ai4ia_api.usage.models import UsageRecord
from tests.conftest import make_settings

from .test_gateway_tracing import phase_traces as phase_traces
from .test_genai_telemetry import POISON, _gateway, _model, _native, capture as capture

_SCHEMA = json.loads(
    (Path(__file__).resolve().parents[3] / "docs" / "schemas" / "trace-summary.v1.schema.json")
    .read_text(encoding="utf-8")
)


def contract_trace(**span):
    now = datetime.now(timezone.utc).isoformat()
    return {
        "schema": "gwtrace.summary/v1", "traceId": "a" * 32, "rootSpanName": "chat.turn",
        "startedAt": now, "durationMs": 12, "outcome": "success", "surface": "chat",
        "spans": [{
            "spanId": "b" * 16, "parentSpanId": None, "name": "chat", "kind": "model",
            "operation": "chat", "model": "gpt-test", "startedAt": now, "durationMs": 10,
            "status": "success", "httpStatus": 200, "gwError": None,
            "gateway": {"apimRequestId": "apim-1"}, "usage": {"inputTokens": None},
            "decisions": [{"type": "quota", "outcome": "admitted"}], **span,
        }],
    }


@pytest.fixture
def client():
    with TestClient(create_app(make_settings(activity_enabled=True))) as client:
        yield client


def seed(client, user="alice", count=1, *, old=False, surface="chat"):
    headers = {"X-Dev-User": user}
    session = client.post("/api/sessions", json={"title": "Private title"}, headers=headers).json()
    now = datetime.now(timezone.utc) - timedelta(days=91 if old else 0, seconds=1)
    for i in range(count):
        message = Message(
            id=f"m-{user}-{i}", sessionId=session["id"], userId=session["userId"],
            role=MessageRole.assistant, content="private response", createdAt=now,
            source="voice" if surface == "voice" else "chat",
            workflowRunId="run-1" if surface == "workflow" else None,
            workflowStepReceipts=[ExecutionReceipt(
                prompt=[ReceiptPromptMessage(role="user", content=text_payload("private step"))],
            )] if surface == "workflow" else None,
            executionReceipt=ExecutionReceipt(
                correlationId=f"corr-{user}-{i}", runtime=ReceiptRuntime(modelId="historical-model"),
                prompt=[ReceiptPromptMessage(role="system", content=text_payload("private system prompt"))],
            ),
        )
        client.portal.call(client.app.state.session_repo.add_message, session["userId"], message)
    return session, headers


def test_scopes_list_and_detail_and_ignores_user_parameter(client):
    alice, a = seed(client)
    _, b = seed(client, "bob")
    response = client.get(f"/api/activity?user_id={alice['userId']}", headers=b)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert [row["id"] for row in response.json()["items"]] == ["message:m-bob-0"]
    assert client.get("/api/activity/message:m-alice-0", headers=b).status_code == 404
    assert client.get("/api/activity/message:m-alice-0", headers=a).status_code == 200
    text = client.get("/api/activity", headers=a).text
    assert "private" not in text
    assert "content" not in text
    assert "systemPrompt" not in text
    assert "userId" not in text


def test_paginates_equal_timestamps_without_gaps_or_duplicates(client):
    _, headers = seed(client, count=5)
    cursor, ids = None, []
    for _ in range(4):
        params = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        response = client.get("/api/activity", params=params, headers=headers)
        assert response.status_code == 200, response.text
        page = response.json()
        ids.extend(row["id"] for row in page["items"])
        cursor = page["nextCursor"]
        if cursor is None:
            break
    assert ids == [f"message:m-alice-{i}" for i in reversed(range(5))]
    assert cursor is None
    assert client.get("/api/activity?cursor=not-valid", headers=headers).status_code == 422
    assert client.get("/api/activity?limit=51", headers=headers).status_code == 422


def test_retention_and_absent_evidence_are_unknown(client):
    _, headers = seed(client)
    seed(client, "old", old=True)
    row = client.get("/api/activity", headers=headers).json()["items"][0]
    assert row["durationMs"] is None
    assert row["traceSummary"] is None
    assert row["ledger"]["totalTokens"] is None
    assert row["ledger"]["costMicroUsd"] is None
    assert client.get("/api/activity", headers={"X-Dev-User": "old"}).json()["items"] == []


@pytest.mark.parametrize("surface", ["voice", "workflow"])
def test_voice_and_workflow_receipts_are_listed_and_detailed_owner_only(client, surface):
    session, headers = seed(client, surface=surface)
    _, bob = seed(client, "bob", surface=surface)
    client.portal.call(client.app.state.activity.usage.record, UsageRecord(
        id=f"usage-{surface}", userId=session["userId"], sessionId=session["id"],
        model="historical-model", correlationId="corr-alice-0",
        usageKnown=True, promptTokens=7, completionTokens=3, totalTokens=10,
        costKnown=True, estCostMicroUsd=45,
    ))
    listed = client.get("/api/activity", headers=headers).json()["items"]
    assert [(row["id"], row["surface"]) for row in listed] == [("message:m-alice-0", surface)]
    detail = client.get("/api/activity/message:m-alice-0", headers=headers)
    assert detail.status_code == 200
    body = detail.json()
    assert body["surface"] == surface
    assert body["model"] == "historical-model"
    assert body["ledger"] == {
        "source": "usage ledger", "records": 1, "truncated": False, "inputTokens": 7,
        "outputTokens": 3, "totalTokens": 10, "usageComplete": True,
        "costMicroUsd": 45, "currency": "USD",
    }
    assert "private" not in detail.text
    assert "workflowStepReceipts" not in detail.text
    assert "workflowRunId" not in detail.text
    assert client.get("/api/activity/message:m-alice-0", headers=bob).status_code == 404
    assert [row["id"] for row in client.get(
        f"/api/activity?userId={session['userId']}", headers=bob,
    ).json()["items"]] == ["message:m-bob-0"]


def test_message_surface_classifies_voice_and_workflow_receipts():
    now = datetime.now(timezone.utc)

    def surface(**raw):
        return receipt_row({"id": "m", "createdAt": now, **raw}, "message").surface

    assert surface() == "chat"
    assert surface(source="voice") == "voice"
    assert surface(workflowRunId="run") == "workflow"
    assert surface(hasWorkflowSteps=True) == "workflow"
    assert surface(executionReceipt={"runtime": {"workflowConfigSha256": "a" * 64}}) == "workflow"
    assert receipt_row({"id": "d", "createdAt": now}, "library").surface == "library"
    assert receipt_row({"id": "u", "createdAt": now}, "ledger").surface == "usage"


def test_library_metadata_is_private_and_never_exposes_document_content(client):
    session, headers = seed(client)
    library = InMemoryDocumentLibraryRepository()
    client.app.state.activity.library = library
    client.portal.call(library.create_document, UserDocument(
        id="document-1", userId=session["userId"], filename="private document",
        summary="private summary", rawPath="private/blob/path", analysisModel="historic-analyzer",
    ))
    response = client.get("/api/activity/library:document-1", headers=headers)
    assert response.status_code == 200
    assert response.json()["surface"] == "library"
    assert response.json()["model"] == "historic-analyzer"
    assert "private" not in response.text
    assert "filename" not in response.text
    assert client.get(
        "/api/activity/library:document-1", headers={"X-Dev-User": "bob"},
    ).status_code == 404


def test_ledger_values_are_frozen_not_receipt_estimates(client):
    session, headers = seed(client)
    record = UsageRecord(
        id="usage-a", userId=session["userId"], sessionId=session["id"],
        model="historical-model", correlationId="corr-alice-0",
        usageKnown=True, promptTokens=10, completionTokens=2, totalTokens=12,
        costKnown=True, estCostMicroUsd=123,
    )
    client.portal.call(client.app.state.activity.usage.record, record)
    row = client.get("/api/activity/message:m-alice-0", headers=headers).json()
    assert row["ledger"]["source"] == "usage ledger"
    assert row["ledger"]["costMicroUsd"] == 123
    assert row["ledger"]["totalTokens"] == 12
    assert [item["id"] for item in client.get("/api/activity", headers=headers).json()["items"]] == [
        "message:m-alice-0",
    ]
    record.usageKnown = False
    record.costKnown = False
    assert ledger_values([record]).totalTokens is None
    assert ledger_values([record]).costMicroUsd is None


def test_trace_optional_unknown_fields_are_ignored_and_payload_is_not_exposed():
    trace = contract_trace(
        content="secret", serviceTier="future", toolKinds=["mcp", "has space"],
        usage={"inputTokens": None, "cacheWriteTokens": 77},
        cost={"source": "gateway", "status": "priced", "microUsd": 22},
        promptCache={"set": True, "mode": "auto", "ttl": "private text", "content": "secret"},
        gwError="free text error",
    )
    trace["newOptional"] = {"content": "secret"}
    summary = project_trace(trace)
    assert summary is not None
    span = summary.spans[0]
    assert span.usage.inputTokens is None
    assert span.cost is not None and span.cost.microUsd == 22
    assert span.promptCache is not None and span.promptCache.ttl is None
    assert span.toolKinds == ["mcp"]
    assert span.gwError is None
    assert "secret" not in summary.model_dump_json()
    row = receipt_row({
        "id": "m", "createdAt": datetime.now(timezone.utc),
        "traceSummary": trace, "executionReceipt": {},
    }, "message")
    assert row.traceSummary is None  # Messages have only the receipt path.
    assert receipt_row({
        "id": "d", "createdAt": datetime.now(timezone.utc), "traceSummary": trace,
    }, "library").traceSummary == summary


def test_non_conforming_summaries_degrade_and_unknown_stays_null():
    assert project_trace(dict(contract_trace(), schema="ai4ia.traceSummary/v1")) is None
    assert project_trace(dict(contract_trace(), traceId="not-hex")) is None
    assert project_trace(None) is None
    summary = project_trace(contract_trace(
        name="private text must not be surfaced",
        cost={"microUsd": 99, "status": "unpriced", "source": "unknown", "reason": "no_rate"},
    ))
    assert summary is not None
    assert summary.spans[0].name is None
    assert summary.spans[0].cost is not None and summary.spans[0].cost.microUsd is None
    assert summary.spans[0].cost.reason == "no_rate"
    assert summary.spans[0].gateway.xGwRequestId is None


def test_786_receipt_summary_round_trips_through_activity_projection(client, phase_traces):
    model, deployment = _model()

    def upstream(request):
        return httpx.Response(200, headers={
            "apim-request-id": "safe-request-01", "x-gw-model": POISON,
        }, json=_native("chat", model.id))

    async def produce():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            with request_trace("chat.turn", surface="chat"):
                await _gateway(http).complete(
                    deployment=deployment, messages=[{"role": "user", "content": POISON}],
                )
                record_decision("quota", "admitted")
                return with_trace_summary(ExecutionReceipt(
                    status="complete", correlationId="corr-trace",
                    runtime=ReceiptRuntime(modelId="historical-model"),
                ))

    receipt = asyncio.run(produce())
    assert receipt.traceSummary is not None
    produced = receipt.model_dump(mode="json")["traceSummary"]
    validator = Draft202012Validator(_SCHEMA, format_checker=FormatChecker())
    validator.validate(produced)
    headers = {"X-Dev-User": "alice"}
    session = client.post("/api/sessions", json={"title": "t"}, headers=headers).json()
    client.portal.call(client.app.state.session_repo.add_message, session["userId"], Message(
        id="m-traced", sessionId=session["id"], userId=session["userId"],
        role=MessageRole.assistant, content=POISON, executionReceipt=receipt,
    ))
    by_id = client.get("/api/activity/message:m-traced", headers=headers)
    by_trace = client.get(f"/api/activity/{produced['traceId']}", headers=headers)
    assert by_id.status_code == by_trace.status_code == 200
    assert by_id.json() == by_trace.json()
    projected = by_id.json()["traceSummary"]
    validator.validate(projected)
    assert projected == produced
    span = projected["spans"][0]
    assert span["gateway"]["apimRequestId"] == "safe-request-01"
    assert span["gateway"]["xGwModel"] is None
    assert span["usage"]["reasoningTokens"] is None
    assert {"type": "quota", "outcome": "admitted"} in projected["spans"][-1]["decisions"]
    assert POISON not in by_id.text
    assert client.get(
        f"/api/activity/{produced['traceId']}", headers={"X-Dev-User": "bob"},
    ).status_code == 404


def test_disabled_and_unauthenticated_fail_closed():
    with TestClient(create_app(make_settings())) as client:
        assert client.get("/api/activity").status_code == 404
        assert client.get("/api/activity/foreign").status_code == 404
    app = create_app(make_settings(
        auth_provider="entra", allow_dev_auth=False,
        entra_tenant_id="test-tenant", entra_audience="api://test",
    ))
    with TestClient(app) as client:
        assert client.get("/api/activity").status_code == 401
