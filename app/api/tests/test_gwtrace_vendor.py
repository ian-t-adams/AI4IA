"""Keep the shared telemetry implementation byte-identical to its reviewed source."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from ai4ia_api._vendor import gwtrace
from ai4ia_api.gateway_tracing import request_trace
from ai4ia_api.trace_summary import current_summary

from .test_gateway_tracing import capture as capture, phase_traces as phase_traces
from .test_genai_telemetry import POISON, _gateway, _model, _native


def test_vendored_gwtrace_bytes_match_provenance():
    source = Path(gwtrace.__file__)
    body = source.read_bytes()
    provenance = json.loads(source.with_suffix(".provenance.json").read_text(encoding="utf-8"))
    assert provenance == {
        "repository": "partyninja/dootz-n-mittenz",
        "commit": "0961df8b25a64142c5cd269c1622c503a44b010f",
        "path": "agent-service/gwtrace.py",
        "version": "1.0.0",
        "sha256": "a583f1ae5822cb070ff177d6bd850b7c368cceb78ea7df3f96ff9689c22b4a7e",
        "bytes": 24058,
        "license": "MIT",
        "licensePath": "LICENSE",
    }
    assert hashlib.sha256(body).hexdigest() == provenance["sha256"]
    assert len(body) == provenance["bytes"] and b"\r" not in body
    assert gwtrace.VERSION == provenance["version"]


async def test_shared_exchange_enriches_metadata_without_content_or_attribution(phase_traces, monkeypatch):
    exporter, _ = phase_traces
    model, deployment = _model()
    exchanges = []
    original_response = gwtrace.Exchange.observe_response

    def observe_response(exchange, *args, **kwargs):
        exchanges.append(exchange)
        return original_response(exchange, *args, **kwargs)

    def no_body_capture(*_args, **_kwargs):
        raise AssertionError("Raw exchange body capture is not permitted.")

    monkeypatch.setattr(gwtrace.Exchange, "observe_response", observe_response)
    monkeypatch.setattr(gwtrace.Exchange, "feed", no_body_capture)
    monkeypatch.setattr(gwtrace.Exchange, "observe_request", no_body_capture)
    response = _native("chat", model.id)
    response["id"] = "resp_test123"
    response["private"] = POISON
    headers = {
        "x-gw-request-id": "gw-123", "apim-request-id": "apim-123",
        "x-gw-backend": "backend-1", "x-gw-region": "westus",
        "x-gw-subscription": "subscription-1", "x-gw-operation-id": "operation-1",
        "x-gw-attempts": "2",
        "x-gw-cost-status": "priced", "x-gw-cost-micro-usd": "71",
        "x-gw-pricing-id": "prices-v1", "x-gw-service-tier": "priority",
        "x-gw-end-user": POISON, "x-gw-session": POISON, "x-gw-feature": POISON,
        "server-timing": 'gw-apim;dur=2.75, gw-upstream;dur=3;desc="incomplete"',
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, headers=headers, json=response),
    )) as http:
        with request_trace("test.vendor"):
            await _gateway(http).complete(
                deployment=deployment, messages=[{"role": "user", "content": POISON}],
                params={"prompt_cache_key": POISON, "prompt_cache_retention": "24h"},
            )
            summary = current_summary("success")
            assert gwtrace.current() is not None
    assert gwtrace.current() is None
    assert summary is not None and len(summary.spans) == 1
    call = summary.spans[0]
    assert call.gateway.xGwBackend == "backend-1" and call.gateway.xGwRegion == "westus"
    assert call.gateway.xGwAttempts == 2 and call.gateway.xGwSubscription == "subscription-1"
    assert call.serviceTier == "priority" and call.responseId == "resp_test123"
    assert call.promptCache.model_dump() == {"set": True, "mode": "extended", "ttl": "24h"}
    assert call.cost.model_dump() == {
        "microUsd": 71, "status": "priced", "reason": None,
        "pricingId": "prices-v1", "source": "gateway",
    }
    assert call.timing.apimMs == 2 and call.timing.upstreamMs == 3 and call.timing.upstreamIncomplete
    assert call.usage.inputTokens == 10 and call.usage.outputTokens == 3
    assert len(exchanges) == 1
    exchange = exchanges[0]
    assert not exchange._buffer and not exchange._line and exchange._response is None
    assert POISON not in gwtrace.to_json(exchange.attributes)
    assert POISON not in summary.model_dump_json()
    for span in exporter.get_finished_spans():
        assert POISON not in span.to_json()


@pytest.mark.parametrize("hook", [
    "begin", "header_attributes", "request_attributes", "usage_attributes", "new_traceparent", "to_json",
])
async def test_shared_helper_failure_cannot_fail_model_call(phase_traces, monkeypatch, hook):
    def failed(*_args, **_kwargs):
        raise RuntimeError("synthetic shared telemetry failure")

    monkeypatch.setattr(gwtrace, hook, failed)
    model, deployment = _model()
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=_native("chat", model.id)),
    )) as http:
        with request_trace("test.vendor-failure"):
            result = await _gateway(http).complete(
                deployment=deployment, messages=[{"role": "user", "content": POISON}],
            )
            current_summary("success")
    assert result["choices"][0]["message"]["content"] == POISON
