"""Bounded, request-local transport evidence; never routing or model identity."""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import logging
import re

from .media_attribution import media_request_id

_HEADERS = ("x-gw-request-id", "apim-request-id", "x-gw-partition", "x-gw-model")
_VALUE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_LOG = logging.getLogger(__name__)
_CLAUDE_DENY_REASONS = {
    "explicit_placement_required", "model_placement_not_granted",
    "bridge_caller_or_operation_not_authorized", "claude_bridge_disabled", "quota_exceeded",
}


def gateway_header_values(
    headers: Mapping[str, str], *, additional: tuple[str, ...] = (),
) -> dict[str, str]:
    return {
        name: value for name in (*_HEADERS, *additional)
        if (value := headers.get(name)) is not None and _VALUE.fullmatch(value)
    }


def log_image_gateway_response(
    status: int, headers: Mapping[str, str], *, deployment: str, response_bytes: int,
) -> None:
    """Correlate each image call, including those inside multi-call chat turns."""
    media_type = headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type not in {"application/json", "application/problem+json", "text/plain", "text/html"}:
        media_type = "other"
    _LOG.log(
        logging.INFO if 200 <= status < 300 else logging.WARNING,
        "image_gateway_response model=%s status=%d bytes=%d type=%s gatewayRequestId=%s",
        deployment, status, response_bytes, media_type, media_request_id(headers),
    )


def log_claude_gateway_response(
    status: int, headers: Mapping[str, str], *, model: str, placement: str,
) -> str | None:
    ids = {
        name: value
        for name in ("x-gw-request-id", "apim-request-id", "request-id")
        if (value := headers.get(name)) is not None and _VALUE.fullmatch(value)
    }
    reason = headers.get("x-bridge-deny-reason") if status >= 400 else None
    if reason is not None and reason not in _CLAUDE_DENY_REASONS:
        reason = "unrecognized"
    _LOG.log(
        logging.INFO if 200 <= status < 300 else logging.WARNING,
        "claude_gateway_response status=%d model=%s placement=%s ids=%s bridge_deny_reason=%s",
        status, model, placement, ids, reason,
    )
    return reason


# Mirrors content_understanding/client.py's gateway evidence attributes. Keep
# the key names aligned so GR-1's near-limit acceptance record can join OCR
# calls to the same gateway records as the other apps-gateway surfaces.
_OCR_ADDITIONAL_HEADERS = (
    "x-gw-operation", "x-gw-attempts", "x-gw-upstream-content-length", "x-gw-error",
)
_OCR_HEADER_KEYS = {
    "x-gw-request-id": "gwRequestId",
    "apim-request-id": "apimRequestId",
    "x-gw-partition": "gwPartition",
    "x-gw-model": "gwModel",
    "x-gw-operation": "gwOperation",
    "x-gw-attempts": "gwAttempts",
    "x-gw-upstream-content-length": "gwUpstreamContentLength",
    "x-gw-error": "gwError",
}

# Gateway trace contract v2.1: a fixed allowlist of additional OCR response
# headers whose values are free-form (not bounded identifiers), so they are
# truncated to a sane length instead of being matched against `_VALUE`.
_OCR_TRUNCATED_MAX_LEN = 128
_OCR_TRUNCATED_HEADER_KEYS = {
    "x-gw-trace-id": "gwTraceId",
    "x-gw-cost-micro-usd": "gwCostMicroUsd",
    "x-gw-cost-status": "gwCostStatus",
    "x-gw-cost-reason": "gwCostReason",
    "x-gw-pricing-id": "gwPricingId",
}
_SERVER_TIMING_METRIC_KEYS = {
    "gw-apim": "gwServerTimingApim",
    "gw-upstream": "gwServerTimingUpstream",
}


def _truncate_header_value(value: str) -> str:
    """Strip newlines/control chars (log injection) and bound the length."""
    cleaned = re.sub(r"[\r\n\t\x00-\x1f]", " ", value).strip()
    return cleaned[:_OCR_TRUNCATED_MAX_LEN]


def _server_timing_metrics(value: str) -> dict[str, str]:
    """Pull the raw gw-apim/gw-upstream entries out of a Server-Timing header.

    Ignores any other metrics that may be present; never raises on malformed
    input.
    """
    metrics: dict[str, str] = {}
    for part in value.split(","):
        name, _, params = part.strip().partition(";")
        key = _SERVER_TIMING_METRIC_KEYS.get(name.strip().lower())
        if key is None or key in metrics:
            continue
        metrics[key] = _truncate_header_value(params.strip()) if params else ""
    return metrics


def log_mistral_ocr_gateway_response(
    status: int, headers: Mapping[str, str], *,
    deployment: str, request_bytes: int, pages: int | None = None,
) -> None:
    """Log bounded gateway correlation metadata for one Mistral OCR response.

    Metadata only: never document bytes, OCR text, prompts or tokens.
    """
    evidence = gateway_header_values(headers, additional=_OCR_ADDITIONAL_HEADERS)
    attributes: dict[str, object] = {
        "deployment": deployment,
        "bytes": request_bytes,
        "status": status,
    }
    for name, key in _OCR_HEADER_KEYS.items():
        if name in evidence:
            attributes[key] = evidence[name]
    for name, key in _OCR_TRUNCATED_HEADER_KEYS.items():
        raw = headers.get(name)
        if raw:
            attributes[key] = _truncate_header_value(raw)
    server_timing = headers.get("server-timing")
    if server_timing:
        attributes.update(_server_timing_metrics(server_timing))
    if pages is not None:
        attributes["pages"] = pages
    level = (
        logging.INFO
        if 200 <= status < 300 and "gwError" not in attributes
        else logging.WARNING
    )
    _LOG.log(level, "mistral_ocr_gateway %s", attributes)


@dataclass
class GatewayResponseMetadata:
    dispatches: int = 0
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)

    def dispatched(self) -> None:
        self.dispatches = min(2, self.dispatches + 1)
        self.status = None
        self.headers.clear()

    def received(self, status: int, headers: Mapping[str, str]) -> None:
        if self.dispatches != 1:
            return
        self.status = status
        self.headers.update(gateway_header_values(headers))

    def response_headers(self) -> dict[str, str]:
        if not self.dispatches:
            return {}
        if self.dispatches != 1:
            return {
                "x-ai4ia-gateway-call-count": "multiple",
                "x-ai4ia-gateway-evidence": "multiple",
            }
        result = {
            **self.headers,
            "x-ai4ia-gateway-call-count": "1",
            "x-ai4ia-gateway-evidence": (
                "complete" if len(self.headers) == len(_HEADERS) else "unavailable"
            ),
        }
        if self.status is not None:
            result["x-ai4ia-gateway-status"] = str(self.status)
        return result


_current: ContextVar[GatewayResponseMetadata | None] = ContextVar(
    "apps_gateway_response_metadata", default=None,
)


@contextmanager
def capture_gateway_response_metadata() -> Iterator[GatewayResponseMetadata]:
    metadata = GatewayResponseMetadata()
    token = _current.set(metadata)
    try:
        yield metadata
    finally:
        _current.reset(token)


def gateway_dispatch_started() -> None:
    metadata = _current.get()
    if metadata is not None:
        metadata.dispatched()


def gateway_response_received(status: int, headers: Mapping[str, str]) -> None:
    metadata = _current.get()
    if metadata is not None:
        metadata.received(status, headers)
