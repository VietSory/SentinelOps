from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import math
import re

import httpx
import pytest

from sentinelops.admin.telemetry import (
    CORE_SERVICES,
    PrometheusAdminTelemetry,
    TelemetrySourceError,
)
from sentinelops.telemetry.core import timestamp

NOW = datetime(2026, 12, 27, 10, 5, 40, tzinfo=timezone.utc)
LATEST_BUCKET = datetime(2026, 12, 27, 10, 5, 0, tzinfo=timezone.utc)


def _vec(result: list[dict], *, warnings: list[str] | None = None, status: str = "success", result_type: str = "vector"):
    body = {"status": status, "data": {"resultType": result_type, "result": result}}
    if warnings is not None:
        body["warnings"] = warnings
    return body


def _sample(labels: dict[str, str], value: float | str, at: float) -> dict:
    return {"metric": labels, "value": [at, str(value)]}


def _histogram(total: float, *, at: float = LATEST_BUCKET.timestamp(), overflow: bool = False, le_label: str | None = None) -> list[dict]:
    if overflow:
        pairs = [("0", 0), ("100", total * 0.5), ("10000", total * 0.9), ("+Inf", total)]
    else:
        # 95% of total lies halfway between 100ms and 200ms -> 150ms.
        pairs = [("0", 0), ("100", total * 0.9), ("200", total), ("+Inf", total)]
    if le_label is not None:
        pairs[1] = (le_label, pairs[1][1])
    return [{"metric": {"le": le}, "value": [at, str(val)]} for le, val in pairs]


def _extract_selector(query: str) -> dict[str, str]:
    match = re.search(r"\{([^}]*)\}", query)
    assert match is not None, f"missing selector in {query}"
    return dict(re.findall(r'([a-z_]+)=~?"([^"]*)"', match.group(1)))


def _allowed_job_pattern(name: str, *, job: str = "otel-collector", namespace: str | None = "sentinelops") -> list[str]:
    values = [job, name]
    if namespace:
        values.append(f"{namespace}/{name}")
    return values


def _make_provider(handler, *, bucket_count: int = 5, clock_now: datetime = NOW) -> PrometheusAdminTelemetry:
    return PrometheusAdminTelemetry(
        "http://127.0.0.1:9090",
        transport=httpx.MockTransport(handler),
        bucket_count=bucket_count,
        clock=lambda: clock_now,
    )


def _standard_handler(
    series: dict[tuple[str, str, str], dict],
    *,
    up: float = 1.0,
    scrapes: float = 12.0,
    series_scrapes: float = 12.0,
    hist_scrapes: float = 12.0,
    discover_extra: list[dict] | None = None,
    recorded_queries: list[str] | None = None,
):
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/query"
        query = request.url.params["query"]
        at = float(request.url.params["time"])
        if recorded_queries is not None:
            recorded_queries.append(query)

        if query.startswith("max by (job, service, method, route) (timestamp("):
            result = [
                _sample(
                    {
                        "job": data.get("job", name),
                        "service": name,
                        "method": method,
                        "route": route,
                    },
                    data["last_seen"].timestamp(),
                    at,
                )
                for (name, method, route), data in series.items()
                if data.get("last_seen") is not None
            ]
            if discover_extra:
                result.extend(discover_extra)
            return httpx.Response(200, json=_vec(result))

        labels = _extract_selector(query)
        if query.startswith("min(min_over_time(up{"):
            assert labels.get("job") == "otel-collector"
            return httpx.Response(200, json=_vec([_sample({}, up, at)]))
        if query.startswith("min(count_over_time(up{"):
            assert labels.get("job") == "otel-collector"
            return httpx.Response(200, json=_vec([_sample({}, scrapes, at)]))

        key = (labels["service"], labels["method"], labels["route"])
        pattern = labels["job"].replace(r"\\", "\\")
        expected_jobs = _allowed_job_pattern(key[0])
        assert all(re.fullmatch(pattern, candidate) for candidate in expected_jobs), f"job selector {pattern!r} missed {expected_jobs}"
        assert not re.fullmatch(pattern, "evil-app"), f"job selector {pattern!r} matched spoofed job"
        assert not re.fullmatch(pattern, "unknown_service:python")
        data = series.get(key)
        if data is None:
            if " or vector(0)" in query:
                return httpx.Response(200, json=_vec([_sample({}, 0, at)]))
            return httpx.Response(200, json=_vec([]))

        if query.startswith("max(timestamp(sentinelops_http_requests_total"):
            seen = data.get("last_seen")
            return httpx.Response(200, json=_vec([_sample({}, seen.timestamp(), at)] if seen else []))
        if query.startswith("max(timestamp(sentinelops_http_request_duration_ms_milliseconds_bucket"):
            seen = data.get("hist_last_seen", data.get("last_seen"))
            return httpx.Response(200, json=_vec([_sample({}, seen.timestamp(), at)] if seen else []))
        if query.startswith("max(count_over_time(sentinelops_http_requests_total"):
            return httpx.Response(200, json=_vec([_sample({}, data.get("series_scrapes", series_scrapes), at)]))
        if query.startswith("max(count_over_time(sentinelops_http_request_duration_ms_milliseconds_bucket"):
            return httpx.Response(200, json=_vec([_sample({}, data.get("hist_scrapes", hist_scrapes), at)]))

        bucket_data = data.get("buckets", {}).get(datetime.fromtimestamp(at, timezone.utc))
        if bucket_data is None:
            if " or vector(0)" in query:
                return httpx.Response(200, json=_vec([_sample({}, 0, at)]))
            return httpx.Response(200, json=_vec([]))
        if "status_code=~" in query:
            assert 'status_code=~"5[0-9][0-9]"' in query
            return httpx.Response(200, json=_vec([_sample({}, bucket_data["errors"], at)]))
        if query.startswith("sum(increase(sentinelops_http_requests_total"):
            return httpx.Response(200, json=_vec([_sample({}, bucket_data["requests"], at)]))
        if query.startswith("sum by (le) (increase(sentinelops_http_request_duration_ms_milliseconds_bucket"):
            if "raw_histogram" in bucket_data:
                return httpx.Response(200, json=_vec(bucket_data["raw_histogram"]))
            req = bucket_data["requests"]
            return httpx.Response(
                200,
                json=_vec(_histogram(bucket_data.get("hist_total", req), at=at, overflow=bucket_data.get("overflow", False))),
            )
        raise AssertionError(f"unexpected query: {query}")

    return handle


