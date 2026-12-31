import asyncio
import copy
from pathlib import Path

import pytest
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosBatchOperationError,
    CosmosResourceNotFoundError,
)

from ai4ia_api.agents.agent_catalog import load_agent_catalog
from ai4ia_api.agents.approvals import (
    PendingToolApproval,
    draft_for_call,
    mint_pending_approval,
)
from ai4ia_api.agents.command_service import execute_command
from ai4ia_api.agents.commands import parse_input
from ai4ia_api.agents.summarization import SummarizationService
from ai4ia_api.agents.tools import ToolRisk, ToolSpec
from ai4ia_api.auth.base import AuthenticatedUser
from ai4ia_api.catalog import load_catalog
from ai4ia_api.sessions.cosmos_repo import CosmosSessionRepository
from ai4ia_api.sessions.memory_repo import InMemorySessionRepository
from ai4ia_api.sessions.models import Message, MessageRole, Session, ToolOverrides
from ai4ia_api.sessions.repository import SessionNotFoundError


async def test_model_and_document_updates_survive_concurrency():
    repo = InMemorySessionRepository()
    session = await repo.create_session(
        Session(userId="u1", model="old", libraryDocumentIds=[])
    )
    await asyncio.gather(
        repo.patch_session("u1", session.id, {"model": "new"}),
        repo.mutate_library_document_ids(
            "u1", session.id, "doc-a", add=True
        ),
    )
    final = await repo.get_session("u1", session.id)
    assert final.model == "new"
    assert final.libraryDocumentIds == ["doc-a"]


async def test_tools_and_document_removal_survive_concurrency():
    repo = InMemorySessionRepository()
    session = await repo.create_session(
        Session(userId="u1", libraryDocumentIds=["doc-a", "doc-b"])
    )
    await asyncio.gather(
        repo.patch_session(
            "u1",
            session.id,
            {"toolOverrides": ToolOverrides(added=["calculator"], removed=[])},
        ),
        repo.mutate_library_document_ids(
            "u1", session.id, "doc-a", add=False
        ),
    )
    final = await repo.get_session("u1", session.id)
    assert final.toolOverrides.added == ["calculator"]
    assert final.libraryDocumentIds == ["doc-b"]


async def test_mapping_tool_patch_normalizes_at_repository_boundary():
    repo = InMemorySessionRepository()
    session = await repo.create_session(Session(userId="u1"))
    saved = await repo.patch_session(
        "u1",
        session.id,
        {
            "toolOverrides": {
                "added": [" calculator ", "calculator"],
                "removed": [],
            }
        },
    )
    assert isinstance(saved.toolOverrides, ToolOverrides)
    assert saved.toolOverrides.added == ["calculator"]

    with pytest.raises(ValueError, match="both added and removed"):
        await repo.patch_session(
            "u1",
            session.id,
            {
                "toolOverrides": {
                    "added": ["calculator"],
                    "removed": ["calculator"],
                }
            },
        )


async def test_manual_title_wins_concurrent_generated_title():
    repo = InMemorySessionRepository()
    session = await repo.create_session(Session(userId="u1"))
    generated, renamed = await asyncio.gather(
        repo.set_generated_title_if_eligible("u1", session.id, "Generated"),
        repo.patch_session("u1", session.id, {"title": "Manual"}),
    )
    final = await repo.get_session("u1", session.id)
    assert generated in (True, False)
    assert renamed.title == "Manual"
    assert final.title == "Manual"
    assert final.titleSource == "manual"


async def test_two_document_associations_and_removals_are_atomic():
    repo = InMemorySessionRepository()
    session = await repo.create_session(
        Session(userId="u1", libraryDocumentIds=[])
    )
    await asyncio.gather(
        repo.mutate_library_document_ids("u1", session.id, "doc-a", add=True),
        repo.mutate_library_document_ids("u1", session.id, "doc-b", add=True),
    )
    assert set(
        (await repo.get_session("u1", session.id)).libraryDocumentIds or []
    ) == {"doc-a", "doc-b"}
    await asyncio.gather(
        repo.mutate_library_document_ids("u1", session.id, "doc-a", add=False),
        repo.mutate_library_document_ids("u1", session.id, "doc-b", add=False),
    )
    assert (await repo.get_session("u1", session.id)).libraryDocumentIds == []


def _workflow_claim_pair(
    session_id: str, fingerprint: str
) -> tuple[Message, Message]:
    return (
        Message(
            id="run-user",
            sessionId=session_id,
            userId="u1",
            role=MessageRole.user,
            content=fingerprint[0],
            workflowRunStatus="accepted",
            workflowRunFingerprint=fingerprint,
        ),
        Message(
            id="run-assistant",
            sessionId=session_id,
            userId="u1",
            role=MessageRole.assistant,
            workflowRunStatus="pending",
            workflowRunFingerprint=fingerprint,
        ),
    )


