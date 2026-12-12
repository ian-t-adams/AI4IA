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
from ._vendor import gwtrace
from .trace_summary import (
    SERVICE_TIERS,
    CostEvidence,
    Decision,
    DecisionOutcome,
    DecisionType,
    Outcome,
    PromptCache,
    SpanKind,
    SummarySpan,
    Surface,
    TokenEvidence,
    best_effort,
    collect_trace,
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

    def inject() -> None:
        _PROPAGATOR.inject(carrier, context=context)
        active = trace.get_current_span(context).get_span_context()
        if active.is_valid:
            # The shared helper formats IDs; the existing OTel propagator owns
            # sampling flags and tracestate, including sampled-out requests.
            parent = gwtrace.new_traceparent(
                trace.format_trace_id(active.trace_id), trace.format_span_id(active.span_id),
            )
            carrier["traceparent"] = parent[:-2] + f"{active.trace_flags:02x}"

    best_effort(inject)
    return {**headers, **carrier}


@contextmanager
def gateway_http_scope(enabled: bool) -> Iterator[None]:
    if enabled:
        with suppress_http_instrumentation():
            yield
    else:
        yield


def _enrich_gateway_response(span: GatewaySpan, response: httpx.Response) -> None:
    from .gateway.response_metadata import gateway_header_values

    exchange = span._exchange
    if exchange is None:
        return
    held = {"x-gw-end-user", "x-gw-session", "x-gw-feature"}
    allowed = tuple(
        name for name in (*gwtrace.STRING_HEADERS, *gwtrace.INT_HEADERS, *gwtrace.USAGE_HEADERS)
        if name not in held
    )
    headers = gateway_header_values(
        response.headers, additional=(*allowed, "x-gw-service-tier", "x-gw-cost-micro-usd"),
    )
    for name in (*gwtrace.S7P_TIMING_HEADERS, "server-timing"):
        if (value := response.headers.get(name)) is not None and len(value) <= 1024:
            headers[name] = value
    error = response.headers.get("x-gw-error")
    if error in _GATEWAY_ERROR_CODES:
        headers["x-gw-error"] = error
    # Header-only facts: never feed response bodies or stream frames into the
    # vendor's optional body buffers.
    headers["content-type"] = response.headers.get("content-type", "")
    attributes = exchange.observe_response(response.status_code, headers)
    for name, value in attributes.items():
        if isinstance(value, (str, bool)) or (
            type(value) in (int, float) and 0 <= value < 2**53
        ):
            span.attribute(name, value)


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
        self.tool_kinds: list[str] | None = None
        self.service_tier: str | None = None
        self.response_id: str | None = None
        self.prompt_cache: PromptCache | None = None
        self.cost: CostEvidence | None = None
        self.decisions: list[Decision] = []
        self.usage = TokenEvidence()
        self.outcome: Outcome = "unknown"
        self._collect = None
        self._exchange: gwtrace.Exchange | None = None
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
                active = self.span.get_span_context()
                self._exchange = best_effort(lambda: gwtrace.Exchange(
                    trace_id=trace.format_trace_id(active.trace_id),
                    span_id=trace.format_span_id(active.span_id),
                ))
                if self._exchange is not None:
                    self._exchange.started_at = timestamp(self.started_ns).isoformat().replace("+00:00", "Z")
                    self._collect = best_effort(lambda: reserve_span(active))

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
            self.http_status = response.status_code
            self._apim = bool(response.headers.get("apim-request-id"))
            self.attribute("http.response.status_code", response.status_code)
            if self._exchange is not None:
                self._exchange.bytes_out = _byte_length(response.headers.get("content-length"))
                try:
                    self._exchange.bytes_in = _byte_length(response.request.headers.get("content-length"))
                except RuntimeError:  # httpx.Response can have no attached request
                    self._exchange.bytes_in = None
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
            write = self._collect
            best_effort(lambda: write(self._summary_span()))
        best_effort(span.end)
        self.span = None

    def _summary_span(self) -> SummarySpan:
        exchange = self._exchange
        if exchange is None:
            raise RuntimeError("No shared exchange for a collected span.")
        values = {
            "input_tokens": self.usage.inputTokens, "output_tokens": self.usage.outputTokens,
            "input_tokens_details": {"cached_tokens": self.usage.cachedTokens},
            "cache_write_tokens": self.usage.cacheWriteTokens,
            "output_tokens_details": {"reasoning_tokens": self.usage.reasoningTokens},
        }
        exchange.attributes.update(gwtrace.usage_attributes(values, self.service_tier))
        exchange.response_id = self.response_id
        exchange.finish(outcome=self.outcome)
        # finish() consumes only vendor-owned response state; AI4IA already
        # validated the provider response ID without retaining any body.
        exchange.response_id = self.response_id
        body = exchange.summary_span(
            name=self.name,
            parent_span_id=trace.format_span_id(self._parent.span_id) if self._parent.is_valid else None,
        )
        body.update({
            "kind": self.kind, "operation": self.operation, "model": self.model or self.response_model,
            "decisions": [decision.model_dump() for decision in self.decisions],
            "toolKinds": self.tool_kinds,
            "serviceTier": self.service_tier or (
                body["serviceTier"] if body["serviceTier"] in SERVICE_TIERS else None
            ),
            "promptCache": self.prompt_cache.model_dump() if self.prompt_cache is not None else None,
            "errorLayer": ("apim_or_backend" if self._apim else "s7p_or_ingress")
            if self._outbound and self.outcome == "error" else None,
        })
        if body["cost"]["status"] not in {"priced", "unpriced", "unknown"}:
            body["cost"] = self.cost.model_dump() if self.cost is not None else None
        body["usage"] = {name: count(value) for name, value in body["usage"].items()}
        body["gateway"]["xGwAttempts"] = count(body["gateway"]["xGwAttempts"])
        if body["cost"] is not None:
            body["cost"]["microUsd"] = count(body["cost"]["microUsd"])
        if body["timing"] is not None:
            body["timing"] = {
                name: value if name == "upstreamIncomplete" else (
                    int(value) if type(value) in (int, float) and 0 <= value < 2**53 else None
                )
                for name, value in body["timing"].items()
            }
        return SummarySpan.model_validate(body)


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
