from __future__ import annotations

import base64
import json
import logging

import httpx
import pytest
import ast

from ai4ia_api.catalog import DeploymentOption
from ai4ia_api.gateway.client import ModelGatewayClient
from ai4ia_api.gateway.client import ModelGatewayError
from ai4ia_api.library.mistral_document import (
    MistralDocumentClient,
    MistralDocumentError,
)
from tests.conftest import make_settings
from tests.test_apps_gateway import _ocr_settings
from tests.test_thin_gateway_consumer import _token


def test_mistral_document_request_keeps_proxy_routing_and_inlines_bytes():
    client = ModelGatewayClient(make_settings())
    request = client.build_document_ocr_request(
        deployment="mistral-document-ai-2512-slurmfactory-eastus2-glbl",
        data=b"image-bytes",
        content_type="image/png",
        correlation_id="corr",
    )

    assert request.url.endswith(
        "/deployments/mistral-document-ai-2512-slurmfactory-eastus2-glbl"
        "/document/ocr?api-version=2025-04-01-preview"
    )
    assert request.headers["x-correlation-id"] == "corr"
    assert request.json["model"] == (
        "mistral-document-ai-2512-slurmfactory-eastus2-glbl"
    )
    assert request.json["document"] == {
        "type": "image_url",
        "image_url": (
            "data:image/png;base64,"
            + base64.b64encode(b"image-bytes").decode("ascii")
        ),
    }


async def test_mistral_document_response_is_returned():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["document"]["type"] == "document_url"
        return httpx.Response(
            200,
            json={"pages": [{"markdown": "# Parsed"}]},
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = ModelGatewayClient(make_settings(), http_client=http)
    try:
        result = await client.analyze_document(
            deployment="mistral-ocr-4-0-slurmfactory-eastus2-glbl",
            data=b"%PDF",
            content_type="application/pdf",
        )
    finally:
        await http.aclose()

    assert result["pages"][0]["markdown"] == "# Parsed"


class _Catalog:
    def resolve_deployment(self, _model_id: str):
        return DeploymentOption(
            region="eastus2",
            dataZone="us",
            sku="GlobalStandard",
            deploymentName="mistral-deployment",
        )


class _RejectingGateway:
    async def analyze_document(self, **_kwargs):
        raise ModelGatewayError(
            400,
            '{"message":"Received data:image/png;base64,PRIVATE_DOCUMENT_BYTES"}',
        )


async def test_provider_error_cannot_persist_or_log_echoed_document_bytes():
    client = MistralDocumentClient(_RejectingGateway(), _Catalog())

    with pytest.raises(MistralDocumentError) as captured:
        await client.analyze(
            "mistral-document-ai-2512",
            b"PRIVATE_DOCUMENT_BYTES",
            "image/png",
        )

    assert str(captured.value) == "Mistral document request failed (status=400)."
    assert "PRIVATE_DOCUMENT_BYTES" not in str(captured.value)
    assert captured.value.__cause__ is None
    assert captured.value.provider_completed is True


async def test_malformed_success_body_becomes_a_provider_error_not_a_crash():
    """A 2xx with a non-JSON body must not escape as a raw JSONDecodeError.

    The provider ran (and will bill) but the result is unreadable. Surfacing it as
    a gateway error keeps ingest on its normal terminal-failure path and records a
    provider-completed attempt, instead of an opaque decode crash.
    """

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<html>gateway timeout page</html>")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = ModelGatewayClient(make_settings(), http_client=http)
    try:
        with pytest.raises(ModelGatewayError) as captured:
            await client.analyze_document(
                deployment="mistral-ocr-4-0-slurmfactory-eastus2-glbl",
                data=b"%PDF",
                content_type="application/pdf",
            )
    finally:
        await http.aclose()

    assert captured.value.status_code == 502
    assert captured.value.detail == "malformed provider document response"


async def test_provider_error_body_is_bounded_at_the_gateway():
    """Defense in depth: the raw provider body never travels whole.

    The Mistral client already reduces this to a status-only message, but the
    gateway is the boundary where an arbitrarily long base64 echo would otherwise
    be copied into an exception that other call sites might log.
    """
    echoed = "data:image/png;base64," + ("A" * 5000)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text=echoed)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = ModelGatewayClient(make_settings(), http_client=http)
    try:
        with pytest.raises(ModelGatewayError) as captured:
            await client.analyze_document(
                deployment="mistral-ocr-4-0-slurmfactory-eastus2-glbl",
                data=b"%PDF",
                content_type="application/pdf",
            )
    finally:
        await http.aclose()

    assert len(captured.value.detail) <= 200


