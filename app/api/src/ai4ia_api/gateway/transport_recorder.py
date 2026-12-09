"""Metadata-only byte evidence for one gateway dispatch (OCR parity receipts).

Records digests and lengths of the exact request bytes handed to the HTTP
transport and of the raw (still content-encoded) response bytes before any
decoding or parsing. Never retains the bytes themselves, headers, credentials
or content.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

# A 30-page OCR response is far below this; the bound only stops an unbounded read.
MAX_RECORDED_RESPONSE_BYTES = 64 * 1024 * 1024
_ENCODINGS = frozenset({"identity", "gzip", "deflate", "br", "zstd"})


class RecordedResponseTooLarge(httpx.HTTPError):
    """The raw response exceeded the receipt read bound (an unknown outcome)."""

    def __init__(self) -> None:
        super().__init__("recorded response exceeded its bound")


@dataclass
class TransportRecorder:
    request_sha256: str | None = None
    request_bytes: int | None = None
    response_status: int | None = None
    response_sha256: str | None = None
    response_bytes: int | None = None
    response_content_encoding: str | None = None
    sends: int = 0
    dispatched_at: float | None = None
    headers_at: float | None = None
    body_end_at: float | None = None
    _stream_hash: Any = field(default=None, repr=False)

    def request_sent(self, body: bytes) -> None:
        self.sends += 1
        self.request_sha256 = hashlib.sha256(body).hexdigest()
        self.request_bytes = len(body)
        self.dispatched_at = time.monotonic()

    def request_stream_started(self) -> None:
        self.sends += 1
        self._stream_hash = hashlib.sha256()
        self.request_bytes = 0
        self.request_sha256 = self._stream_hash.hexdigest()
        self.dispatched_at = time.monotonic()

    def request_chunk(self, chunk: bytes) -> None:
        self._stream_hash.update(chunk)
        self.request_bytes = (self.request_bytes or 0) + len(chunk)
        self.request_sha256 = self._stream_hash.hexdigest()

    def headers_received(self, status: int, content_encoding: str | None) -> None:
        self.response_status = status
        self.headers_at = time.monotonic()
        encoding = (content_encoding or "identity").strip().lower()
        self.response_content_encoding = encoding if encoding in _ENCODINGS else "other"

    def body_received(self, body: bytes) -> None:
        self.response_sha256 = hashlib.sha256(body).hexdigest()
        self.response_bytes = len(body)
        self.body_end_at = time.monotonic()


async def read_recorded(response: httpx.Response, recorder: TransportRecorder) -> httpx.Response:
    """Read the raw body once, record it, and return an equivalent readable response.

    The returned response decodes the same raw bytes with the original
    headers, so callers parse exactly what the transport received.
    """
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_raw():
        total += len(chunk)
        if total > MAX_RECORDED_RESPONSE_BYTES:
            raise RecordedResponseTooLarge
        chunks.append(chunk)
    raw = b"".join(chunks)
    recorder.body_received(raw)
    replay = httpx.Response(
        response.status_code, headers=response.headers, content=raw, request=response.request,
    )
    await replay.aread()
    return replay
