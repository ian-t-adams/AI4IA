# pyright: reportArgumentType=false, reportCallIssue=false
# ^ Azure Cosmos SDK typing friction, not real defects: container.query_items's
#   `parameters` is typed list[dict[str, object]], but our list[dict[str, str]]
#   literals are rejected by list/dict invariance, which also makes the query_items
#   overloads fail to resolve. The queries are correct at runtime. Scoped to this
#   Cosmos repo module so the rules stay active everywhere else.
"""Cosmos DB (NoSQL) SessionRepository using AAD (managed identity) auth.

Containers (created by infra/modules/data.bicep):
- ``sessions``  PK ``/userId``
- ``messages``  PK ``/sessionId`` (userId denormalized + ownership-checked)

Azure SDKs are imported lazily so the app and tests run without them installed.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..workflows.automation_models import WorkflowCheckpoint

from pydantic import BaseModel

from ..agents.consent import ToolConsentState
from .composer import Candidate, ComposerConflict, ComposerIntent, selected_exchange
from .cosmos_deletion import (
    CosmosDeletionMixin,
    active_generation_predicate,
    batch_failed_at,
    require_etag,
)
from .deletion_models import (
    CAS_ATTEMPTS,
    ConversationBusyError,
    DeletionDisabledError,
    DeletionIntegrityError,
    DeletionMigrationRequiredError,
)
from .models import (
    MAX_LIBRARY_DOCUMENTS_PER_SESSION,
    Document,
    Message,
    MessageRole,
    MessageStatus,
    Session,
    normalize_session_patch_changes,
    normalize_session_title,
)
from .repository import (
    SessionConflictError,
    SessionLibraryDocumentLimitError,
    SessionNotFoundError,
)
from .chat_continuation import CHAT_HEAD_ID, CHAT_HEAD_KIND, is_chat_head, validate_chat_transition


class CosmosSessionRepository(CosmosDeletionMixin):
    def __init__(
        self, endpoint: str, database: str, *,
        deletion_enabled: bool = False, deletion_rollout_id: str = "",
        attachment_storage_required: bool = False,
        attachment_storage_id: str | None = None,
    ) -> None:
        from azure.cosmos.aio import CosmosClient
        from azure.identity.aio import DefaultAzureCredential

        self._credential = DefaultAzureCredential()
        self._client = CosmosClient(endpoint, credential=self._credential)
        db = self._client.get_database_client(database)
        self._sessions = db.get_container_client("sessions")
        self._messages = db.get_container_client("messages")
        self._documents = db.get_container_client("documents")
        self._deletion_enabled = deletion_enabled
        self._deletion_rollout_id = deletion_rollout_id
        self._attachment_storage_required = attachment_storage_required
        self._attachment_storage_id = attachment_storage_id

    async def close(self) -> None:
        await self._client.close()
        await self._credential.close()

    async def check_ready(self) -> None:
        # Container metadata is the cheapest SDK operation that proves identity,
        # account/database routing, and the canonical sessions container without
        # reading or mutating any user's data.
        await self._sessions.read()

    @staticmethod
    def _to_doc(model: Session | Message | Document) -> dict[str, Any]:
        doc = model.model_dump(mode="json")
        if isinstance(model, Session):
            if model.toolsRevision is not None:
                doc["toolsRevision"] = model.toolsRevision
            if model.freshTurnClaimed:
                doc["freshTurnClaimed"] = True
            doc["toolConsentState"] = (
                model.toolConsentState.model_dump(mode="json")
                if model.toolConsentState is not None else None
            )
            doc["toolConsentVersion"] = model.toolConsentVersion
            if model.deletionProtocol is not None:
                doc.update({
                    "kind": "session_v1", "deletionProtocol": model.deletionProtocol,
                    "deletionEpoch": model.deletionEpoch,
                    "attachmentStorageRequired": model.attachmentStorageRequired,
                    "attachmentStorageId": model.attachmentStorageId,
                    "ttl": -1,
                })
        elif isinstance(model, Message):
            if model.chatContinuation is not None:
                doc["chatContinuation"] = model.chatContinuation.bounded_body()
            doc["workflowToolConsentState"] = (
                model.workflowToolConsentState.model_dump(mode="json")
                if model.workflowToolConsentState is not None else None
            )
        return doc

    async def _owned_session(self, user_id: str, session_id: str) -> Session:
        return Session.model_validate(await self._active_raw(user_id, session_id))

    async def _patch_session_item(
        self,
        user_id: str,
        session_id: str,
        patch_operations: list[dict[str, Any]],
        *,
        etag: str | None = None,
    ) -> None:
        """``patch_item`` on the sessions container, not-found translated the
        same way every read in this repository already is.

        Every caller re-checks (or just read) the session before patching, but
        a concurrent delete can still land in the gap between that check and
        this call. Without translation the raw Cosmos 404 would reach the
        app's generic Azure-error handler and surface as a 500/503 instead of
        the session's normal 404. ``etag`` makes the patch conditional
        (``IfNotModified``) so a concurrent *edit* instead raises
        ``CosmosAccessConditionFailedError`` for the caller's own retry loop.
        Without one, a v1 record is guarded only by its active generation: an
        unrelated concurrent write is not a conflict, a tombstone refuses it.
        """
        from azure.cosmos.exceptions import (
            CosmosAccessConditionFailedError,
            CosmosResourceNotFoundError,
        )

        first: dict[str, Any] | None = None
        for _ in range(CAS_ATTEMPTS):
            raw = await self._read_session_raw(user_id, session_id)
            self._assert_active(raw, user_id, session_id)
            self._assert_same_generation(first, raw)
            first = first or raw
            kwargs: dict[str, Any] = {}
            if etag is not None:
                from azure.core import MatchConditions

                kwargs["etag"] = etag
                kwargs["match_condition"] = MatchConditions.IfNotModified
            elif raw.get("deletionProtocol") == 1:
                kwargs["filter_predicate"] = active_generation_predicate(raw)
            try:
                await self._sessions.patch_item(
                    item=session_id,
                    partition_key=user_id,
                    patch_operations=patch_operations,
                    **kwargs,
                )
                return
            except CosmosResourceNotFoundError as exc:
                raise SessionNotFoundError(session_id) from exc
            except CosmosAccessConditionFailedError:
                if "filter_predicate" not in kwargs:
                    raise
                # Nothing was applied; re-read (a tombstone becomes not found).
                continue
        raise ConversationBusyError("session_patch", "Conversation update is contended")

    async def create_session(self, session: Session) -> Session:
        if self._deletion_enabled:
            return await self._create_fenced_session(session, self._to_doc(session))
        if session.deletionProtocol is not None:
            raise DeletionDisabledError()
        await self._sessions.create_item(self._to_doc(session))
        return session

    async def get_session(self, user_id: str, session_id: str) -> Session:
        return await self._owned_session(user_id, session_id)

    async def claim_fresh_session(self, user_id: str, expected: Session) -> Session | None:
        from azure.cosmos.exceptions import CosmosAccessConditionFailedError

        raw = await self._read_session_raw(user_id, expected.id)
        self._assert_active(raw, user_id, expected.id)
        if (
            not self._deletion_enabled or raw.get("deletionProtocol") != 1
            or "freshTurnClaimed" in raw or Session.model_validate(raw) != expected
        ):
            return None
        try:
            await self._patch_session_item(
                user_id, expected.id,
                [{"op": "set", "path": "/freshTurnClaimed", "value": True}],
                etag=require_etag(raw),
            )
        except CosmosAccessConditionFailedError:
            return None
        # A lost acknowledgement never reaches this return. Its durable marker
        # stays consumed; neither a retry nor an empty child scan can reopen it.
        return expected.model_copy(update={"freshTurnClaimed": True}, deep=True)

    async def list_sessions(self, user_id: str) -> list[Session]:
        query = (
            "SELECT * FROM c WHERE c.userId = @uid "
            "AND (NOT IS_DEFINED(c.kind) OR c.kind = 'session_v1') ORDER BY c.updatedAt DESC"
        )
        params = [{"name": "@uid", "value": user_id}]
        items = []
        async for doc in self._sessions.query_items(query=query, parameters=params):
            if doc.get("kind") in {"session_tombstone_v1", "session_initializing_v1"}:
                continue
            try:
                self._assert_active(doc, user_id, doc["id"])
                items.append(
                    await self._owned_session(user_id, doc["id"])
                    if doc.get("deletionProtocol") == 1 else Session.model_validate(doc)
                )
            except SessionNotFoundError:
                continue
        return items

    async def patch_session(
        self, user_id: str, session_id: str, changes: dict[str, object]
    ) -> Session:
        await self._owned_session(user_id, session_id)
        normalized = normalize_session_patch_changes(changes)
        operations = [
            {
                "op": "set",
                "path": f"/{field_name}",
                "value": (
                    value.model_dump(mode="json")
                    if isinstance(value, BaseModel)
                    else value
                ),
            }
            for field_name, value in normalized.items()
        ]
        operations.append(
            {
                "op": "set",
                "path": "/updatedAt",
                "value": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            }
        )
        if len(operations) > 10:
            # Cosmos permits ten patch operations. Keep a full settings update
            # atomic, retaining hidden/unknown fields and refusing concurrent edits.
            from azure.core import MatchConditions
            from azure.cosmos.exceptions import CosmosAccessConditionFailedError, CosmosResourceNotFoundError

            raw = await self._active_raw(user_id, session_id)
            body = dict(raw)
            body.update({operation["path"][1:]: operation["value"] for operation in operations})
            try:
                await self._sessions.replace_item(
                    item=session_id, body=body, etag=require_etag(raw),
                    match_condition=MatchConditions.IfNotModified,
                )
            except CosmosAccessConditionFailedError as exc:
                raise SessionConflictError(session_id) from exc
            except CosmosResourceNotFoundError as exc:
                raise SessionNotFoundError(session_id) from exc
        else:
            await self._patch_session_item(user_id, session_id, operations)
        return await self._owned_session(user_id, session_id)

    async def set_tool_consent(
        self, user_id: str, session_id: str, consent: ToolConsentState | None,
        *, expected_version: int | None = None,
    ) -> Session:
        from azure.cosmos.exceptions import (
            CosmosAccessConditionFailedError,
            CosmosResourceNotFoundError,
        )

        if consent is not None and (
            consent.userId != user_id or consent.sessionId != session_id
            or consent.grant.scope != "session" or consent.runId is not None
        ):
            raise ValueError("Consent must belong to this session.")
        for _attempt in range(3):
            try:
                raw = await self._sessions.read_item(
                    item=session_id, partition_key=user_id
                )
            except CosmosResourceNotFoundError as exc:
                raise SessionNotFoundError(session_id) from exc
            self._assert_active(raw, user_id, session_id)
            if raw.get("userId") != user_id:
                raise SessionNotFoundError(session_id)
            version = raw.get("toolConsentVersion", 0)
            if expected_version is not None and version != expected_version:
                raise SessionConflictError(session_id)
            # A missing ETag cannot safely fall back to an unconditional write.
            etag = raw.get("_etag")
            if not etag:
                raise SessionConflictError(session_id)
            try:
                await self._patch_session_item(
                    user_id, session_id,
                    [
                        {"op": "set", "path": "/toolConsent", "value": (
                            consent.grant.model_dump(mode="json") if consent else None
                        )},
                        {"op": "set", "path": "/toolConsentState", "value": (
                            consent.model_dump(mode="json") if consent else None
                        )},
                        {"op": "set", "path": "/toolConsentVersion", "value": version + 1},
                        {"op": "set", "path": "/updatedAt", "value": (
                            datetime.now(timezone.utc).isoformat()
                        )},
                    ],
                    etag=etag,
                )
                return await self._owned_session(user_id, session_id)
            except CosmosAccessConditionFailedError:
                continue
        raise SessionConflictError(session_id)

    async def set_generated_title_if_eligible(
        self, user_id: str, session_id: str, title: str
    ) -> bool:
        from azure.cosmos.exceptions import (
            CosmosAccessConditionFailedError,
            CosmosResourceNotFoundError,
        )

        normalized = normalize_session_title(title)
        for _attempt in range(3):
            try:
                raw = await self._sessions.read_item(
                    item=session_id, partition_key=user_id
                )
            except CosmosResourceNotFoundError as exc:
                raise SessionNotFoundError(session_id) from exc
            self._assert_active(raw, user_id, session_id)
            if raw.get("title", "New chat") != "New chat":
                return False
            if raw.get("titleSource", "auto") == "manual":
                return False
            try:
                await self._patch_session_item(
                    user_id,
                    session_id,
                    [
                        {"op": "set", "path": "/title", "value": normalized},
                        {"op": "set", "path": "/titleSource", "value": "auto"},
                        {
                            "op": "set",
                            "path": "/updatedAt",
                            "value": datetime.now(timezone.utc)
                            .isoformat()
                            .replace("+00:00", "Z"),
                        },
                    ],
                    etag=raw.get("_etag"),
                )
                return True
            except CosmosAccessConditionFailedError:
                continue
        raise SessionConflictError(session_id)

    async def mutate_library_document_ids(
        self,
        user_id: str,
        session_id: str,
        document_id: str,
        *,
        add: bool,
        legacy_ids: list[str] | None = None,
    ) -> Session:
        from azure.cosmos.exceptions import CosmosAccessConditionFailedError

        for _attempt in range(3):
            try:
                raw = await self._sessions.read_item(
                    item=session_id, partition_key=user_id
                )
            except Exception as exc:
                from azure.cosmos.exceptions import CosmosResourceNotFoundError

                if isinstance(exc, CosmosResourceNotFoundError):
                    raise SessionNotFoundError(session_id) from exc
                raise
            self._assert_active(raw, user_id, session_id)
            current = raw.get("libraryDocumentIds")
            if current is None:
                if add:
                    return Session.model_validate(raw)
                values = list(legacy_ids or [])
            else:
                values = list(current)
            if add and document_id not in values:
                if len(values) >= MAX_LIBRARY_DOCUMENTS_PER_SESSION:
                    raise SessionLibraryDocumentLimitError(session_id)
                values.append(document_id)
            elif not add:
                values = [value for value in values if value != document_id]
            try:
                await self._patch_session_item(
                    user_id,
                    session_id,
                    [
                        {
                            "op": "set",
                            "path": "/libraryDocumentIds",
                            "value": values,
                        },
                        {
                            "op": "set",
                            "path": "/updatedAt",
                            "value": datetime.now(timezone.utc)
                            .isoformat()
                            .replace("+00:00", "Z"),
                        },
                    ],
                    etag=raw.get("_etag"),
                )
                return await self._owned_session(user_id, session_id)
            except CosmosAccessConditionFailedError:
                continue
        raise SessionConflictError(session_id)

    async def _delete_summary_replies_before(
        self, session: Session, version: int
    ) -> None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        session_id = session.id
        query = (
            "SELECT c.id FROM c WHERE c.sessionId = @sid "
            "AND IS_DEFINED(c.summaryVersion) AND c.summaryVersion < @version"
        )
        params = [
            {"name": "@sid", "value": session_id},
            {"name": "@version", "value": version},
        ]
        async for item in self._messages.query_items(
            query=query, parameters=params, partition_key=session_id
        ):
            if session.deletionProtocol == 1:
                await self._fenced_delete(self._messages, session, item["id"])
                continue
            try:
                await self._messages.delete_item(
                    item=item["id"], partition_key=session_id
                )
            except CosmosResourceNotFoundError:
                pass

    async def invalidate_summary(
        self, user_id: str, session_id: str
    ) -> Session:
        result = await self._mutate_summary(
            user_id,
            session_id,
            expected_version=None,
            summary=None,
            summarized_through_message_id=None,
        )
        assert result is not None
        return result

    async def commit_summary_if_version(
        self,
        user_id: str,
        session_id: str,
        *,
        expected_version: int,
        summary: str,
        summarized_through_message_id: str,
    ) -> Session | None:
        return await self._mutate_summary(
            user_id,
            session_id,
            expected_version=expected_version,
            summary=summary,
            summarized_through_message_id=summarized_through_message_id,
        )

    async def _mutate_summary(
        self,
        user_id: str,
        session_id: str,
        *,
        expected_version: int | None,
        summary: str | None,
        summarized_through_message_id: str | None,
    ) -> Session | None:
        from azure.cosmos.exceptions import (
            CosmosAccessConditionFailedError,
            CosmosResourceNotFoundError,
        )

        for _attempt in range(3):
            try:
                raw = await self._sessions.read_item(
                    item=session_id, partition_key=user_id
                )
            except CosmosResourceNotFoundError as exc:
                raise SessionNotFoundError(session_id) from exc
            self._assert_active(raw, user_id, session_id)
            version = int(raw.get("summaryVersion") or 0)
            if expected_version is not None and version != expected_version:
                return None
            next_version = version + 1
            try:
                await self._patch_session_item(
                    user_id,
                    session_id,
                    [
                        {"op": "set", "path": "/summary", "value": summary},
                        {
                            "op": "set",
                            "path": "/summarizedThroughMessageId",
                            "value": summarized_through_message_id,
                        },
                        {
                            "op": "set",
                            "path": "/summaryVersion",
                            "value": next_version,
                        },
                        {
                            "op": "set",
                            "path": "/updatedAt",
                            "value": datetime.now(timezone.utc)
                            .isoformat()
                            .replace("+00:00", "Z"),
                        },
                    ],
                    etag=raw.get("_etag"),
                )
                committed = await self._owned_session(user_id, session_id)
                await self._delete_summary_replies_before(
                    committed, committed.summaryVersion
                )
                return committed
            except CosmosAccessConditionFailedError:
                continue
        raise SessionConflictError(session_id)

    async def touch_session(self, user_id: str, session_id: str) -> None:
        await self._owned_session(user_id, session_id)
        updated_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        await self._patch_session_item(
            user_id,
            session_id,
            [{"op": "set", "path": "/updatedAt", "value": updated_at}],
        )

    async def delete_session(self, user_id: str, session_id: str) -> None:
        """Legacy best-effort cascade, available only for unversioned records.

        Records created before resumable deletion was enabled have no protocol
        marker. Their owner can delete them this way whether or not the flag is
        on (at the owner's request, 2026-10-02); they are never enrolled. This
        does NOT prove completeness against late writers. The v1 protocol uses
        begin_deletion and same-partition transactional fences; a parent-only
        CAS plus delayed scans would not close this legacy race.
        """
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        raw = await self._read_session_raw(user_id, session_id)
        if "deletionProtocol" in raw or "kind" in raw:
            # Pausing the feature must never erase retained coordination state,
            # and a v1 record never falls back to this unverified path.
            raise DeletionDisabledError()
        await self._owned_session(user_id, session_id)
        await self.invalidate_chat_turn(user_id, session_id)
        # Delete child messages first (partition = sessionId).
        query = "SELECT c.id FROM c WHERE c.sessionId = @sid"
        params = [{"name": "@sid", "value": session_id}]
        async for doc in self._messages.query_items(
            query=query, parameters=params, partition_key=session_id
        ):
            try:
                await self._messages.delete_item(item=doc["id"], partition_key=session_id)
            except CosmosResourceNotFoundError:
                # Another concurrent delete/cascade (e.g. a duplicate request,
                # or a racing single-message delete) already removed this
                # child between the query above and this call. The cascade's
                # goal -- no messages left for this session -- already holds
                # for this item, so treat it as done and keep going rather
                # than surfacing a raw SDK error for a row that's already gone.
                continue
        # Cascade-delete uploaded documents (also partitioned by sessionId).
        async for doc in self._documents.query_items(
            query=query, parameters=params, partition_key=session_id
        ):
            try:
                await self._documents.delete_item(item=doc["id"], partition_key=session_id)
            except CosmosResourceNotFoundError:
                continue  # same idempotent reasoning as the messages loop above

        try:
            await self._sessions.delete_item(item=session_id, partition_key=user_id)
        except CosmosResourceNotFoundError as exc:
            # Deleted concurrently during the cascade above (e.g. a duplicate
            # request) — same outcome as never having existed for this call.
            raise SessionNotFoundError(session_id) from exc

    async def add_message(self, user_id: str, message: Message) -> Message:
        self._assert_child_id(message.id)
        session = await self._owned_session(user_id, message.sessionId)
        message.userId = user_id
        if message.role is MessageRole.user:
            await self._advance_chat_turn(user_id, message.sessionId, message)
            return message
        if session.deletionProtocol == 1:
            self._assert_child_id(message.id)
            await self._fenced_batch(
                self._messages, session, [("create", (self._to_doc(message),), {})]
            )
        else:
            await self._messages.create_item(self._to_doc(message))
        return message

    async def _chat_raw(self, session_id: str, item_id: str) -> dict[str, Any] | None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        try:
            return await self._messages.read_item(item=item_id, partition_key=session_id)
        except CosmosResourceNotFoundError:
            return None

    async def _chat_batch(self, session: Session, operations: list[tuple]) -> None:
        if session.deletionProtocol == 1:
            await self._fenced_batch(self._messages, session, operations)
        else:
            await self._messages.execute_item_batch(
                batch_operations=[(op, args, dict(options)) for op, args, options in operations],
                partition_key=session.id,
            )

    async def _advance_chat_turn(
        self, user_id: str, session_id: str, message: Message | None,
        *, extra_operations: list[tuple] | None = None, claim: bool = False,
        expected: list[Message] | None = None,
    ) -> bool:
        from azure.cosmos.exceptions import CosmosBatchOperationError

        for _ in range(CAS_ATTEMPTS):
            session = await self._owned_session(user_id, session_id)
            head = await self._chat_raw(session_id, CHAT_HEAD_ID)
            if message is None and head is None:
                return True
            if head is not None and not is_chat_head(head, user_id, session_id):
                raise DeletionIntegrityError("Chat turn ownership mismatch")
            # Read between the head read and CAS, never advance a stale review on retry.
            if expected is not None and await self.list_messages(user_id, session_id) != expected:
                return False
            updated = {
                "id": CHAT_HEAD_ID, "kind": CHAT_HEAD_KIND, "userId": user_id,
                "sessionId": session_id, "turnId": message.id if message is not None else None,
                "assistantId": None,
            }
            operations: list[tuple] = [
                ("create", (updated,), {}) if head is None else
                ("replace", (CHAT_HEAD_ID, updated), {"if_match_etag": require_etag(head)})
            ]
            if head is not None and isinstance(head.get("assistantId"), str):
                prior_raw = await self._chat_raw(session_id, head["assistantId"])
                if prior_raw is not None:
                    prior = Message.model_validate(prior_raw)
                    if prior.userId != user_id:
                        raise DeletionIntegrityError("Chat message ownership mismatch")
                    state = prior.chatContinuation
                    if state is not None and state.payload is not None:
                        terminal = "unknown" if state.status == "dispatched" else "cancelled"
                        prior.chatContinuation = state.cleared(terminal, "conversation_changed")
                        prior.continuationStatus = terminal
                        prior.status = MessageStatus.cancelled
                        for approval in prior.pendingApprovals or []:
                            approval.consumed = True
                        operations.append((
                            "replace", (prior.id, self._to_doc(prior)),
                            {"if_match_etag": require_etag(prior_raw)},
                        ))
            if message is not None:
                operations.append(("create", (self._to_doc(message),), {}))
            first_claim = len(operations) - 1
            operations.extend(extra_operations or [])
            try:
                await self._chat_batch(session, operations)
                return True
            except CosmosBatchOperationError as exc:
                offset = 1 if session.deletionProtocol == 1 else 0
                if claim and any(
                    batch_failed_at(exc, i + offset, 409) for i in range(first_claim, len(operations))
                ):
                    return False
                if any(batch_failed_at(exc, i + offset, 404, 409, 412) for i in range(len(operations))):
                    continue
                raise
        raise SessionConflictError("The conversation changed; refresh before continuing.")

    async def read_composer_intent(self, intent: ComposerIntent) -> ComposerIntent | None:
        await self._owned_session(intent.userId, intent.sessionId)
        raw = await self._chat_raw(intent.sessionId, intent.id)
        if raw is None:
            return None
        return ComposerIntent.persisted(raw, intent.userId, intent.sessionId)

    async def claim_composer_intent(
        self, intent: ComposerIntent, prompt: Message, expected: list[Message],
    ) -> bool:
        intent.check_messages(prompt, [])
        self._assert_child_id(prompt.id)
        return await self._advance_chat_turn(
            intent.userId, intent.sessionId, prompt, claim=True, expected=expected,
            extra_operations=[("create", (intent.model_dump(mode="json"),), {})],
        )

    async def finish_composer_intent(
        self, intent: ComposerIntent, prompt: Message, results: list[Message],
    ) -> None:
        from azure.cosmos.exceptions import CosmosBatchOperationError

        intent.check_messages(prompt, results)
        session = await self._owned_session(intent.userId, intent.sessionId)
        raw = await self._chat_raw(session.id, intent.id)
        if raw is None or ComposerIntent.persisted(raw, intent.userId, session.id) != intent:
            raise ComposerConflict("intent_outcome_unknown")
        operations: list[tuple] = [(
            "replace", (intent.id, intent.finished(results).model_dump(mode="json")),
            {"if_match_etag": require_etag(raw)},
        )]
        if results:
            # A clear between dispatch and completion must not resurrect an exchange.
            original = await self._chat_raw(session.id, intent.promptId)
            if original is None or Message.model_validate(original) != prompt:
                raise ComposerConflict()
            operations.append((
                "replace", (prompt.id, self._to_doc(prompt)), {"if_match_etag": require_etag(original)},
            ))
            for result in results:
                self._assert_child_id(result.id)
                operations.append(("create", (self._to_doc(result),), {}))
        try:
            await self._chat_batch(session, operations)
        except CosmosBatchOperationError as exc:
            offset = int(session.deletionProtocol == 1)
            if any(batch_failed_at(exc, i + offset, 404, 409, 412) for i in range(len(operations))):
                raise ComposerConflict() from exc
            raise

    async def select_comparison(
        self, user_id: str, session_id: str, comparison_id: str, candidate: Candidate,
    ) -> list[Message]:
        from azure.cosmos.exceptions import CosmosBatchOperationError

        for _ in range(CAS_ATTEMPTS):
            session = await self._owned_session(user_id, session_id)
            head = await self._chat_raw(session_id, CHAT_HEAD_ID)
            messages = await self.list_messages(user_id, session_id)
            exchange = selected_exchange(messages, comparison_id, candidate)
            if (
                not head or not is_chat_head(head, user_id, session_id)
                or head["turnId"] != exchange[0].id or head["assistantId"] is not None
            ):
                raise ComposerConflict()
            operations: list[tuple] = [(
                "replace", (CHAT_HEAD_ID, {k: v for k, v in head.items() if not k.startswith("_")}),
                {"if_match_etag": require_etag(head)},
            )]
            for before, after in zip(messages[-3:], exchange, strict=True):
                raw = await self._chat_raw(session_id, before.id)
                if raw is None or Message.model_validate(raw) != before:
                    break
                operations.append((
                    "replace", (after.id, self._to_doc(after)), {"if_match_etag": require_etag(raw)},
                ))
            else:
                try:
                    await self._chat_batch(session, operations)
                    return exchange
                except CosmosBatchOperationError as exc:
                    offset = int(session.deletionProtocol == 1)
                    if not any(batch_failed_at(exc, i + offset, 404, 412) for i in range(len(operations))):
                        raise
        raise ComposerConflict()

    async def invalidate_chat_turn(self, user_id: str, session_id: str) -> None:
        await self._advance_chat_turn(user_id, session_id, None)

    async def read_chat_assistant(
        self, user_id: str, session_id: str, message_id: str,
    ) -> Message | None:
        await self._owned_session(user_id, session_id)
        self._assert_child_id(message_id)
        raw = await self._chat_raw(session_id, message_id)
        if raw is None:
            return None
        if raw.get("userId") != user_id or raw.get("sessionId") != session_id or "kind" in raw:
            raise DeletionIntegrityError("Chat message ownership mismatch")
        return Message.model_validate(raw)

    async def save_chat_assistant(
        self, user_id: str, message: Message, *, expected: Message | None, turn_id: str,
    ) -> bool:
        from azure.cosmos.exceptions import CosmosBatchOperationError

        session = await self._owned_session(user_id, message.sessionId)
        self._assert_child_id(message.id)
        head = await self._chat_raw(session.id, CHAT_HEAD_ID)
        raw = await self._chat_raw(session.id, message.id)
        original = await self._chat_raw(session.id, turn_id)
        if (
            head is None or not is_chat_head(head, user_id, session.id)
            or head.get("turnId") != turn_id or head.get("assistantId") not in {None, message.id}
            or message.userId != user_id or message.role is not MessageRole.assistant
            or message.chatContinuation is None or message.chatContinuation.turnId != turn_id
            or (expected is None and raw is not None)
            or (expected is not None and (raw is None or Message.model_validate(raw) != expected))
            or original is None or original.get("userId") != user_id or original.get("role") != "user"
        ):
            return False
        body = self._to_doc(message)
        validate_chat_transition(expected.chatContinuation if expected is not None else None, message.chatContinuation)
        updated_head = {key: value for key, value in head.items() if not key.startswith("_")}
        updated_head["assistantId"] = message.id
        operations = [
            ("replace", (CHAT_HEAD_ID, updated_head), {"if_match_etag": require_etag(head)}),
            ("replace", (turn_id, {key: value for key, value in original.items() if not key.startswith("_")}),
             {"if_match_etag": require_etag(original)}),
            ("create", (body,), {}) if raw is None else
            ("replace", (message.id, body), {"if_match_etag": require_etag(raw)}),
        ]
        try:
            await self._chat_batch(session, operations)
        except CosmosBatchOperationError as exc:
            offset = 1 if session.deletionProtocol == 1 else 0
            if any(batch_failed_at(exc, i + offset, 404, 409, 412) for i in range(3)):
                return False
            raise
        return True

    async def add_message_if_summary_version(
        self, user_id: str, message: Message, *, expected_version: int
    ) -> bool:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        session = await self._owned_session(user_id, message.sessionId)
        if session.summaryVersion != expected_version:
            return False
        message.userId = user_id
        message.summaryVersion = expected_version
        if session.deletionProtocol == 1:
            self._assert_child_id(message.id)
            await self._fenced_batch(
                self._messages, session, [("create", (self._to_doc(message),), {})]
            )
        else:
            await self._messages.create_item(self._to_doc(message))
        latest = await self._owned_session(user_id, message.sessionId)
        if latest.summaryVersion == expected_version:
            return True
        if session.deletionProtocol == 1:
            await self._fenced_delete(self._messages, session, message.id)
            return False
        try:
            await self._messages.delete_item(
                item=message.id, partition_key=message.sessionId
            )
        except CosmosResourceNotFoundError:
            pass
        return False

    async def claim_workflow_run_if_absent(
        self,
        user_id: str,
        user_message: Message,
        pending_assistant: Message,
    ) -> bool:
        if user_message.sessionId != pending_assistant.sessionId:
            raise ValueError("workflow claim messages must share one session")
        session = await self._owned_session(user_id, user_message.sessionId)
        user_message.userId = user_id
        pending_assistant.userId = user_id
        self._assert_child_id(user_message.id)
        self._assert_child_id(pending_assistant.id)
        return await self._advance_chat_turn(
            user_id, session.id, user_message,
            extra_operations=[("create", (self._to_doc(pending_assistant),), {})], claim=True,
        )

    async def replace_message_if_workflow_status(
        self,
        user_id: str,
        message: Message,
        *,
        expected_status: str,
        expected_lease_token: str | None,
        expected_message: Message | None = None,
    ) -> bool:
        from azure.core import MatchConditions
        from azure.cosmos.exceptions import (
            CosmosAccessConditionFailedError,
            CosmosBatchOperationError,
            CosmosResourceNotFoundError,
        )

        session = await self._owned_session(user_id, message.sessionId)
        self._assert_child_id(message.id)
        try:
            current = await self._messages.read_item(
                item=message.id, partition_key=message.sessionId
            )
        except CosmosResourceNotFoundError:
            return False
        if (
            current.get("userId") != user_id
            or current.get("workflowRunStatus") != expected_status
            or current.get("workflowRunFingerprint")
            != message.workflowRunFingerprint
            or current.get("workflowScheduleLeaseToken")
            != expected_lease_token
            or (
                expected_message is not None
                and Message.model_validate(current) != expected_message
            )
        ):
            return False
        message.userId = user_id
        try:
            if session.deletionProtocol == 1:
                await self._fenced_batch(self._messages, session, [
                    ("replace", (message.id, self._to_doc(message)),
                     {"if_match_etag": require_etag(current)})
                ])
            else:
                await self._messages.replace_item(
                    item=message.id,
                    body=self._to_doc(message),
                    etag=current.get("_etag"),
                    match_condition=MatchConditions.IfNotModified,
                )
        except (CosmosAccessConditionFailedError, CosmosResourceNotFoundError):
            return False
        except CosmosBatchOperationError as exc:
            if batch_failed_at(exc, 1, 404, 412):
                return False
            raise
        return True

    async def read_workflow_checkpoint(
        self, user_id: str, session_id: str, checkpoint_id: str,
    ) -> WorkflowCheckpoint | None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        from ..workflows.automation_models import WorkflowCheckpoint, persisted_model

        session = await self._owned_session(user_id, session_id)
        if session.deletionProtocol != 1:
            raise DeletionMigrationRequiredError()
        self._assert_child_id(checkpoint_id)
        try:
            raw = await self._messages.read_item(item=checkpoint_id, partition_key=session_id)
        except CosmosResourceNotFoundError:
            return None
        result = persisted_model(WorkflowCheckpoint, raw)
        if (
            result.id != checkpoint_id or result.userId != user_id
            or result.sessionId != session_id or result.deletionEpoch != session.deletionEpoch
        ):
            raise DeletionIntegrityError("Workflow checkpoint ownership mismatch")
        return result

    async def claim_workflow_checkpoint(
        self, user_id: str, user_message: Message, assistant: Message,
        checkpoint: WorkflowCheckpoint,
    ) -> bool:
        from ..workflows.checkpoint_contract import validate_pair
        from ..workflows.automation_models import writable_body

        session = await self._owned_session(user_id, checkpoint.sessionId)
        validate_pair(session, checkpoint, assistant, user_message=user_message)
        for item_id in (checkpoint.id, user_message.id, assistant.id):
            self._assert_child_id(item_id)
        return await self._advance_chat_turn(
            user_id, session.id, user_message, extra_operations=[
                ("create", (self._to_doc(assistant),), {}),
                ("create", (writable_body(checkpoint),), {}),
            ], claim=True,
        )

    async def replace_workflow_checkpoint(
        self, user_id: str, checkpoint: WorkflowCheckpoint, assistant: Message, *,
        expected: WorkflowCheckpoint, expected_assistant: Message,
    ) -> bool:
        from azure.cosmos.exceptions import CosmosBatchOperationError, CosmosResourceNotFoundError

        from ..workflows.automation_models import WorkflowCheckpoint, persisted_model, writable_body
        from ..workflows.checkpoint_contract import validate_pair, validate_transition

        session = await self._owned_session(user_id, checkpoint.sessionId)
        validate_pair(session, checkpoint, assistant)
        validate_transition(expected, checkpoint, expected_assistant, assistant)
        self._assert_child_id(checkpoint.id)
        self._assert_child_id(assistant.id)
        try:
            raw = await self._messages.read_item(item=checkpoint.id, partition_key=session.id)
            message_raw = await self._messages.read_item(item=assistant.id, partition_key=session.id)
        except CosmosResourceNotFoundError:
            return False
        if (
            persisted_model(WorkflowCheckpoint, raw) != expected
            or Message.model_validate(message_raw) != expected_assistant
        ):
            return False
        try:
            await self._fenced_batch(self._messages, session, [
                ("replace", (checkpoint.id, writable_body(checkpoint)),
                 {"if_match_etag": require_etag(raw)}),
                ("replace", (assistant.id, self._to_doc(assistant)),
                 {"if_match_etag": require_etag(message_raw)}),
            ])
        except CosmosBatchOperationError as exc:
            if any(batch_failed_at(exc, index, 404, 412) for index in (1, 2)):
                return False
            raise
        return True

    async def _clear_workflow_checkpoints(self, user_id: str, session: Session) -> None:
        from azure.cosmos.exceptions import CosmosBatchOperationError

        from ..workflows.automation_models import CHECKPOINT_KIND, WorkflowCheckpoint, persisted_model
        from ..workflows.checkpoint_contract import cleared_checkpoint

        query = "SELECT * FROM c WHERE c.sessionId = @sid AND c.kind = @kind"
        async for raw in self._messages.query_items(
            query=query, parameters=[
                {"name": "@sid", "value": session.id}, {"name": "@kind", "value": CHECKPOINT_KIND},
            ], partition_key=session.id,
        ):
            for attempt in range(CAS_ATTEMPTS):
                state = persisted_model(WorkflowCheckpoint, raw)
                if state.userId != user_id or state.deletionEpoch != session.deletionEpoch:
                    raise DeletionIntegrityError("Workflow checkpoint ownership mismatch")
                self._assert_child_id(state.id)
                try:
                    await self._fenced_batch(self._messages, session, [
                        ("replace", (state.id, cleared_checkpoint(state).model_dump(mode="json")),
                         {"if_match_etag": require_etag(raw)}),
                    ])
                    break
                except CosmosBatchOperationError as exc:
                    if not batch_failed_at(exc, 1, 412) or attempt == CAS_ATTEMPTS - 1:
                        raise
                    raw = await self._messages.read_item(item=state.id, partition_key=session.id)

    async def upsert_message(self, user_id: str, message: Message) -> Message:
        from azure.cosmos.exceptions import CosmosBatchOperationError, CosmosResourceNotFoundError

        self._assert_child_id(message.id)
        session = await self._owned_session(user_id, message.sessionId)
        message.userId = user_id
        existing = await self._chat_raw(message.sessionId, message.id)
        if existing is not None and existing.get("chatContinuation") is not None:
            raise SessionConflictError("A pending chat message requires its snapshot CAS.")
        if session.deletionProtocol != 1:
            await self._messages.upsert_item(self._to_doc(message))
            return message
        self._assert_child_id(message.id)
        for _ in range(CAS_ATTEMPTS):
            try:
                raw = await self._messages.read_item(
                    item=message.id, partition_key=message.sessionId
                )
            except CosmosResourceNotFoundError:
                operation = ("create", (self._to_doc(message),), {})
            else:
                if raw.get("userId") != user_id or raw.get("sessionId") != session.id:
                    raise DeletionIntegrityError("Message ownership mismatch")
                operation = (
                    "replace", (message.id, self._to_doc(message)),
                    {"if_match_etag": require_etag(raw)},
                )
            try:
                await self._fenced_batch(self._messages, session, [operation])
                return message
            except CosmosBatchOperationError as exc:
                if batch_failed_at(exc, 1, 404, 409, 412):
                    continue
                raise
        raise ConversationBusyError("message_write", "Message write is contended")

    async def consume_tool_approval(
        self, user_id: str, session_id: str, message_id: str, request_id: str
    ) -> bool:
        """Flip one pending tool approval to spent with an ETag-conditional write.

        An unconditional read-modify-write is not good enough here. The approval
        is a one-shot capability to make a real outbound call, and two concurrent
        ``POST /api/chat`` requests presenting the same ``{requestId, grant}``
        would both read ``consumed=False`` from their own snapshot and both
        redeem it — doubling every side effect a single human decision
        authorized. The conditional replace makes exactly one of them win.

        Retries a bounded number of times because a *different* concurrent write
        to the same message (the terminal assistant upsert, for instance) also
        invalidates the ETag without meaning the approval was spent. On re-read
        the record is examined again, so a genuine loser sees ``consumed=True``
        and returns False rather than retrying into a second redemption.
        Mirrors the existing CAS loops in ``set_generated_title_if_eligible`` and
        ``mutate_library_document_ids``.
        """
        from azure.core import MatchConditions
        from azure.cosmos.exceptions import (
            CosmosAccessConditionFailedError,
            CosmosBatchOperationError,
            CosmosResourceNotFoundError,
        )

        session = await self._owned_session(user_id, session_id)
        self._assert_child_id(message_id)
        for _attempt in range(3):
            try:
                raw = await self._messages.read_item(
                    item=message_id, partition_key=session_id
                )
            except CosmosResourceNotFoundError:
                return False
            if raw.get("userId") != user_id or raw.get("sessionId") != session_id:
                return False
            approvals = raw.get("pendingApprovals") or []
            index = next(
                (
                    position
                    for position, record in enumerate(approvals)
                    if isinstance(record, dict) and record.get("id") == request_id
                ),
                None,
            )
            if index is None:
                return False
            if approvals[index].get("consumed") is True:
                return False
            try:
                patches = [
                    {"op": "set", "path": f"/pendingApprovals/{index}/consumed", "value": True}
                ]
                if session.deletionProtocol == 1:
                    await self._fenced_batch(self._messages, session, [
                        ("patch", (message_id, patches), {"if_match_etag": require_etag(raw)})
                    ])
                    return True
                await self._messages.patch_item(
                    item=message_id,
                    partition_key=session_id,
                    patch_operations=[
                        {
                            "op": "set",
                            "path": f"/pendingApprovals/{index}/consumed",
                            "value": True,
                        }
                    ],
                    etag=raw.get("_etag"),
                    match_condition=MatchConditions.IfNotModified,
                )
                return True
            except CosmosAccessConditionFailedError:
                continue
            except CosmosBatchOperationError as exc:
                if batch_failed_at(exc, 1, 404):
                    return False
                if batch_failed_at(exc, 1, 412):
                    continue
                raise
        # Bounded retries exhausted under sustained contention: deny. An
        # approval we cannot prove we spent must not authorize a call.
        return False

    async def list_messages(self, user_id: str, session_id: str) -> list[Message]:
        await self._owned_session(user_id, session_id)
        query = (
            "SELECT * FROM c WHERE c.sessionId = @sid "
            "AND NOT IS_DEFINED(c.kind) ORDER BY c.createdAt ASC"
        )
        params = [{"name": "@sid", "value": session_id}]
        items = []
        async for doc in self._messages.query_items(
            query=query, parameters=params, partition_key=session_id
        ):
            if doc.get("userId") != user_id or doc.get("sessionId") != session_id:
                raise DeletionIntegrityError("Message ownership mismatch")
            items.append(Message.model_validate(doc))
        return items

    async def clear_messages(self, user_id: str, session_id: str) -> None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        session = await self._owned_session(user_id, session_id)
        await self.invalidate_chat_turn(user_id, session_id)
        if session.deletionProtocol == 1:
            await self._clear_workflow_checkpoints(user_id, session)
        query = (
            "SELECT c.id FROM c WHERE c.sessionId = @sid AND NOT IS_DEFINED(c.kind)"
        )
        params = [{"name": "@sid", "value": session_id}]
        async for doc in self._messages.query_items(
            query=query, parameters=params, partition_key=session_id
        ):
            if session.deletionProtocol == 1:
                await self._fenced_delete(self._messages, session, doc["id"])
                continue
            try:
                await self._messages.delete_item(item=doc["id"], partition_key=session_id)
            except CosmosResourceNotFoundError:
                continue  # already gone (concurrent clear/delete) -- idempotent

    async def add_document(self, user_id: str, document: Document) -> Document:
        session = await self._owned_session(user_id, document.sessionId)
        document.userId = user_id
        if session.deletionProtocol == 1:
            self._assert_child_id(document.id)
            await self._fenced_batch(
                self._documents, session, [("create", (self._to_doc(document),), {})]
            )
        else:
            await self._documents.create_item(self._to_doc(document))
        return document

    async def list_documents(self, user_id: str, session_id: str) -> list[Document]:
        await self._owned_session(user_id, session_id)
        query = (
            "SELECT * FROM c WHERE c.sessionId = @sid "
            "AND NOT IS_DEFINED(c.kind) ORDER BY c.createdAt ASC"
        )
        params = [{"name": "@sid", "value": session_id}]
        items = []
        async for doc in self._documents.query_items(
            query=query, parameters=params, partition_key=session_id
        ):
            if doc.get("userId") != user_id or doc.get("sessionId") != session_id:
                raise DeletionIntegrityError("Document ownership mismatch")
            items.append(Document.model_validate(doc))
        return items

    async def get_document(
        self, user_id: str, session_id: str, document_id: str
    ) -> Document | None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        await self._owned_session(user_id, session_id)
        self._assert_child_id(document_id)
        try:
            doc = await self._documents.read_item(
                item=document_id, partition_key=session_id
            )
        except CosmosResourceNotFoundError:
            return None
        document = Document.model_validate(doc)
        # Defense in depth: the partition already scopes to the owned session,
        # but never return a doc whose denormalized owner doesn't match.
        if document.userId != user_id:
            return None
        return document

    async def delete_document(
        self, user_id: str, session_id: str, document_id: str
    ) -> None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        session = await self._owned_session(user_id, session_id)
        self._assert_child_id(document_id)
        if session.deletionProtocol == 1:
            await self._fenced_delete(self._documents, session, document_id)
            return
        try:
            await self._documents.delete_item(
                item=document_id, partition_key=session_id
            )
        except CosmosResourceNotFoundError:
            return
