"""Content-free GenAI spans on the existing, connection-gated OTel exporter."""
from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import httpx

from . import logging_setup
from ._vendor import gwtrace
from .catalog import load_catalog
from .config import Settings
from .gateway_tracing import GatewaySpan, count, gateway_http_scope, inject_trace_headers
from .model_evidence import _parameters
from .trace_summary import SERVICE_TIERS, CostEvidence, PromptCache, TokenEvidence, best_effort
from .usage.native import GatewayUsage

if TYPE_CHECKING:
    from .catalog import ModelCatalog
    from .model_evidence import CapturedModelCall

INSTRUMENTATION_NAME = "ai4ia_api.genai"
CONTRACT_VERSION = "1.0.0"
# GenAI moved out of semantic-conventions after v1.43. This development snapshot
# has no published schema URL; do not label it as a released/stable OTel schema.
SEMCONV_REVISION = "0c87594975195608dc91b3f702e250a7b240c151"
_FINISH_REASONS = frozenset({
    "stop", "length", "tool_calls", "function_call", "content_filter", "end_turn",
    "max_tokens", "stop_sequence", "tool_use", "pause_turn", "refusal",
    "completed", "incomplete", "max_output_tokens",
})
ATTRIBUTE_NAMES = frozenset({
    "gen_ai.operation.name", "gen_ai.provider.name", "gen_ai.system", "gen_ai.request.model",
    "gen_ai.request.stream", "gen_ai.request.max_tokens", "gen_ai.request.temperature",
    "gen_ai.request.top_p", "gen_ai.request.reasoning.level", "gen_ai.response.model",
    "gen_ai.response.finish_reasons", "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens",
    "ai4ia.gen_ai.http_attempts", "ai4ia.gen_ai.usage.coverage",
    "ai4ia.gen_ai.semconv_revision", "error.type",
})
_OPERATIONS = {
    "responses": "generate_content",
    "decision": "decision",
    "embedding": "embeddings",
    "image": "generate_image",
    "image_edits": "edit_image",
    "speech": "text_to_speech",
    "transcription": "speech_to_text",
    "document": "analyze_document",
}
_TOOL_KINDS = frozenset({
    "function", "file_search", "web_search", "web_search_preview", "code_interpreter", "mcp",
})
_CATALOG_PROVIDERS = {
    "Black Forest Labs": "black_forest_labs",
    "Cohere": "cohere",
    "Microsoft": "azure.ai.inference",
    "Mistral AI": "mistral_ai",
}
_RESPONSE_ID = re.compile(r"(?:chatcmpl-|resp_|msg_)[A-Za-z0-9]{1,96}")


class ModelTelemetry:
    def __init__(self, settings: Settings, *, apps_catalog: ModelCatalog | None = None) -> None:
        self.enabled = bool(settings.applicationinsights_connection_string)
        self.models: dict[str, frozenset[str]] = {}
        self.providers: dict[str, str] = {}
        if self.enabled:
            catalog = load_catalog(
                settings.model_catalog_path, settings.data_residency, settings.claude_enabled,
            )
            bridge_models = (
                [entry for entry in apps_catalog.models if entry.api == "anthropic"]
                if apps_catalog is not None else []
            )
            for entry in [*catalog.models, *bridge_models]:
                for option in entry.options:
                    self.models[option.deploymentName] = frozenset(
                        name for name in (entry.id, option.deploymentName)
                        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", name)
                    )
                    if (provider := _CATALOG_PROVIDERS.get(entry.format)) is not None:
                        self.providers[option.deploymentName] = provider

    def start(self, deployment: str, api: str, *, extended: bool = False) -> ModelSpan:
        return ModelSpan(
            enabled=self.enabled and (
                logging_setup.gateway_tracing_enabled() if extended else logging_setup.telemetry_enabled()
            ),
            deployment=deployment, api=api, models=self.models.get(deployment, frozenset()),
            provider=self.providers.get(deployment) if extended else None,
        )


