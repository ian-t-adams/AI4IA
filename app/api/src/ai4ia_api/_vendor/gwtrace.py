"""Shared gateway tracing helpers for OpenTelemetry GenAI spans (gwtrace).

Vendorable: standard library only, so other gateway consumers can copy this
file unchanged, pinned by ``VERSION`` and SHA-256. Spec: docs/gwtrace.md.

Three pieces:

* ``header_attributes`` maps gateway response headers to span attributes,
  following the gateway trace contract's OpenTelemetry table. An absent header
  leaves its attribute unset; nothing is ever defaulted to 0.
* ``Exchange`` reads one gateway exchange (request facts, headers, body or
  stream) into those attributes plus usage, without keeping any content.
* ``begin``/``end`` run a request-scoped collector that builds a
  ``gwtrace.summary/v1`` summary. It is fed by the app's own hooks, so it is
  complete whatever the export sampler drops.

Metadata only: no prompts, outputs, tool or MCP arguments, error text, URL
query strings, emails, UPNs or credentials.
"""
from __future__ import annotations

import contextvars
import datetime as _dt
import json
import re
import time
import uuid
from typing import Any

VERSION = "1.0.0"
SUMMARY_SCHEMA = "gwtrace.summary/v1"
MAX_SUMMARY_SPANS = 32
LONG_CONTEXT_INPUT_TOKENS = 272_000

SURFACES = frozenset({"chat", "voice", "library", "agent", "workflow", "mcp", "job", "unknown"})
SPAN_KINDS = frozenset({"model", "tool", "mcp", "gateway", "decision", "other"})
OUTCOMES = frozenset({"success", "error", "cancelled", "unknown"})

_MAX_BODY_BYTES = 8 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9._:/-]{1,128}")
_TOKEN = re.compile(r"[A-Za-z0-9._-]{1,64}")
_HEX32 = re.compile(r"[0-9a-f]{32}")
_CACHE_VALUE = re.compile(r"[A-Za-z0-9_.:-]{1,32}")
_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")
_TERMINAL_EVENTS = frozenset({"response.completed", "response.incomplete", "response.failed"})

# Gateway trace contract: response header -> span attribute (string values).
STRING_HEADERS = {
    "x-gw-request-id": "gateway.request_id",
    "apim-request-id": "gateway.apim_request_id",
    "x-gw-partition": "gateway.partition",
    "x-gw-operation": "gateway.operation",
    "x-gw-model": "gateway.model",
    "x-gw-backend": "gateway.backend",
    "x-gw-region": "gateway.region",
    "x-gw-subscription": "gateway.subscription",
    "x-gw-qualification": "gateway.qualification",
    "x-gw-operation-id": "gateway.operation_id",
    "x-gw-pricing-id": "gateway.pricing_id",
    "x-gw-cost-status": "gateway.cost.status",
    "x-gw-cost-reason": "gateway.cost.reason",
    "x-gw-end-user": "enduser.pseudo.id",
    "x-gw-session": "gateway.session",
    "x-gw-feature": "gateway.feature",
}
INT_HEADERS = {
    "x-gw-attempts": "gateway.attempts",
    "x-gw-upstream-content-length": "gateway.upstream_content_length",
}
# Non-streaming only; a stream's usage comes from the provider's terminal event.
USAGE_HEADERS = {
    "x-gw-usage-input-tokens": "gen_ai.usage.input_tokens",
    "x-gw-usage-cached-input-tokens": "gen_ai.usage.cache_read.input_tokens",
    "x-gw-usage-cache-write-tokens": "gen_ai.usage.cache_creation.input_tokens",
    "x-gw-usage-output-tokens": "gen_ai.usage.output_tokens",
    "x-gw-usage-reasoning-tokens": "gen_ai.usage.reasoning.output_tokens",
    "x-gw-usage-total-tokens": "gateway.usage.total_tokens",
}
S7P_TIMING_HEADERS = {
    "total-latency": "gateway.timing.s7p_total_ms",
    "request-queue-duration": "gateway.timing.s7p_queue_ms",
    "request-process-duration": "gateway.timing.s7p_process_ms",
}
SERVER_TIMING = {"gw-apim": "gateway.timing.apim_ms", "gw-upstream": "gateway.timing.upstream_ms"}


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _leading_number(value: Any) -> float | None:
    match = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", str(value)) if value is not None else None
    return float(match.group(1)) if match else None


def _clean_id(value: Any) -> str | None:
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


def _clean_token(value: Any) -> str | None:
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else None


