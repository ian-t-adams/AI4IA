"""Read platform metrics through ARM's single-resource Metrics - List API.

Monitoring Reader on the containing resource group is sufficient. Mixed
aggregations remain separate requests, so an unsupported aggregation or a failed
group cannot discard healthy siblings. Missing datapoints remain unknown.
Timespans use UTC Z timestamps to avoid ARM misreading '+' offsets as spaces.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, Field

from ..http_retry import RetryPolicy, request_with_retry
from .models import MetricPoint, MetricRequest

logger = logging.getLogger(__name__)
ARM_ENDPOINT = "https://management.azure.com"
METRICS_API_VERSION = "2023-10-01"
_REQUEST_TIMEOUT_SECONDS = 300
_METRICS_RETRY_POLICY = RetryPolicy(
    max_attempts=3,
    deadline_seconds=_REQUEST_TIMEOUT_SECONDS,
    retry_after_cap_seconds=5,
    retryable_status=frozenset({408, 429, 500, 502, 503, 504}),
)


@runtime_checkable
class MetricsQuerier(Protocol):
    async def query(
        self,
        resource_id: str,
        requests: list[MetricRequest],
        *,
        window_minutes: int,
        granularity_minutes: int,
    ) -> list[MetricPoint]: ...

    async def close(self) -> None: ...


def _metric_namespace(resource_id: str) -> str:
    marker = "/providers/"
    index = resource_id.find(marker)
    if index == -1:
        raise ValueError(f"resource id has no '/providers/' segment: {resource_id!r}")
    parts = [p for p in resource_id[index + len(marker):].split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"cannot derive metric namespace from resource id: {resource_id!r}")
    return f"{parts[0]}/{parts[1]}"


def _safe_error_reason(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        try:
            code = exc.response.json().get("error", {}).get("code")
        except (ValueError, AttributeError):
            code = None
        return f"HTTP {status} ({code})" if code else f"HTTP {status}"
    return "query failed"


def _safe_metric_error_reason(error_code: str) -> str:
    return f"metric query failed ({error_code})"


def _safe_metric_error_message(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:512] if text else None


class _MetricName(BaseModel):
    value: str


class _DataPoint(BaseModel):
    count: float | None = None
    total: float | None = None
    average: float | None = None
    maximum: float | None = None


class _TimeSeries(BaseModel):
    data: list[_DataPoint] | None = Field(default_factory=list)


class _Metric(BaseModel):
    name: _MetricName
    unit: str | None = None
    timeseries: list[_TimeSeries] | None = Field(default_factory=list)
    errorCode: str | None = None
    errorMessage: str | None = None


class _MetricsResponse(BaseModel):
    value: list[_Metric] | None


class AzureMonitorQuerier:
    """One pooled ARM client with a bounded number of in-flight resource reads."""

    def __init__(self) -> None:
        from azure.identity.aio import DefaultAzureCredential

        self._credential = DefaultAzureCredential()
        # Azure SDK's former aiohttp transport defaults to 300s connect/read.
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(_REQUEST_TIMEOUT_SECONDS), follow_redirects=False,
        )
        self._concurrency = asyncio.Semaphore(4)

    async def query(
        self,
        resource_id: str,
        requests: list[MetricRequest],
        *,
        window_minutes: int,
        granularity_minutes: int,
    ) -> list[MetricPoint]:
        namespace = _metric_namespace(resource_id)
        # Resource ids are paths, never arbitrary URLs or query strings.
        if not resource_id.startswith("/subscriptions/") or any(
            char in resource_id for char in ("?", "#", "\\")
        ):
            raise ValueError("Expected an ARM resource id")
        groups: dict[str, list[MetricRequest]] = {}
        for req in requests:
            groups.setdefault(req.aggregation, []).append(req)
        end = datetime.now(timezone.utc)
        start = end - timedelta(minutes=window_minutes)
        resolved: dict[tuple[str, str], _Metric] = {}
        group_errors: dict[str, str] = {}
        for aggregation, group_requests in groups.items():
            try:
                async with asyncio.timeout(_REQUEST_TIMEOUT_SECONDS), self._concurrency:
                    token = await self._credential.get_token(f"{ARM_ENDPOINT}/.default")

                    async def send() -> httpx.Response:
                        return await self._client.get(
                            f"{ARM_ENDPOINT}{resource_id.rstrip('/')}"
                            "/providers/Microsoft.Insights/metrics",
                            headers={"Authorization": f"Bearer {token.token}"},
                            params={
                                "api-version": METRICS_API_VERSION,
                                "metricnamespace": namespace,
                                "metricnames": ",".join(r.name for r in group_requests),
                                "timespan": (
                                    f"{start:%Y-%m-%dT%H:%M:%SZ}/{end:%Y-%m-%dT%H:%M:%SZ}"
                                ),
                                "interval": f"PT{granularity_minutes}M",
                                "aggregation": aggregation.capitalize(),
                            },
                        )

                    response = await request_with_retry(
                        send, method="GET", policy=_METRICS_RETRY_POLICY,
                    )
                    response.raise_for_status()
                    result = _MetricsResponse.model_validate(response.json())
            except Exception as exc:  # one failed group must not discard siblings
                logger.warning("Azure Monitor metrics aggregation %s failed: %s",
                               aggregation, _safe_error_reason(exc))
                group_errors[aggregation] = _safe_error_reason(exc)
                continue
            for metric in result.value or []:
                resolved[(metric.name.value, aggregation)] = metric
        return [
            self._resolve(req, resolved.get((req.name, req.aggregation)),
                          group_errors.get(req.aggregation))
            for req in requests
        ]

    @staticmethod
    def _resolve(
        req: MetricRequest, metric: _Metric | None, error: str | None = None,
    ) -> MetricPoint:
        value: float | None = None
        unit = req.unit
        code = metric.errorCode if metric else None
        failed = code is not None and code != "Success" and code != ""
        if failed and code:
            error = _safe_metric_error_reason(code)
        if metric is not None and error is None:
            unit = metric.unit or unit
            for ts in metric.timeseries or []:
                for dp in reversed(ts.data or []):
                    candidate = getattr(dp, req.aggregation)
                    if candidate is not None:
                        value = float(candidate)
                        break
                if value is not None:
                    break
        return MetricPoint(
            name=req.name, label=req.label, aggregation=req.aggregation,
            value=value, unit=unit, error=error,
            errorCode=code if failed else None,
            errorMessage=_safe_metric_error_message(metric.errorMessage)
            if metric and failed else None,
        )

    async def close(self) -> None:
        try:
            await self._client.aclose()
        finally:
            await self._credential.close()
