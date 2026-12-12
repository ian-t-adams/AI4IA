"""Owner-private, metadata-only views over retained receipts and the usage ledger."""
from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .sessions.repository import SessionNotFoundError, SessionRepository
from .library.repository import DocumentLibraryRepository
from .usage.models import UsageRecord
from .usage.repository import UsageRepository

ACTIVITY_DAYS = 90
LEDGER_LIMIT = 100
# Container-backed sources. Voice (Voice Live / published / avatar sessions) and
# workflow (interactive, durable and scheduled runs) receipts are persisted as
# assistant messages, so the "message" source covers chat, voice and workflow.
Source = Literal["message", "library", "ledger"]
Surface = Literal["chat", "voice", "workflow", "library", "usage"]
Count = Annotated[int, Field(strict=True, ge=0, le=2**53 - 1)]


class TraceMetadata(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)

    @field_validator("*", mode="before")
    @classmethod
    def safe_metadata_strings(cls, value: Any) -> Any:
        if isinstance(value, str) and not re.fullmatch(r"[A-Za-z0-9_.:/@+-]{1,160}", value):
            return None
        return value


class TraceGateway(TraceMetadata):
    xGwRequestId: str | None = None
    apimRequestId: str | None = None
    xGwPartition: str | None = None
    xGwModel: str | None = None
    xGwOperation: str | None = None
    xGwBackend: str | None = None
    xGwRegion: str | None = None
    xGwAttempts: Count | None = None
    xGwOperationId: str | None = None
    xGwSubscription: str | None = None


class TraceUsage(TraceMetadata):
    inputTokens: Count | None = None
    outputTokens: Count | None = None
    cachedTokens: Count | None = None
    reasoningTokens: Count | None = None
    cacheWriteTokens: Count | None = None


class TraceDecision(TraceMetadata):
    type: str | None = None
    outcome: str | None = None

    @field_validator("type", mode="before")
    @classmethod
    def known_type(cls, value: Any) -> str | None:
        if value is None:
            return None
        return value if isinstance(value, str) and value in {
            "approval", "safety", "delegation", "quota", "fallback", "grounding",
        } else "other"


class TraceCost(TraceMetadata):
    microUsd: Count | None = None
    status: Literal["priced", "unpriced", "unknown"] | None = None
    reason: str | None = None
    pricingId: str | None = None
    source: Literal["gateway", "gateway_rate_card", "app_estimate", "unknown"] | None = None

    @field_validator("reason", mode="before")
    @classmethod
    def safe_reason(cls, value: Any) -> str | None:
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", value) else None

    @model_validator(mode="after")
    def only_priced_amount(self) -> TraceCost:
        if self.status != "priced":
            self.microUsd = None
        return self


class TracePromptCache(TraceMetadata):
    set: bool | None = None
    mode: str | None = None
    ttl: str | None = None

    @field_validator("mode", "ttl", mode="before")
    @classmethod
    def safe_token(cls, value: Any) -> str | None:
        return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", value) else None


class TraceTiming(TraceMetadata):
    apimMs: Count | None = None
    upstreamMs: Count | None = None
    s7pTotalMs: Count | None = None
    s7pQueueMs: Count | None = None
    s7pProcessMs: Count | None = None
    upstreamIncomplete: bool | None = None


class TraceSpan(TraceMetadata):
    spanId: str | None = None
    parentSpanId: str | None = None
    name: str | None = None
    kind: Literal["model", "tool", "mcp", "gateway", "decision", "other"] | None = None
    operation: str | None = None
    model: str | None = None
    startedAt: datetime | None = None
    durationMs: Count | None = None
    status: str | None = None
    httpStatus: int | None = None
    gwError: str | None = None
    gateway: TraceGateway | None = None
    usage: TraceUsage | None = None
    decisions: list[TraceDecision] | None = Field(default=None, max_length=4)
    toolKinds: list[str] | None = None
    cost: TraceCost | None = None
    serviceTier: str | None = None
    responseId: str | None = None
    bytesIn: Count | None = None
    bytesOut: Count | None = None
    promptCache: TracePromptCache | None = None
    timing: TraceTiming | None = None
    errorLayer: str | None = None

    @field_validator("toolKinds", mode="before")
    @classmethod
    def safe_tool_kinds(cls, value: Any) -> list[str] | None:
        if not isinstance(value, list):
            return None
        return [
            item for item in value[:16]
            if isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", item)
        ]


class TraceSummary(TraceMetadata):
    # Unknown optional fields are intentionally ignored at this output boundary.
    schema_: Literal["gwtrace.summary/v1", "ai4ia.traceSummary/v1"] = Field(alias="schema")
    traceId: str = Field(pattern=r"^[a-fA-F0-9]{32}$")
    rootSpanName: str | None = None
    surface: str | None = None
    job: str | None = None
    runId: str | None = None
    startedAt: datetime | None = None
    durationMs: Count | None = None
    outcome: Literal["success", "error", "cancelled", "unknown"] | None = None
    spans: list[TraceSpan] = Field(default_factory=list, max_length=32)
    spansTruncated: bool = False


