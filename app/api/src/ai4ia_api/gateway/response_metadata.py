"""Bounded, request-local transport evidence; never routing or model identity."""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import re

_HEADERS = ("x-gw-request-id", "apim-request-id", "x-gw-partition", "x-gw-model")
_VALUE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


@dataclass
class GatewayResponseMetadata:
    dispatches: int = 0
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    buffered_nonstreaming: bool = False

    def dispatched(self) -> None:
        self.dispatches = min(2, self.dispatches + 1)
        self.status = None
        self.headers.clear()
        self.buffered_nonstreaming = False

    def received(self, status: int, headers: Mapping[str, str]) -> None:
        if self.dispatches != 1:
            return
        self.status = status
        for name in _HEADERS:
            value = headers.get(name)
            if value is not None and _VALUE.fullmatch(value):
                self.headers[name] = value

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
        if self.buffered_nonstreaming:
            result["x-ai4ia-gateway-delivery"] = "buffered-nonstreaming"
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


def gateway_buffered_nonstreaming() -> None:
    metadata = _current.get()
    if metadata is not None and metadata.dispatches == 1:
        metadata.buffered_nonstreaming = True
