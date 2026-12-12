"""The content-free receipt contract and its bounded, request-local source."""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Annotated, Literal, Protocol, TypeVar

from opentelemetry.trace import SpanContext, format_trace_id
from pydantic import BaseModel, ConfigDict, Field, field_validator

TRACE_SUMMARY_SCHEMA = "gwtrace.summary/v1"
MAX_SPANS = 32
Outcome = Literal["success", "error", "cancelled", "unknown"]
SpanKind = Literal["model", "tool", "mcp", "gateway", "decision", "other"]
Surface = Literal["chat", "voice", "library", "agent", "workflow", "mcp", "job", "unknown"]
DecisionType = Literal["approval", "safety", "delegation", "quota", "fallback", "grounding"]
DecisionOutcome = Literal["approved", "required", "denied", "started", "blocked", "admitted"]
ErrorLayer = Literal["s7p_or_ingress", "apim_or_backend"]
_Id = Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
_Label = Annotated[str, Field(max_length=160)]
_Count = Annotated[int, Field(strict=True, ge=0, le=2**53 - 1)]
_CACHE_TOKEN_PATTERN = r"^[A-Za-z0-9_.:-]{1,32}$"
_CacheToken = Annotated[str, Field(pattern=_CACHE_TOKEN_PATTERN)]
_T = TypeVar("_T")
_logger = logging.getLogger(__name__)


class _Projection(BaseModel):
    # Forward-compatible reads must not retain unknown fields (including content).
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)


class GatewayEvidence(_Projection):
    xGwRequestId: _Label | None = None
    apimRequestId: _Label | None = None
    xGwPartition: _Label | None = None
    xGwModel: _Label | None = None
    xGwOperation: _Label | None = None
    xGwBackend: _Label | None = None
    xGwRegion: _Label | None = None
    xGwAttempts: _Count | None = None
    xGwOperationId: _Label | None = None
    xGwSubscription: _Label | None = None


class TokenEvidence(_Projection):
    inputTokens: _Count | None = None
    outputTokens: _Count | None = None
    cachedTokens: _Count | None = None
    reasoningTokens: _Count | None = None
    cacheWriteTokens: _Count | None = None


class PromptCache(_Projection):
    set: bool | None = None
    mode: _CacheToken | None = None
    ttl: _CacheToken | None = None

    @field_validator("mode", "ttl", mode="before")
    @classmethod
    def normalize_token(cls, value: object) -> str | None:
        return value if isinstance(value, str) and re.fullmatch(_CACHE_TOKEN_PATTERN, value) else None


class TimingEvidence(_Projection):
    apimMs: _Count | None = None
    upstreamMs: _Count | None = None
    s7pTotalMs: _Count | None = None
    s7pQueueMs: _Count | None = None
    s7pProcessMs: _Count | None = None
    upstreamIncomplete: bool | None = None


class CostEvidence(_Projection):
    microUsd: _Count | None = None
    status: Literal["priced", "unpriced", "unknown"]
    reason: _Label | None = None
    pricingId: _Label | None = None
    source: Literal["gateway", "gateway_rate_card", "app_estimate", "unknown"]


class Decision(_Projection):
    type: DecisionType
    outcome: DecisionOutcome


class SummarySpan(_Projection):
    spanId: _Id
    parentSpanId: _Id | None
    name: _Label
    kind: SpanKind
    operation: _Label | None
    model: _Label | None
    startedAt: datetime
    durationMs: _Count
    status: Outcome
    httpStatus: Annotated[int, Field(ge=100, le=599)] | None
    gwError: _Label | None
    gateway: GatewayEvidence
    usage: TokenEvidence
    decisions: list[Decision] = Field(max_length=4)
    toolKinds: list[_Label] | None = Field(default=None, max_length=16)
    serviceTier: _Label | None = None
    responseId: _Label | None = None
    bytesIn: _Count | None = None
    bytesOut: _Count | None = None
    promptCache: PromptCache | None = None
    timing: TimingEvidence | None = None
    errorLayer: ErrorLayer | None = None
    cost: CostEvidence | None = None


