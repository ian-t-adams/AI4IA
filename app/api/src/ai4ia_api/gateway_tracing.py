"""Application-owned tracing at the gateway transport and governance boundaries."""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from contextlib import contextmanager, nullcontext
from functools import wraps
from typing import Any, ParamSpec, TypeVar
from urllib.parse import urlsplit

import httpx
from opentelemetry import trace
from opentelemetry.instrumentation.utils import is_instrumentation_enabled, suppress_http_instrumentation
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.types import ASGIApp, Receive, Scope, Send

from . import logging_setup
from .trace_summary import (
    CostEvidence,
    Decision,
    DecisionOutcome,
    DecisionType,
    GatewayEvidence,
    Outcome,
    PromptCache,
    SpanKind,
    SummarySpan,
    Surface,
    TimingEvidence,
    TokenEvidence,
    best_effort,
    collect_trace,
    elapsed_ms,
    reserve_span,
    timestamp,
)

INSTRUMENTATION_NAME = "ai4ia_api.gateway"
_PROPAGATOR = TraceContextTextMapPropagator()
_GATEWAY_ERROR_CODES = frozenset({
    "content_understanding_disabled", "caller_not_authorized", "operation_not_enabled",
    "unsupported_query", "unexpected_body", "length_required", "request_too_large",
    "unsupported_media_type", "unsupported_content_encoding", "upstream_unavailable",
    "upstream_timeout", "model_operation_not_enabled", "content_length_required",
    "multipart_required", "transcription_disabled",
})
_P = ParamSpec("_P")
_R = TypeVar("_R")


def count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < 2**53 else None


def _byte_length(value: str | None) -> int | None:
    return count(int(value)) if value and len(value) <= 16 and value.isascii() and value.isdigit() else None


def inject_trace_headers(
    headers: dict[str, str], span: trace.Span | None = None,
) -> dict[str, str]:
    """Propagate trace context only, never baggage or identity headers."""
    if not logging_setup.gateway_tracing_enabled() or not is_instrumentation_enabled():
        return headers
    carrier: dict[str, str] = {}
    context = trace.set_span_in_context(span) if span is not None else None
    best_effort(lambda: _PROPAGATOR.inject(carrier, context=context))
    return {**headers, **carrier}


@contextmanager
def gateway_http_scope(enabled: bool) -> Iterator[None]:
    if enabled:
        with suppress_http_instrumentation():
            yield
    else:
        yield


def _enrich_gateway_response(_span: GatewaySpan, _response: httpx.Response) -> None:
    """Reserved seam for the shared gateway response-header enricher."""


class GatewaySpan:
    """One owned observation feeds both OTel and the independently sampled receipt."""

    def __init__(
        self,
        name: str,
        kind: SpanKind,
        attributes: dict[str, str],
        *,
        enabled: bool,
        instrumentation: str = INSTRUMENTATION_NAME,
        version: str | None = None,
    ) -> None:
        self.span: trace.Span | None = None
        self.name = name
        self.kind: SpanKind = kind
        self.operation = attributes.get("gen_ai.operation.name") or attributes.get("mcp.method.name")
        self.model = attributes.get("gen_ai.request.model")
        self.response_model: str | None = None
        self.started_ns = time.time_ns()
        self.http_status: int | None = None
        self.gateway = GatewayEvidence()
        self.gw_error: str | None = None
        self.tool_kinds: list[str] | None = None
        self.service_tier: str | None = None
        self.response_id: str | None = None
        self.bytes_in: int | None = None
        self.bytes_out: int | None = None
        self.prompt_cache: PromptCache | None = None
        self.timing: TimingEvidence | None = None
        self.cost: CostEvidence | None = None
        self.decisions: list[Decision] = []
        self.usage = TokenEvidence()
        self.outcome: Outcome = "unknown"
        self._collect = None
        self._parent = trace.INVALID_SPAN_CONTEXT
        self._outbound = False
        self._apim = False
        if enabled and is_instrumentation_enabled():
            self._parent = trace.get_current_span().get_span_context()
            self.span = best_effort(lambda: trace.get_tracer(instrumentation, version).start_span(
                name, attributes=attributes, start_time=self.started_ns,
                kind=trace.SpanKind.INTERNAL if kind in {"other", "decision"} else trace.SpanKind.CLIENT,
            ))
            if self.span is not None and kind != "other" and logging_setup.gateway_tracing_enabled():
                self._collect = reserve_span(self.span.get_span_context())

    def target(self, url: str) -> None:
        if self.span is None or not logging_setup.gateway_tracing_enabled():
            return

        def annotate() -> None:
            parsed = urlsplit(url)
            host = parsed.hostname
            if host and re.fullmatch(r"[a-zA-Z0-9.:-]{1,253}", host):
                self._outbound = True
                self.attribute("server.address", host)
                port = parsed.port or {"https": 443, "http": 80, "wss": 443, "ws": 80}.get(parsed.scheme)
                if port:
                    self.attribute("server.port", port)

        best_effort(annotate)

    def attribute(self, name: str, value: str | bool | int | float | tuple[str, ...]) -> None:
        span = self.span
        if span is not None:
            best_effort(lambda: span.set_attribute(name, value))

    def response(self, response: httpx.Response) -> None:
        if self.span is None or not logging_setup.gateway_tracing_enabled():
            return

        def annotate() -> None:
            from .gateway.response_metadata import gateway_header_values

            self.http_status = response.status_code
            self._apim = bool(response.headers.get("apim-request-id"))
            self.attribute("http.response.status_code", response.status_code)
            self.bytes_out = _byte_length(response.headers.get("content-length"))
            try:
                self.bytes_in = _byte_length(response.request.headers.get("content-length"))
            except RuntimeError:  # httpx.Response can have no attached request
                self.bytes_in = None
            known = gateway_header_values(response.headers, additional=("x-gw-operation", "x-gw-attempts"))
            self.gateway = GatewayEvidence(
                xGwRequestId=known.get("x-gw-request-id"), apimRequestId=known.get("apim-request-id"),
                xGwPartition=known.get("x-gw-partition"), xGwModel=known.get("x-gw-model"),
                xGwOperation=known.get("x-gw-operation"),
                xGwAttempts=_byte_length(known.get("x-gw-attempts")),
            )
            error = response.headers.get("x-gw-error")
            self.gw_error = error if error in _GATEWAY_ERROR_CODES else None
            _enrich_gateway_response(self, response)

        best_effort(annotate)

    def decision(self, type_: DecisionType, outcome: DecisionOutcome) -> None:
        span = self.span
        if span is not None and len(self.decisions) < 4:
            self.decisions.append(Decision(type=type_, outcome=outcome))
            best_effort(lambda: span.add_event(
                "ai4ia.decision", {"ai4ia.decision.type": type_, "ai4ia.decision.outcome": outcome},
            ))

    def error(self, kind: str) -> None:
        self.outcome = "cancelled" if kind == "cancelled" else "error"
        self.attribute("error.type", kind)
        span = self.span
        if span is not None:
            best_effort(lambda: span.set_status(trace.StatusCode.ERROR))

    def record_exception(self, exc: BaseException) -> None:
        if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
            self.error("cancelled")
        elif isinstance(exc, (httpx.TimeoutException, TimeoutError)):
            self.error("timeout")
        elif isinstance(exc, httpx.TransportError):
            self.error("transport")
        elif (status := self.http_status) is not None and status >= 400:
            self.error(str(status))
        else:
            self.error("execution")

    def finish(self) -> None:
        span = self.span
        if span is None:
            return
        if self._collect is not None:
            context = span.get_span_context()
            write = self._collect
            best_effort(lambda: write(SummarySpan(
                spanId=trace.format_span_id(context.span_id),
                parentSpanId=trace.format_span_id(self._parent.span_id) if self._parent.is_valid else None,
                name=self.name, kind=self.kind, operation=self.operation,
                model=self.model or self.response_model,
                startedAt=timestamp(self.started_ns), durationMs=elapsed_ms(self.started_ns),
                status=self.outcome, httpStatus=self.http_status, gwError=self.gw_error,
                gateway=self.gateway, usage=self.usage, decisions=self.decisions,
                toolKinds=self.tool_kinds, serviceTier=self.service_tier, responseId=self.response_id,
                bytesIn=self.bytes_in, bytesOut=self.bytes_out, promptCache=self.prompt_cache,
                timing=self.timing, cost=self.cost,
                errorLayer=("apim_or_backend" if self._apim else "s7p_or_ingress")
                if self._outbound and self.outcome == "error" else None,
            )))
        best_effort(span.end)
        self.span = None