async def test_memory_workflow_pair_claim_has_one_winner():
    repo = InMemorySessionRepository()
    session = await repo.create_session(Session(userId="u1"))
    first = _workflow_claim_pair(session.id, "a" * 64)
    second = _workflow_claim_pair(session.id, "b" * 64)
    outcomes = await asyncio.gather(
        repo.claim_workflow_run_if_absent("u1", *first),
        repo.claim_workflow_run_if_absent("u1", *second),
    )
    assert sorted(outcomes) == [False, True]
    messages = await repo.list_messages("u1", session.id)
    assert len(messages) == 2
    assert {message.role for message in messages} == {
        MessageRole.user,
        MessageRole.assistant,
    }
    assert len({message.workflowRunFingerprint for message in messages}) == 1


async def test_memory_workflow_status_cas_cannot_replace_terminal():
    repo = InMemorySessionRepository()
    session = await repo.create_session(Session(userId="u1"))
    user_message, pending = _workflow_claim_pair(session.id, "a" * 64)
    assert await repo.claim_workflow_run_if_absent(
        "u1", user_message, pending
    )
    terminal = pending.model_copy(
        update={"workflowRunStatus": "completed", "content": "finished"}
    )
    await repo.upsert_message("u1", terminal)
    stale = pending.model_copy(update={"workflowRunStatus": "accepted"})
    assert not await repo.replace_message_if_workflow_status(
        "u1",
        stale,
        expected_status="pending",
        expected_lease_token=None,
    )
    saved = next(
        message
        for message in await repo.list_messages("u1", session.id)
        if message.role is MessageRole.assistant
    )
    assert saved.workflowRunStatus == "completed"
    assert saved.content == "finished"


class _FakeSessions:
    def __init__(self, session: Session) -> None:
        self.item = {**session.model_dump(mode="json"), "_etag": "e1"}
        self.conflicts = 1
        self.etags: list[str | None] = []

    async def read_item(self, *, item, partition_key):
        return dict(self.item)

    async def patch_item(
        self,
        *,
        item,
        partition_key,
        patch_operations,
        etag=None,
        match_condition=None,
    ):
        self.etags.append(etag)
        if etag is not None and self.conflicts:
            self.conflicts -= 1
            self.item["libraryDocumentIds"] = ["doc-a"]
            self.item["_etag"] = "e2"
            raise CosmosAccessConditionFailedError(message="etag")
        for operation in patch_operations:
            self.item[operation["path"].lstrip("/")] = operation["value"]
        self.item["_etag"] = "e3"
        return dict(self.item)


async def test_cosmos_document_list_cas_retries_and_merges():
    session = Session(userId="u1", libraryDocumentIds=[])
    repo = object.__new__(CosmosSessionRepository)
    fake = _FakeSessions(session)
    repo._sessions = fake
    saved = await repo.mutate_library_document_ids(
        "u1", session.id, "doc-b", add=True
    )
    assert fake.etags == ["e1", "e2"]
    assert saved.libraryDocumentIds == ["doc-a", "doc-b"]


class _WorkflowMessages:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.etag = 0
        self.complete_before_replace = False
        self.fail_batch_operation: int | None = None
        self.create_calls = 0

    async def create_item(self, body):
        operation_index = self.create_calls
        self.create_calls += 1
        if self.fail_batch_operation == operation_index:
            raise RuntimeError("injected batch failure")
        self.etag += 1
        self.items[body["id"]] = {
            **copy.deepcopy(body),
            "_etag": f"m{self.etag}",
        }

    async def execute_item_batch(self, *, batch_operations, partition_key):
        staged = copy.deepcopy(self.items)
        next_etag = self.etag
        for index, batch_operation in enumerate(batch_operations):
            operation, args, options = batch_operation
            if self.fail_batch_operation == index:
                raise RuntimeError("injected batch failure")
            assert operation in {"create", "replace"}
            body = args[0] if operation == "create" else args[1]
            assert body["sessionId"] == partition_key
            if operation == "create" and body["id"] in staged:
                raise CosmosBatchOperationError(
                    error_index=index,
                    headers={},
                    status_code=409,
                    message="exists",
                    operation_responses=[],
                )
            if operation == "replace" and (
                body["id"] not in staged or staged[body["id"]]["_etag"] != options["if_match_etag"]
            ):
                raise CosmosBatchOperationError(
                    error_index=index, headers={}, status_code=412, message="etag", operation_responses=[],
                )
            next_etag += 1
            staged[body["id"]] = {
                **copy.deepcopy(body),
                "_etag": f"m{next_etag}",
            }
        self.items = staged
        self.etag = next_etag

    async def read_item(self, *, item, partition_key):
        if item not in self.items:
            raise CosmosResourceNotFoundError(message="missing")
        return copy.deepcopy(self.items[item])

    async def replace_item(
        self,
        *,
        item,
        body,
        etag=None,
        match_condition=None,
    ):
        current = self.items.get(item)
        if current is None:
            raise CosmosResourceNotFoundError(message="missing")
        if self.complete_before_replace:
            self.complete_before_replace = False
            self.etag += 1
            self.items[item] = {
                **current,
                "workflowRunStatus": "completed",
                "content": "finished",
                "_etag": f"m{self.etag}",
            }
            raise CosmosAccessConditionFailedError(message="etag")
        if current["_etag"] != etag:
            raise CosmosAccessConditionFailedError(message="etag")
        self.etag += 1
        self.items[item] = {**copy.deepcopy(body), "_etag": f"m{self.etag}"}


