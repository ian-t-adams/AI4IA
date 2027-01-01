"""Composer HTTP contracts, using local stores and recording fakes only."""
from __future__ import annotations

import asyncio
import copy
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from ai4ia_api.gateway.client import ModelGatewayError
from ai4ia_api.main import create_app
from ai4ia_api.memory.in_memory import InMemoryVectorStore
from ai4ia_api.memory.service import MemoryService
from ai4ia_api.request_constraints import automatic_memory_allowed, tools_allowed
from ai4ia_api.sessions.deletion_models import DeletionIntegrityError, FENCE_ID
from ai4ia_api.sessions.models import Message, MessageRole
from ai4ia_api.usage.pricing import PricingBook
from tests.conftest import make_settings
from tests.cosmos_deletion_fake import CosmosState
from tests.test_admin_pending_models import PENDING, _as, app_client as app_client
from tests.test_chat_memory_api import KeywordEmbedder
from tests.test_gateway_tracing import phase_traces as phase_traces
from tests.test_genai_telemetry import _gateway, capture as capture
from tests.test_image_api import ADMIN, FakeImageGateway
from tests.test_policy_execution_profiles import EVALUATOR, MONITOR, profiles as profiles

COMPARE = "/api/chat/compare"
IMAGE = "/api/images/session-generations"


class RecordingGateway(FakeImageGateway):
    def __init__(self):
        super().__init__()
        self.text = []
        self.constraints = []

    async def complete(self, **kwargs):
        self.text.append(copy.deepcopy(kwargs))
        self.constraints.append((tools_allowed(), automatic_memory_allowed()))
        return {"choices": [{"message": {"content": f"answer {len(self.text)}"}}]}


@pytest.fixture
def client():
    with TestClient(create_app(make_settings(image_generation_enabled=True, admin_subjects="alice"))) as c:
        c.app.state.gateway = RecordingGateway()
        yield c


def _session(client, **overrides):
    created = client.post("/api/sessions", json={"model": "gpt-5.2", **overrides})
    assert created.status_code == 201, created.text
    return created.json()


def _candidate(model_id, models, options):
    target = next(m for m in models if m["id"] == model_id)["options"][0]
    quote = next(m for m in options if m["id"] == model_id)
    return {
        "model": model_id, "region": target["region"], "dataZone": target["dataZone"],
        "reviewed": {
            "deploymentName": target["deploymentName"], "modelVersion": target.get("modelVersion"),
            "residency": target["residency"], **{k: v for k, v in quote.items() if k.startswith("price")},
        },
    }


def _compare(client, sid, **overrides):
    models = client.get("/api/models").json()["models"]
    options = client.get(f"{COMPARE}/options").json()["models"]
    return {
        "sessionId": sid, "intentId": str(uuid4()), "content": "frozen request",
        "checkpointMessageId": None,
        "reviewedSystemPrompt": client.get(f"/api/sessions/{sid}").json()["systemPrompt"],
        "candidates": [_candidate(mid, models, options) for mid in ("gpt-5.2", "gpt-5.4")],
        **overrides,
    }


def _image(sid):
    return {
        "sessionId": sid, "intentId": str(uuid4()), "prompt": "a watercolor",
        "model": "gpt-image-2", "size": "1024x1024", "quality": "auto",
    }


def _select(client, body, candidate):
    return client.post(
        f"{COMPARE}/{body['intentId']}/select",
        json={"sessionId": body["sessionId"], "candidate": candidate},
    )


def _transcript(client, sid, *, legacy=False):
    suffix = "" if legacy else "?includeComparisons=true"
    r = client.get(f"/api/sessions/{sid}/messages{suffix}")
    assert r.status_code == 200, r.text
    return r.json()


def _chat(client, sid, text, *, stream=False):
    result = client.post("/api/chat", json={
        "sessionId": sid, "content": text, "stream": stream,
        "allowTools": text.startswith("/"), "allowAutomaticMemory": False,
    })
    assert result.status_code == 200, result.text
    return result


def _ledger(client, session):
    rows = client.app.state.usage._repo._by_user[session["userId"]]
    return [r for r in rows if r.sessionId == session["id"]]


