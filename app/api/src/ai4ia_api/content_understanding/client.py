"""Async Content Understanding REST client.

Verified against Microsoft Learn (2025-11-01 GA and selected
2026-06-01-preview operations):

- Submit bytes: ``POST {base}/contentunderstanding/analyzers/{analyzerId}:analyzeBinary
  ?api-version=...`` with the raw bytes as the body and the file ``Content-Type``.
  A 202 returns the ``Operation-Location`` response header.
- Poll: ``GET {operation-location}`` → ``200 {id, status, result}``; ``status`` is
  ``NotStarted``/``Running`` until terminal (``Succeeded``/``Failed``).
- Synchronous Read/Layout: ``POST …:{analyzeBinaryInline}`` returns the result
  directly and never produces or polls an operation URL.

Auth mirrors the model gateway: ``api_key`` sends the CU resource key in
``Ocp-Apim-Subscription-Key``; ``bearer`` sends a static key as a bearer when one
is configured, otherwise an AAD managed-identity token (Cognitive Services scope).
``httpx`` and the azure SDK are injected/lazy so tests run without network or the
azure libraries.

On the apps gateway lane the client instead uses only the issued
``{apps base}/contentunderstanding/`` route with the lane's managed-identity token
(apps gateway scope). There is no direct, key or legacy APIM fallback: a submit is
sent once (never replayed), polls go only to the gateway-rewritten
``analyzerResults`` URL, and bodies above the gateway's 44,040,192-byte limit are
refused before egress. See docs/runbooks/feature-enablement.md.
"""
from __future__ import annotations

import hashlib
import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from ..gateway_tracing import GatewaySpan, client_operation, count, gateway_http_scope, inject_trace_headers
from ..trace_summary import TokenEvidence, best_effort

from ..hard_quota.dispatch import admitted_dispatch

from ..config import GatewayAuthMode, Settings
from ..http_retry import parse_retry_after, request_with_retry
from ..logging_setup import emit_custom_event
from .models import (
    CU_GA_API_VERSION,
    CU_GATEWAY_MAX_UPLOAD_BYTES,
    CU_PREVIEW_API_VERSION,
    GATEWAY_TOO_LARGE_MESSAGE,
    TERMINAL_STATES,
    CUResult,
    is_valid_analyzer_id,
    parse_result,
)

logger = logging.getLogger(__name__)

# AAD scope for an Azure AI Services / Cognitive Services access token.
_CS_SCOPE = "https://cognitiveservices.azure.com/.default"
_TOKEN_REFRESH_MARGIN_S = 300
# Upper bound on a single honoured ``Retry-After`` sleep. The overall poll budget
# still applies; this only stops one absurd header from consuming it in one go.
_MAX_RETRY_AFTER_S = 30.0

# Apps gateway Content Understanding contract (planetexpress-gateway
# infra/generated/ai4ia-content-understanding/contract.json).
_GATEWAY_API_VERSIONS = frozenset({CU_GA_API_VERSION, CU_PREVIEW_API_VERSION})
_GATEWAY_ANALYZER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_GATEWAY_RESULT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_GATEWAY_ERRORS = frozenset({
    "content_understanding_disabled", "caller_not_authorized", "operation_not_enabled",
    "unsupported_query", "unexpected_body", "length_required", "request_too_large",
    "unsupported_media_type", "unsupported_content_encoding", "upstream_unavailable",
    "upstream_timeout",
})
_GATEWAY_EVIDENCE_HEADERS = {
    "x-gw-request-id": "gwRequestId",
    "apim-request-id": "apimRequestId",
    "x-gw-partition": "gwPartition",
    "x-gw-model": "gwModel",
    "x-gw-operation": "gwOperation",
    "x-gw-attempts": "gwAttempts",
    "x-gw-upstream-content-length": "gwUpstreamContentLength",
}
_EVIDENCE_VALUE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_MEDIA_TYPE = re.compile(r"[A-Za-z0-9!#$&^_.+-]{1,127}/[A-Za-z0-9!#$&^_.+-]{1,127}")


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    """The ``Retry-After`` delay on ``resp`` in seconds, or ``None`` if absent."""
    raw = resp.headers.get("retry-after")
    if not raw:
        return None
    return parse_retry_after(raw)