async def test_cosmos_workflow_pair_claim_and_status_cas():
    session = Session(userId="u1")
    repo = object.__new__(CosmosSessionRepository)
    repo._sessions = _FakeSessions(session)
    repo._messages = _WorkflowMessages()
    user_message, pending = _workflow_claim_pair(session.id, "a" * 64)
    assert await repo.claim_workflow_run_if_absent(
        "u1", user_message, pending
    )
    assert not await repo.claim_workflow_run_if_absent(
        "u1", user_message.model_copy(), pending.model_copy()
    )
    from ai4ia_api.sessions.chat_continuation import CHAT_HEAD_ID

    assert set(repo._messages.items) == {"run-user", "run-assistant", CHAT_HEAD_ID}
    accepted = pending.model_copy(update={"workflowRunStatus": "accepted"})
    assert await repo.replace_message_if_workflow_status(
        "u1",
        accepted,
        expected_status="pending",
        expected_lease_token=None,
    )
    saved = repo._messages.items[pending.id]
    assert saved["workflowRunStatus"] == "accepted"

    pending_again = {**saved, "workflowRunStatus": "pending"}
    repo._messages.etag += 1
    pending_again["_etag"] = f"m{repo._messages.etag}"
    repo._messages.items[pending.id] = pending_again
    repo._messages.complete_before_replace = True
    stale = pending.model_copy(update={"workflowRunStatus": "accepted"})
    assert not await repo.replace_message_if_workflow_status(
        "u1",
        stale,
        expected_status="pending",
        expected_lease_token=None,
    )
    assert repo._messages.items[pending.id]["workflowRunStatus"] == "completed"
    assert repo._messages.items[pending.id]["content"] == "finished"


async def test_cosmos_workflow_batch_failure_cannot_partially_write_claim():
    session = Session(userId="u1")
    repo = object.__new__(CosmosSessionRepository)
    repo._sessions = _FakeSessions(session)
    repo._messages = _WorkflowMessages()
    user_message, pending = _workflow_claim_pair(session.id, "a" * 64)
    repo._messages.fail_batch_operation = 1

    with pytest.raises(RuntimeError, match="injected batch failure"):
        await repo.claim_workflow_run_if_absent("u1", user_message, pending)

    assert repo._messages.items == {}


@pytest.mark.parametrize("existing_id", ["run-user", "run-assistant"])
async def test_cosmos_workflow_batch_conflict_creates_neither_missing_row(
    existing_id: str,
):
    session = Session(userId="u1")
    repo = object.__new__(CosmosSessionRepository)
    repo._sessions = _FakeSessions(session)
    repo._messages = _WorkflowMessages()
    user_message, pending = _workflow_claim_pair(session.id, "a" * 64)
    existing = user_message if existing_id == user_message.id else pending
    repo._messages.items[existing_id] = {
        **existing.model_dump(mode="json"),
        "_etag": "existing",
    }

    assert not await repo.claim_workflow_run_if_absent(
        "u1", user_message, pending
    )
    assert set(repo._messages.items) == {existing_id}


class _SummarySessions:
    def __init__(self, session: Session) -> None:
        self.item = {**session.model_dump(mode="json"), "_etag": "s1"}
        self.conflict_once = False
        self.etags: list[str | None] = []

    async def read_item(self, *, item, partition_key):
        return dict(self.item)

    async def patch_item(
        self,
        *,
        item,
        partition_key,
        patch_operations,
        etag=None,
        match_condition=None,
    ):
        self.etags.append(etag)
        if self.conflict_once:
            self.conflict_once = False
            self.item["model"] = "concurrent-model"
            self.item["_etag"] = "s2"
            raise CosmosAccessConditionFailedError(message="etag")
        for operation in patch_operations:
            self.item[operation["path"].lstrip("/")] = operation["value"]
        self.item["_etag"] = "s3"
        return dict(self.item)


