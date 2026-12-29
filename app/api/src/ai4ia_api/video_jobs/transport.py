"""Apps-gateway video job transport: one POST and bounded status GETs, no replay.

The separately authorized content GET is bounded, identity-encoded and never retried.

Relative to the issued apps base on the lane's existing workload identity.
Only the final authorization guard can add optional app-owned correlation.
No redirects. Raw gateway job IDs never leave the service layer, and no
gateway or provider text (including upstream URLs) is ever surfaced.
"""
from __future__ import annotations

import asyncio
import email.utils
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal, Protocol

import httpx
from opentelemetry.instrumentation.utils import suppress_http_instrumentation

from . import contract
from .idempotency import StaleIdempotencyKey, require_fresh
from .media import validate_mp4

_SUBMIT_TIMEOUT = 60.0
_STATUS_TIMEOUT = 30.0
_UNSAFE_CONTENT_HEADERS = (
    "Content-Encoding", "Location", "Content-Location", "Link", "Content-Range", "Refresh", "Trailer",
)


FailureKind = Literal[
    "rejected", "throttled", "unknown_outcome", "not_found", "not_ready", "expired",
    "unavailable", "invalid_response", "redirect", "not_sent", "video_content_unverified",
]


class VideoGatewayError(Exception):
    """Safe classification only; never carries a payload, URL or provider text."""

    def __init__(
        self, kind: FailureKind, *, status: int | None = None, retry_after: int | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(kind)
        self.kind: FailureKind = kind
        self.status = status
        self.retry_after = retry_after
        self.request_id = request_id
        self.gateway_error_code: str | None = None


@dataclass(frozen=True, slots=True)
class GatewayJob:
    id: str
    status: str
    model: str
    retry_after: int | None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class GatewayClip:
    data: bytes
    request_id: str | None


def _request_id(response: httpx.Response) -> str | None:
    value = response.headers.get(contract.GATEWAY_REQUEST_ID_HEADER)
    return value if value and contract.GATEWAY_REQUEST_ID_RE.fullmatch(value) else None


BeforeSend = Callable[[], Awaitable[dict[str, str] | None]]


class VideoJobsTransport(Protocol):
    async def submit(
        self, body: dict[str, Any], *, idempotency_key: str, before_send: BeforeSend,
        signed_qualification: bool = False,
    ) -> GatewayJob: ...
    async def status(self, job_id: str, *, expected_model: str, before_send: BeforeSend) -> GatewayJob: ...
    async def content(self, job_id: str, *, before_send: BeforeSend, allow_audio: bool = False) -> GatewayClip: ...


def retry_after_seconds(value: str | None, *, now: datetime | None = None) -> int | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return min(int(value), 3600)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        return None
    delta = (when - (now or datetime.now(timezone.utc))).total_seconds()
    return max(0, min(int(delta), 3600))


def encode_submit_body(body: dict[str, Any]) -> bytes:
    """Compact UTF-8 JSON, exactly as sent; unpaired surrogates fail to encode."""
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _media_type(response: httpx.Response) -> str:
    return response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError("duplicate member")
    return dict(pairs)


def _job(response: httpx.Response, *, expected_model: str) -> GatewayJob:
    """Exactly ``{id, model, status}`` as JSON; anything else is invalid."""
    code = response.status_code
    if _media_type(response) != contract.JOB_MEDIA_TYPE or len(response.content) > contract.MAX_JOB_JSON_BYTES:
        raise VideoGatewayError("invalid_response", status=code)
    try:
        payload = json.loads(response.content.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeDecodeError, ValueError) as exc:
        raise VideoGatewayError("invalid_response", status=code) from exc
    if not isinstance(payload, dict) or set(payload) != contract.JOB_FIELDS:
        raise VideoGatewayError("invalid_response", status=code)
    job_id, status, model = payload["id"], payload["status"], payload["model"]
    if (
        not isinstance(job_id, str) or not contract.JOB_ID_RE.fullmatch(job_id)
        or not isinstance(status, str) or status not in contract.GATEWAY_STATUSES
        or not isinstance(model, str) or model != expected_model
    ):
        raise VideoGatewayError("invalid_response", status=code)
    return GatewayJob(
        id=job_id, status=status, model=model, request_id=_request_id(response),
        retry_after=retry_after_seconds(response.headers.get("Retry-After")),
    )


def _content_unverified(response: httpx.Response, raw: bytes) -> bool:
    return response.status_code == 502 and contract.gateway_error_code(
        response.headers.get("Content-Type"), raw, response.headers.get(contract.ERROR_HEADER),
    ) == "video_content_unverified"


async def bounded_submit_reply(response: httpx.Response, limit: int) -> bytes | None:
    headers = response.headers
    if any(name in headers for name in _UNSAFE_CONTENT_HEADERS):
        return None
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > limit:
            return None
        data.extend(chunk)
    if "Content-Length" in headers and (
        "Transfer-Encoding" in headers or headers.get_list("Content-Length") != [str(len(data))]
    ):
        return None
    return bytes(data)


def _status_error(response: httpx.Response) -> VideoGatewayError:
    code = response.status_code
    if not any(name in response.headers for name in _UNSAFE_CONTENT_HEADERS) and _content_unverified(
        response, response.content,
    ):
        return VideoGatewayError("video_content_unverified", status=code, request_id=_request_id(response))
    retry_after = retry_after_seconds(response.headers.get("Retry-After"))
    if 300 <= code < 400:
        return VideoGatewayError("redirect", status=code)
    kind: FailureKind = {
        contract.NOT_FOUND: "not_found", contract.NOT_READY: "not_ready",
        contract.GONE: "expired", 429: "throttled",
    }.get(code, "unavailable" if code >= 500 else "rejected")  # type: ignore[assignment]
    return VideoGatewayError(kind, status=code, retry_after=retry_after, request_id=_request_id(response))


async def _read_clip(response: httpx.Response, *, allow_audio: bool) -> GatewayClip:
    headers = response.headers
    request_id = _request_id(response)
    invalid = VideoGatewayError("invalid_response", request_id=request_id)
    if any(name in headers for name in _UNSAFE_CONTENT_HEADERS):
        raise invalid
    error = response.status_code == 502
    if error:
        limit = contract.MAX_ERROR_JSON_BYTES
    else:
        lengths = headers.get_list("Content-Length")
        if (
            response.status_code != 200 or headers.get("Content-Type", "").lower() != contract.CONTENT_MEDIA_TYPE
            or "Transfer-Encoding" in headers or len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,7}", lengths[0])
            or int(lengths[0]) > contract.MAX_CONTENT_BYTES
        ):
            raise invalid
        limit = int(lengths[0])
    data = bytearray()
    async for chunk in response.aiter_raw():
        if len(data) + len(chunk) > limit:
            raise invalid
        data.extend(chunk)
    raw = bytes(data)
    if _content_unverified(response, raw):
        raise VideoGatewayError("video_content_unverified", status=502, request_id=request_id)
    if error or len(raw) != limit:
        raise invalid
    try:
        validate_mp4(raw, allow_audio=allow_audio)
    except ValueError as exc:
        raise invalid from exc
    return GatewayClip(raw, request_id)