async def test_mistral_ocr_gateway_logs_bounded_headers_and_pages_on_success(tmp_path, caplog):
    """A successful OCR gateway response logs correlation metadata, not content."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"pages": [{"markdown": "# secret document text"}, {"markdown": "page 2"}]},
            headers={
                "x-gw-request-id": "gw-req-1",
                "apim-request-id": "apim-req-1",
                "x-gw-partition": "ai4ia",
                "x-gw-model": "mistral-ocr-4-0",
                "x-gw-operation": "document_ocr",
                "x-gw-attempts": "1",
                "x-gw-upstream-content-length": "4096",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _ocr_settings(tmp_path), http, shared_gateway_token_provider=_token,
        )
        with caplog.at_level(logging.INFO, logger="ai4ia_api.gateway.response_metadata"):
            result = await gateway.analyze_document(
                deployment="mistral-ocr-4-0",
                data=b"%PDF-1.4 secret document bytes",
                content_type="application/pdf",
            )

    assert result["pages"][0]["markdown"] == "# secret document text"
    records = [r for r in caplog.records if r.getMessage().startswith("mistral_ocr_gateway ")]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.INFO
    message = record.getMessage()
    assert "secret document text" not in message
    assert "%PDF" not in message
    attributes = ast.literal_eval(message.removeprefix("mistral_ocr_gateway "))
    assert attributes == {
        "deployment": "mistral-ocr-4-0",
        "bytes": len(b"%PDF-1.4 secret document bytes"),
        "status": 200,
        "gwRequestId": "gw-req-1",
        "apimRequestId": "apim-req-1",
        "gwPartition": "ai4ia",
        "gwModel": "mistral-ocr-4-0",
        "gwOperation": "document_ocr",
        "gwAttempts": "1",
        "gwUpstreamContentLength": "4096",
        "pages": 2,
    }


async def test_mistral_ocr_gateway_logs_omit_absent_headers(caplog):
    """Legacy (non-apps-gateway) OCR responses carry no x-gw-* headers.

    Absent headers must be omitted from the log attributes, never invented.
    """

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"pages": [{"markdown": "ok"}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = ModelGatewayClient(make_settings(), http_client=http)
    try:
        with caplog.at_level(logging.INFO, logger="ai4ia_api.gateway.response_metadata"):
            await client.analyze_document(
                deployment="mistral-ocr-4-0-slurmfactory-eastus2-glbl",
                data=b"%PDF",
                content_type="application/pdf",
            )
    finally:
        await http.aclose()

    records = [r for r in caplog.records if r.getMessage().startswith("mistral_ocr_gateway ")]
    assert len(records) == 1
    attributes = ast.literal_eval(records[0].getMessage().removeprefix("mistral_ocr_gateway "))
    assert attributes == {
        "deployment": "mistral-ocr-4-0-slurmfactory-eastus2-glbl",
        "bytes": 4,
        "status": 200,
        "pages": 1,
    }


async def test_mistral_ocr_gateway_logs_warning_with_gw_error_on_non_2xx(tmp_path, caplog):
    """A non-2xx gateway answer logs at WARNING with the gateway error reason."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503,
            json={"error": "upstream_unavailable"},
            headers={
                "x-gw-request-id": "gw-req-2",
                "apim-request-id": "apim-req-2",
                "x-gw-error": "upstream_unavailable",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _ocr_settings(tmp_path), http, shared_gateway_token_provider=_token,
        )
        with caplog.at_level(logging.INFO, logger="ai4ia_api.gateway.response_metadata"):
            with pytest.raises(ModelGatewayError):
                await gateway.analyze_document(
                    deployment="mistral-ocr-4-0",
                    data=b"%PDF-1.4 secret document bytes",
                    content_type="application/pdf",
                )

    records = [r for r in caplog.records if r.getMessage().startswith("mistral_ocr_gateway ")]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.WARNING
    attributes = ast.literal_eval(record.getMessage().removeprefix("mistral_ocr_gateway "))
    assert attributes == {
        "deployment": "mistral-ocr-4-0",
        "bytes": len(b"%PDF-1.4 secret document bytes"),
        "status": 503,
        "gwRequestId": "gw-req-2",
        "apimRequestId": "apim-req-2",
        "gwError": "upstream_unavailable",
    }
    assert "secret document" not in record.getMessage()