class _TitleRaceSessions(_SummarySessions):
    async def patch_item(
        self,
        *,
        item,
        partition_key,
        patch_operations,
        etag=None,
        match_condition=None,
    ):
        self.etags.append(etag)
        if self.conflict_once:
            self.conflict_once = False
            self.item["title"] = "Manual"
            self.item["titleSource"] = "manual"
            self.item["_etag"] = "manual-etag"
            raise CosmosAccessConditionFailedError(message="etag")
        for operation in patch_operations:
            self.item[operation["path"].lstrip("/")] = operation["value"]
        return dict(self.item)


async def test_cosmos_generated_title_stops_after_manual_race():
    session = Session(userId="u1")
    repo = object.__new__(CosmosSessionRepository)
    fake = _TitleRaceSessions(session)
    fake.conflict_once = True
    repo._sessions = fake

    updated = await repo.set_generated_title_if_eligible(
        "u1", session.id, "Generated"
    )
    assert updated is False
    assert fake.item["title"] == "Manual"
    assert fake.item["titleSource"] == "manual"
    assert fake.etags == ["s1"]


class _SummaryMessages:
    def __init__(self, sessions: _SummarySessions) -> None:
        self.sessions = sessions
        self.items: dict[str, dict] = {}
        self.advance_after_create = False

    async def create_item(self, body):
        self.items[body["id"]] = dict(body)
        if self.advance_after_create:
            self.advance_after_create = False
            self.sessions.item["summaryVersion"] += 1
            self.sessions.item["_etag"] = "s-race"
            self.items.pop(body["id"], None)
        return body

    async def delete_item(self, *, item, partition_key):
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        if item not in self.items:
            raise CosmosResourceNotFoundError(message="already deleted")
        self.items.pop(item)

    async def query_items(self, *, query, parameters=None, partition_key=None):
        version = next(
            parameter["value"]
            for parameter in parameters or []
            if parameter["name"] == "@version"
        )
        for item in list(self.items.values()):
            if item.get("summaryVersion") is not None and item["summaryVersion"] < version:
                yield {"id": item["id"]}


async def test_cosmos_summary_version_is_backward_compatible_and_conditional():
    session = Session(userId="u1")
    repo = object.__new__(CosmosSessionRepository)
    fake = _SummarySessions(session)
    fake.item.pop("summaryVersion")
    repo._sessions = fake
    repo._messages = _SummaryMessages(fake)

    cleared = await repo.invalidate_summary("u1", session.id)
    assert cleared.summaryVersion == 1
    fake.conflict_once = True
    committed = await repo.commit_summary_if_version(
        "u1",
        session.id,
        expected_version=1,
        summary="summary",
        summarized_through_message_id="m1",
    )
    assert committed is not None
    assert committed.summary == "summary"
    assert committed.summaryVersion == 2
    assert committed.model == "concurrent-model"
    assert fake.etags == ["s1", "s3", "s2"]
    stale = await repo.commit_summary_if_version(
        "u1",
        session.id,
        expected_version=1,
        summary="stale",
        summarized_through_message_id="m0",
    )
    assert stale is None
    assert (await repo.get_session("u1", session.id)).summary == "summary"


async def test_cosmos_summary_reply_rechecks_and_compensates_cross_container_race():
    session = Session(userId="u1", summary="summary", summaryVersion=1)
    repo = object.__new__(CosmosSessionRepository)
    sessions = _SummarySessions(session)
    messages = _SummaryMessages(sessions)
    repo._sessions = sessions
    repo._messages = messages
    raced = Message(
        sessionId=session.id,
        userId="u1",
        role=MessageRole.assistant,
        content="stale",
    )
    messages.advance_after_create = True
    assert (
        await repo.add_message_if_summary_version(
            "u1", raced, expected_version=1
        )
        is False
    )
    assert messages.items == {}

    current = Message(
        sessionId=session.id,
        userId="u1",
        role=MessageRole.assistant,
        content="current",
    )
    assert await repo.add_message_if_summary_version(
        "u1", current, expected_version=2
    )
    assert current.id in messages.items
    committed = await repo.commit_summary_if_version(
        "u1",
        session.id,
        expected_version=2,
        summary="newer",
        summarized_through_message_id="m2",
    )
    assert committed is not None and committed.summaryVersion == 3
    assert messages.items == {}


async def test_stale_command_writer_preserves_model_tools_and_documents():
    repo = InMemorySessionRepository()
    created = await repo.create_session(
        Session(userId="u1", model="old", libraryDocumentIds=[])
    )
    stale = await repo.get_session("u1", created.id)
    await repo.patch_session(
        "u1",
        created.id,
        {
            "model": "gpt-5.2",
            "toolOverrides": ToolOverrides(added=["calculator"], removed=[]),
        },
    )
    await repo.mutate_library_document_ids(
        "u1", created.id, "doc-a", add=True
    )
    await execute_command(
        parsed=parse_input("/system concise"),
        session=stale,
        user=AuthenticatedUser(
            internal_user_id="u1", subject="sub", issuer="iss", provider="dev"
        ),
        repo=repo,
        catalog=load_catalog(),
        agents=load_agent_catalog(),
    )
    final = await repo.get_session("u1", created.id)
    assert final.systemPrompt == "concise"
    assert final.model == "gpt-5.2"
    assert final.toolOverrides.added == ["calculator"]
    assert final.libraryDocumentIds == ["doc-a"]