def new_traceparent(trace_id: str | None = None, span_id: str | None = None) -> str:
    """A valid, never all-zero W3C traceparent; a fresh trace when none is given."""
    if not (trace_id and _HEX32.fullmatch(trace_id) and trace_id != "0" * 32):
        trace_id = uuid.uuid4().hex
    if not (span_id and re.fullmatch(r"[0-9a-f]{16}", span_id) and span_id != "0" * 16):
        span_id = uuid.uuid4().hex[:16]
    return f"00-{trace_id}-{span_id}-01"


# -- header mapping -------------------------------------------------------------
def header_attributes(headers: Any, *, own_trace_id: str | None = None, streaming: bool = False) -> dict:
    """Gateway response headers -> span attributes. Absent headers stay unset."""
    get = headers.get
    attrs: dict[str, Any] = {}
    for header, name in STRING_HEADERS.items():
        value = _clean_id(get(header))
        if value is not None:
            attrs[name] = value
    for header, name in INT_HEADERS.items():
        value = _int(get(header))
        if value is not None:
            attrs[name] = value
    error = _clean_token(get("x-gw-error"))
    if error:
        attrs["error.type"] = error
        attrs["gateway.error.code"] = error
    if attrs.get("gateway.cost.status") == "priced":
        cost = _int(get("x-gw-cost-micro-usd"))
        if cost is not None:
            attrs["gateway.cost.micro_usd"] = cost
    for header, name in S7P_TIMING_HEADERS.items():
        value = _leading_number(get(header))
        if value is not None:
            attrs[name] = value
    attrs.update(_server_timing(get("server-timing")))
    if not streaming:
        for header, name in USAGE_HEADERS.items():
            value = _int(get(header))
            if value is not None:
                attrs[name] = value
        units = get("x-gw-usage-units")
        if isinstance(units, str) and re.fullmatch(r"[A-Za-z0-9._=, -]{1,256}", units):
            attrs["gateway.usage.units"] = units
        tier = _clean_token(get("x-gw-service-tier"))
        if tier:
            attrs["openai.response.service_tier"] = tier
    echoed = {_clean_id(get("x-gw-trace-id"))}
    match = _TRACEPARENT.fullmatch(get("traceparent") or "")
    if match:
        echoed.add(match.group(1))
    echoed.discard(None)
    differing = sorted(value for value in echoed if value != own_trace_id)
    if own_trace_id and differing:
        attrs["gateway.trace_id"] = differing[0]
    return attrs


def _server_timing(value: str | None) -> dict:
    attrs: dict[str, Any] = {}
    for metric in (value or "").split(","):
        name, *params = [part.strip() for part in metric.split(";")]
        target = SERVER_TIMING.get(name)
        if not target:
            continue
        for param in params:
            key, _, raw = param.partition("=")
            key, raw = key.strip().lower(), raw.strip().strip('"')
            if key == "dur" and _leading_number(raw) is not None:
                attrs[target] = _leading_number(raw)
            elif key == "desc" and name == "gw-upstream" and raw == "incomplete":
                attrs["gateway.timing.upstream_incomplete"] = True
    return attrs


# -- request and usage ----------------------------------------------------------
def request_attributes(body: Any) -> dict:
    """Content-free facts about a JSON request body."""
    if not isinstance(body, dict):
        return {}
    attrs: dict[str, Any] = {}
    model = _clean_id(body.get("model"))
    if model:
        attrs["gen_ai.request.model"] = model
    agent = body.get("agent_reference") or body.get("agent")
    agent_name = _clean_id(agent.get("name")) if isinstance(agent, dict) else None
    if agent_name:
        attrs["gen_ai.agent.name"] = agent_name
    attrs["gateway.request.streamed"] = body.get("stream") is True
    if isinstance(body.get("background"), bool):
        attrs["gateway.request.background"] = body["background"]
    tools = body.get("tools")
    if isinstance(tools, list):
        attrs["gateway.request.tool_kinds"] = tuple(sorted({
            _clean_token(tool.get("type")) or "other" for tool in tools if isinstance(tool, dict)
        }))
    if body.get("jsonrpc") == "2.0" and _clean_id(body.get("method")):
        attrs["gateway.request.mcp_method"] = body["method"]
    # Flag and values only: gateway pricing keys cache writes on the requested TTL.
    attrs["gateway.prompt_cache.set"] = "prompt_cache_options" in body
    cache = body.get("prompt_cache_options")
    if isinstance(cache, dict):
        # Strings only; numeric or freeform values stay unknown, never converted.
        for key in ("mode", "ttl"):
            value = cache.get(key)
            if isinstance(value, str) and _CACHE_VALUE.fullmatch(value):
                attrs[f"gateway.prompt_cache.{key}"] = value
    return attrs