class HttpVideoJobsTransport:
    def __init__(
        self, base_url: str, token_provider: Callable[[], Awaitable[str]], *,
        http_client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        if not base_url.startswith("https://") and http_client is None:
            raise ValueError("The apps video base must be HTTPS.")
        self._base = base_url.rstrip("/")
        self._token_provider = token_provider
        self._http = http_client
        self._clock = clock

    async def _headers(self, accept: str, before_send: BeforeSend) -> dict[str, str]:
        try:
            token = await self._token_provider()
        except Exception as exc:  # noqa: BLE001 - credential detail is never surfaced
            raise VideoGatewayError("unavailable") from exc
        if not token or "\r" in token or "\n" in token:
            raise VideoGatewayError("unavailable")
        correlation = await before_send()
        return {**(correlation or {}), "Authorization": f"Bearer {token}", "Accept": accept}

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return self._http or httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False)

    async def _close(self, client: httpx.AsyncClient) -> None:
        if client is not self._http:
            await client.aclose()

    @asynccontextmanager
    async def submit_response(
        self, content: bytes, *, idempotency_key: str, before_send: BeforeSend,
    ) -> AsyncIterator[httpx.Response]:
        if not 0 < len(content) <= contract.MAX_REQUEST_BYTES:
            raise VideoGatewayError("not_sent")
        headers = await self._headers(contract.JOB_MEDIA_TYPE, before_send)
        headers["Content-Type"] = contract.REQUEST_MEDIA_TYPE
        # Checked after the token await, immediately before the one POST; a stale
        # key is refused locally and never replaced.
        try:
            require_fresh(idempotency_key, self._clock())
        except StaleIdempotencyKey as exc:
            raise VideoGatewayError("not_sent") from exc
        headers[contract.IDEMPOTENCY_HEADER] = idempotency_key
        client = self._client(_SUBMIT_TIMEOUT)
        try:
            with suppress_http_instrumentation():
                async with client.stream(
                    "POST", f"{self._base}{contract.OPERATION_PATH}", headers=headers, content=content,
                    follow_redirects=False, timeout=_SUBMIT_TIMEOUT,
                ) as response:
                    yield response
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise VideoGatewayError("not_sent") from exc
        except httpx.HTTPError as exc:
            raise VideoGatewayError("unknown_outcome") from exc
        finally:
            await self._close(client)

    async def submit(
        self, body: dict[str, Any], *, idempotency_key: str, before_send: BeforeSend,
        signed_qualification: bool = False,
    ) -> GatewayJob:
        try:
            content = encode_submit_body(body)
        except (TypeError, ValueError) as exc:
            raise VideoGatewayError("not_sent") from exc
        async with self.submit_response(content, idempotency_key=idempotency_key, before_send=before_send) as response:
            if signed_qualification and response.status_code == 400:
                error = VideoGatewayError("rejected", status=400, request_id=_request_id(response))
                if error.request_id:
                    code = contract.gateway_error_code(
                        response.headers.get("Content-Type"),
                        await bounded_submit_reply(response, contract.MAX_ERROR_JSON_BYTES),
                        response.headers.get(contract.ERROR_HEADER),
                    )
                    if code in contract.QUALIFICATION_SUBMIT_ERRORS:
                        error.gateway_error_code = code
                raise error
            await response.aread()
        if response.status_code == contract.SUBMIT_ACCEPTED:
            try:
                return _job(response, expected_model=body["model"])
            except VideoGatewayError as exc:
                # Accepted, but the handle is unusable: the job may exist.
                raise VideoGatewayError(
                    "unknown_outcome", status=response.status_code, request_id=_request_id(response),
                ) from exc
        if response.status_code in {contract.NOT_READY, 500, 502, 503, 504} or 200 <= response.status_code < 400:
            # Duplicate/conflict, server failure, redirect or another success code: uncertain.
            raise VideoGatewayError("unknown_outcome", status=response.status_code, request_id=_request_id(response))
        error = _status_error(response)
        if error.kind in {"not_found", "expired", "unavailable"}:
            error.kind = "rejected"
        raise error

    async def status(self, job_id: str, *, expected_model: str, before_send: BeforeSend) -> GatewayJob:
        if not contract.JOB_ID_RE.fullmatch(job_id):
            raise VideoGatewayError("invalid_response")
        headers = await self._headers(contract.JOB_MEDIA_TYPE, before_send)
        client = self._client(_STATUS_TIMEOUT)
        try:
            with suppress_http_instrumentation():
                response = await client.get(
                    f"{self._base}{contract.status_path(job_id)}", headers=headers,
                    follow_redirects=False, timeout=_STATUS_TIMEOUT,
                )
        except httpx.HTTPError as exc:
            raise VideoGatewayError("unavailable") from exc
        finally:
            await self._close(client)
        if response.status_code != contract.STATUS_OK:
            raise _status_error(response)
        job = _job(response, expected_model=expected_model)
        if job.id != job_id:
            raise VideoGatewayError("invalid_response", status=response.status_code)
        return job

    async def content(self, job_id: str, *, before_send: BeforeSend, allow_audio: bool = False) -> GatewayClip:
        if not contract.JOB_ID_RE.fullmatch(job_id):
            raise VideoGatewayError("invalid_response")
        timeout = contract.CONTENT_TIMEOUT_SECONDS
        client = self._client(timeout)
        try:
            async with asyncio.timeout(timeout):
                headers = await self._headers(contract.CONTENT_MEDIA_TYPE, before_send)
                headers["Accept-Encoding"] = "identity"
                with suppress_http_instrumentation():
                    async with client.stream(
                        "GET", f"{self._base}{contract.status_path(job_id)}/content",
                        headers=headers, follow_redirects=False, timeout=timeout,
                    ) as response:
                        return await _read_clip(response, allow_audio=allow_audio)
        except (TimeoutError, httpx.HTTPError, httpx.StreamError) as exc:
            raise VideoGatewayError("unavailable") from exc
        finally:
            await self._close(client)