class _SummaryGateway:
    async def complete(self, **_kwargs):
        return {"choices": [{"message": {"content": "summary"}}]}


async def test_stale_summarizer_preserves_workspace_policy():
    repo = InMemorySessionRepository()
    created = await repo.create_session(
        Session(userId="u1", model="old", libraryDocumentIds=[])
    )
    stale = await repo.get_session("u1", created.id)
    prior = [
        Message(sessionId=created.id, userId="u1", role=MessageRole.user, content="a" * 40),
        Message(
            sessionId=created.id,
            userId="u1",
            role=MessageRole.assistant,
            content="b" * 40,
        ),
    ]
    await repo.patch_session(
        "u1",
        created.id,
        {
            "model": "gpt-5.2",
            "toolOverrides": ToolOverrides(added=["calculator"], removed=[]),
        },
    )
    await repo.mutate_library_document_ids(
        "u1", created.id, "doc-a", add=True
    )
    service = SummarizationService(
        enabled=True,
        recent_turns=1,
        threshold_ratio=0.1,
        fallback_threshold_chars=1,
    )
    await service.apply(
        gateway=_SummaryGateway(),
        repo=repo,
        session=stale,
        user_id="u1",
        deployment="dep",
        prior=prior,
        system_prompt=None,
        context_window=None,
    )
    final = await repo.get_session("u1", created.id)
    assert final.summary == "summary"
    assert final.model == "gpt-5.2"
    assert final.toolOverrides.added == ["calculator"]
    assert final.libraryDocumentIds == ["doc-a"]


def test_application_has_no_unversioned_full_session_writers():
    source = Path(__file__).resolve().parents[1] / "src" / "ai4ia_api"
    offenders = []
    for path in source.rglob("*.py"):
        if path.parts[-2] == "sessions":
            continue
        if ".update_session(" in path.read_text(encoding="utf-8"):
            offenders.append(str(path.relative_to(source)))
    assert offenders == []


class _ConcurrentlyDeletedSessions:
    """Fake ``sessions`` container simulating a delete that lands in the gap
    between a method's existence check and its own write.

    ``read_item`` still succeeds (the check-before-write step), but every
    ``patch_item``/``delete_item`` call raises ``CosmosResourceNotFoundError``,
    mimicking another concurrent request deleting the session first.
    """

    def __init__(self, session: Session) -> None:
        self.item = {**session.model_dump(mode="json"), "_etag": "e1"}

    async def read_item(self, *, item, partition_key):
        return dict(self.item)

    async def patch_item(
        self,
        *,
        item,
        partition_key,
        patch_operations,
        etag=None,
        match_condition=None,
    ):
        raise CosmosResourceNotFoundError(message="deleted concurrently")

    async def delete_item(self, *, item, partition_key):
        raise CosmosResourceNotFoundError(message="deleted concurrently")


class _EmptyQueryContainer:
    """Fake ``messages``/``documents`` container with no rows, so
    ``delete_session``'s cascade loops are no-ops before it reaches the
    final (concurrently-raced) ``sessions.delete_item`` call."""

    async def read_item(self, *, item, partition_key):
        raise CosmosResourceNotFoundError(message="missing")

    async def query_items(self, *, query, parameters=None, partition_key=None):
        return
        yield  # pragma: no cover - makes this an async generator


@pytest.mark.parametrize(
    "method_name, call_kwargs",
    [
        ("patch_session", {"changes": {"model": "gpt-5.2"}}),
        ("touch_session", {}),
        (
            "invalidate_summary",
            {},
        ),
    ],
)
async def test_cosmos_patch_paths_translate_concurrent_delete_to_not_found(
    method_name, call_kwargs
):
    session = Session(userId="u1")
    repo = object.__new__(CosmosSessionRepository)
    repo._sessions = _ConcurrentlyDeletedSessions(session)
    method = getattr(repo, method_name)
    with pytest.raises(SessionNotFoundError):
        await method("u1", session.id, **call_kwargs)


async def test_cosmos_mutate_library_document_ids_translates_concurrent_delete():
    session = Session(userId="u1", libraryDocumentIds=[])
    repo = object.__new__(CosmosSessionRepository)
    repo._sessions = _ConcurrentlyDeletedSessions(session)
    with pytest.raises(SessionNotFoundError):
        await repo.mutate_library_document_ids("u1", session.id, "doc-a", add=True)


