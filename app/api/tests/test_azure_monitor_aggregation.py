"""ARM transport regressions: exact queries, aggregation isolation and unknowns."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from ai4ia_api.metrics.azure_monitor import ARM_ENDPOINT, AzureMonitorQuerier
from ai4ia_api.metrics.models import MetricRequest
from ai4ia_api.metrics.service import PANEL_SPECS

RESOURCE = "/subscriptions/x/resourceGroups/rg/providers/Microsoft.DocumentDB/databaseAccounts/c"


@pytest.fixture
def fast_retries(monkeypatch):
    from ai4ia_api.http_retry import request_with_retry

    sleep = AsyncMock()

    async def retry(send, **kwargs):
        return await request_with_retry(send, **kwargs, sleep=sleep)

    monkeypatch.setattr("ai4ia_api.metrics.azure_monitor.request_with_retry", retry)
    return sleep


def metric(name, **fields):
    return {"name": {"value": name}, **fields}


def querier_with(handler):
    querier = AzureMonitorQuerier()
    querier._credential = AsyncMock()
    querier._credential.get_token.return_value = SimpleNamespace(token="test-token")
    querier._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=300)
    return querier


async def query(querier, requests):
    return await querier.query(RESOURCE, requests, window_minutes=60, granularity_minutes=60)


@pytest.mark.parametrize("aggregation", ["count", "total", "average", "maximum"])
async def test_aggregation_mapping_and_exact_arm_request(aggregation, monkeypatch):
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 12, 0, 30, 24, 839408, tzinfo=timezone.utc)
    monkeypatch.setattr("ai4ia_api.metrics.azure_monitor.datetime", clock)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"value": [
            metric("Foo", unit="Count", timeseries=[{"data": [{aggregation: 42}]}]),
        ]})

    querier = querier_with(handler)
    points = await query(querier, [MetricRequest(name="Foo", label="Foo", aggregation=aggregation)])
    assert points[0].value == 42
    assert points[0].unit == "Count"
    (call,) = calls
    assert str(call.url).split("?")[0] == (
        f"{ARM_ENDPOINT}{RESOURCE}/providers/Microsoft.Insights/metrics"
    )
    assert call.url.query == (
        b"api-version=2023-10-01"
        b"&metricnamespace=Microsoft.DocumentDB%2FdatabaseAccounts"
        b"&metricnames=Foo"
        b"&timespan=2026-12-11T23%3A30%3A24Z%2F2026-12-12T00%3A30%3A24Z"
        b"&interval=PT60M"
        b"&aggregation=" + aggregation.capitalize().encode("ascii")
    )
    for forbidden in (b"+", b"%2B", b" ", b"%20"):
        assert forbidden not in call.url.query.upper()
    clock.now.assert_called_once_with(timezone.utc)
    assert dict(call.url.params) == {
        "api-version": "2023-10-01",
        "metricnamespace": "Microsoft.DocumentDB/databaseAccounts",
        "metricnames": "Foo",
        "timespan": call.url.params["timespan"],
        "interval": "PT60M",
        "aggregation": aggregation.capitalize(),
    }
    start, end = map(datetime.fromisoformat, call.url.params["timespan"].split("/"))
    assert (end - start).total_seconds() == 3600
    assert start.utcoffset().total_seconds() == 0
    assert call.headers["Authorization"] == "Bearer test-token"
    querier._credential.get_token.assert_awaited_once_with(f"{ARM_ENDPOINT}/.default")
    assert querier._client.timeout.read == 300
    await querier.close()


def test_cosmos_panel_spec_requests_count_for_total_requests():
    cosmos = next(s for s in PANEL_SPECS if s.key == "cosmos")
    assert next(m for m in cosmos.metrics if m.name == "TotalRequests").aggregation == "count"


@pytest.mark.parametrize("key,expected_groups", [("cosmos", 3), ("containerApp", 2), ("search", 1)])
async def test_panels_split_only_by_aggregation_and_preserve_order(key, expected_groups):
    calls = []
    requests = list(next(s for s in PANEL_SPECS if s.key == key).metrics)

    def handler(request):
        params = request.url.params
        for forbidden in (b"+", b"%2B", b" ", b"%20"):
            assert forbidden not in request.url.query.upper()
        calls.append(dict(params))
        aggregation = params["aggregation"].lower()
        return httpx.Response(200, json={"value": [
            metric(name, timeseries=[{"data": [{aggregation: index + 1}]}])
            for index, name in enumerate(params["metricnames"].split(","))
        ]})

    querier = querier_with(handler)
    points = await query(querier, requests)
    assert len(calls) == expected_groups
    assert [p.name for p in points] == [r.name for r in requests]
    assert all(p.value is not None and p.error is None for p in points)
    for call in calls:
        assert call["metricnames"].split(",") == [
            r.name for r in requests if r.aggregation == call["aggregation"].lower()
        ]
    await querier.close()


@pytest.mark.parametrize("transport_failure", [False, True])
async def test_one_failed_group_preserves_healthy_siblings_and_safe_error(transport_failure):
    def handler(request):
        params = request.url.params
        if params["aggregation"] == "Count":
            if transport_failure:
                raise httpx.ReadTimeout("private socket detail", request=request)
            return httpx.Response(400, json={"error": {
                "code": "BadRequest", "message": "prod-secret resource details",
            }})
        return httpx.Response(200, json={"value": [
            metric(name, timeseries=[{"data": [{params["aggregation"].lower(): 123}]}])
            for name in params["metricnames"].split(",")
        ]})

    querier = querier_with(handler)
    points = await query(querier, list(next(s for s in PANEL_SPECS if s.key == "cosmos").metrics))
    assert [p.value for p in points] == [123, None, 123]
    assert points[1].error == ("query failed" if transport_failure else "HTTP 400 (BadRequest)")
    assert points[0].error is points[2].error is None
    await querier.close()


async def test_metric_error_on_http_200_preserves_sibling_and_bounded_message():
    message = "  private detail\n" + "x" * 600

    def handler(request):
        return httpx.Response(200, json={"value": [
            metric("Requests", timeseries=[{"data": [{"total": 10}]}], errorCode="Success"),
            metric("RestartCount", timeseries=[{"data": [{"total": 9}]}],
                   errorCode="BadRequest", errorMessage=message),
        ]})

    querier = querier_with(handler)
    points = await query(querier, [
        MetricRequest(name=name, label=name, aggregation="total")
        for name in ("Requests", "RestartCount")
    ])
    assert points[0].value == 10 and points[0].error is None
    assert points[1].value is None
    assert points[1].error == "metric query failed (BadRequest)"
    assert points[1].errorCode == "BadRequest"
    assert points[1].errorMessage == " ".join(message.split())[:512]
    await querier.close()


async def test_latest_non_null_bucket_zero_missing_metric_and_no_data_are_distinct():
    def handler(request):
        return httpx.Response(200, json={"value": [
            metric("Latest", timeseries=[{"data": [{"total": 8}, {"total": 7}, {"total": None}]}]),
            metric("Zero", timeseries=[{"data": [{"total": 0}]}]),
            metric("Empty", timeseries=[]),
        ]})

    querier = querier_with(handler)
    points = await query(querier, [
        MetricRequest(name=name, label=name, aggregation="total")
        for name in ("Latest", "Zero", "Empty", "Missing")
    ])
    assert [p.value for p in points] == [7, 0, None, None]
    assert all(p.error is None for p in points)
    await querier.close()


async def test_same_name_different_aggregations_never_shadow():
    def handler(request):
        aggregation = request.url.params["aggregation"].lower()
        return httpx.Response(200, json={"value": [
            metric("Foo", timeseries=[{"data": [{aggregation: 8 if aggregation == "total" else 2}]}]),
        ]})

    querier = querier_with(handler)
    points = await query(querier, [
        MetricRequest(name="Foo", label="Foo", aggregation=aggregation)
        for aggregation in ("total", "average")
    ])
    assert [p.value for p in points] == [8, 2]
    await querier.close()


async def test_malformed_response_is_failure_not_zero():
    querier = querier_with(lambda request: httpx.Response(200, json={"unexpected": []}))
    (point,) = await query(querier, [MetricRequest(name="Foo", label="Foo", aggregation="total")])
    assert point.value is None and point.error == "query failed"
    await querier.close()


@pytest.mark.parametrize("payload", [
    {"value": None},
    {"value": []},
    {"value": [metric("Foo", timeseries=None)]},
    {"value": [metric("Foo", timeseries=[{"data": None}])]},
])
async def test_null_or_empty_series_remain_unknown_without_error(payload):
    querier = querier_with(lambda request: httpx.Response(200, json=payload))
    (point,) = await query(querier, [MetricRequest(name="Foo", label="Foo", aggregation="total")])
    assert point.value is None and point.error is None
    await querier.close()


async def test_resource_fanout_is_bounded_and_credentials_close():
    active = peak = 0

    async def handler(request):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return httpx.Response(200, json={"value": []})

    querier = querier_with(handler)
    requests = [MetricRequest(name="Foo", label="Foo", aggregation="total")]
    await asyncio.gather(*(query(querier, requests) for _ in range(12)))
    assert peak == 4
    await querier.close()
    assert querier._client.is_closed
    querier._credential.close.assert_awaited_once()


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
async def test_retry_then_success_preserves_value(status, fast_retries):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(status)
        return httpx.Response(200, json={"value": [
            metric("Foo", timeseries=[{"data": [{"total": 42}]}]),
        ]})

    querier = querier_with(handler)
    (point,) = await query(querier, [MetricRequest(name="Foo", label="Foo", aggregation="total")])
    assert calls == 2 and point.value == 42 and point.error is None
    (delay,) = fast_retries.await_args.args
    assert 0 <= delay <= 0.5
    await querier.close()


@pytest.mark.parametrize("connection_failure", [False, True])
async def test_three_attempt_exhaustion_is_unknown_not_zero(connection_failure, fast_retries):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if connection_failure:
            raise httpx.ConnectError("private connection detail", request=request)
        return httpx.Response(503, headers={"Retry-After": "60"})

    querier = querier_with(handler)
    (point,) = await query(querier, [MetricRequest(name="Foo", label="Foo", aggregation="total")])
    assert calls == 3
    assert point.value is None
    assert point.error == ("query failed" if connection_failure else "HTTP 503")
    assert fast_retries.await_count == 2
    delays = [call.args[0] for call in fast_retries.await_args_list]
    if connection_failure:
        assert 0 <= delays[0] <= 0.5 and 0 <= delays[1] <= 1
    else:
        assert delays == [5, 5]
    await querier.close()


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_deterministic_4xx_is_never_retried(status, fast_retries):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(status)

    querier = querier_with(handler)
    (point,) = await query(querier, [MetricRequest(name="Foo", label="Foo", aggregation="total")])
    assert calls == 1 and point.value is None and point.error == f"HTTP {status}"
    fast_retries.assert_not_awaited()
    await querier.close()


async def test_overall_deadline_cancels_a_slow_attempt_and_stays_unknown(monkeypatch):
    monkeypatch.setattr("ai4ia_api.metrics.azure_monitor._REQUEST_TIMEOUT_SECONDS", 0.01)
    cancelled = False

    async def handler(request):
        nonlocal cancelled
        try:
            await asyncio.sleep(1)
        finally:
            cancelled = True
        return httpx.Response(200, json={"value": []})

    querier = querier_with(handler)
    (point,) = await asyncio.wait_for(
        query(querier, [MetricRequest(name="Foo", label="Foo", aggregation="total")]), timeout=1,
    )
    assert cancelled
    assert point.value is None and point.error == "query failed"
    await querier.close()