class CUTokenProvider(Protocol):
    def __call__(self) -> Awaitable[str]: ...


class _AadTokenProvider:
    """Caches + refreshes an AAD token for Cognitive Services, single-flight.

    The credential is created lazily on first call so importing this module never
    requires the azure SDK; tests inject a provider and never reach this path.
    """

    def __init__(self, credential: Any | None = None) -> None:
        self._credential = credential
        self._owns_credential = credential is None
        self._token: Any | None = None
        self._lock = asyncio.Lock()

    def _fresh(self) -> bool:
        tok = self._token
        return tok is not None and (tok.expires_on - time.time()) > _TOKEN_REFRESH_MARGIN_S

    async def __call__(self) -> str:
        if self._fresh():
            return self._token.token  # pyright: ignore[reportOptionalMemberAccess]
        async with self._lock:
            if self._fresh():
                return self._token.token  # pyright: ignore[reportOptionalMemberAccess]
            if self._credential is None:
                from azure.identity.aio import DefaultAzureCredential

                self._credential = DefaultAzureCredential()
            self._token = await self._credential.get_token(_CS_SCOPE)
            return self._token.token  # pyright: ignore[reportOptionalMemberAccess]

    async def close(self) -> None:
        if self._owns_credential and self._credential is not None:
            close = getattr(self._credential, "close", None)
            if close is not None:
                await close()