def usage_attributes(usage: Any, service_tier: Any = None) -> dict:
    """Responses- or Chat-Completions-style usage -> gen_ai.usage.* attributes."""
    attrs: dict[str, Any] = {}
    tier = _clean_token(service_tier)
    if tier:
        attrs["openai.response.service_tier"] = tier
    if not isinstance(usage, dict):
        return attrs
    in_details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
    out_details = usage.get("output_tokens_details") or usage.get("completion_tokens_details") or {}
    in_details = in_details if isinstance(in_details, dict) else {}
    out_details = out_details if isinstance(out_details, dict) else {}
    values = {
        "gen_ai.usage.input_tokens": _int(usage.get("input_tokens", usage.get("prompt_tokens"))),
        "gen_ai.usage.output_tokens": _int(usage.get("output_tokens", usage.get("completion_tokens"))),
        "gen_ai.usage.cache_read.input_tokens": _int(in_details.get("cached_tokens")),
        "gen_ai.usage.cache_creation.input_tokens": _cache_write(usage, in_details),
        "gen_ai.usage.reasoning.output_tokens": _int(out_details.get("reasoning_tokens")),
        "gateway.usage.total_tokens": _int(usage.get("total_tokens")),
    }
    attrs.update({name: value for name, value in values.items() if value is not None})
    return attrs


def _cache_write(usage: dict, details: dict) -> int | None:
    """Cache-write tokens: a scalar counter first, else the sum of a TTL breakdown.

    The measured shape is ``input_tokens_details.cache_write_tokens``; a
    breakdown object, when also present, splits that same total, so it is
    summed only when no scalar counter exists.
    """
    breakdown = None
    for source in (details, usage):
        for key, value in source.items():
            lowered = key.lower()
            if "cache_write" not in lowered and "cache_creation" not in lowered:
                continue
            if isinstance(value, dict):
                for count in (_int(item) for item in value.values()):
                    if count is not None:
                        breakdown = (breakdown or 0) + count
            elif _int(value) is not None:
                return _int(value)
    return breakdown