@contextmanager
def client_operation(
    name: str, kind: SpanKind, url: str, attributes: dict[str, str], *, enabled: bool,
) -> Iterator[GatewaySpan]:
    observation = GatewaySpan(
        name, kind, attributes, enabled=enabled and logging_setup.gateway_tracing_enabled(),
    )
    observation.target(url)
    try:
        with (
            trace.use_span(observation.span, record_exception=False, set_status_on_exception=False)
            if observation.span is not None else nullcontext()
        ):
            yield observation
        if observation.outcome == "unknown":
            observation.outcome = "success"
    except BaseException as exc:
        observation.record_exception(exc)
        raise
    finally:
        observation.finish()


@contextmanager
def request_trace(name: str, *, surface: Surface = "unknown", job: str | None = None) -> Iterator[None]:
    if not logging_setup.gateway_tracing_enabled():
        yield
        return
    observation = GatewaySpan(name, "other", {}, enabled=True)
    span = observation.span
    if span is None:
        yield
        return
    try:
        with (
            trace.use_span(span, record_exception=False, set_status_on_exception=False),
            collect_trace(name, span.get_span_context(), observation.started_ns, surface, job),
        ):
            yield
    except BaseException as exc:
        observation.record_exception(exc)
        raise
    finally:
        observation.finish()


def traced_background(
    name: str, *, surface: Surface, job: str,
) -> Callable[[Callable[_P, Awaitable[_R]]], Callable[_P, Coroutine[Any, Any, _R]]]:
    def decorate(operation: Callable[_P, Awaitable[_R]]) -> Callable[_P, Coroutine[Any, Any, _R]]:
        @wraps(operation)
        async def run(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            with request_trace(name, surface=surface, job=job):
                return await operation(*args, **kwargs)

        return run

    return decorate


class TraceSummaryMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in {"http", "websocket"}:
            path = scope["path"]
            for prefix, surface in _SURFACES:
                if path == prefix or path.startswith(prefix + "/"):
                    with request_trace(f"ai4ia.{surface}", surface=surface):
                        await self.app(scope, receive, send)
                    return
        await self.app(scope, receive, send)


_SURFACES: tuple[tuple[str, Surface], ...] = (
    ("/api/chat", "chat"), ("/api/images", "chat"), ("/api/voice", "voice"),
    ("/api/library", "library"), ("/api/workflows", "workflow"), ("/api/agents", "agent"),
)


def record_decision(type_: DecisionType, outcome: DecisionOutcome) -> None:
    if not logging_setup.gateway_tracing_enabled():
        return

    def record() -> None:
        span = GatewaySpan(f"ai4ia.{type_}", "decision", {}, enabled=True)
        span.decision(type_, outcome)
        span.outcome = "success"
        span.finish()

    best_effort(record)