@pytest.mark.parametrize("store", ["memory", "cosmos", "fenced"])
def test_image_one_intent_no_chat_and_no_preference_fallback(client, store):
    state = client.app.state
    if store != "memory":
        state.session_repo = CosmosState().repo(enabled=store == "fenced")
    session = _session(client, imagePreferences={"models": ["FLUX.2-flex"]})
    sid = session["id"]
    body = _image(sid)
    assert client.get("/api/images/options").json()["directGeneration"]
    for changes in ({"model": ""}, {"model": "gpt-5.2"}, {"size": "tiny"},
                    {"quality": "bad"}, {"n": 2}, {"prompt": "   "}, {"intentId": "x"}):
        assert client.post(IMAGE, json=body | changes).status_code == 422
    assert client.post(IMAGE, json={k: v for k, v in body.items() if k != "model"}).status_code == 422
    assert client.post(IMAGE, json=body, headers={"X-Dev-User": "other"}).status_code == 404
    assert not state.gateway.calls and not _transcript(client, sid)
    response = client.post(IMAGE, json=body)
    assert response.status_code == 200, response.text
    assert client.post(IMAGE, json=body).json() == response.json()
    assert client.post(IMAGE, json=body | {"prompt": "other"}).json()["code"] == "intent_mismatch"
    user, answer = response.json()["messages"]
    assert _transcript(client, sid, legacy=True) == [user, answer]
    assert user["intentId"] == answer["intentId"] == body["intentId"]
    assert user["content"] == body["prompt"]
    assert client.get(f"/api/sessions/{sid}").json()["title"] == body["prompt"]
    assert not state.gateway.text
    call, = state.gateway.calls
    assert call["model_id"] == body["model"] and call["n"] == 1
    attachment, = answer["attachments"]
    assert attachment["model"] == body["model"] and attachment["estimatedCostUsd"] is None
    assert client.get(f"/api/images/artifacts/{attachment['id']}").content.startswith(b"\x89PNG")
    receipt = answer["executionReceipt"]
    assert receipt["timing"]["gatewayCalls"] == 1
    assert not receipt["toolCalls"]
    row, = _ledger(client, session)
    assert row.correlationId == receipt["correlationId"] and row.billableUnits == 1
    assert not row.costKnown


@pytest.mark.parametrize("path", [COMPARE, IMAGE])
def test_racing_duplicate_while_claimed_cannot_dispatch_twice(client, path):
    sid = _session(client)["id"]
    body = _compare(client, sid) if path == COMPARE else _image(sid)
    state = client.app.state
    entered, release = Event(), Event()
    attr = "complete" if path == COMPARE else "generate_image"
    real = getattr(state.gateway, attr)

    async def wait(**kwargs):
        entered.set()
        assert await asyncio.to_thread(release.wait, 10)
        return await real(**kwargs)

    setattr(state.gateway, attr, wait)
    with ThreadPoolExecutor(max_workers=1) as worker:
        first = worker.submit(client.post, path, json=body)
        try:
            assert entered.wait(10)
            duplicate = client.post(path, json=body)
            assert duplicate.status_code == 409 and duplicate.json()["code"] == "intent_in_progress"
        finally:
            release.set()
        result = first.result()
    assert result.status_code == 200 and client.post(path, json=body).json() == result.json()
    assert (len(state.gateway.text), len(state.gateway.calls)) == (
        (2, 0) if path == COMPARE else (0, 1)
    )


def test_provider_completed_failure_metered_once_and_unknown_never_replayed(client):
    session = _session(client)
    body = _image(session["id"])
    state = client.app.state
    state.gateway.empty = True
    assert client.post(IMAGE, json=body).status_code == 502
    state.gateway.empty = False
    duplicate = client.post(IMAGE, json=body)
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "intent_outcome_unknown"
    row, = _ledger(client, session)
    assert row.status == "error" and row.providerCompleted and len(state.gateway.calls) == 1
    assert client.post(IMAGE, json=_image(session["id"])).status_code == 200
    assert len(state.gateway.calls) == 2