class LedgerValues(BaseModel):
    source: Literal["usage ledger"] = "usage ledger"
    records: int = 0
    truncated: bool = False
    inputTokens: int | None = None
    outputTokens: int | None = None
    totalTokens: int | None = None
    usageComplete: bool | None = None
    costMicroUsd: int | None = None
    currency: str = "USD"


class ActivityAction(BaseModel):
    id: str = Field(max_length=256, pattern=r"^(message|library|ledger):[A-Za-z0-9_.:-]+$")
    createdAt: datetime
    surface: str
    model: str | None = None
    operation: str | None = None
    status: str | None = None
    durationMs: int | None = None
    traceSummary: TraceSummary | None = None
    ledger: LedgerValues = Field(default_factory=LedgerValues)


class ActivityPage(BaseModel):
    items: list[ActivityAction]
    nextCursor: str | None = None
    retainedSince: datetime
    through: datetime


class SourceRow(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    id: str = Field(max_length=256, pattern=r"^(message|library|ledger):[A-Za-z0-9_.:-]+$")
    createdAt: datetime
    surface: Surface = "chat"
    sessionId: str | None = None
    model: str | None = None
    status: str | None = None
    correlationId: str | None = None
    traceSummary: TraceSummary | None = None
    visible: bool = True


def message_surface(raw: dict[str, Any]) -> Surface:
    """Classify an assistant-message receipt as a workflow, voice or chat record."""
    runtime = (raw.get("executionReceipt") or {}).get("runtime") or {}
    if (
        raw.get("workflowRunId") or raw.get("workflowStepReceipts") or raw.get("hasWorkflowSteps")
        or runtime.get("workflowConfigSha256")
    ):
        return "workflow"
    return "voice" if raw.get("source") == "voice" else "chat"


def receipt_row(raw: dict[str, Any], source: Source) -> SourceRow:
    receipt = raw.get("executionReceipt") or {}
    runtime = receipt.get("runtime") or {}
    analysis = raw.get("analysis") or {}
    surface: Surface = (
        message_surface(raw) if source == "message" else "library" if source == "library" else "usage"
    )
    return SourceRow(
        id=f"{source}:{raw['id']}", createdAt=raw["createdAt"], surface=surface,
        sessionId=raw.get("sessionId"),
        model=safe_label(runtime.get("modelId") or raw.get("model") or analysis.get("model") or raw.get("analysisModel")),
        status=safe_label(receipt.get("status") or raw.get("status")),
        correlationId=receipt.get("correlationId") or raw.get("correlationId"),
        traceSummary=(
            receipt.get("traceSummary") if source == "message" else raw.get("traceSummary")
        ),
    )


def safe_label(value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:/@-]{1,160}", value) else None


class ActivityReader(Protocol):
    async def rows(
        self, user_id: str, since: datetime, through: datetime, *,
        before: tuple[datetime, str] | None = None, limit: int = 51,
        lookup: str | None = None, correlation: str | None = None,
        receipts_only: bool = False,
    ) -> list[SourceRow]: ...

    async def ledger(
        self, user_id: str, since: datetime, through: datetime, *,
        correlation: str | None = None, record_id: str | None = None,
    ) -> list[UsageRecord]: ...

    async def close(self) -> None: ...


class LocalActivityReader:
    def __init__(
        self, sessions: SessionRepository, library: DocumentLibraryRepository | None,
        usage: UsageRepository,
    ) -> None:
        self.sessions, self.library, self.usage = sessions, library, usage

    async def ledger(
        self, user_id: str, since: datetime, through: datetime, *,
        correlation: str | None = None, record_id: str | None = None,
    ) -> list[UsageRecord]:
        rows = await self.usage.list_for_user(user_id, since=since, through=through)
        return [
            row for row in rows
            if (correlation is None or row.correlationId == correlation)
            and (record_id is None or row.id == record_id)
        ][:LEDGER_LIMIT + 1]

    async def rows(
        self, user_id: str, since: datetime, through: datetime, *,
        before: tuple[datetime, str] | None = None, limit: int = 51,
        lookup: str | None = None, correlation: str | None = None,
        receipts_only: bool = False,
    ) -> list[SourceRow]:
        rows: list[SourceRow] = []
        for session in await self.sessions.list_sessions(user_id):
            try:
                messages = await self.sessions.list_messages(user_id, session.id)
            except SessionNotFoundError:
                continue  # Concurrent deletion must not resurface a child receipt.
            rows.extend(
                receipt_row(message.model_dump(mode="json"), "message")
                for message in messages
                if message.role.value == "assistant" and message.executionReceipt is not None
            )
        documents = await self.library.list_documents(user_id) if self.library else []
        rows.extend(
            receipt_row(document.model_dump(mode="json"), "library")
            for document in documents
        )
        if not receipts_only:
            rows.extend(
                receipt_row(record.model_dump(mode="json"), "ledger")
                for record in await self.usage.list_for_user(user_id, since=since, through=through)
            )
        rows = [
            row for row in rows if since <= row.createdAt <= through
            and (before is None or (row.createdAt, row.id) < before)
            and (lookup is None or row.id == lookup or (
                row.traceSummary is not None and row.traceSummary.traceId == lookup
            ))
            and (correlation is None or row.correlationId == correlation)
        ]
        return sorted(rows, key=lambda row: (row.createdAt, row.id), reverse=True)[:limit]

    async def close(self) -> None:
        pass


class CosmosActivityReader:
    """Only existing stores; projections never retrieve prompt/tool payloads.

    ``messages`` holds chat, voice and workflow (interactive, durable and
    scheduled) receipts; ``userDocuments`` holds library records; ``usage`` is
    the billing ledger.
    """

    def __init__(self, endpoint: str, database: str, sessions: SessionRepository) -> None:
        from azure.cosmos.aio import CosmosClient
        from azure.identity.aio import DefaultAzureCredential

        self.credential = DefaultAzureCredential()
        self.client = CosmosClient(endpoint, credential=self.credential)
        db = self.client.get_database_client(database)
        self.containers: dict[Source, Any] = {
            "message": db.get_container_client("messages"),
            "library": db.get_container_client("userDocuments"),
            "ledger": db.get_container_client("usage"),
        }
        self.sessions = sessions

    async def close(self) -> None:
        await self.client.close()
        await self.credential.close()

    async def rows(
        self, user_id: str, since: datetime, through: datetime, *,
        before: tuple[datetime, str] | None = None, limit: int = 51,
        lookup: str | None = None, correlation: str | None = None,
        receipts_only: bool = False,
    ) -> list[SourceRow]:
        rows: list[SourceRow] = []
        for source, container in self.containers.items():
            if receipts_only and source == "ledger":
                continue
            clauses = ["c.userId = @uid", "c.createdAt >= @since", "c.createdAt <= @through"]
            params: list[dict[str, Any]] = [
                {"name": "@uid", "value": user_id},
                {"name": "@since", "value": since.isoformat()},
                {"name": "@through", "value": through.isoformat()},
            ]
            trace = "c.executionReceipt.traceSummary" if source == "message" else "c.traceSummary"
            corr = "c.executionReceipt.correlationId" if source == "message" else "c.correlationId"
            if source == "message":
                clauses.append("c.role = 'assistant' AND IS_OBJECT(c.executionReceipt)")
            if source == "ledger":
                clauses.append("IS_STRING(c.model) AND IS_STRING(c.sessionId)")
            if before is not None:
                clauses.append(
                    "(c.createdAt < @before OR (c.createdAt = @before AND "
                    f"CONCAT('{source}:', c.id) < @beforeId))"
                )
                params.extend([
                    {"name": "@before", "value": before[0].isoformat().replace("+00:00", "Z")},
                    {"name": "@beforeId", "value": before[1]},
                ])
            if lookup is not None:
                clauses.append(f"(CONCAT('{source}:', c.id) = @lookup OR {trace}.traceId = @lookup)")
                params.append({"name": "@lookup", "value": lookup})
            if correlation is not None:
                clauses.append(f"{corr} = @correlation")
                params.append({"name": "@correlation", "value": correlation})
            projection = "c.id, c.userId, c.createdAt, c.status, "
            if source == "message":
                projection += (
                    "c.sessionId, c.source, c.workflowRunId, c.model, "
                    "IS_ARRAY(c.workflowStepReceipts) AS hasWorkflowSteps, "
                    "c.executionReceipt.runtime.workflowConfigSha256 AS workflowConfigSha256, "
                    "c.executionReceipt.runtime.modelId AS receiptModel, "
                    "c.executionReceipt.status AS receiptStatus, "
                    "c.executionReceipt.correlationId AS receiptCorrelation, "
                    "c.executionReceipt.traceSummary AS receiptTrace"
                )
            elif source == "library":
                projection += "c.traceSummary, c.analysis.model AS analysisModel, c.analysisModel AS legacyModel"
            else:
                projection += "c.sessionId, c.model, c.correlationId"
            query = (
                f"SELECT TOP {int(limit)} {projection} FROM c WHERE "
                + " AND ".join(clauses) + " ORDER BY c.createdAt DESC, c.id DESC"
            )
            kwargs: dict[str, Any] = {} if source == "message" else {"partition_key": user_id}
            async for raw in container.query_items(query=query, parameters=params, **kwargs):
                if raw.get("userId") != user_id:
                    continue
                if source == "message":
                    try:
                        await self.sessions.get_session(user_id, raw["sessionId"])
                    except SessionNotFoundError:
                        rows.append(SourceRow(
                            id=f"message:{raw['id']}", createdAt=raw["createdAt"], visible=False,
                        ))
                        continue
                raw["analysis"] = {"model": raw.get("analysisModel") or raw.get("legacyModel")}
                raw["executionReceipt"] = {
                    "runtime": {
                        "modelId": raw.get("receiptModel"),
                        "workflowConfigSha256": raw.get("workflowConfigSha256"),
                    },
                    "status": raw.get("receiptStatus"),
                    "correlationId": raw.get("receiptCorrelation"),
                    "traceSummary": raw.get("receiptTrace"),
                }
                rows.append(receipt_row(raw, source))
        return sorted(rows, key=lambda row: (row.createdAt, row.id), reverse=True)[:limit]

    async def ledger(
        self, user_id: str, since: datetime, through: datetime, *,
        correlation: str | None = None, record_id: str | None = None,
    ) -> list[UsageRecord]:
        clauses = [
            "c.userId = @uid", "c.createdAt >= @since", "c.createdAt <= @through",
            "IS_STRING(c.model)", "IS_STRING(c.sessionId)",
        ]
        params: list[dict[str, Any]] = [
            {"name": "@uid", "value": user_id},
            {"name": "@since", "value": since.isoformat()},
            {"name": "@through", "value": through.isoformat()},
        ]
        for key, value in (("correlationId", correlation), ("id", record_id)):
            if value is not None:
                clauses.append(f"c.{key} = @{key}")
                params.append({"name": f"@{key}", "value": value})
        query = (
            f"SELECT TOP {LEDGER_LIMIT + 1} * FROM c WHERE "
            + " AND ".join(clauses) + " ORDER BY c.createdAt DESC"
        )
        return [
            UsageRecord.model_validate(raw)
            async for raw in self.containers["ledger"].query_items(
                query=query, parameters=params, partition_key=user_id,
            ) if raw.get("userId") == user_id
        ]


def ledger_values(records: list[UsageRecord]) -> LedgerValues:
    truncated = len(records) > LEDGER_LIMIT
    records = records[:LEDGER_LIMIT]
    tokens_known = bool(records) and not truncated and all(
        row.usageKnown and row.usageComplete for row in records
    )
    cost_known = bool(records) and not truncated and all(
        row.costKnown and row.estCostMicroUsd is not None for row in records
    )

    def tokens(field: str) -> int | None:
        values = [getattr(row, field) for row in records]
        return sum(values) if tokens_known and all(value is not None for value in values) else None

    return LedgerValues(
        records=len(records), truncated=truncated,
        inputTokens=tokens("promptTokens"), outputTokens=tokens("completionTokens"),
        totalTokens=tokens("totalTokens"),
        usageComplete=all(row.usageComplete for row in records) if records else None,
        costMicroUsd=sum(row.estCostMicroUsd or 0 for row in records) if cost_known else None,
    )


async def action_for(
    reader: ActivityReader, user_id: str, row: SourceRow, since: datetime, through: datetime,
) -> ActivityAction:
    records = []
    if row.id.startswith("ledger:"):
        records = await reader.ledger(user_id, since, through, record_id=row.id[7:])
    elif row.correlationId is not None:
        records = await reader.ledger(user_id, since, through, correlation=row.correlationId)
        records = [record for record in records if record.sessionId == row.sessionId]
    trace = row.traceSummary
    return ActivityAction(
        id=row.id, createdAt=row.createdAt, surface=row.surface,
        model=row.model, operation=trace.rootSpanName if trace else None,
        status=trace.outcome if trace else row.status,
        durationMs=trace.durationMs if trace else None, traceSummary=trace,
        ledger=ledger_values(records),
    )


def encode_cursor(through: datetime, row: SourceRow) -> str:
    payload = json.dumps([through.isoformat(), row.createdAt.isoformat(), row.id]).encode()
    return base64.urlsafe_b64encode(payload).decode()


def decode_cursor(cursor: str) -> tuple[datetime, tuple[datetime, str]]:
    try:
        through, stamp, action_id = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        end, start = datetime.fromisoformat(through), datetime.fromisoformat(stamp)
        if (
            end.tzinfo is None or start.tzinfo is None or start > end
            or not isinstance(action_id, str) or len(action_id) > 256
            or not action_id.startswith(("message:", "library:", "ledger:"))
        ):
            raise ValueError
        return end, (start, action_id)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid Activity cursor.") from exc


def activity_window() -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    return now - timedelta(days=ACTIVITY_DAYS), now