class ContentUnderstandingError(Exception):
    """An upstream CU error (non-2xx, missing Operation-Location, or timeout)."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        gateway_code: str | None = None,
        outcome_unknown: bool = False,
    ) -> None:
        super().__init__(f"content understanding error {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail
        self.gateway_code = gateway_code
        self.outcome_unknown = outcome_unknown


def _http_error_detail(resp: httpx.Response) -> str:
    """Bounded provider-owned code only; response messages can echo document data."""
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("code"):
            return f"upstream code={str(error['code'])[:80]}"
        if body.get("code"):
            return f"upstream code={str(body['code'])[:80]}"
    return f"upstream status={resp.status_code}"


def _gateway_evidence(headers: Mapping[str, str]) -> dict[str, str]:
    """Bounded correlation metadata only; never bodies, tokens or URLs."""
    return {
        key: value
        for name, key in _GATEWAY_EVIDENCE_HEADERS.items()
        if (value := headers.get(name)) is not None and _EVIDENCE_VALUE.fullmatch(value)
    }


def _gateway_error(resp: httpx.Response, *, submitted: bool) -> ContentUnderstandingError:
    """Classify a gateway answer by ``x-gw-error`` plus ``apim-request-id``."""
    status = resp.status_code
    reason = resp.headers.get("x-gw-error")
    code = None if reason is None else reason if reason in _GATEWAY_ERRORS else "unrecognized"
    unknown = submitted and status in (502, 504) and (
        code is not None or "apim-request-id" not in resp.headers
    )
    if code is not None:
        detail = f"gateway code={code}"
    elif status in (429, 503) and "apim-request-id" not in resp.headers:
        detail = "gateway not ready before dispatch"
    elif status == 401:
        detail = "gateway rejected the lane token"
    else:
        detail = _http_error_detail(resp)
    if code == "content_understanding_disabled":
        detail += "; Content Understanding is not enabled on the gateway"
    elif code == "request_too_large":
        detail = GATEWAY_TOO_LARGE_MESSAGE
    if unknown:
        detail += "; outcome unknown, not resent"
    return ContentUnderstandingError(status, detail, gateway_code=code, outcome_unknown=unknown)


class ContentUnderstandingClient:
    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
        token_provider: CUTokenProvider | None = None,
    ) -> None:
        self._base = (settings.cu_base_url or "").rstrip("/")
        self._api_version = settings.cu_api_version
        self._auth_mode = settings.cu_auth_mode
        self._api_key = settings.cu_api_key
        self._timeout = settings.cu_timeout_seconds
        self._poll_interval = settings.cu_poll_interval_seconds
        self._max_poll = settings.cu_max_poll_seconds
        # Transient-retry policy for the idempotent GET poll only. The submit POST
        # starts a new analyze operation and is never retried — see
        # ai4ia_api.http_retry.
        self._retry_policy = settings.outbound_retry_policy()
        self._http = http_client
        self._token_provider = token_provider
        self._owns_token_provider = token_provider is None
        self._hard_quota_enabled = settings.hard_quota_enabled
        self._group_policy_enabled = settings.group_policy_enabled
        self._gateway = settings.apps_content_understanding_enabled
        self._gateway_netloc = ""
        self._gateway_results_prefix = ""
        if self._gateway:
            # Only the lane token may authorize gateway calls; never construct the
            # Cognitive Services credential or send a key on this route.
            if token_provider is None:
                raise RuntimeError(
                    "Apps gateway Content Understanding requires the apps-lane token provider."
                )
            self._api_key = None
            self._auth_mode = GatewayAuthMode.bearer
            parsed = urlsplit(self._base)
            self._gateway_netloc = parsed.netloc.lower()
            self._gateway_results_prefix = f"{parsed.path}/contentunderstanding/analyzerResults/"

    @property
    def gateway(self) -> bool:
        return self._gateway

    def _check_gateway_document(self, data: bytes, content_type: str) -> None:
        """GR-6 and the gateway's raw-body shape, checked before any egress."""
        if not data:
            raise ContentUnderstandingError(422, "document is empty")
        if len(data) > CU_GATEWAY_MAX_UPLOAD_BYTES:
            raise ContentUnderstandingError(
                413, GATEWAY_TOO_LARGE_MESSAGE, gateway_code="request_too_large",
            )
        media_type = content_type.split(";", 1)[0].strip().lower()
        if (
            "\r" in content_type or "\n" in content_type
            or _MEDIA_TYPE.fullmatch(media_type) is None
            or media_type.startswith("multipart/")
        ):
            raise ContentUnderstandingError(
                415, "document media type is not supported by the gateway",
                gateway_code="unsupported_media_type",
            )

    async def _post_document(
        self, client: httpx.AsyncClient, url: str, *, headers: dict[str, str], data: bytes,
        telemetry: GatewaySpan,
    ) -> httpx.Response:
        if self._gateway:
            self._check_gateway_document(data, headers.get("Content-Type", ""))
            headers = {**headers, "Content-Length": str(len(data))}
        async with admitted_dispatch(
            "document", {"operation": url, "dataDigest": hashlib.sha256(data).hexdigest()},
            required=self._hard_quota_enabled,
            policy_required=self._group_policy_enabled,
        ) as admission:
            if self._gateway:
                # Exactly one attempt: an accepted analyze may be billed, so a lost
                # answer is unknown, never a reason to resend.
                try:
                    with gateway_http_scope(telemetry.span is not None):
                        response = await client.post(
                            url, headers=inject_trace_headers(headers, telemetry.span),
                            content=data, follow_redirects=False,
                        )
                    telemetry.response(response)
                except httpx.TimeoutException as exc:
                    raise ContentUnderstandingError(
                        504, "gateway request timed out; outcome unknown, not resent",
                        outcome_unknown=True,
                    ) from exc
                except httpx.TransportError as exc:
                    raise ContentUnderstandingError(
                        502, "gateway transport failed; outcome unknown, not resent",
                        outcome_unknown=True,
                    ) from exc
                if response.is_redirect:
                    raise ContentUnderstandingError(502, "gateway redirect refused")
            else:
                response = await client.post(url, headers=headers, content=data)
            if 200 <= response.status_code < 300:
                admission.report()
            return response

    def _gateway_api_version(self, api_version: str) -> str:
        if self._gateway and api_version not in _GATEWAY_API_VERSIONS:
            raise ContentUnderstandingError(
                400, "api-version is not issued on the gateway", gateway_code="unsupported_query",
            )
        return api_version

    def _checked_analyzer_id(self, analyzer_id: str) -> str:
        # Defense in depth: the request model validates this at creation time,
        # but the ``Analyzer`` domain model itself does not, so a persisted
        # legacy id (or any other path that builds an ``Analyzer`` directly)
        # could otherwise reach this URL unvalidated.
        if not is_valid_analyzer_id(analyzer_id) or (
            self._gateway and _GATEWAY_ANALYZER_ID.fullmatch(analyzer_id) is None
        ):
            raise ValueError(f"invalid content understanding analyzer id: {analyzer_id!r}")
        return analyzer_id

    def analyzer_url(
        self,
        analyzer_id: str,
        *,
        action: str,
        api_version: str | None = None,
    ) -> str:
        analyzer_id = self._checked_analyzer_id(analyzer_id)
        version = self._gateway_api_version(api_version or self._api_version)
        return (
            f"{self._base}/contentunderstanding/analyzers/{analyzer_id}"
            f":{action}?api-version={version}"
        )

    def submit_url(
        self, analyzer_id: str, *, api_version: str | None = None
    ) -> str:
        return self.analyzer_url(
            analyzer_id, action="analyzeBinary", api_version=api_version
        )

    def inline_url(
        self,
        analyzer_id: str,
        *,
        api_version: str = CU_PREVIEW_API_VERSION,
        allow_input_truncation: bool | None = None,
    ) -> str:
        url = self.analyzer_url(
            analyzer_id, action="analyzeBinaryInline", api_version=api_version
        )
        if allow_input_truncation is not None:
            url += f"&allowInputTruncation={'true' if allow_input_truncation else 'false'}"
        return url

    def get_analyzer_url(
        self, analyzer_id: str, *, api_version: str | None = None
    ) -> str:
        analyzer_id = self._checked_analyzer_id(analyzer_id)
        version = self._gateway_api_version(api_version or self._api_version)
        return (
            f"{self._base}/contentunderstanding/analyzers/{analyzer_id}"
            f"?api-version={version}"
        )

    def gateway_poll_url(self, operation_location: str | None) -> str:
        """The exact gateway ``analyzerResults`` URL, or a refusal before any token is sent."""
        if not operation_location:
            raise ContentUnderstandingError(
                502, "gateway response missing Operation-Location; not polled"
            )
        value = operation_location.strip()
        refused = ContentUnderstandingError(502, "foreign Operation-Location refused; not polled")
        if len(value) > 2048 or any(ch in value for ch in "\r\n\t \\"):
            raise refused
        try:
            parts = urlsplit(value)
            _ = parts.port  # raises on a malformed port
        except ValueError as exc:
            raise refused from exc
        if (
            parts.scheme != "https"
            or parts.netloc.lower() != self._gateway_netloc
            or parts.username is not None
            or parts.password is not None
            or parts.fragment
            or "#" in value
        ):
            raise refused
        if not parts.path.startswith(self._gateway_results_prefix):
            raise refused
        result_id = parts.path[len(self._gateway_results_prefix):]
        version = parts.query.removeprefix("api-version=")
        if (
            _GATEWAY_RESULT_ID.fullmatch(result_id) is None
            or parts.query != f"api-version={version}"
            or version not in _GATEWAY_API_VERSIONS
        ):
            raise refused
        return f"https://{self._gateway_netloc}{parts.path}?api-version={version}"

    async def _auth_headers(self, content_type: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if content_type:
            headers["Content-Type"] = content_type
        if self._gateway:
            headers["Authorization"] = f"Bearer {await self._gateway_token()}"
        elif self._auth_mode == GatewayAuthMode.api_key and self._api_key:
            headers["Ocp-Apim-Subscription-Key"] = self._api_key
        elif self._auth_mode == GatewayAuthMode.bearer:
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
            else:
                headers["Authorization"] = f"Bearer {await self._token()}"
        return headers

    async def _gateway_token(self) -> str:
        assert self._token_provider is not None
        try:
            # Called per request; the lane provider refreshes before expiry.
            token = await self._token_provider()
        except Exception as exc:  # noqa: BLE001 - never fall back to another credential
            raise ContentUnderstandingError(
                503, "gateway authentication is unavailable"
            ) from exc
        if not isinstance(token, str) or not token or "\r" in token or "\n" in token:
            raise ContentUnderstandingError(503, "gateway authentication is unavailable")
        return token

    async def _token(self) -> str:
        if self._token_provider is None:
            self._token_provider = _AadTokenProvider()
        return await self._token_provider()

    def _client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._http is not None:
            return self._http, False
        if self._gateway:
            # No ambient proxy and no redirects on the gateway route.
            return httpx.AsyncClient(
                timeout=self._timeout, trust_env=False, follow_redirects=False,
            ), True
        return httpx.AsyncClient(timeout=self._timeout), True

    def _record(self, phase: str, resp: httpx.Response | None, **fields: object) -> None:
        attributes: dict[str, object] = {"phase": phase, **fields}
        if resp is not None:
            attributes["status"] = resp.status_code
            attributes.update(_gateway_evidence(resp.headers))
        level = (
            logging.INFO
            if resp is not None and resp.status_code < 400 and "error" not in fields
            else logging.WARNING
        )
        logger.log(level, "content_understanding_gateway %s", attributes)
        emit_custom_event("content_understanding_gateway", attributes)

    async def _submit_binary(
        self,
        client: httpx.AsyncClient,
        analyzer_id: str,
        data: bytes,
        content_type: str,
        api_version: str | None = None,
        *,
        telemetry: GatewaySpan,
    ) -> str:
        url = self.submit_url(analyzer_id, api_version=api_version)
        if self._gateway:
            self._check_gateway_document(data, content_type or "application/octet-stream")
        headers = await self._auth_headers(content_type or "application/octet-stream")
        resp = await self._post_document(client, url, headers=headers, data=data, telemetry=telemetry)
        if self._gateway:
            return self._gateway_submitted(resp, len(data))
        if resp.status_code >= 400:
            raise ContentUnderstandingError(
                resp.status_code, _http_error_detail(resp)
            )
        op = resp.headers.get("operation-location") or resp.headers.get(
            "Operation-Location"
        )
        if not op:
            raise ContentUnderstandingError(
                resp.status_code, "response missing Operation-Location header"
            )
        return op

    def _gateway_submitted(self, resp: httpx.Response, size: int) -> str:
        if resp.status_code >= 400:
            error = _gateway_error(resp, submitted=True)
            self._record("submit", resp, bytes=size, error=error.gateway_code or "provider")
            raise error
        if resp.status_code != 202:
            self._record("submit", resp, bytes=size, error="unexpected_status")
            raise ContentUnderstandingError(502, "gateway submit did not return 202")
        removed = resp.headers.get("x-gw-operation-location", "").lower() == "removed"
        try:
            if removed:
                raise ContentUnderstandingError(
                    502, "gateway removed a foreign Operation-Location; not polled"
                )
            poll_url = self.gateway_poll_url(resp.headers.get("operation-location"))
        except ContentUnderstandingError:
            self._record("submit", resp, bytes=size, error="operation_location")
            raise
        self._record(
            "submit", resp, bytes=size,
            operationLocationOrigin=f"https://{self._gateway_netloc}",
        )
        return poll_url

    async def _poll_once(
        self, client: httpx.AsyncClient, operation_url: str
    ) -> tuple[dict[str, Any], float | None]:
        if self._gateway:
            body, retry_after, _ = await self._gateway_poll(client, operation_url)
            return body, retry_after
        headers = await self._auth_headers()
        resp = await request_with_retry(
            lambda: client.get(operation_url, headers=headers),
            method="GET",
            policy=self._retry_policy,
        )
        if resp.status_code >= 400:
            raise ContentUnderstandingError(
                resp.status_code, _http_error_detail(resp)
            )
        return resp.json(), _retry_after_seconds(resp)

    async def _gateway_get(
        self, client: httpx.AsyncClient, url: str, *, operation: str,
    ) -> httpx.Response:
        with client_operation(
            operation, "gateway", url, {"gen_ai.operation.name": operation}, enabled=self._gateway,
        ) as telemetry:
            async def send() -> httpx.Response:
                # A fresh token per attempt; idempotent GETs may be retried.
                headers = await self._auth_headers()
                with gateway_http_scope(telemetry.span is not None):
                    return await client.get(
                        url, headers=inject_trace_headers(headers, telemetry.span), follow_redirects=False,
                    )

            try:
                resp = await request_with_retry(send, method="GET", policy=self._retry_policy)
            except httpx.TimeoutException as exc:
                raise ContentUnderstandingError(504, "gateway request timed out") from exc
            except httpx.TransportError as exc:
                raise ContentUnderstandingError(502, "gateway transport failed") from exc
            telemetry.response(resp)
            if self._gateway and resp.status_code >= 400:
                telemetry.error(str(resp.status_code))
            if resp.is_redirect:
                raise ContentUnderstandingError(502, "gateway redirect refused")
            return resp

    async def _gateway_poll(
        self, client: httpx.AsyncClient, operation_url: str
    ) -> tuple[dict[str, Any], float | None, httpx.Response]:
        url = self.gateway_poll_url(operation_url)
        resp = await self._gateway_get(client, url, operation="content_understanding.poll")
        if resp.status_code >= 400:
            error = _gateway_error(resp, submitted=False)
            self._record("poll", resp, error=error.gateway_code or "provider")
            raise error
        try:
            body = resp.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self._record("poll", resp, error="malformed")
            raise ContentUnderstandingError(502, "poll response was not an object")
        return body, _retry_after_seconds(resp), resp

    async def submit_binary(
        self,
        analyzer_id: str,
        data: bytes,
        content_type: str,
        *,
        api_version: str | None = None,
    ) -> str:
        """POST the bytes and return the ``Operation-Location`` poll URL."""
        client, owned = self._client()
        try:
            with self._analysis_span() as telemetry:
                return await self._submit_binary(
                    client, analyzer_id, data, content_type, api_version, telemetry=telemetry,
                )
        finally:
            if owned:
                await client.aclose()

    async def poll_once(self, operation_url: str) -> dict[str, Any]:
        client, owned = self._client()
        try:
            body, _ = await self._poll_once(client, operation_url)
            return body
        finally:
            if owned:
                await client.aclose()

    async def get_analyzer(
        self, analyzer_id: str, *, api_version: str | None = None
    ) -> dict[str, Any]:
        client, owned = self._client()
        try:
            url = self.get_analyzer_url(analyzer_id, api_version=api_version)
            if self._gateway:
                resp = await self._gateway_get(client, url, operation="content_understanding.get_analyzer")
                if resp.status_code >= 400:
                    raise _gateway_error(resp, submitted=False)
            else:
                headers = await self._auth_headers()
                resp = await request_with_retry(
                    lambda: client.get(url, headers=headers),
                    method="GET",
                    policy=self._retry_policy,
                )
                if resp.status_code >= 400:
                    raise ContentUnderstandingError(
                        resp.status_code, _http_error_detail(resp)
                    )
            body = resp.json()
            if not isinstance(body, dict):
                raise ContentUnderstandingError(
                    502, "analyzer response was not an object"
                )
            return body
        finally:
            if owned:
                await client.aclose()

    async def analyze_inline(
        self,
        analyzer_id: str,
        data: bytes,
        content_type: str,
        *,
        api_version: str = CU_PREVIEW_API_VERSION,
        allow_input_truncation: bool | None = None,
    ) -> CUResult:
        with self._analysis_span() as telemetry:
            result = await self._analyze_inline(
                analyzer_id, data, content_type, api_version=api_version,
                allow_input_truncation=allow_input_truncation, telemetry=telemetry,
            )
            self._record_analysis(telemetry, result)
            return result

    async def _analyze_inline(
        self, analyzer_id: str, data: bytes, content_type: str, *,
        api_version: str, allow_input_truncation: bool | None, telemetry: GatewaySpan,
    ) -> CUResult:
        client, owned = self._client()
        try:
            url = self.inline_url(
                analyzer_id, api_version=api_version,
                allow_input_truncation=allow_input_truncation,
            )
            media_type = content_type or "application/octet-stream"
            if self._gateway:
                self._check_gateway_document(data, media_type)
            headers = await self._auth_headers(media_type)
            resp = await self._post_document(client, url, headers=headers, data=data, telemetry=telemetry)
            if resp.status_code >= 400:
                if self._gateway:
                    error = _gateway_error(resp, submitted=True)
                    self._record(
                        "inline", resp, bytes=len(data), error=error.gateway_code or "provider",
                    )
                    raise error
                raise ContentUnderstandingError(
                    resp.status_code, _http_error_detail(resp)
                )
            try:
                body = resp.json()
            except ValueError:
                body = None
            if not isinstance(body, dict):
                if self._gateway:
                    self._record("inline", resp, bytes=len(data), error="malformed")
                raise ContentUnderstandingError(
                    502, "synchronous analysis response was not an object"
                )
            result = parse_result(body)
            if self._gateway:
                self._record(
                    "inline", resp, bytes=len(data), terminalState=result.status,
                    usagePresent=_usage_present(body),
                )
            return result
        finally:
            if owned:
                await client.aclose()

    async def analyze(
        self,
        analyzer_id: str,
        data: bytes,
        content_type: str,
        *,
        api_version: str | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> CUResult:
        """Submit + poll until the operation reaches a terminal state.

        Raises :class:`ContentUnderstandingError` on an upstream error or if the
        poll budget (``cu_max_poll_seconds``) is exhausted. One ``httpx`` client
        (and TLS connection) is reused across the submit + every poll.
        """
        with self._analysis_span() as telemetry:
            result = await self._analyze(
                analyzer_id, data, content_type, api_version=api_version, sleep=sleep, telemetry=telemetry,
            )
            self._record_analysis(telemetry, result)
            return result

    def _analysis_span(self):
        provider = "azure.ai.content_understanding"
        return client_operation(
            "analyze", "model", self._base, {
                "gen_ai.operation.name": "analyze", "gen_ai.provider.name": provider,
                "gen_ai.system": provider,
            }, enabled=self._gateway,
        )

    @staticmethod
    def _record_analysis(telemetry: GatewaySpan, result: CUResult) -> None:
        if telemetry.span is None:
            return
        if result.status.lower() == "failed":
            telemetry.error("provider")
        elif result.status.lower() in {"cancelled", "canceled"}:
            telemetry.error("cancelled")

        def record_usage() -> None:
            tokens = result.usage.get("tokens")
            if not isinstance(tokens, dict) or not 1 <= len(tokens) <= 64:
                return
            inputs, outputs = [], []
            for name, value in tokens.items():
                if not isinstance(name, str):
                    continue
                if name.endswith("-output"):
                    outputs.append(count(value))
                elif name.endswith("-input"):
                    inputs.append(count(value))

            def total(values: list[int | None]) -> int | None:
                return count(sum(value for value in values if value is not None)) if (
                    values and None not in values
                ) else None

            telemetry.usage = TokenEvidence(inputTokens=total(inputs), outputTokens=total(outputs))
            for name, value in (
                ("gen_ai.usage.input_tokens", telemetry.usage.inputTokens),
                ("gen_ai.usage.output_tokens", telemetry.usage.outputTokens),
            ):
                if value is not None:
                    telemetry.attribute(name, value)

        best_effort(record_usage)

    async def _analyze(
        self, analyzer_id: str, data: bytes, content_type: str, *,
        api_version: str | None, sleep: Callable[[float], Awaitable[None]], telemetry: GatewaySpan,
    ) -> CUResult:
        client, owned = self._client()
        try:
            operation_url = await self._submit_binary(
                client, analyzer_id, data, content_type, api_version, telemetry=telemetry,
            )
            deadline = time.monotonic() + self._max_poll
            polls = 0
            resp: httpx.Response | None = None
            while True:
                polls += 1
                if self._gateway:
                    body, retry_after, resp = await self._gateway_poll(client, operation_url)
                else:
                    body, retry_after = await self._poll_once(client, operation_url)
                status = str(body.get("status", "")).lower()
                if status in TERMINAL_STATES:
                    if self._gateway:
                        self._record(
                            "final_poll", resp, pollCount=polls,
                            terminalState=str(body.get("status"))[:32],
                            usagePresent=_usage_present(body),
                        )
                    return parse_result(body)
                if time.monotonic() >= deadline:
                    if self._gateway:
                        self._record("final_poll", None, pollCount=polls, error="deadline")
                    raise ContentUnderstandingError(
                        408, "content understanding analyze timed out"
                    )
                # Honour the service's own pacing when it asks for it. Polling
                # faster than Retry-After is what earns a 429 on a busy analyzer;
                # the value is clamped so a hostile or fat-fingered header cannot
                # stall a request for the whole poll budget in one sleep.
                delay = self._poll_interval
                if retry_after is not None:
                    delay = max(delay, min(retry_after, _MAX_RETRY_AFTER_S))
                await sleep(delay)
        finally:
            if owned:
                await client.aclose()

    async def close(self) -> None:
        if self._owns_token_provider and self._token_provider is not None:
            close = getattr(self._token_provider, "close", None)
            if close is not None:
                await close()


def _usage_present(body: dict[str, Any]) -> bool:
    result = body.get("result")
    return isinstance(body.get("usage"), dict) or (
        isinstance(result, dict) and isinstance(result.get("usage"), dict)
    )