class TraceSummary(_Projection):
    model_config = ConfigDict(serialize_by_alias=True)

    schema_id: str = Field(alias="schema", json_schema_extra={"const": TRACE_SUMMARY_SCHEMA})
    traceId: str = Field(pattern=r"^[0-9a-f]{32}$")
    rootSpanName: _Label
    startedAt: datetime
    durationMs: _Count
    outcome: Outcome
    spans: list[SummarySpan] = Field(max_length=MAX_SPANS)
    spansTruncated: bool = Field(default=False, exclude_if=lambda value: not value)
    surface: Surface | None = None
    job: _Label | None = None
    runId: _Label | None = None

    @field_validator("schema_id")
    @classmethod
    def valid_schema(cls, value: str) -> str:
        if value != TRACE_SUMMARY_SCHEMA:
            raise ValueError("Unsupported trace summary schema.")
        return value


def best_effort(action: Callable[[], _T]) -> _T | None:
    try:
        return action()
    except Exception:  # noqa: BLE001 - only telemetry work, never the operation itself
        _logger.warning("Trace telemetry operation failed; continuing.")
        return None


def timestamp(start_ns: int) -> datetime:
    return datetime.fromtimestamp(start_ns / 1_000_000_000, timezone.utc)


def elapsed_ms(start_ns: int) -> int:
    return max(0, (time.time_ns() - start_ns) // 1_000_000)


def safe_run_id(value: str | None) -> str | None:
    return value if value is not None and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", value) else None


class TraceSummarySource(Protocol):
    def snapshot(self, outcome: Outcome) -> TraceSummary | None: ...


class _RequestCollector:
    def __init__(
        self, name: str, root: SpanContext, started_ns: int, surface: Surface, job: str | None,
    ) -> None:
        self.name = name
        self.root = root
        self.started_ns = started_ns
        self.surface: Surface = surface
        self.job = job
        self.entries: list[SummarySpan | None] = []
        self.truncated = False
        self.closed = False

    def reserve(self, context: SpanContext) -> int | None:
        if self.closed or not context.is_valid or context.trace_id != self.root.trace_id:
            return None
        if len(self.entries) >= MAX_SPANS:
            self.truncated = True
            return None
        self.entries.append(None)
        return len(self.entries) - 1

    def put(self, index: int, span: SummarySpan) -> None:
        if not self.closed:
            self.entries[index] = span

    def snapshot(self, outcome: Outcome) -> TraceSummary | None:
        spans = [span for span in self.entries if span is not None]
        if not spans:
            return None
        return TraceSummary(
            schema=TRACE_SUMMARY_SCHEMA, traceId=format_trace_id(self.root.trace_id),
            rootSpanName=self.name, startedAt=timestamp(self.started_ns),
            durationMs=elapsed_ms(self.started_ns), outcome=outcome, spans=spans,
            spansTruncated=self.truncated, surface=self.surface, job=self.job,
        )


_current: ContextVar[_RequestCollector | None] = ContextVar("trace_summary", default=None)


@contextmanager
def collect_trace(
    name: str, root: SpanContext, started_ns: int, surface: Surface, job: str | None,
) -> Iterator[None]:
    collector = _RequestCollector(name, root, started_ns, surface, job)
    token = _current.set(collector)
    try:
        yield
    finally:
        collector.closed = True
        _current.reset(token)


def reserve_span(context: SpanContext) -> Callable[[SummarySpan], None] | None:
    collector = _current.get()
    if collector is None:
        return None
    index = collector.reserve(context)
    if index is None:
        return None
    return lambda span: collector.put(index, span)


def current_summary(outcome: Outcome) -> TraceSummary | None:
    source: TraceSummarySource | None = _current.get()
    return best_effort(lambda: source.snapshot(outcome)) if source is not None else None


def summary_outcome(status: str) -> Outcome:
    if status in {"complete", "completed", "ready"}:
        return "success"
    if status in {"error", "failed"}:
        return "error"
    if status == "cancelled":
        return "cancelled"
    return "unknown"