def test_discover_filters_core_and_untrusted_labels_and_deduplicates():
    recent = NOW - timedelta(seconds=10)
    newer = NOW - timedelta(seconds=3)
    older = NOW - timedelta(seconds=20)
    series = {
        ("orders-api", "GET", "/v1/orders/{id}"): {"job": "orders-api", "last_seen": recent},
        ("billing-api", "POST", "/v1/invoices"): {"job": "sentinelops/billing-api", "last_seen": older},
        ("legacy-api", "GET", "/v1/legacy"): {"job": "otel-collector", "last_seen": recent},
        **{(core, "POST", "/v1/checkout"): {"job": f"sentinelops/{core}", "last_seen": recent} for core in CORE_SERVICES},
    }
    extra = [
        _sample({"job": "sentinelops/billing-api", "service": "billing-api", "method": "POST", "route": "/v1/invoices"}, newer.timestamp(), NOW.timestamp()),
        _sample({"job": "evil-app", "service": "spoof-api", "method": "GET", "route": "/v1/orders"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "unknown_service:python", "service": "nores-api", "method": "GET", "route": "/v1/orders"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "other-ns/orders-api", "service": "orders-api", "method": "GET", "route": "/v1/other-ns"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/health"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/readyz"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/metrics"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/internal/faults"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "__unmatched__"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "TRACE", "route": "/v1/orders"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "get", "route": "/v1/orders"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "BAD_NAME", "service": "BAD_NAME", "method": "GET", "route": "/v1/orders"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": 'evil"} or up', "method": "GET", "route": "/v1/orders"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/v1/orders?x=1"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/v1/../secret"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/v1//bad"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/v1/extra", "evil": "1"}, recent.timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/v1/future"}, (NOW + timedelta(seconds=5)).timestamp(), NOW.timestamp()),
        _sample({"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/v1/zero"}, 0, NOW.timestamp()),
    ]

    async def run():
        async with _make_provider(_standard_handler(series, discover_extra=extra)) as provider:
            return await provider.discover()

    items = asyncio.run(run())
    assert items == [
        {"name": "billing-api", "method": "POST", "route": "/v1/invoices", "last_seen": timestamp(newer)},
        {"name": "legacy-api", "method": "GET", "route": "/v1/legacy", "last_seen": timestamp(recent)},
        {"name": "orders-api", "method": "GET", "route": "/v1/orders/{id}", "last_seen": timestamp(recent)},
    ]


def test_verify_ready_and_uses_max_series_scrapes():
    recent = NOW - timedelta(seconds=8)
    recorded: list[str] = []
    series = {
        ("orders-api", "POST", "/v1/orders"): {
            "last_seen": recent,
            "buckets": {LATEST_BUCKET: {"requests": 60, "errors": 3}},
        },
    }

    async def run():
        async with _make_provider(_standard_handler(series, recorded_queries=recorded)) as provider:
            return await provider.verify("orders-api", "POST", "/v1/orders")

    result = asyncio.run(run())
    assert result == {"status": "ready", "last_seen": timestamp(recent), "requests": 60}
    assert any(q.startswith("max(count_over_time(sentinelops_http_requests_total") for q in recorded)
    assert any(q.startswith("max(count_over_time(sentinelops_http_request_duration_ms_milliseconds_bucket") for q in recorded)


@pytest.mark.parametrize("case", ["missing", "stale", "collector_down"])
def test_verify_waiting_cases(case):
    if case == "missing":
        series = {}
        up = 1.0
        expected_seen = None
    elif case == "stale":
        stale = NOW - timedelta(seconds=121)
        series = {("orders-api", "GET", "/v1/orders"): {"last_seen": stale, "buckets": {LATEST_BUCKET: {"requests": 50, "errors": 0}}}}
        up = 1.0
        expected_seen = timestamp(stale)
    else:
        recent = NOW - timedelta(seconds=10)
        series = {("orders-api", "GET", "/v1/orders"): {"last_seen": recent, "buckets": {LATEST_BUCKET: {"requests": 50, "errors": 0}}}}
        up = 0.0
        expected_seen = timestamp(recent)

    async def run():
        async with _make_provider(_standard_handler(series, up=up)) as provider:
            return await provider.verify("orders-api", "GET", "/v1/orders")

    assert asyncio.run(run()) == {"status": "waiting", "last_seen": expected_seen, "requests": 0}


@pytest.mark.parametrize(
    ("override", "expected_requests"),
    [
        ({"buckets": {}}, 0),
        ({"buckets": {LATEST_BUCKET: {"requests": 15, "errors": 0}}}, 15),
        ({"hist_last_seen": None, "buckets": {LATEST_BUCKET: {"requests": 50, "errors": 0}}}, 50),
        ({"hist_last_seen": NOW - timedelta(seconds=121), "buckets": {LATEST_BUCKET: {"requests": 50, "errors": 0}}}, 50),
        ({"series_scrapes": 8, "buckets": {LATEST_BUCKET: {"requests": 50, "errors": 0}}}, 50),
        ({"hist_scrapes": 8, "buckets": {LATEST_BUCKET: {"requests": 50, "errors": 0}}}, 50),
        ({"buckets": {LATEST_BUCKET: {"requests": 50, "errors": 0, "overflow": True}}}, 50),
        ({"buckets": {LATEST_BUCKET: {"requests": 50, "errors": 0, "hist_total": 100}}}, 50),
        ({"buckets": {LATEST_BUCKET: {"requests": 50, "errors": 60}}}, 50),
        ({"buckets": {LATEST_BUCKET: {"requests": 50, "errors": 0, "raw_histogram": _histogram(50, le_label="oops")}}}, 50),
    ],
)
def test_verify_insufficient_cases(override, expected_requests):
    recent = NOW - timedelta(seconds=10)
    data = {"last_seen": recent, **override}
    series = {("orders-api", "GET", "/v1/orders"): data}

    async def run():
        async with _make_provider(_standard_handler(series)) as provider:
            return await provider.verify("orders-api", "GET", "/v1/orders")

    assert asyncio.run(run()) == {"status": "insufficient", "last_seen": timestamp(recent), "requests": expected_requests}


def test_buckets_ascending_skips_gaps_invalid_and_isolates_services():
    t4 = LATEST_BUCKET - timedelta(minutes=4)
    t3 = LATEST_BUCKET - timedelta(minutes=3)
    t2 = LATEST_BUCKET - timedelta(minutes=2)
    t1 = LATEST_BUCKET - timedelta(minutes=1)
    t0 = LATEST_BUCKET
    series = {
        ("orders-api", "GET", "/v1/orders"): {
            "last_seen": NOW - timedelta(seconds=5),
            "buckets": {
                t4: {"requests": 40, "errors": 2},
                # t3 intentionally missing (gap)
                t2: {"requests": 50, "errors": 0, "overflow": True},  # skipped
                t1: {"requests": 50, "errors": 55},  # invalid errors > requests
                t0: {"requests": 80, "errors": 0},
            },
        },
        ("billing-api", "GET", "/v1/orders"): {
            "last_seen": NOW - timedelta(seconds=5),
            "buckets": {
                t4: {"requests": 999, "errors": 500},
                t3: {"requests": 999, "errors": 500},
                t0: {"requests": 999, "errors": 500},
            },
        },
    }

    async def run():
        async with _make_provider(_standard_handler(series), bucket_count=5) as provider:
            return await provider.buckets("orders-api", "GET", "/v1/orders")

    items = asyncio.run(run())
    assert items == [
        {"end_at": timestamp(t4), "requests": 40, "errors": 2, "p95_ms": 150.0},
        {"end_at": timestamp(t0), "requests": 80, "errors": 0, "p95_ms": 150.0},
    ]


@pytest.mark.parametrize(
    ("name", "method", "route"),
    [
        ("payment-service", "POST", "/v1/payments/charge"),
        ("checkout-service", "POST", "/v1/checkout"),
        ("inventory-service", "GET", "/v1/inventory/{sku}"),
        ('bad"} or {x="', "GET", "/v1/orders"),
        ("orders-api", "TRACE", "/v1/orders"),
        ("orders-api", "GET", "__unmatched__"),
        ("orders-api", "GET", "/health"),
        ("orders-api", "GET", "/internal/debug"),
        ("orders-api", "GET", "/v1/orders?id=1"),
    ],
)
def test_rejects_core_and_untrusted_inputs_before_http(name, method, route):
    def fail(request: httpx.Request) -> httpx.Response:
        raise AssertionError("unexpected HTTP call")

    async def run():
        async with _make_provider(fail) as provider:
            with pytest.raises(ValueError):
                await provider.verify(name, method, route)
            with pytest.raises(ValueError):
                await provider.buckets(name, method, route)

    asyncio.run(run())


@pytest.mark.parametrize(
    "mode",
    ["http_error", "transport_error", "bad_json", "status_error", "warnings", "matrix", "nan", "negative", "future", "extra_label"],
)
def test_source_errors_raise_never_return_fake_healthy(mode):
    def handle(request: httpx.Request) -> httpx.Response:
        at = float(request.url.params["time"])
        if mode == "http_error":
            return httpx.Response(503, text="down")
        if mode == "transport_error":
            raise httpx.ConnectError("unreachable", request=request)
        if mode == "bad_json":
            return httpx.Response(200, text="not-json")
        if mode == "status_error":
            return httpx.Response(200, json=_vec([], status="error"))
        if mode == "warnings":
            return httpx.Response(200, json=_vec([], warnings=["partial"]))
        if mode == "matrix":
            return httpx.Response(200, json=_vec([], result_type="matrix"))
        if mode == "nan":
            return httpx.Response(200, json=_vec([_sample({}, "NaN", at)]))
        if mode == "negative":
            return httpx.Response(200, json=_vec([_sample({}, "-1", at)]))
        if mode == "future":
            return httpx.Response(200, json=_vec([_sample({}, "1", at + 1)]))
        return httpx.Response(200, json=_vec([_sample({"unexpected": "label"}, "1", at)]))

    async def run():
        async with _make_provider(handle) as provider:
            with pytest.raises(TelemetrySourceError):
                await provider.verify("orders-api", "GET", "/v1/orders")

    asyncio.run(run())


@pytest.mark.parametrize(
    "endpoint",
    [
        "ftp://127.0.0.1:9090",
        "http://user:pass@127.0.0.1:9090",
        "http://127.0.0.1:9090?foo=bar",
        "http://127.0.0.1:9090#frag",
        "http://127.0.0.1:99999",
    ],
)
def test_rejects_invalid_prometheus_endpoints(endpoint):
    with pytest.raises(ValueError):
        PrometheusAdminTelemetry(endpoint)


def test_query_time_is_floored_to_milliseconds_for_prometheus_precision():
    sub_ms_now = datetime(2026, 12, 27, 10, 5, 40, 999900, tzinfo=timezone.utc)
    seen_params: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen_params.append(request.url.params["time"])
        return httpx.Response(200, json=_vec([]))

    async def run():
        async with _make_provider(handle, clock_now=sub_ms_now) as provider:
            return await provider.discover()

    assert asyncio.run(run()) == []
    assert seen_params == [f"{math.floor(sub_ms_now.timestamp() * 1000) / 1000:.3f}"]
