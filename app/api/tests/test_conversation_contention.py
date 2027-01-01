"""Concurrent access to one enrolled conversation, against the Cosmos fake.

Fake calls normally complete without yielding, so ``asyncio.gather`` would run
each request to completion in turn. ``concurrent`` makes every data-plane call
yield first, as a network round-trip does, so requests really interleave.
``lagging_reads`` models a session-consistent read served by a replica that has
not yet applied another client's write (another API replica's request).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import pytest
from azure.cosmos.exceptions import CosmosAccessConditionFailedError
from fastapi.testclient import TestClient

from ai4ia_api.main import create_app
from ai4ia_api.sessions.deletion_models import (
    ConversationBusyError,
    DeletionIntegrityError,
    DeletionUnavailableError,
)
from ai4ia_api.sessions.models import Message, MessageRole, Session
from ai4ia_api.sessions.repository import SessionNotFoundError
from tests.conftest import make_settings
from tests.cosmos_deletion_fake import CosmosState

UID = "u1"
KEY = (UID, "s0")


def concurrent(state: CosmosState) -> None:
    for container in (state.sessions, state.messages, state.documents):
        container.yield_calls = True


async def conversations(state: CosmosState, count: int = 6):
    repo = state.repo()
    for index in range(count):
        await repo.create_session(Session(id=f"s{index}", userId=UID, title=f"Chat {index}"))
    await repo.add_message(UID, Message(
        id="answer", sessionId="s0", userId=UID, role=MessageRole.assistant, content="hello",
    ))
    # The most recently updated conversation is listed (and guarded) first.
    await repo.touch_session(UID, "s0")
    return repo


def failures(results):
    return [result for result in results if isinstance(result, BaseException)]


async def test_reselecting_a_conversation_while_polls_read_it_does_not_contend():
    state = CosmosState()
    repo = await conversations(state)
    concurrent(state)
    # The web's reselect (messages, sidebar, documents) plus a pending-turn
    # reconciliation poll and the composer's own message read.
    results = await asyncio.gather(
        repo.list_messages(UID, "s0"), repo.list_sessions(UID),
        repo.list_documents(UID, "s0"), repo.list_messages(UID, "s0"),
        repo.list_messages(UID, "s0"), return_exceptions=True,
    )
    assert failures(results) == []
    assert len(results[1]) == 6 and [m.id for m in results[0]] == ["answer"]


@pytest.mark.parametrize("read", ["list_messages", "list_documents", "get_session"])
async def test_reads_served_by_a_lagging_replica_do_not_exhaust_access(read):
    state = CosmosState()
    repo = await conversations(state)
    # Another API replica just wrote the conversation; every point read this
    # request makes during its bounded attempts still observes the prior version.
    state.sessions.lagging_reads[KEY] = 3
    await getattr(repo, read)(UID, "s0")


@pytest.mark.parametrize("pair", [
    ("touch", "sidebar"), ("rename", "sidebar"), ("rename", "messages"), ("sidebar", "rename"),
])
async def test_session_updates_racing_reads_neither_leak_preconditions_nor_exhaust(pair):
    state = CosmosState()
    repo = await conversations(state)
    concurrent(state)
    calls = {
        "touch": lambda: repo.touch_session(UID, "s0"),
        "rename": lambda: repo.patch_session(UID, "s0", {"title": "Renamed"}),
        "sidebar": lambda: repo.list_sessions(UID),
        "messages": lambda: repo.list_messages(UID, "s0"),
    }
    results = await asyncio.gather(*(calls[name]() for name in pair), return_exceptions=True)
    assert failures(results) == []
    if "rename" in pair:
        assert (await repo.get_session(UID, "s0")).title == "Renamed"


@pytest.mark.parametrize("lag", [1, 3, 10])
async def test_a_stale_read_after_deletion_never_returns_or_writes_the_conversation(lag):
    state = CosmosState()
    repo = await conversations(state)
    await repo.begin_deletion(UID, "s0")
    tombstone = dict(state.sessions.items[KEY])
    state.sessions.lagging_reads[KEY] = lag
    for read in (repo.list_messages, repo.list_documents, repo.get_session):
        with pytest.raises((SessionNotFoundError, DeletionUnavailableError)):
            await read(UID, "s0")
    assert all(s.id != "s0" for s in await repo.list_sessions(UID))
    assert state.sessions.items[KEY] == tombstone


async def test_a_session_patch_from_a_stale_read_never_writes_into_a_tombstone():
    state = CosmosState()
    repo = await conversations(state)
    await repo.begin_deletion(UID, "s0")
    tombstone = dict(state.sessions.items[KEY])
    state.sessions.lagging_reads[KEY] = 1
    with pytest.raises((SessionNotFoundError, DeletionUnavailableError)):
        await repo._patch_session_item(
            UID, "s0", [{"op": "set", "path": "/updatedAt", "value": "2026-12-31T00:00:00Z"}],
        )
    assert state.sessions.items[KEY] == tombstone


async def test_access_still_refuses_a_generation_it_did_not_read():
    state = CosmosState()
    repo = await conversations(state)
    state.sessions.stale_reads[KEY] = dict(state.sessions.items[KEY]) | {"deletionEpoch": "older"}
    before = dict(state.sessions.items[KEY])
    state.sessions.patch_predicates.clear()
    with pytest.raises(ConversationBusyError) as refused:
        await repo.list_messages(UID, "s0")
    assert refused.value.guard == "access"
    # Every attempt was refused by the server; nothing was written.
    assert state.sessions.items[KEY] == before
    assert len(state.sessions.patch_predicates) == 3
    assert all(p.endswith("c.deletionEpoch = 'older'") for p in state.sessions.patch_predicates)


def body_of(raw: dict) -> dict:
    return {key: value for key, value in raw.items() if not key.startswith("_")}


TRANSITIONS = {
    # The committed record after this request's first (lagging) observation.
    "same_generation_edit": lambda body: body | {"title": "Edited elsewhere"},
    "new_generation": lambda body: body | {"deletionEpoch": "newer-generation"},
    "legacy_downgrade": lambda body: {
        key: value for key, value in body.items()
        if key not in {"kind", "deletionProtocol", "deletionEpoch", "ttl"}
    },
    "legacy_downgrade_keeping_epoch": lambda body: {
        key: value for key, value in body.items() if key not in {"kind", "deletionProtocol"}
    },
}


@pytest.mark.parametrize("operation", ["access", "mutation"])
@pytest.mark.parametrize("transition", [*TRANSITIONS, "tombstone"])
async def test_bounded_attempts_never_adopt_another_generation_or_a_downgrade(
    operation, transition,
):
    state = CosmosState()
    repo = await conversations(state)
    if transition == "tombstone":
        await repo.begin_deletion(UID, "s0")
    else:
        state.sessions._put(TRANSITIONS[transition](body_of(state.sessions.items[KEY])))
    committed = dict(state.sessions.items[KEY])
    # This request's first read still observes the active v1 generation.
    state.sessions.lagging_reads[KEY] = 1
    stamp = "2026-12-31T00:00:00Z"
    run = (
        (lambda: repo.get_session(UID, "s0")) if operation == "access" else
        (lambda: repo._patch_session_item(
            UID, "s0", [{"op": "set", "path": "/updatedAt", "value": stamp}],
        ))
    )
    if transition == "same_generation_edit":
        # An unrelated edit of the same generation is not a conflict.
        await run()
        current = state.sessions.items[KEY]
        assert current["title"] == "Edited elsewhere"
        assert (current["updatedAt"] == stamp) == (operation == "mutation")
        return
    expected = SessionNotFoundError if transition == "tombstone" else DeletionIntegrityError
    with pytest.raises(expected):
        await run()
    assert state.sessions.items[KEY] == committed


async def test_an_explicit_caller_etag_still_refuses_a_same_generation_edit():
    state = CosmosState()
    repo = await conversations(state)
    observed = state.sessions.items[KEY]["_etag"]
    await repo.touch_session(UID, "s0")
    committed = dict(state.sessions.items[KEY])
    state.sessions.patch_predicates.clear()
    # The caller owns this compare-and-swap (and its retry loop); it is never
    # relaxed into a generation predicate.
    with pytest.raises(CosmosAccessConditionFailedError):
        await repo._patch_session_item(
            UID, "s0", [{"op": "set", "path": "/title", "value": "Lost update"}], etag=observed,
        )
    assert state.sessions.patch_predicates == []
    assert state.sessions.items[KEY] == committed


def api_with(state: CosmosState):
    for container in (state.sessions, state.messages, state.documents):
        container.now = datetime.now(timezone.utc)
    return create_app(make_settings(session_deletion_enabled=True))


def recorded_events(monkeypatch):
    events = []
    monkeypatch.setattr(
        "ai4ia_api.main.emit_custom_event", lambda name, attrs: events.append((name, attrs))
    )
    return events


def test_exhausted_access_is_a_retryable_busy_refusal_with_only_fixed_telemetry(monkeypatch):
    state = CosmosState()
    events = recorded_events(monkeypatch)
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append
    app = api_with(state)
    with TestClient(app) as client:
        app.state.session_repo = state.repo()
        sid = client.post("/api/sessions", json={"title": "Private title"}).json()["id"]

        async def refuse(*_args, **_kwargs):
            raise CosmosAccessConditionFailedError(message="precondition")

        monkeypatch.setattr(state.sessions, "patch_item", refuse)
        logging.getLogger("ai4ia_api.main").addHandler(handler)
        try:
            response = client.get(f"/api/sessions/{sid}/messages")
        finally:
            logging.getLogger("ai4ia_api.main").removeHandler(handler)
    assert response.status_code == 503
    assert response.json()["code"] == "conversation_busy"
    assert response.headers["retry-after"] == "1"
    assert events == [("conversation_store_refusal", {
        "category": "busy", "reason": "access",
        "route": "/api/sessions/{session_id}/messages", "method": "GET",
    })]
    logged = " ".join(record.getMessage() for record in records)
    assert "category=busy reason=access" in logged
    assert sid not in logged and "Private title" not in logged


def test_integrity_refusal_has_its_own_code_and_a_source_constant_reason(monkeypatch):
    state = CosmosState()
    events = recorded_events(monkeypatch)
    app = api_with(state)
    with TestClient(app) as client:
        app.state.session_repo = state.repo()
        sid = client.post("/api/sessions", json={"title": "t"}).json()["id"]
        # A message row that is not owned by this conversation's owner.
        state.messages._put({"id": "foreign", "sessionId": sid, "userId": "someone-else",
                             "role": "user", "content": "x"})
        response = client.get(f"/api/sessions/{sid}/messages")
    assert response.status_code == 503
    assert response.json()["code"] == "conversation_integrity"
    assert "retry-after" not in response.headers
    assert [attrs["category"] for _, attrs in events] == ["integrity"]
    assert events[0][1]["reason"] == "Message ownership mismatch"