class Exchange:
    """One gateway exchange: request facts, headers and usage, never content."""

    def __init__(self, *, trace_id: str | None = None, span_id: str | None = None) -> None:
        self.trace_id, self.span_id = trace_id, span_id or uuid.uuid4().hex[:16]
        self.started_at = _now_iso()
        self.attributes: dict[str, Any] = {}
        self.http_status: int | None = None
        self.sent = False
        self.response_id: str | None = None
        self.response_status: str | None = None
        self.bytes_in: int | None = None
        self.bytes_out: int | None = None
        self.outcome = "unknown"
        self._t0 = time.monotonic()
        self.duration_ms: int | None = None
        self._sse = self._json = self._overflow = self._done = False
        self._buffer, self._line = bytearray(), bytearray()
        self._response: dict | None = None
        self._usage: dict | None = None
        self._stream_error: str | None = None

    def observe_request(self, content: bytes | None) -> dict:
        self.sent = True
        self.bytes_in = len(content) if content is not None else None
        body = None
        if content:
            try:
                body = json.loads(content)
            except (UnicodeError, ValueError):
                body = None
        facts = request_attributes(body)
        self.attributes.update(facts)
        return facts

    def observe_response(self, status: int, headers: Any) -> dict:
        self.http_status = status
        content_type = headers.get("content-type") or ""
        self._sse = content_type.startswith("text/event-stream")
        self._json = "json" in content_type
        mapped = header_attributes(headers, own_trace_id=self.trace_id, streaming=self._sse)
        if status >= 400:
            # Contract rule: an error without apim-request-id came from S7P or ingress.
            mapped["gateway.error_layer"] = (
                "apim_or_backend" if "gateway.apim_request_id" in mapped else "s7p_or_ingress"
            )
        self.attributes.update(mapped)
        return mapped

    def feed(self, chunk: bytes) -> None:
        if self._done or not chunk:
            return
        self.bytes_out = (self.bytes_out or 0) + len(chunk)
        if self._sse:
            self._feed_sse(chunk)
        elif self._json and not self._overflow:
            if len(self._buffer) + len(chunk) > _MAX_BODY_BYTES:
                self._overflow = True
                self._buffer.clear()
            else:
                self._buffer.extend(chunk)

    def _feed_sse(self, chunk: bytes) -> None:
        start = 0
        while True:
            newline = chunk.find(b"\n", start)
            if newline == -1:
                if len(self._line) + len(chunk) - start <= _MAX_BODY_BYTES:
                    self._line.extend(chunk[start:])
                else:
                    self._line.clear()
                return
            self._line.extend(chunk[start:newline])
            self._sse_line(bytes(self._line).strip())
            self._line.clear()
            start = newline + 1

    def _sse_line(self, line: bytes) -> None:
        if not line.startswith(b"data:") or line[5:].strip() in (b"", b"[DONE]"):
            return
        try:
            event = json.loads(line[5:])
        except (UnicodeError, ValueError):
            return
        if not isinstance(event, dict):
            return
        response = event.get("response")
        if isinstance(response, dict):
            self._response = response
            if event.get("type") in _TERMINAL_EVENTS and isinstance(response.get("usage"), dict):
                self._usage = response["usage"]
        elif event.get("type") == "error":
            error = event.get("error") if isinstance(event.get("error"), dict) else event
            self._stream_error = _clean_token(error.get("code"))
        else:
            # Chat Completions chunk: id/service_tier on every chunk, usage on the last.
            self._response = {**(self._response or {}), **{
                k: event[k] for k in ("id", "service_tier") if k in event
            }}
            if isinstance(event.get("usage"), dict):
                self._usage = event["usage"]

    def finish(self, *, outcome: str | None = None, error: BaseException | None = None) -> dict | None:
        """Usage attributes once, at body end or failure. None if already finished."""
        if self._done:
            return None
        self._done = True
        if not self._sse and self._buffer:
            try:
                body = json.loads(bytes(self._buffer))
            except (UnicodeError, ValueError):
                body = None
            if isinstance(body, dict):
                self._response = body
                self._usage = body.get("usage") if isinstance(body.get("usage"), dict) else None
                problem = body.get("error")
                if isinstance(problem, dict) and problem.get("type") == "gateway_error":
                    self._stream_error = _clean_token(problem.get("code"))
        self._buffer.clear()
        response = self._response or {}
        self.response_id = _clean_id(response.get("id"))
        self.response_status = _clean_token(response.get("status"))
        found = usage_attributes(self._usage, response.get("service_tier"))
        # Body usage wins; gateway headers fill only what the body leaves unknown.
        self.attributes.update(found)
        if self._stream_error and "gateway.error.code" not in self.attributes:
            self.attributes["gateway.error.code"] = self._stream_error
        inputs = self.attributes.get("gen_ai.usage.input_tokens")
        if inputs is not None:
            self.attributes["gateway.usage.input_over_272k"] = inputs > LONG_CONTEXT_INPUT_TOKENS
        if self.response_id:
            self.attributes["gen_ai.response.id"] = self.response_id
        self.duration_ms = int((time.monotonic() - self._t0) * 1000)
        self.outcome = outcome or self._outcome(error)
        if error is not None:
            self.attributes.setdefault("error.type", type(error).__name__)
        return dict(self.attributes)

    def _outcome(self, error: BaseException | None) -> str:
        if error is not None:
            name = type(error).__name__
            if name in {"CancelledError", "KeyboardInterrupt", "GeneratorExit"}:
                return "cancelled"
            # A timeout after send has no observed result: unknown, never resend.
            return "unknown" if "Timeout" in name and self.sent else "error"
        if self.http_status is None:
            return "unknown"
        if self.http_status >= 400 or self.response_status in {"failed", "incomplete"}:
            return "error"
        return "cancelled" if self.response_status == "cancelled" else "success"

    def summary_span(self, *, name: str, parent_span_id: str | None = None) -> dict:
        a = self.attributes
        timing = {
            "apimMs": a.get("gateway.timing.apim_ms"), "upstreamMs": a.get("gateway.timing.upstream_ms"),
            "upstreamIncomplete": a.get("gateway.timing.upstream_incomplete"),
            "s7pTotalMs": a.get("gateway.timing.s7p_total_ms"),
            "s7pQueueMs": a.get("gateway.timing.s7p_queue_ms"),
            "s7pProcessMs": a.get("gateway.timing.s7p_process_ms"),
        }
        cost_status = a.get("gateway.cost.status")
        return {
            "spanId": self.span_id, "parentSpanId": parent_span_id, "name": name, "kind": "gateway",
            "operation": a.get("gateway.operation"),
            "model": a.get("gen_ai.request.model") or a.get("gateway.model"),
            "startedAt": self.started_at, "durationMs": self.duration_ms, "status": self.outcome,
            "httpStatus": self.http_status, "gwError": a.get("gateway.error.code"),
            "gateway": {
                "xGwRequestId": a.get("gateway.request_id"), "apimRequestId": a.get("gateway.apim_request_id"),
                "xGwPartition": a.get("gateway.partition"), "xGwModel": a.get("gateway.model"),
                "xGwOperation": a.get("gateway.operation"), "xGwBackend": a.get("gateway.backend"),
                "xGwRegion": a.get("gateway.region"), "xGwAttempts": a.get("gateway.attempts"),
                "xGwOperationId": a.get("gateway.operation_id"), "xGwSubscription": a.get("gateway.subscription"),
            },
            "usage": {
                "inputTokens": a.get("gen_ai.usage.input_tokens"),
                "outputTokens": a.get("gen_ai.usage.output_tokens"),
                "cachedTokens": a.get("gen_ai.usage.cache_read.input_tokens"),
                "reasoningTokens": a.get("gen_ai.usage.reasoning.output_tokens"),
                "cacheWriteTokens": a.get("gen_ai.usage.cache_creation.input_tokens"),
            },
            "decisions": [],
            "toolKinds": list(a["gateway.request.tool_kinds"]) if "gateway.request.tool_kinds" in a else None,
            "serviceTier": a.get("openai.response.service_tier"), "responseId": self.response_id,
            "bytesIn": self.bytes_in, "bytesOut": self.bytes_out,
            "promptCache": {
                "set": a.get("gateway.prompt_cache.set"), "mode": a.get("gateway.prompt_cache.mode"),
                "ttl": a.get("gateway.prompt_cache.ttl"),
            } if "gateway.prompt_cache.set" in a else None,
            "cost": {
                "microUsd": a.get("gateway.cost.micro_usd"), "status": cost_status,
                "reason": a.get("gateway.cost.reason"), "pricingId": a.get("gateway.pricing_id"),
                "source": "gateway" if cost_status else "unknown",
            },
            "timing": timing if any(v is not None for v in timing.values()) else None,
            "errorLayer": a.get("gateway.error_layer"),
        }