@pytest.mark.parametrize("backend", ["memory", "cosmos"])
async def test_associating_beyond_session_document_cap_is_refused_before_writing(backend):
    # docs-data B9: both repositories enforce the cap inside their atomic
    # mutation; the cosmos fake fails any write, so refusal must come first.
    from ai4ia_api.sessions.models import MAX_LIBRARY_DOCUMENTS_PER_SESSION
    from ai4ia_api.sessions.repository import SessionLibraryDocumentLimitError

    full = [f"doc-{index}" for index in range(MAX_LIBRARY_DOCUMENTS_PER_SESSION)]
    session = Session(userId="u1", libraryDocumentIds=full)
    if backend == "memory":
        repo = InMemorySessionRepository()
        session = await repo.create_session(session)
    else:
        repo = object.__new__(CosmosSessionRepository)
        repo._sessions = _ConcurrentlyDeletedSessions(session)
    with pytest.raises(SessionLibraryDocumentLimitError):
        await repo.mutate_library_document_ids("u1", session.id, "doc-new", add=True)
    if backend == "memory":
        assert (await repo.get_session("u1", session.id)).libraryDocumentIds == full


async def test_cosmos_generated_title_translates_concurrent_delete_to_not_found():
    session = Session(userId="u1")  # title="New chat", titleSource="auto" (eligible)
    repo = object.__new__(CosmosSessionRepository)
    repo._sessions = _ConcurrentlyDeletedSessions(session)
    with pytest.raises(SessionNotFoundError):
        await repo.set_generated_title_if_eligible("u1", session.id, "Generated")


async def test_cosmos_delete_session_translates_concurrent_delete_to_not_found():
    session = Session(userId="u1")
    repo = object.__new__(CosmosSessionRepository)
    repo._sessions = _ConcurrentlyDeletedSessions(session)
    repo._messages = _EmptyQueryContainer()
    repo._documents = _EmptyQueryContainer()
    with pytest.raises(SessionNotFoundError):
        await repo.delete_session("u1", session.id)


class _SucceedingSessions:
    """Fake ``sessions`` container where reads, patches, and the final
    delete all succeed normally -- isolates the child-container race
    (below) from the session's own concurrent-delete race, which is
    already covered by ``_ConcurrentlyDeletedSessions`` above."""

    def __init__(self, session: Session) -> None:
        self.item = {**session.model_dump(mode="json"), "_etag": "e1"}
        self.deleted = False

    async def read_item(self, *, item, partition_key):
        return dict(self.item)

    async def patch_item(
        self, *, item, partition_key, patch_operations, etag=None, match_condition=None
    ):
        for op in patch_operations:
            self.item[op["path"].lstrip("/")] = op["value"]
        self.item["_etag"] = "e2"

    async def delete_item(self, *, item, partition_key):
        self.deleted = True


class _RacedChildContainer:
    """Fake ``messages``/``documents`` container whose listed rows are each
    already gone by the time this container's own ``delete_item`` runs --
    every delete raises ``CosmosResourceNotFoundError``, exactly as Cosmos
    does for a real concurrent double-delete (e.g. a duplicate request, or a
    racing single-item delete) landing in the query-then-delete gap. Deleted
    (albeit 404ing) ids stop being returned by later queries, matching a real
    container so delete_session's bounded repeated sweep converges instead of
    re-attempting the same already-gone rows every pass."""

    def __init__(self, ids: list[str]) -> None:
        self._ids = list(ids)
        self.delete_attempts: list[str] = []

    async def read_item(self, *, item, partition_key):
        raise CosmosResourceNotFoundError(message="missing")

    async def query_items(self, *, query, parameters=None, partition_key=None):
        for item_id in list(self._ids):
            yield {"id": item_id}

    async def delete_item(self, *, item, partition_key):
        self.delete_attempts.append(item)
        if item in self._ids:
            self._ids.remove(item)
        raise CosmosResourceNotFoundError(message="deleted concurrently")


async def test_cosmos_delete_session_tolerates_concurrently_deleted_children():
    """Production-shape regression: delete_session's cascade previously let a
    raw CosmosResourceNotFoundError from the *messages* or *documents*
    container escape uncaught when a concurrent request/cascade removed a
    child row between this call's own query and its delete_item. That 404 is
    the cascade's already-achieved goal state for that row, so it must be
    swallowed and the cascade must continue -- and the still-existing session
    must still be deleted, not misreported as SessionNotFoundError."""
    session = Session(userId="u1")
    repo = object.__new__(CosmosSessionRepository)
    repo._sessions = _SucceedingSessions(session)
    messages = _RacedChildContainer(["m1", "m2"])
    documents = _RacedChildContainer(["d1"])
    repo._messages = messages
    repo._documents = documents

    await repo.delete_session("u1", session.id)  # must not raise

    assert messages.delete_attempts == ["m1", "m2"]
    assert documents.delete_attempts == ["d1"]
    assert repo._sessions.deleted is True


