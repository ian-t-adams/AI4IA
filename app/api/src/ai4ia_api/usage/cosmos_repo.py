# pyright: reportArgumentType=false, reportCallIssue=false
# ^ Azure Cosmos SDK typing friction, not real defects: container.query_items's
#   `parameters` is typed list[dict[str, object]], but our list[dict[str, str]]
#   literals are rejected by list/dict invariance, which also makes the query_items
#   overloads fail to resolve. The queries are correct at runtime. Scoped to this
#   Cosmos repo module so the rules stay active everywhere else.
"""Cosmos DB (NoSQL) usage ledger using AAD (managed identity) auth.

Container ``usage`` (PK ``/userId``) is created by infra/modules/data.bicep. The
api managed identity already holds the Cosmos Built-in Data Contributor role, so
no extra RBAC is required. Azure SDKs are imported lazily so the app and tests
run without them installed.

Resilience: a missing container or a transient write failure must not break the
chat path. ``record`` lets exceptions propagate to the service, which shields and
logs them; ``summarize`` degrades to an empty summary if the container is absent.
"""
from __future__ import annotations

from datetime import datetime

from ..hard_quota.models import CONTROL_PARTITION, ROLLOUT_KIND, STATE_ID, STATE_KIND
from .models import ROLLUP_FIELDS, UsageRecord, UsageRollupRow, UsageSummary, summarize_records
from .repository import UsageRecordConflict

#: Projected ``SELECT`` list for the admin rollup scan, derived from the field
#: tuple the row type owns so the query and the parser can never drift.
_ROLLUP_SELECT = ", ".join(f"c.{field}" for field in ROLLUP_FIELDS)

# Legacy usage rows have no kind. Exclude both the reserved identity and kind,
# including a damaged coordination document whose discriminator was lost, and
# the operator rollout records in their control partition (by partition or kind).
_USAGE_ONLY = (
    f"c.id != '{STATE_ID}' AND c.userId != '{CONTROL_PARTITION}' AND "
    f"(NOT IS_DEFINED(c.kind) OR (c.kind != '{STATE_KIND}' AND c.kind != '{ROLLOUT_KIND}'))"
)


class CosmosUsageRepository:
    async def list_for_user(
        self, user_id: str, *, since: datetime, through: datetime,
    ) -> list[UsageRecord]:
        query = (
            f"SELECT * FROM c WHERE {_USAGE_ONLY} AND c.userId = @uid "
            "AND c.createdAt >= @since AND c.createdAt <= @through ORDER BY c.createdAt DESC"
        )
        return [
            UsageRecord.model_validate(raw)
            async for raw in self._usage.query_items(
                query=query, partition_key=user_id, parameters=[
                    {"name": "@uid", "value": user_id},
                    {"name": "@since", "value": since.isoformat()},
                    {"name": "@through", "value": through.isoformat()},
                ],
            )
        ]

    def __init__(self, endpoint: str, database: str) -> None:
        from azure.cosmos.aio import CosmosClient
        from azure.identity.aio import DefaultAzureCredential

        self._credential = DefaultAzureCredential()
        self._client = CosmosClient(endpoint, credential=self._credential)
        db = self._client.get_database_client(database)
        self._usage = db.get_container_client("usage")

    async def close(self) -> None:
        await self._client.close()
        await self._credential.close()

    async def record(self, record: UsageRecord) -> None:
        await self._usage.create_item(record.model_dump(mode="json"))

    async def record_once(self, record: UsageRecord) -> bool:
        from azure.cosmos.exceptions import CosmosResourceExistsError

        body = record.model_dump(mode="json")
        try:
            await self._usage.create_item(body)
            return True
        except CosmosResourceExistsError:
            existing = await self._usage.read_item(item=record.id, partition_key=record.userId)
        if (
            not isinstance(existing, dict)
            or not set(body).issubset(existing)
            or UsageRecord.model_validate(existing) != record
        ):
            raise UsageRecordConflict("Usage operation identity has different accounting.")
        return False

    async def summarize(
        self, user_id: str, *, since: datetime, since_days: int, now: datetime
    ) -> UsageSummary:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        query = (
            f"SELECT * FROM c WHERE {_USAGE_ONLY} AND c.userId = @uid AND c.createdAt >= @since "
            "ORDER BY c.createdAt DESC"
        )
        params = [
            {"name": "@uid", "value": user_id},
            {"name": "@since", "value": since.isoformat()},
        ]
        try:
            records = [
                UsageRecord.model_validate(doc)
                async for doc in self._usage.query_items(query=query, parameters=params)
            ]
        except CosmosResourceNotFoundError:
            records = []
        return summarize_records(
            user_id, records, since_days=since_days, from_time=since, to_time=now
        )

    async def query_records(
        self, *, since: datetime, now: datetime, limit: int
    ) -> list[UsageRecord]:
        """Admin-only cross-partition window scan, capped at ``limit`` rows.

        ``TOP`` bounds the RU a single dashboard request can consume; ordering
        newest-first means the cap drops the oldest rows when a window overflows.
        A missing container degrades to an empty list (best-effort), never a 500.
        """
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        query = (
            f"SELECT TOP {int(limit)} * FROM c "
            f"WHERE {_USAGE_ONLY} AND c.createdAt >= @since AND c.createdAt <= @now "
            "ORDER BY c.createdAt DESC"
        )
        params = [
            {"name": "@since", "value": since.isoformat()},
            {"name": "@now", "value": now.isoformat()},
        ]
        try:
            return [
                UsageRecord.model_validate(doc)
                async for doc in self._usage.query_items(query=query, parameters=params)
            ]
        except CosmosResourceNotFoundError:
            return []

    async def query_rollup_rows(
        self, *, since: datetime, now: datetime, limit: int
    ) -> list[UsageRollupRow]:
        """Same bounded admin scan as :meth:`query_records`, but *projected*.

        Identical filter, ordering and ``TOP`` cap, so the RU shape and
        truncation semantics are unchanged — only the shape of each row differs:
        the ``SELECT`` names the sixteen fields the rollups read instead of ``*``,
        so ten unread fields per document (``id``, ``sessionId``, ``target``,
        ``usageComplete``, ``calls``, ``currency``, the three price snapshot
        fields, ``correlationId``) never cross the wire or get materialized.
        """
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        query = (
            f"SELECT TOP {int(limit)} {_ROLLUP_SELECT} FROM c "
            f"WHERE {_USAGE_ONLY} AND c.createdAt >= @since AND c.createdAt <= @now "
            "ORDER BY c.createdAt DESC"
        )
        params = [
            {"name": "@since", "value": since.isoformat()},
            {"name": "@now", "value": now.isoformat()},
        ]
        try:
            return [
                UsageRollupRow.from_document(doc)
                async for doc in self._usage.query_items(query=query, parameters=params)
            ]
        except CosmosResourceNotFoundError:
            return []

    async def list_for_session(
        self, user_id: str, session_id: str, *, limit: int
    ) -> list[UsageRecord]:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        query = (
            f"SELECT TOP {max(1, int(limit))} * FROM c "
            f"WHERE {_USAGE_ONLY} AND c.userId = @uid AND c.sessionId = @sid "
            "ORDER BY c.createdAt DESC"
        )
        params = [
            {"name": "@uid", "value": user_id},
            {"name": "@sid", "value": session_id},
        ]
        try:
            return [
                UsageRecord.model_validate(doc)
                async for doc in self._usage.query_items(query=query, parameters=params)
            ]
        except CosmosResourceNotFoundError:
            return []