# -- request-scoped summary collector -----------------------------------------
class Collector:
    """Builds one ``gwtrace.summary/v1`` per user request, bounded in-process."""

    def __init__(self, root_span_name: str, *, trace_id: str | None = None, surface: str = "unknown",
                 job: str | None = None, run_id: str | None = None) -> None:
        self.root_span_name, self.trace_id = root_span_name, trace_id
        self.surface = surface if surface in SURFACES else "unknown"
        self.job, self.run_id = job, run_id
        self.started_at, self._t0 = _now_iso(), time.monotonic()
        self.spans: list[dict] = []
        self.truncated = False

    def add(self, span: dict) -> None:
        if len(self.spans) >= MAX_SUMMARY_SPANS:
            self.truncated = True
            return
        if span.get("kind") not in SPAN_KINDS:
            span = {**span, "kind": "other"}
        self.spans.append(span)

    def decision(self, decision_type: str, outcome: str, *, name: str | None = None,
                 parent_span_id: str | None = None) -> None:
        self.add({
            "spanId": uuid.uuid4().hex[:16], "parentSpanId": parent_span_id,
            "name": name or f"decision {decision_type}", "kind": "decision", "operation": None,
            "model": None, "startedAt": _now_iso(), "durationMs": 0, "status": "success",
            "httpStatus": None, "gwError": None, "gateway": None, "usage": None,
            "decisions": [{"type": _clean_token(decision_type), "outcome": _clean_token(outcome)}],
        })

    def summary(self, outcome: str = "unknown") -> dict:
        return {
            "schema": SUMMARY_SCHEMA, "traceId": self.trace_id, "rootSpanName": self.root_span_name,
            "startedAt": self.started_at, "durationMs": int((time.monotonic() - self._t0) * 1000),
            "outcome": outcome if outcome in OUTCOMES else "unknown",
            "spans": list(self.spans), "spansTruncated": self.truncated,
            "surface": self.surface, "job": self.job, "runId": self.run_id,
        }


_current: contextvars.ContextVar[Collector | None] = contextvars.ContextVar("gwtrace_collector", default=None)


def begin(root_span_name: str, **kwargs: Any) -> contextvars.Token:
    return _current.set(Collector(root_span_name, **kwargs))


def current() -> Collector | None:
    return _current.get()


def end(token: contextvars.Token, outcome: str = "unknown") -> dict | None:
    collector = _current.get()
    _current.reset(token)
    return collector.summary(outcome) if collector is not None else None


def to_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, default=list)