async def test_cosmos_clear_messages_tolerates_concurrently_deleted_messages():
    """Same idempotent-child-404 reasoning as delete_session's cascade,
    applied to the standalone clear-messages path (identical query-then-
    delete-per-row shape, same race)."""
    session = Session(userId="u1")
    repo = object.__new__(CosmosSessionRepository)
    repo._sessions = _SucceedingSessions(session)
    messages = _RacedChildContainer(["m1"])
    repo._messages = messages

    await repo.clear_messages("u1", session.id)  # must not raise

    assert messages.delete_attempts == ["m1"]


class _LegacyDocSessions:
    """Cosmos container stand-in serving one already-stored document whose
    ``toolOverrides`` predates/violates the current schema (e.g. written by
    an older code path, or hand-edited)."""

    def __init__(self, item: dict) -> None:
        self.item = item

    async def read_item(self, *, item, partition_key):
        return dict(self.item)

    async def patch_item(
        self, *, item, partition_key, patch_operations, etag=None, match_condition=None
    ):
        for operation in patch_operations:
            self.item[operation["path"].lstrip("/")] = operation["value"]
        self.item["_etag"] = "e2"
        return dict(self.item)


@pytest.mark.parametrize(
    "malformed",
    [None, [], "corrupt", {"add": ["x"]}, {"added": "not-a-list"}],
)
def test_session_model_tolerates_malformed_persisted_tool_overrides(malformed):
    """Regression for a production 500 on PATCH /api/sessions/<id> traced to
    ``sessions.py``'s ``update_session`` -> ``_validate_policy_fields`` reading
    ``session.toolOverrides`` as its unset-field fallback. The root cause was
    upstream: ``Session.model_validate`` raised ``ValidationError`` (not
    caught anywhere in the read path) whenever a persisted document's
    ``toolOverrides`` didn't match the current schema, making every future
    read *and* patch of that one session a permanent 500. A malformed value
    must be tolerated as "no overrides" instead of failing the whole read.
    """
    session = Session(userId="u1", title="Legacy chat")
    doc = {**session.model_dump(mode="json"), "toolOverrides": malformed}
    restored = Session.model_validate(doc)
    assert restored.toolOverrides == ToolOverrides(added=[], removed=[])


async def test_cosmos_get_and_patch_session_survive_corrupted_tool_overrides():
    """End-to-end version of the above through the actual Cosmos repository:
    both ``get_session`` (GET) and ``patch_session`` (PATCH) must succeed
    against a legacy/corrupted document rather than 500ing, and the field
    self-heals to empty overrides on the next write."""
    session = Session(userId="u1", title="Legacy chat")
    doc = {
        **session.model_dump(mode="json"),
        "toolOverrides": None,
        "_etag": "e1",
    }
    repo = object.__new__(CosmosSessionRepository)
    repo._sessions = _LegacyDocSessions(doc)

    fetched = await repo.get_session("u1", session.id)
    assert fetched.toolOverrides == ToolOverrides(added=[], removed=[])

    patched = await repo.patch_session("u1", session.id, {"title": "Renamed"})
    assert patched.title == "Renamed"
    assert patched.toolOverrides == ToolOverrides(added=[], removed=[])



# --- Per-invocation tool approval: the burn must be a real compare-and-set ----
#
# ``PendingToolApproval`` is a one-shot capability to make a real outbound call
# (see agents/approvals.py). Burning it as read-modify-write let two concurrent
# POST /api/chat requests presenting the same {requestId, grant} both observe
# consumed=False from their own snapshots and both redeem it, doubling every
# side effect one human decision authorized. These drive the Cosmos path, where
# the race is real -- the in-memory store serializes on its own lock.


class _ApprovalMessages:
    """Messages container that models Cosmos ETag semantics faithfully.

    The concurrency here is driven **only** by ETag state, exactly as real
    Cosmos behaves — no out-of-band "fail this write" counter. That matters:
    a fake that rejects writes by counter would keep these tests green even if
    the implementation dropped its precondition, which is the single most
    important thing they exist to catch. Verified by mutation: removing
    ``etag=``/``match_condition=`` from ``consume_tool_approval`` fails these.
    """

    def __init__(self, message: Message) -> None:
        self.item = {**message.model_dump(mode="json"), "_etag": "m0"}
        self.etags: list[str | None] = []
        self.writes = 0
        self._version = 0
        # A concurrent actor that lands between this caller's read and its
        # write. ``redeemer`` also spends the approval; ``unrelated`` only
        # touches another field (e.g. the terminal assistant upsert), which
        # invalidates the ETag without meaning the approval was spent.
        self.race_once: str | None = None

    def _bump(self) -> None:
        self._version += 1
        self.item["_etag"] = f"m{self._version}"

    async def read_item(self, *, item, partition_key):
        return copy.deepcopy(self.item)

    async def patch_item(
        self,
        *,
        item,
        partition_key,
        patch_operations,
        etag=None,
        match_condition=None,
    ):
        self.etags.append(etag)
        if self.race_once is not None:
            if self.race_once == "redeemer":
                self.item["pendingApprovals"][0]["consumed"] = True
            else:
                self.item["content"] = "written by something else"
            self._bump()
            self.race_once = None
        if etag is not None and etag != self.item["_etag"]:
            raise CosmosAccessConditionFailedError(message="etag")
        self.writes += 1
        for operation in patch_operations:
            parts = operation["path"].lstrip("/").split("/")
            target = self.item
            for part in parts[:-1]:
                target = target[int(part)] if part.isdigit() else target[part]
            key = parts[-1]
            if isinstance(target, list):
                target[int(key)] = operation["value"]
            else:
                target[key] = operation["value"]
        self._bump()
        return copy.deepcopy(self.item)


