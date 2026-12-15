"""Cover the opt-in gateway signal and its independent, owner-local projection."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from ai4ia_api import logging_setup, trace_summary
from ai4ia_api.catalog import load_catalog
from ai4ia_api.gateway.client import ModelGatewayError
from ai4ia_api.gateway_tracing import client_operation, record_decision, request_trace
from ai4ia_api.library.memory_repo import InMemoryDocumentLibraryRepository
from ai4ia_api.library.models import DocumentStatus
from ai4ia_api.main import create_app
from ai4ia_api.receipts import MAX_RECEIPT_BYTES, ExecutionReceipt, enforce_receipt_budget, with_trace_summary
from ai4ia_api.trace_summary import TRACE_SUMMARY_SCHEMA, PromptCache, TraceSummary, current_summary

from .conftest import make_settings
from .test_cu_apps_gateway import _analyze, _run, _submitted
from .test_doc_ingest import FakeCU, _make, _succeeded
from .test_genai_telemetry import POISON, _frames, _gateway, _model, _native, capture as capture
from .test_official_mcp import _APPS_AUTH, _APPS_CONTEXT, _APPS_ENDPOINT, _apps_connector, _initialize

TRACE_ID = "47bd41a2e1c04f92e87a6ac47a4cb978"
INBOUND = {"traceparent": f"00-{TRACE_ID}-2222222222222222-01", "tracestate": "vendor=parent"}
MESSAGES = [{"role": "user", "content": POISON}]
_SCHEMA = Path(__file__).resolve().parents[3] / "docs" / "schemas" / "trace-summary.v1.schema.json"


@pytest.fixture
def phase_traces(capture, monkeypatch):
    monkeypatch.setattr(logging_setup, "_gateway_tracing", True)
    return capture


def assert_gateway_headers(request: httpx.Request) -> list[str]:
    assert "traceparent" in request.headers
    assert not {
        "baggage", "x-gw-end-user", "x-gw-session", "x-gw-feature",
    }.intersection(request.headers)
    return request.headers["traceparent"].split("-")


@pytest.mark.parametrize("bad_value", [300, POISON, "has spaces", "a" * 33])
def test_prompt_cache_numeric_and_freeform_values_are_unknown_on_wire(bad_value):
    schema = json.loads(_SCHEMA.read_text(encoding="utf-8"))
    validator = Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/promptCache"})
    raw = {"set": True, "mode": bad_value, "ttl": bad_value}
    assert not validator.is_valid(raw)
    projected = PromptCache.model_validate(raw).model_dump(mode="json")
    assert projected == {"set": True, "mode": None, "ttl": None}
    validator.validate(projected)
    tokens = {"set": True, "mode": "in_memory", "ttl": "24h"}
    assert PromptCache.model_validate(tokens).model_dump(mode="json") == tokens
    validator.validate(tokens)


@pytest.mark.parametrize("api", ["chat", "responses", "anthropic"])
async def test_model_spans_propagate_w3c_and_exclude_content(phase_traces, api):
    exporter, _ = phase_traces
    model, deployment = _model(api)
    native = _native(api, model.id)
    native["id"] = "resp_01abc"
    native["service_tier"] = "default"
    native["usage"]["private"] = POISON
    sent: list[httpx.Request] = []

    def upstream(request):
        sent.append(request)
        return httpx.Response(200, headers={
            "apim-request-id": "safe-request-01", "x-gw-model": POISON,
        }, json=native)

    incoming = TraceContextTextMapPropagator().extract(INBOUND)
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
        with trace.use_span(trace.get_current_span(incoming)), request_trace("test.chat", surface="chat"):
            result = await _gateway(http).complete(deployment=deployment, messages=MESSAGES, api=api)
            receipt = with_trace_summary(ExecutionReceipt())

    model_span = next(span for span in exporter.get_finished_spans() if span.kind == trace.SpanKind.CLIENT)
    assert model_span.name.split()[0] == ("generate_content" if api == "responses" else "chat")
    assert model_span.attributes["server.address"] == "gateway.invalid"
    assert model_span.attributes["gen_ai.request.model"] == deployment
    assert model_span.attributes["gen_ai.response.model"] == model.id
    assert model_span.attributes["gen_ai.provider.name"] == ("anthropic" if api == "anthropic" else "openai")
    assert model_span.attributes["gen_ai.usage.input_tokens"] == 10
    assert model_span.attributes["gen_ai.usage.output_tokens"] == 3
    assert model_span.attributes["http.response.status_code"] == 200
    assert model_span.events == ()
    assert model_span.status.description is None
    assert POISON in json.dumps(result) and POISON not in model_span.to_json()

    _, trace_id, span_id, flags = assert_gateway_headers(sent[0])
    assert sent[0].headers["tracestate"] == "vendor=parent"
    assert (trace_id, span_id, int(flags, 16) & 1) == (
        TRACE_ID, trace.format_span_id(model_span.context.span_id), 1,
    )
    summary = receipt.model_dump(mode="json")["traceSummary"]
    schema = json.loads(_SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(summary)
    assert summary["schema"] == TRACE_SUMMARY_SCHEMA
    assert summary["traceId"] == TRACE_ID and summary["surface"] == "chat"
    call = summary["spans"][0]
    assert call["spanId"] == span_id and call["model"] == deployment
    assert call["gateway"]["apimRequestId"] == "safe-request-01"
    assert call["gateway"]["xGwModel"] is None and call["usage"]["reasoningTokens"] is None
    assert call["responseId"] == "resp_01abc" and call["serviceTier"] == "default"
    assert POISON not in json.dumps(summary)
    # Future optional fields are tolerated on reads but not copied to new receipts.
    assert TraceSummary.model_validate(dict(summary, futureField=POISON)) == receipt.traceSummary


@pytest.mark.parametrize("category,operation", [
    ("embedding", "embeddings"), ("image", "generate_image"),
    ("tts", "text_to_speech"), ("transcription", "speech_to_text"),
])
async def test_non_text_surface_spans_and_unknown_counts(phase_traces, category, operation):
    exporter, _ = phase_traces
    catalog = load_catalog(None, "global", True)
    model = next(item for item in catalog.models if item.category == category and item.options)
    deployment = model.options[0].deploymentName

    def handle(request):
        assert_gateway_headers(request)
        if category == "embedding":
            return httpx.Response(200, json={"data": [{"embedding": [0.5]}], "usage": {"prompt_tokens": 4}})
        if category == "tts":
            return httpx.Response(200, content=b"synthetic-audio")
        return httpx.Response(200, json={"data": [{"b64_json": POISON}], "text": POISON})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        with request_trace("test.media"):
            gateway = _gateway(http)
            if category == "embedding":
                assert await gateway.embed(deployment=deployment, inputs=[POISON]) == [[0.5]]
            elif category == "image":
                await gateway.generate_image(deployment=deployment, prompt=POISON, api=model.api)
            elif category == "tts":
                await gateway.synthesize_speech(
                    deployment=deployment, text=POISON, voice="alloy", response_format="mp3",
                )
            else:
                await gateway.transcribe(
                    deployment=deployment, audio=POISON.encode(), filename="private.wav",
                    content_type="audio/wav", prompt=POISON,
                )
            summary = current_summary("success")
    assert summary is not None
    span = next(span for span in exporter.get_finished_spans() if span.kind == trace.SpanKind.CLIENT)
    assert span.name == f"{operation} {deployment}"
    assert span.attributes["gen_ai.operation.name"] == operation
    assert POISON not in span.to_json() and POISON not in summary.model_dump_json()
    assert summary.spans[0].usage.inputTokens == (4 if category == "embedding" else None)
    assert summary.spans[0].usage.outputTokens is None


async def test_cu_poll_children_propagate_without_saving_operation_url(phase_traces):
    exporter, _ = phase_traces
    done = httpx.Response(200, json={
        "status": "Succeeded", "result": {"contents": [{"markdown": POISON}]},
        "usage": {"tokens": {"gpt-5.2-input": 17, "undifferentiated": 300}},
    })
    with request_trace("test.document", surface="library"):
        result, requests, _ = await _run([_submitted(), done], _analyze())
        summary = current_summary("success")
    assert result.markdown == POISON
    spans = {span.name: span for span in exporter.get_finished_spans()}
    analyze, poll = spans["analyze"], spans["content_understanding.poll"]
    assert poll.parent.span_id == analyze.context.span_id
    assert [assert_gateway_headers(request)[2] for request in requests] == [
        trace.format_span_id(span.context.span_id) for span in (analyze, poll)
    ]
    assert summary is not None and len(summary.spans) == 2
    assert summary.spans[0].gateway.xGwOperation == "cu-analyze-binary"
    assert summary.spans[0].gateway.xGwAttempts == 1
    assert summary.spans[0].usage.inputTokens == 17
    assert summary.spans[0].usage.outputTokens is None
    assert "operation-location" not in summary.model_dump_json()
    assert POISON not in analyze.to_json() and POISON not in summary.model_dump_json()


async def test_apps_toolbox_traces_each_rpc_including_notification(phase_traces):
    exporter, _ = phase_traces
    sent = []

    def upstream(request):
        body = json.loads(request.content)
        sent.append((body["method"], assert_gateway_headers(request)[2]))
        if body["method"] == "initialize":
            return _initialize(body)
        if body["method"] == "notifications/initialized":
            return httpx.Response(204)
        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": body["id"],
            "result": {"tools": [{"name": "tool_abc", "description": POISON, "inputSchema": {}}]},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
        with request_trace("test.toolbox", surface="mcp"):
            await _apps_connector(http).discover(endpoint=_APPS_ENDPOINT, auth=_APPS_AUTH, context=_APPS_CONTEXT)
            summary = current_summary("success")
    assert summary is not None
    assert [span.name for span in summary.spans] == ["initialize", "notifications/initialized", "tools/list"]
    spans = {span.name: span for span in exporter.get_finished_spans()}
    for method, span_id in sent:
        assert spans[method].attributes["mcp.method.name"] == method
        assert trace.format_span_id(spans[method].context.span_id) == span_id
        assert POISON not in spans[method].to_json()
    assert POISON not in summary.model_dump_json()


async def test_sampled_out_trace_still_records_and_caps_summary(phase_traces, monkeypatch):
    exporter, _ = phase_traces
    provider = TracerProvider(sampler=ALWAYS_OFF, shutdown_on_exit=False)
    try:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
        model, deployment = _model()
        sent = []

        def handle(request):
            sent.append(assert_gateway_headers(request))
            return httpx.Response(200, json=_native("chat", model.id))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            with request_trace("test.sampled-out"):
                await _gateway(http).complete(deployment=deployment, messages=MESSAGES)
                for _ in range(40):
                    record_decision("quota", "admitted")
                receipt = with_trace_summary(ExecutionReceipt())
    finally:
        provider.shutdown()
    summary = receipt.traceSummary
    assert not exporter.get_finished_spans()
    assert summary is not None and summary.traceId == sent[0][1]
    assert summary.spans[0].spanId == sent[0][2] and int(sent[0][3], 16) & 1 == 0
    assert summary.spans[0].usage.inputTokens == 10
    assert len(summary.spans) == 32 and summary.spansTruncated
    assert summary.spans[1].decisions[0].outcome == "admitted"
    assert len(json.dumps(receipt.model_dump(mode="json")).encode("ascii")) <= MAX_RECEIPT_BYTES
    assert current_summary("success") is None


def test_receipt_budget_sheds_nested_summaries_before_step_evidence(phase_traces):
    with request_trace("test.workflow"):
        for _ in range(32):
            record_decision("quota", "admitted")
        step = with_trace_summary(ExecutionReceipt(notes=["keep_step_evidence"]))
    receipt = ExecutionReceipt(
        delegations=[step.model_copy(deep=True) for _ in range(3)],
        traceSummary=step.traceSummary,
    )
    assert len(json.dumps(receipt.model_dump(mode="json")).encode("ascii")) > MAX_RECEIPT_BYTES
    bounded = enforce_receipt_budget(receipt)
    assert len(json.dumps(bounded.model_dump(mode="json")).encode("ascii")) <= MAX_RECEIPT_BYTES
    assert bounded.traceSummary is not None
    assert [child.notes for child in bounded.delegations] == [["keep_step_evidence"]] * 3
    assert any(child.traceSummary is None for child in bounded.delegations)


@pytest.mark.parametrize("apim_id,layer,error,expected", [
    (None, "s7p_or_ingress", "upstream_unavailable", "upstream_unavailable"),
    ("apim-01", "apim_or_backend", POISON, None),
])
async def test_export_error_layer_is_bounded(phase_traces, apim_id, layer, error, expected):
    exporter, _ = phase_traces
    _, deployment = _model()
    headers = {"x-gw-error": error}
    if apim_id is not None:
        headers["apim-request-id"] = apim_id
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(502, headers=headers, text=POISON),
    )) as http:
        with request_trace("test.failed"):
            with pytest.raises(ModelGatewayError):
                await _gateway(http).complete(deployment=deployment, messages=MESSAGES)
            summary = current_summary("error")
    assert summary is not None and summary.spans[0].errorLayer == layer
    assert summary.spans[0].gwError == expected
    assert summary.spans[0].status == "error"
    span = next(span for span in exporter.get_finished_spans() if span.kind == trace.SpanKind.CLIENT)
    assert span.attributes["error.type"] and span.status.status_code == trace.StatusCode.ERROR
    assert POISON not in span.to_json() and POISON not in summary.model_dump_json()


async def test_exporter_and_receipt_projection_failure_do_not_fail_request(phase_traces, monkeypatch):
    _, provider = phase_traces
    failures = []

    class BrokenExporter(SpanExporter):
        def export(self, spans):
            failures.extend(spans)
            raise RuntimeError("synthetic export failure")

    def fail_write(*_):
        raise RuntimeError("synthetic receipt projection failure")

    provider.add_span_processor(SimpleSpanProcessor(BrokenExporter()))
    monkeypatch.setattr(trace_summary._RequestCollector, "put", fail_write)
    model, deployment = _model()
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=_native("chat", model.id)),
    )) as http:
        with request_trace("test.fail-open"):
            result = await _gateway(http).complete(deployment=deployment, messages=MESSAGES)
            dumped = with_trace_summary(ExecutionReceipt()).model_dump(mode="json")
    assert result["choices"][0]["message"]["content"] == POISON
    assert "traceSummary" not in dumped
    assert {span.name for span in failures} >= {"test.fail-open", f"chat {deployment}"}


@pytest.mark.parametrize("stream", [False, True])
def test_app_persists_assistant_summary_with_gateway_trace(phase_traces, monkeypatch, stream):
    _, provider = phase_traces
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    model, _ = _model("chat")
    sent = []

    def handle(request):
        sent.append(assert_gateway_headers(request))
        if stream:
            return httpx.Response(200, text=_frames("chat", model.id, done=True))
        return httpx.Response(200, json=_native("chat", model.id))

    app = create_app(make_settings(
        gateway_tracing_enabled=True, applicationinsights_connection_string="InstrumentationKey=synthetic",
    ))
    with TestClient(app) as client:
        fake_http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        app.state.gateway = _gateway(fake_http)
        session = client.post("/api/sessions", json={"model": model.id}).json()
        response = client.post(
            "/api/chat", json={"sessionId": session["id"], "content": POISON, "stream": stream},
            headers=INBOUND,
        )
        assert response.status_code == 200
        messages = client.get(f"/api/sessions/{session['id']}/messages").json()
        client.portal.call(fake_http.aclose)
    assistant = next(message for message in messages if message["role"] == "assistant")
    summary = assistant["executionReceipt"]["traceSummary"]
    assert summary["traceId"] == TRACE_ID and summary["surface"] == "chat"
    assert any(span["kind"] == "model" and span["spanId"] == sent[0][2] for span in summary["spans"])
    assert POISON not in json.dumps(summary)


async def test_library_ingest_persists_summary_on_document(phase_traces):
    class TracedCU(FakeCU):
        async def analyze(self, *args, **kwargs):
            with client_operation("analyze", "gateway", "https://gateway.invalid",
                                  {"gen_ai.operation.name": "analyze"}, enabled=True):
                return await super().analyze(*args, **kwargs)

    repository = InMemoryDocumentLibraryRepository()
    ingestor = _make(cu=TracedCU(result=_succeeded(POISON)), library=repository)
    stored = await ingestor.ingest(
        user_id="u1", filename="private.pdf", content_type="application/pdf", data=b"synthetic",
    )
    await ingestor.enrich(
        user_id="u1", document_id=stored.document.id, data=b"synthetic", content_type="application/pdf",
    )
    document = await repository.get_document("u1", stored.document.id)
    assert document.status == DocumentStatus.ready
    payload = document.model_dump(mode="json")
    assert "executionReceipt" not in payload
    summary = payload["traceSummary"]
    assert (summary["job"], summary["surface"], summary["outcome"]) == ("document_ingest", "library", "success")
    assert summary["spans"][0]["operation"] == "analyze"
    assert POISON not in json.dumps(summary) and "private.pdf" not in json.dumps(summary)