class ModelSpan:
    def __init__(
        self, *, enabled: bool, deployment: str, api: str, models: frozenset[str],
        provider: str | None = None,
    ) -> None:
        self.models = models
        self.api = api
        self.attempts = 0
        self.completed = False
        self.failed = False
        self.counts: tuple[int | None, int | None] | None = None
        self.cached_tokens: int | None = None
        self.cache_write_tokens: int | None = None
        self.reasoning_tokens: int | None = None
        self.response_model: str | None = None
        self.model_conflict = False
        self.reasons: dict[int, str] = {}
        self.request_attributes: dict[str, str | int | float | bool] = {}
        operation = _OPERATIONS.get(api, "chat")
        provider = provider or (
            "azure.ai.inference" if api in {"mai", "decision"}
            else "anthropic" if api == "anthropic"
            else "mistral_ai" if api == "document"
            else "openai"
        )
        attributes: dict[str, str] = {
            "gen_ai.operation.name": operation,
            "gen_ai.provider.name": provider,
            # The pinned Azure exporter still classifies dependencies by this
            # deprecated alias. Keep it equal to provider.name, never content.
            "gen_ai.system": provider,
            "ai4ia.gen_ai.semconv_revision": SEMCONV_REVISION,
        }
        # Only a catalog-owned identifier may enter a span name or model field.
        # Provider-returned arbitrary strings are not made safe by a regex.
        model = deployment if deployment in models else None
        if model is not None:
            attributes["gen_ai.request.model"] = model
        self._trace = GatewaySpan(
            f"{operation} {model}" if model else operation,
            "model", attributes, enabled=enabled,
            instrumentation=INSTRUMENTATION_NAME, version=CONTRACT_VERSION,
        )

    @contextmanager
    def http_scope(self) -> Iterator[None]:
        # Never keep an OTel ContextVar token across an async-generator yield:
        # ASGI disconnect cleanup can close it in a different task.
        enabled = self.api in {"chat", "responses", "anthropic", "decision", "mai"}
        with gateway_http_scope(logging_setup.telemetry_enabled() and (enabled or self._trace.span is not None)):
            yield

    def headers(self, headers: dict[str, str], url: str) -> dict[str, str]:
        self._trace.target(url)
        return inject_trace_headers(headers, self._trace.span)

    def http_response(self, response: httpx.Response) -> None:
        self._trace.response(response)

    def request(self, body: dict[str, Any]) -> None:
        if self._trace.span is None:
            return
        self.attempts += 1
        parsed = best_effort(lambda: _parameters(body))
        if parsed is None:
            return
        parameters, _ = parsed
        self.request_attributes = {}
        for name, value in (
            ("gen_ai.request.max_tokens", parameters.maxOutputTokens),
            ("gen_ai.request.temperature", parameters.temperature),
            ("gen_ai.request.top_p", parameters.topP),
            ("gen_ai.request.reasoning.level", parameters.reasoningEffort),
        ):
            if value is not None:
                self.request_attributes[name] = value
        self.request_attributes["gen_ai.request.stream"] = body.get("stream") is True
        if logging_setup.gateway_tracing_enabled():
            facts_body: dict[str, Any] = {"stream": body.get("stream") is True}
            tools = body.get("tools")
            if isinstance(tools, list) and len(tools) <= 64:
                facts_body["tools"] = [
                    {"type": tool.get("type", "function" if self.api == "anthropic" else None)}
                    for tool in tools if isinstance(tool, dict)
                ]
            retention = body.get("prompt_cache_retention")
            cache_key = body.get("prompt_cache_key")
            if isinstance(cache_key, str) and cache_key or retention in ("in_memory", "24h"):
                facts_body["prompt_cache_options"] = {
                    "mode": "in_memory" if retention == "in_memory"
                    else "extended" if retention == "24h" else None,
                    "ttl": "24h" if retention == "24h" else None,
                }
            elif isinstance(body.get("prompt_cache_options"), dict):
                facts_body["prompt_cache_options"] = body["prompt_cache_options"]
            facts = best_effort(lambda: gwtrace.request_attributes(facts_body))
            if facts is None:
                return
            if "gateway.request.tool_kinds" in facts:
                self._trace.tool_kinds = [kind for kind in facts["gateway.request.tool_kinds"] if kind in _TOOL_KINDS]
            if facts.get("gateway.prompt_cache.set"):
                self._trace.prompt_cache = PromptCache(
                    set=True, mode=facts.get("gateway.prompt_cache.mode"), ttl=facts.get("gateway.prompt_cache.ttl"),
                )

    def response_metadata(self, body: dict[str, Any]) -> None:
        if self._trace.span is None:
            return
        response = body
        if self.api == "responses" and isinstance(body.get("response"), dict):
            response = body["response"]
        elif self.api == "anthropic" and isinstance(body.get("message"), dict):
            response = body["message"]
        if logging_setup.gateway_tracing_enabled():
            tier = response.get("service_tier")
            if isinstance(tier, str) and tier in SERVICE_TIERS:
                self._trace.service_tier = tier
            response_id = response.get("id")
            if isinstance(response_id, str) and len(response_id) <= 105 and _RESPONSE_ID.fullmatch(response_id):
                self._trace.response_id = response_id
            usage = response.get("usage")
            if self.api == "anthropic" and isinstance(usage, dict):
                if "cache_read_input_tokens" in usage:
                    self.cached_tokens = count(usage.get("cache_read_input_tokens"))
                if "cache_creation_input_tokens" in usage:
                    self.cache_write_tokens = count(usage.get("cache_creation_input_tokens"))
            if self.api == "responses" and body.get("type") in ("response.refusal.delta", "response.refusal.done"):
                self._record_refusal()
        if isinstance(response.get("error"), dict) and response["error"]:
            self._fail("provider")
        model = response.get("model")
        if model is not None:
            if not isinstance(model, str) or model not in self.models:
                self.model_conflict = True
            elif self.response_model is not None and model != self.response_model:
                self.model_conflict = True
            else:
                self.response_model = model
        if self.api == "responses":
            details = response.get("incomplete_details")
            reason = details.get("reason") if isinstance(details, dict) else response.get("status")
            self._reason(0, reason)
        elif self.api == "anthropic":
            delta = body.get("delta")
            self._reason(0, delta.get("stop_reason") if isinstance(delta, dict) else response.get("stop_reason"))
        else:
            choices = body.get("choices")
            if isinstance(choices, list) and len(choices) <= 8:
                for index, choice in enumerate(choices):
                    if isinstance(choice, dict):
                        self._reason(choice.get("index", index), choice.get("finish_reason"))
                        message = choice.get("message") or choice.get("delta")
                        if isinstance(message, dict) and isinstance(message.get("refusal"), str):
                            self._record_refusal()

    def _record_refusal(self) -> None:
        if logging_setup.gateway_tracing_enabled() and not self._trace.decisions:
            self._trace.decision("safety", "blocked")

    def _reason(self, index: object, value: object) -> None:
        if (
            isinstance(index, int) and not isinstance(index, bool) and 0 <= index < 8
            and isinstance(value, str) and value in _FINISH_REASONS
        ):
            self.reasons[index] = value
            if value in {"content_filter", "refusal"}:
                self._record_refusal()

    def usage(self, raw: object, *, completed: bool) -> None:
        if self._trace.span is None:
            return
        self.completed = self.completed or completed
        if raw is None:
            return
        # Stream usage is cumulative: replace, never sum repeated reports.
        self.counts = None
        if self.api != "anthropic":
            self.cached_tokens = self.reasoning_tokens = None
        if isinstance(raw, dict):
            prompt = raw.get("prompt_tokens_details", raw.get("input_tokens_details"))
            completion = raw.get("completion_tokens_details", raw.get("output_tokens_details"))
            facts = best_effort(lambda: gwtrace.usage_attributes({
                "input_tokens": count(raw.get("prompt_tokens", raw.get("input_tokens"))),
                "output_tokens": count(raw.get("completion_tokens", raw.get("output_tokens"))),
                "input_tokens_details": {
                    "cached_tokens": count(prompt.get("cached_tokens")) if isinstance(prompt, dict) else None,
                },
                "output_tokens_details": {
                    "reasoning_tokens": count(completion.get("reasoning_tokens")) if isinstance(completion, dict) else None,
                },
            }))
            if facts is None:
                return
            self.counts = (facts.get("gen_ai.usage.input_tokens"), facts.get("gen_ai.usage.output_tokens"))
            if logging_setup.gateway_tracing_enabled() and self.api != "anthropic":
                self.cached_tokens = facts.get("gen_ai.usage.cache_read.input_tokens")
                self.reasoning_tokens = facts.get("gen_ai.usage.reasoning.output_tokens")
                if isinstance(raw, GatewayUsage) and raw.native.api == "responses":
                    self.cached_tokens = raw.native.values.get("input_tokens_details.cached_tokens")

    def completed_response(self, body: object = None) -> None:
        if isinstance(body, dict):
            self.response_metadata(body)
        self.usage(body.get("usage") if isinstance(body, dict) else None, completed=True)

    def error(self, exc: BaseException) -> None:
        if self._trace.span is None or self.failed:
            return
        if self.completed and isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
            # Consumers normally close on the terminal chunk instead of asking
            # for another item. The provider already completed in that case.
            return
        if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
            category = "cancelled"
        elif isinstance(exc, httpx.TimeoutException) or isinstance(exc.__cause__, httpx.TimeoutException):
            category = "timeout"
        elif isinstance(exc, httpx.HTTPError) or isinstance(exc.__cause__, httpx.HTTPError):
            category = "transport"
        elif type(getattr(exc, "status_code", None)) is int:
            code = getattr(exc, "status_code")
            category = (
                "authentication" if code in (401, 403) else "rate_limit" if code == 429
                else "provider" if code >= 500 else "request"
            )
        else:
            category = "execution"
        self._fail(category)

    def _fail(self, category: str) -> None:
        self.failed = True
        self._trace.error(category)

    def finish(self, evidence: CapturedModelCall | None = None) -> None:
        if self._trace.span is None:
            return
        if not self.completed and not self.failed:
            self._fail("incomplete_stream")
        if not self.failed:
            self._trace.outcome = "success"
        partial_allowed = logging_setup.gateway_tracing_enabled()
        input_tokens, output_tokens = (
            self.counts if self.counts is not None and self.completed and not self.failed else (None, None)
        )
        known = input_tokens is not None and output_tokens is not None
        for name, value in self.request_attributes.items():
            self._trace.attribute(name, value)
        self._trace.attribute("ai4ia.gen_ai.http_attempts", self.attempts)
        self._trace.attribute("ai4ia.gen_ai.usage.coverage", "known" if known else "unknown")
        if known or partial_allowed:
            cache = self.cached_tokens if not self.failed and self.completed else None
            cache_write = self.cache_write_tokens if not self.failed and self.completed else None
            reasoning = self.reasoning_tokens if not self.failed and self.completed else None
            for name, value in (
                ("gen_ai.usage.input_tokens", input_tokens),
                ("gen_ai.usage.output_tokens", output_tokens),
                ("gen_ai.usage.cache_read.input_tokens", cache),
                ("gen_ai.usage.cache_write.input_tokens", cache_write),
                ("gen_ai.usage.reasoning.output_tokens", reasoning),
            ):
                if value is not None:
                    self._trace.attribute(name, value)
            self._trace.usage = TokenEvidence(
                inputTokens=input_tokens, outputTokens=output_tokens,
                cachedTokens=cache, reasoningTokens=reasoning, cacheWriteTokens=cache_write,
            )
        if partial_allowed:
            if self._trace.response_id is not None:
                self._trace.attribute("gen_ai.response.id", self._trace.response_id)
            if evidence is not None:
                self._trace.cost = best_effort(lambda: _estimated_cost(evidence))
        if self.response_model is not None and not self.model_conflict:
            self._trace.response_model = self.response_model
            self._trace.attribute("gen_ai.response.model", self.response_model)
        if self.reasons:
            self._trace.attribute(
                "gen_ai.response.finish_reasons",
                tuple(self.reasons[index] for index in sorted(self.reasons)),
            )
        self._trace.finish()


def _estimated_cost(evidence: CapturedModelCall) -> CostEvidence:
    call = evidence.snapshot()
    cost = call.cost
    return CostEvidence(
        microUsd=cost.estCostMicroUsd if cost.coverage == "known" else None,
        status="priced" if cost.coverage == "known" else "unpriced" if call.usageKnown else "unknown",
        reason=cost.reason, pricingId=cost.priceVersion, source="app_estimate",
    )