def _approval_message() -> tuple[Message, PendingToolApproval]:
    record, _grant = mint_pending_approval(
        draft_for_call(
            ToolSpec(name="mcp_x", description="d", risk=ToolRisk.external),
            tool="mcp_x",
            label="mcp:x/send",
            arguments={"to": "someone@example.com"},
        )
    )
    message = Message(
        sessionId="s1",
        userId="u1",
        role=MessageRole.assistant,
        pendingApprovals=[record],
    )
    return message, record


def _approval_repo(fake) -> CosmosSessionRepository:
    repo = object.__new__(CosmosSessionRepository)
    repo._messages = fake

    async def _owned(_user_id, _session_id):
        return Session(userId="u1")

    repo._owned_session = _owned  # type: ignore[method-assign]
    return repo


async def test_cosmos_approval_burn_is_conditional_and_single_winner():
    message, record = _approval_message()
    fake = _ApprovalMessages(message)
    repo = _approval_repo(fake)

    first = await repo.consume_tool_approval("u1", "s1", message.id, record.id)
    second = await repo.consume_tool_approval("u1", "s1", message.id, record.id)

    assert first is True
    assert second is False
    # The write was ETag-conditional, not a blind upsert.
    assert fake.etags[0] == "m0"
    assert fake.item["pendingApprovals"][0]["consumed"] is True


async def test_cosmos_approval_burn_loses_to_a_concurrent_redeemer():
    """A racing redeemer that wins in the ETag gap must make this caller lose.

    This is the exact double-spend the read-modify-write allowed: both callers
    read ``consumed=False``, so only the conditional write can arbitrate. The
    loser must re-read, see the record spent, and deny — not retry into a
    second burn, and not write at all.
    """
    message, record = _approval_message()
    fake = _ApprovalMessages(message)
    fake.race_once = "redeemer"
    repo = _approval_repo(fake)

    won = await repo.consume_tool_approval("u1", "s1", message.id, record.id)

    assert won is False
    assert fake.writes == 0


async def test_cosmos_approval_burn_retries_an_unrelated_concurrent_write():
    """A different write to the same message invalidates the ETag without
    meaning the approval was spent, so that must retry rather than deny."""
    message, record = _approval_message()
    fake = _ApprovalMessages(message)
    fake.race_once = "unrelated"
    repo = _approval_repo(fake)

    won = await repo.consume_tool_approval("u1", "s1", message.id, record.id)

    assert won is True
    assert len(fake.etags) == 2  # first rejected, second accepted
    assert fake.writes == 1
    assert fake.item["pendingApprovals"][0]["consumed"] is True


async def test_cosmos_approval_burn_denies_unknown_record_and_message():
    message, record = _approval_message()
    fake = _ApprovalMessages(message)
    repo = _approval_repo(fake)

    assert await repo.consume_tool_approval("u1", "s1", message.id, "nope") is False

    class _Missing(_ApprovalMessages):
        async def read_item(self, *, item, partition_key):
            raise CosmosResourceNotFoundError(message="missing")

    gone = _approval_repo(_Missing(message))
    assert await gone.consume_tool_approval("u1", "s1", message.id, record.id) is False


async def test_cosmos_approval_burn_denies_under_sustained_contention():
    """Retries are bounded; exhausting them must deny, never fall through."""
    message, record = _approval_message()

    class _AlwaysStale(_ApprovalMessages):
        async def read_item(self, *, item, partition_key):
            # Every read hands out an ETag that is stale by the time the write
            # lands — sustained contention from unrelated writers.
            snapshot = copy.deepcopy(self.item)
            self._bump()
            return snapshot

    fake = _AlwaysStale(message)
    repo = _approval_repo(fake)

    assert await repo.consume_tool_approval("u1", "s1", message.id, record.id) is False
    assert fake.writes == 0
    assert fake.item["pendingApprovals"][0]["consumed"] is False