def test_image_provider_invalid_response_and_partial_usage_keep_unknown_token_counts(client):
    session = _session(client)
    gateway = client.app.state.gateway
    body = _image(session["id"])
    gateway.error = ModelGatewayError(502, "provider detail", provider_responded=True)
    response = client.post(IMAGE, json=body)
    assert response.status_code == 502 and "provider detail" not in response.text
    gateway.error = None
    assert client.post(IMAGE, json=body).json()["code"] == "intent_outcome_unknown"
    assert len(gateway.calls) == 1
    gateway.usage = {"total_tokens": 100}
    answer = client.post(IMAGE, json=_image(session["id"])).json()["messages"][1]
    assert answer["executionReceipt"]["usage"]["promptTokens"] is None
    success, = _ledger(client, session)
    assert success.status == "complete" and success.providerCompleted
    assert success.billableUnits == 1 and not success.usageKnown


def test_pilot_guards_even_if_the_middleware_is_not_installed(client):
    state = client.app.state
    body = _compare(client, _session(client)["id"])
    options = client.get(f"{COMPARE}/options").json()
    assert options["enabled"] and options["maxCandidates"] == 2
    assert "model-router" not in {m["id"] for m in options["models"]}
    assert client.post(COMPARE, json=body).status_code == 200
    state.settings.chat_pilot_isolation_enabled = True
    assert client.get(f"{COMPARE}/options").json() == {"enabled": False, "maxCandidates": 2, "models": []}
    assert not client.get("/api/images/options").json()["directGeneration"]
    assert client.post(IMAGE, json=_image(body["sessionId"])).status_code == 503
    assert client.post(COMPARE, json=body).status_code == 503
    assert len(state.gateway.text) == 2 and not state.gateway.calls


def test_both_candidates_validated_against_review_before_any_spend(client):
    state = client.app.state
    sid = _session(client, systemPrompt="reviewed instructions")["id"]
    body = _compare(client, sid)
    a, b = body["candidates"]
    review = b["reviewed"]
    b.update(params={"max_tokens": 1024})
    missing_prompt = {k: v for k, v in body.items() if k != "reviewedSystemPrompt"}
    assert client.post(COMPARE, json=missing_prompt).status_code == 422
    for changes in (
        {"model": "model-router"}, {"model": a["model"]}, {"model": "gpt-image-2"},
        {"region": "unavailable"}, {"dataZone": "unavailable"}, {"reviewed": None},
        {"params": {"tools": []}}, {"params": {"max_tokens": 10**8}},
    ):
        assert client.post(COMPARE, json=body | {"candidates": [a, b | changes]}).status_code == 422
    for changes in ({"deploymentName": "changed"}, {"residency": "changed"},
                    {"priceVersion": "old"}, {"modelVersion": None}):
        changed = body | {"candidates": [a, b | {"reviewed": review | changes}]}
        assert client.post(COMPARE, json=changed).json()["code"] == "conversation_changed"
    for changes in ({"checkpointMessageId": "stale"}, {"reviewedSystemPrompt": None}):
        assert client.post(COMPARE, json=body | changes).json()["code"] == "conversation_changed"
    entry = state.catalog.get("gpt-5.4")
    window = entry.contextWindow
    entry.contextWindow = 1024
    assert client.post(COMPARE, json=body).status_code == 422
    entry.contextWindow = window
    assert not state.gateway.text and not _transcript(client, sid)
    assert client.post(COMPARE, json=body).status_code == 200
    assert state.gateway.text[1]["params"]["max_tokens"] == 1024


def test_reviewed_placement_disambiguates_same_region_and_zone_before_spend(client):
    body = _compare(client, _session(client)["id"])
    first, second = body["candidates"]
    options = next(
        m["options"] for m in client.get("/api/models").json()["models"] if m["id"] == second["model"]
    )
    sibling = next(
        option for option in options
        if option["region"] == second["region"] and option["dataZone"] == second["dataZone"]
        and option["deploymentName"] != second["reviewed"]["deploymentName"]
    )
    reviewed = second["reviewed"]
    reviewed["deploymentName"] = "no-longer-issued"
    assert client.post(COMPARE, json=body).json()["code"] == "conversation_changed"
    assert not client.app.state.gateway.text
    reviewed.update({key: sibling[key] for key in ("deploymentName", "modelVersion", "residency")})
    response = client.post(COMPARE, json=body)
    assert response.status_code == 200, response.text
    assert [call["deployment"] for call in client.app.state.gateway.text] == [
        first["reviewed"]["deploymentName"], sibling["deploymentName"],
    ]
    runtime = response.json()["messages"][2]["executionReceipt"]["runtime"]
    assert runtime["deployment"] == sibling["deploymentName"] and runtime["residency"] == sibling["residency"]