async def test_mistral_ocr_gateway_logs_nothing_on_pure_transport_failure(tmp_path, caplog):
    """A transport failure before any response has no gateway metadata to log."""

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _ocr_settings(tmp_path), http, shared_gateway_token_provider=_token,
        )
        with caplog.at_level(logging.INFO, logger="ai4ia_api.gateway.response_metadata"):
            with pytest.raises(ModelGatewayError):
                await gateway.analyze_document(
                    deployment="mistral-ocr-4-0",
                    data=b"%PDF",
                    content_type="application/pdf",
                )

    records = [r for r in caplog.records if r.getMessage().startswith("mistral_ocr_gateway ")]
    assert records == []


async def test_mistral_ocr_gateway_logs_trace_contract_v2_1_fields(tmp_path, caplog):
    """Gateway trace contract v2.1: trace id, cost and Server-Timing metadata.

    These are a fixed, truncated allowlist; any other Server-Timing metric or
    unexpected header must not leak through.
    """

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"pages": [{"markdown": "secret"}]},
            headers={
                "x-gw-request-id": "gw-req-3",
                "x-gw-trace-id": "trace-abc-123",
                "x-gw-cost-micro-usd": "1250",
                "x-gw-cost-status": "estimated",
                "x-gw-cost-reason": "no pricing entry; fell back to default tier",
                "x-gw-pricing-id": "pricing-2026-01",
                "server-timing": (
                    "gw-apim;dur=12.4, gw-upstream;dur=340.1, other-metric;dur=1.0"
                ),
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _ocr_settings(tmp_path), http, shared_gateway_token_provider=_token,
        )
        with caplog.at_level(logging.INFO, logger="ai4ia_api.gateway.response_metadata"):
            await gateway.analyze_document(
                deployment="mistral-ocr-4-0",
                data=b"%PDF-1.4 secret document bytes",
                content_type="application/pdf",
            )

    records = [r for r in caplog.records if r.getMessage().startswith("mistral_ocr_gateway ")]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "secret" not in message
    attributes = ast.literal_eval(message.removeprefix("mistral_ocr_gateway "))
    assert attributes == {
        "deployment": "mistral-ocr-4-0",
        "bytes": len(b"%PDF-1.4 secret document bytes"),
        "status": 200,
        "gwRequestId": "gw-req-3",
        "gwTraceId": "trace-abc-123",
        "gwCostMicroUsd": "1250",
        "gwCostStatus": "estimated",
        "gwCostReason": "no pricing entry; fell back to default tier",
        "gwPricingId": "pricing-2026-01",
        "gwServerTimingApim": "dur=12.4",
        "gwServerTimingUpstream": "dur=340.1",
        "pages": 1,
    }
    assert "other-metric" not in attributes.values()


async def test_mistral_ocr_gateway_truncates_oversized_header_values(tmp_path, caplog):
    """Free-form v2.1 header values are truncated to a sane length, never dropped."""

    oversized_reason = "x" * 500

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"pages": []},
            headers={"x-gw-cost-reason": oversized_reason},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        gateway = ModelGatewayClient(
            _ocr_settings(tmp_path), http, shared_gateway_token_provider=_token,
        )
        with caplog.at_level(logging.INFO, logger="ai4ia_api.gateway.response_metadata"):
            await gateway.analyze_document(
                deployment="mistral-ocr-4-0",
                data=b"%PDF",
                content_type="application/pdf",
            )

    records = [r for r in caplog.records if r.getMessage().startswith("mistral_ocr_gateway ")]
    assert len(records) == 1
    attributes = ast.literal_eval(records[0].getMessage().removeprefix("mistral_ocr_gateway "))
    assert attributes["gwCostReason"] == "x" * 128
    assert len(attributes["gwCostReason"]) == 128