@pytest.mark.parametrize("store", ["memory", "cosmos", "fenced"])
def test_selection_idempotence_and_legacy_context_through_chat_and_summary(client, store):
    state = client.app.state
    if store != "memory":
        state.session_repo = CosmosState().repo(enabled=store == "fenced")
    sid = _session(client, systemPrompt="same instructions", title="My title")["id"]
    _chat(client, sid, "first")
    original = _transcript(client, sid)
    body = _compare(client, sid, checkpointMessageId=original[-1]["id"])
    response = client.post(COMPARE, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["comparisonId"] == body["intentId"]
    assert client.post(COMPARE, json=body).json() == response.json()
    rows = response.json()["messages"]
    assert [row["comparison"]["candidate"] for row in rows] == [None, "A", "B"]
    assert all(row["fromCommand"] for row in rows)
    assert _transcript(client, sid, legacy=True) == original
    assert _transcript(client, sid) == original + rows
    _, a, b = state.gateway.text
    assert a["messages"] == b["messages"]
    assert [m["content"] for m in a["messages"]] == [
        "same instructions", "first", "answer 1", "frozen request",
    ]
    assert client.get(f"/api/sessions/{sid}").json()["title"] == "My title"
    selected = _select(client, body, "B")
    assert selected.status_code == 200, selected.text
    assert _select(client, body, "B").json() == selected.json()
    assert _select(client, body, "A").json()["code"] == "already_selected"
    selected_rows = selected.json()["messages"]
    assert [row["fromCommand"] for row in selected_rows] == [False, True, False]
    assert [row["comparison"]["selected"] for row in selected_rows] == [None, False, True]
    assert _transcript(client, sid, legacy=True) == original + [selected_rows[0], selected_rows[2]]
    assert client.post(COMPARE, json=body).json()["messages"] == selected_rows
    stale = _compare(client, sid, checkpointMessageId=rows[1]["id"])
    assert client.post(COMPARE, json=stale).status_code == 409
    unselected = _compare(client, sid, checkpointMessageId=rows[2]["id"], content="unselected prompt")
    assert client.post(COMPARE, json=unselected).status_code == 200
    _chat(client, sid, "next")
    assert [m["content"] for m in state.gateway.text[-1]["messages"]] == [
        "same instructions", "first", "answer 1", "frozen request", "answer 3", "next",
    ]
    assert _select(client, unselected, "A").json()["code"] == "conversation_changed"
    _chat(client, sid, "/summarize")
    folded = json.dumps(state.gateway.text[-1]["messages"])
    assert "frozen request" in folded and "answer 3" in folded
    for excluded in ("answer 2", "unselected prompt", "answer 4", "answer 5"):
        assert excluded not in folded


def test_request_denials_and_memory_io_are_isolated_to_compare(client):
    state = client.app.state
    memory = MemoryService(
        store=InMemoryVectorStore(), embedder=KeywordEmbedder(),
        min_score=0.5, top_k=5, min_chars_to_store=8,
    )
    state.memory = memory
    memory.recall = AsyncMock(wraps=memory.recall)
    memory.remember = AsyncMock(wraps=memory.remember)
    sid = _session(client)["id"]
    assert client.post(COMPARE, json=_compare(client, sid)).status_code == 200
    assert not memory.recall.called and not memory.remember.called
    assert state.gateway.constraints == [(False, False), (False, False)]
    response = client.post("/api/chat", json={
        "sessionId": sid, "stream": False, "content": "My favorite color is orange",
    })
    assert response.status_code == 200, response.text
    assert memory.recall.called and memory.remember.called
    assert state.gateway.constraints[-1] == (True, True)
    assert [m["content"] for m in state.gateway.text[-1]["messages"]] == ["My favorite color is orange"]


@pytest.mark.parametrize("failure", [ModelGatewayError(502, "private"), asyncio.CancelledError()])
def test_one_failure_preserves_the_other_answer_and_unknown_usage(client, failure):
    session = _session(client)
    body = _compare(client, session["id"])
    state = client.app.state
    state.gateway.complete = AsyncMock(side_effect=[
        failure, {"choices": [{"message": {"content": "usable answer"}}]},
    ])
    response = client.post(COMPARE, json=body)
    assert response.status_code == 200 and "private" not in response.text
    _, a, b = response.json()["messages"]
    assert [a["status"], b["status"]] == ["error", "complete"]
    assert _select(client, body, "A").json()["code"] == "candidate_unavailable"
    assert _select(client, body, "B").status_code == 200
    for row in (a, b):
        receipt = row["executionReceipt"]
        assert receipt["usage"]["totalTokens"] is None
        assert receipt["timing"]["persistenceMs"] is None
        assert receipt["timing"]["gatewayCalls"] == 1
        assert "memory" in receipt["droppedContextBlocks"]
    assert len(_ledger(client, session)) == 2
    assert state.gateway.complete.await_count == 2


def test_actual_adapter_distinct_receipts_ledger_and_gateway_attempts(phase_traces):
    sent = []

    async def upstream(request):
        index = len(sent)
        sent.append(json.loads(request.content))
        if index == 0:
            app.state.usage._pricing = PricingBook({}, currency="USD", version="changed")
            await asyncio.sleep(0.015)
        return httpx.Response(200, headers={"x-gw-attempts": str(index + 1)}, json={
            "model": ("gpt-5.2", "gpt-5.4")[index],
            "choices": [{"message": {"role": "assistant", "content": f"answer {index}"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": index + 1, "total_tokens": 11 + index},
        })

    app = create_app(make_settings(
        gateway_tracing_enabled=True, applicationinsights_connection_string="InstrumentationKey=synthetic",
    ))
    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        app.state.gateway = _gateway(http)
        session = _session(client)
        body = _compare(client, session["id"])
        limits = (8, 1024)
        for candidate, limit in zip(body["candidates"], limits, strict=True):
            candidate["params"] = {"max_tokens": limit}
        response = client.post(COMPARE, json=body)
        client.portal.call(http.aclose)
        assert response.status_code == 200, response.text
        _, a, b = response.json()["messages"]
        assert [a["content"], b["content"]] == ["answer 0", "answer 1"]
        assert len(sent) == 2 and sent[0]["messages"] == sent[1]["messages"]
        assert all("tools" not in req and not req.get("stream") for req in sent)
        ledger = {r.correlationId: r for r in _ledger(client, session)}
        assert len(ledger) == 2
        for i, message in enumerate([a, b]):
            receipt = message["executionReceipt"]
            assert receipt["runtime"]["requestedModelVersion"] == body["candidates"][i]["reviewed"]["modelVersion"]
            call, = receipt["runtime"]["modelCalls"]
            row = ledger[receipt["correlationId"]]
            assert call["httpAttempts"] == 1 and receipt["timing"]["gatewayCalls"] == 1
            assert call["parameters"]["outputTokenField"] == "max_completion_tokens"
            assert call["parameters"]["maxOutputTokens"] == sent[i]["max_completion_tokens"] == limits[i]
            assert call["responseModel"]["modelId"] == row.model
            assert receipt["usage"]["totalTokens"] == row.totalTokens == 11 + i
            assert row.costKnown and row.priceVersion != "changed"
            assert receipt["usage"]["cost"]["estCostMicroUsd"] == row.estCostMicroUsd
            spans = receipt["traceSummary"]["spans"]
            model, = [s for s in spans if s["kind"] == "model"]
            assert model["gateway"]["xGwAttempts"] == i + 1


def test_cosmos_selection_cannot_race_a_new_turn(client):
    cosmos = CosmosState()
    repo = cosmos.repo()
    client.app.state.session_repo = repo
    session = _session(client)
    body = _compare(client, session["id"])
    assert client.post(COMPARE, json=body).status_code == 200

    async def new_turn(operations, partition):
        cosmos.messages.before_batch = None
        await repo.add_message(session["userId"], Message(
            userId=session["userId"], sessionId=session["id"], role=MessageRole.user, content="new",
        ))

    cosmos.messages.before_batch = new_turn
    assert _select(client, body, "A").json()["code"] == "conversation_changed"
    assert [m["content"] for m in _transcript(client, session["id"], legacy=True)] == ["new"]


def test_only_ordinary_profiles_may_compare_eligible_models(profiles):
    client, model, headers, calls = profiles
    ordinary = headers(str(uuid4()))
    options = client.get(f"{COMPARE}/options", headers=ordinary).json()["models"]
    models = client.get("/api/models", headers=ordinary).json()["models"]
    assert len(options) >= 2
    allowed = {m["id"] for m in models}
    assert all(option["id"] in allowed for option in options)
    candidates = [_candidate(m["id"], models, options) for m in options[:2]]
    for auth in (headers(MONITOR), headers(EVALUATOR), ordinary):
        session = client.post("/api/sessions", json={"model": model}, headers=auth).json()
        body = {
            "sessionId": session["id"], "intentId": str(uuid4()), "content": "compare",
            "checkpointMessageId": None, "reviewedSystemPrompt": None, "candidates": candidates,
        }
        discovery = client.get(f"{COMPARE}/options", headers=auth).json()
        result = client.post(COMPARE, json=body, headers=auth)
        if auth is ordinary:
            assert discovery["enabled"] and result.status_code == 200, result.text
            assert len(calls) == 2
        else:
            assert not discovery["enabled"] and not discovery["models"]
            assert result.status_code == 503 and not calls


@pytest.mark.parametrize("fenced", [False, True])
def test_clear_during_completion_cannot_restore_messages_or_release_claim(client, fenced):
    cosmos = CosmosState()
    repo = cosmos.repo(enabled=fenced)
    client.app.state.session_repo = repo
    session = _session(client)
    body = _compare(client, session["id"])
    original = repo.finish_composer_intent

    async def clear(operations, partition):
        cosmos.messages.before_batch = None
        await repo.clear_messages(session["userId"], session["id"])

    async def interrupted(intent, prompt, results):
        if results:
            cosmos.messages.before_batch = clear
        await original(intent, prompt, results)

    repo.finish_composer_intent = interrupted
    assert client.post(COMPARE, json=body).json()["code"] == "conversation_changed"
    assert not _transcript(client, session["id"])
    assert client.post(COMPARE, json=body).json()["code"] == "intent_outcome_unknown"
    assert len(client.app.state.gateway.text) == len(_ledger(client, session)) == 2


async def _apps_comparison(browser, headers, apis):
    options = (await browser.get(f"{COMPARE}/options", headers=headers)).json()["models"]
    models = (await browser.get("/api/models", headers=headers)).json()["models"]
    available = [m for m in models if m["id"] in PENDING]
    candidates = []
    for api in apis:
        model = next(m for m in available if m["api"] == api)
        available.remove(model)
        candidates.append(_candidate(model["id"], models, options))
    session = (await browser.post("/api/sessions", headers=headers, json={})).json()
    return {
        "sessionId": session["id"], "intentId": str(uuid4()), "content": "reviewed",
        "checkpointMessageId": None, "reviewedSystemPrompt": None,
        "candidates": candidates,
    }


@pytest.mark.parametrize("limits", [(256, 1024), (16, 32768)])
async def test_compare_preserves_each_reviewed_responses_limit_on_wire_and_receipt(app_client, limits):
    browser, calls = app_client
    headers = _as("admin")
    body = await _apps_comparison(browser, headers, ("responses", "responses"))
    for candidate, limit in zip(body["candidates"], limits, strict=True):
        candidate["params"] = {"max_tokens": limit}
    response = await browser.post(COMPARE, json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert (await browser.post(COMPARE, json=body, headers=headers)).json() == response.json()
    assert len(calls) == 2 and all(r.url.path.endswith("/responses") for r in calls)
    sent = {wire["model"]: wire for wire in (json.loads(r.content) for r in calls)}
    for candidate, limit, row in zip(body["candidates"], limits, response.json()["messages"][1:], strict=True):
        name = candidate["model"]
        assert sent[name]["store"] is False
        assert row["status"] == "complete"
        call, = row["executionReceipt"]["runtime"]["modelCalls"]
        assert call["modelId"] == name and call["httpAttempts"] == 1
        assert call["parameters"]["outputTokenField"] == "max_output_tokens"
        assert call["parameters"]["maxOutputTokens"] == sent[name]["max_output_tokens"] == limit


async def test_compare_rejects_an_unsupported_limit_before_either_dispatch(app_client):
    browser, calls = app_client
    headers = _as("admin")
    body = await _apps_comparison(browser, headers, ("anthropic", "responses"))
    a, b = body["candidates"]
    for first, second in ((0, 256), (1025, 256), (True, 256), (8, 15), (8, 128001),
                          (8, "256"), (8, 25.5), (8, None)):
        a["params"], b["params"] = {"max_tokens": first}, {"max_tokens": second}
        response = await browser.post(COMPARE, headers=headers, json=body)
        assert response.status_code == 422, (first, second)
        assert not calls
    # Neither the intent nor a candidate may have been consumed on rejection.
    a["params"], b["params"] = {"max_tokens": 8}, {"max_tokens": 256}
    response = await browser.post(COMPARE, headers=headers, json=body)
    assert response.status_code == 200 and len(calls) == 2
    sent = {wire["model"]: wire for wire in (json.loads(r.content) for r in calls)}
    for row, candidate, field in zip(
        response.json()["messages"][1:], (a, b), ("max_tokens", "max_output_tokens"), strict=True,
    ):
        call, = row["executionReceipt"]["runtime"]["modelCalls"]
        wire = sent[candidate["model"]]
        assert call["parameters"]["outputTokenField"] == field
        assert call["parameters"]["maxOutputTokens"] == wire[field] == candidate["params"]["max_tokens"]


async def test_apps_post_uses_only_verified_admin_placements_and_never_replays(app_client):
    browser, calls = app_client
    options = (await browser.get(f"{COMPARE}/options", headers=_as("admin"))).json()["models"]
    assert set(PENDING) <= {m["id"] for m in options}
    minima = {m["id"]: m["minOutputTokens"] for m in options}
    for mid, (_, placement) in PENDING.items():
        assert minima[mid] == (16 if placement is None else 1)
    member = (await browser.get(f"{COMPARE}/options", headers=_as("member"))).json()["models"]
    assert not set(PENDING) & {m["id"] for m in member}
    models = (await browser.get("/api/models", headers=_as("admin"))).json()["models"]
    session = (await browser.post("/api/sessions", headers=_as("admin"), json={})).json()
    body = {
        "sessionId": session["id"], "intentId": str(uuid4()), "content": "reviewed",
        "checkpointMessageId": None, "reviewedSystemPrompt": None,
        "candidates": [_candidate(mid, models, options) for mid in ("gpt-6-3-astra", "claude-sonnet-5-5")],
    }
    assert (await browser.post(COMPARE, json=body, headers=_as("member"))).status_code == 404
    assert (await browser.post(COMPARE, json=body, headers=_as("demoted"))).status_code == 422
    assert calls == []
    response = await browser.post(COMPARE, json=body, headers=_as("admin"))
    assert response.status_code == 200, response.text
    assert (await browser.post(COMPARE, json=body, headers=_as("admin"))).json() == response.json()
    _, a, b = response.json()["messages"]
    assert a["status"] == b["status"] == "complete"
    assert len(calls) == 2
    responses, = [r for r in calls if r.url.path.endswith("/responses")]
    messages, = [r for r in calls if r.url.path.endswith("/messages")]
    assert json.loads(responses.content)["store"] is False
    assert messages.headers.get_list("x-claude-placement") == ["global"]
    for request in calls:
        payload = json.loads(request.content)
        assert payload["model"] in PENDING and not payload.get("stream") and "tools" not in payload


@pytest.mark.parametrize("error", [asyncio.CancelledError(), RuntimeError("unavailable")])
def test_recording_failure_does_not_sink_sibling_or_trigger_replay(client, error):
    session = _session(client)
    state = client.app.state
    body = _compare(client, session["id"])
    real = state.usage._repo.record_once

    async def record(row):
        if row.model == body["candidates"][0]["model"]:
            raise error
        return await real(row)

    state.usage._repo.record_once = record
    response = client.post(COMPARE, json=body)
    assert response.status_code == 200, response.text
    _, a, b = response.json()["messages"]
    assert "usage_recording_unknown" in a["executionReceipt"]["notes"]
    assert b["status"] == "complete" and b["content"] == "answer 2"
    assert client.post(COMPARE, json=body).json() == response.json()
    assert len(state.gateway.text) == 2 and len(_ledger(client, session)) == 1


def test_disabled_owner_or_missing_store_prevents_spend(client):
    state = client.app.state
    session = _session(client)
    image = _image(session["id"])
    comparison = _compare(client, session["id"])
    artifacts, state.image_artifacts = state.image_artifacts, None
    assert not client.get("/api/images/options").json()["directGeneration"]
    assert client.post(IMAGE, json=image).status_code == 503
    state.image_artifacts = artifacts
    assert client.get("/api/images/options").json()["directGeneration"]
    path = f"/api/admin/entitlements/{session['userId']}"
    assert client.put(path, json={"disabled": True}, headers=ADMIN).is_success
    assert client.post(IMAGE, json=image).status_code == 403
    assert client.post(COMPARE, json=comparison).status_code == 403
    assert not _transcript(client, session["id"]) and not state.gateway.text and not state.gateway.calls
    assert client.delete(path, headers=ADMIN).is_success
    assert client.post(COMPARE, json=comparison).status_code == 200
    assert client.post(IMAGE, json=image).status_code == 200


@pytest.mark.parametrize("malformed", [True, False])
def test_v1_deletion_validates_and_removes_intent_even_after_clear(client, malformed):
    cosmos = CosmosState()
    repo = cosmos.repo()
    client.app.state.session_repo = repo
    session = _session(client)
    owner, sid = session["userId"], session["id"]
    body = _compare(client, sid)
    assert client.post(COMPARE, json=body).status_code == 200
    client.portal.call(repo.clear_messages, owner, sid)
    assert not _transcript(client, sid)
    assert client.post(COMPARE, json=body).json()["code"] == "intent_outcome_unknown"
    assert len(client.app.state.gateway.text) == 2
    intent, = [row for row in cosmos.messages.items.values() if row.get("kind") == "composer_intent_v1"]
    assert body["content"] not in json.dumps(intent)
    client.portal.call(repo.begin_deletion, owner, sid)
    lease = client.portal.call(repo.claim_deletion, owner, sid)
    client.portal.call(repo.close_deletion_fences, lease)
    assert client.post(COMPARE, json=body).status_code == 404

    async def cleanup():
        return await repo.cleanup_child_page(lease, documents=False)

    if malformed:
        cosmos.messages.items[sid, intent["id"]]["userId"] = "another"
        with pytest.raises(DeletionIntegrityError):
            client.portal.call(cleanup)
        assert (sid, intent["id"]) in cosmos.messages.items
    else:
        assert not client.portal.call(cleanup)
        assert client.portal.call(cleanup)
        assert set(cosmos.messages.items) == {(sid, FENCE_ID)}


@pytest.mark.parametrize("after_commit", [True, False])
def test_lost_ack_before_or_after_completion_never_repeats_generation(client, after_commit):
    cosmos = CosmosState()
    repo = cosmos.repo()
    client.app.state.session_repo = repo
    session = _session(client)
    body = _image(session["id"])
    real_finish = repo.finish_composer_intent

    async def interrupted(intent, prompt, results):
        if not results or after_commit:
            await real_finish(intent, prompt, results)
        if results:
            raise TimeoutError("synthetic acknowledgement failure")

    repo.finish_composer_intent = interrupted
    with pytest.raises(TimeoutError):
        client.post(IMAGE, json=body)
    repo.finish_composer_intent = real_finish
    retry = client.post(IMAGE, json=body)
    if after_commit:
        assert retry.status_code == 200
        assert retry.json()["messages"] == _transcript(client, session["id"])
    else:
        assert retry.status_code == 409 and retry.json()["code"] == "intent_outcome_unknown"
    assert len(client.app.state.gateway.calls) == len(_ledger(client, session)) == 1
