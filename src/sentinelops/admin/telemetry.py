"""Prometheus/OTel telemetry provider for external HTTP service admin config.

Locked metric convention for external demo apps sending OTLP to the existing
collector (``observability/otel-collector-config.yaml``, gRPC ``:4317`` or
HTTP ``:4318``, scraped by Prometheus at ``:8889`` with ``job="otel-collector"``
and ``scrape_interval=5s``; ``processors: []`` keeps 60s buckets unbuffered;
OTel SDK default **cumulative** temporality is required):

- Counter ``sentinelops_http_requests`` (``unit="{request}"``) exported as
  ``sentinelops_http_requests_total``.
- Histogram ``sentinelops_http_request_duration_ms`` (``unit="ms"``, explicit
  boundaries ``DURATION_HISTOGRAM_BOUNDARIES_MS``) exported as
  ``sentinelops_http_request_duration_ms_milliseconds_bucket``.
- Optional counter ``sentinelops_http_errors`` (``unit="{error}"``) exported as
  ``sentinelops_http_errors_total`` (errors are derived from
  ``sentinelops_http_requests_total{status_code=~"5[0-9][0-9]"}``).

Required datapoint attributes on every HTTP metric (do not rely on resource
attributes alone because the shared collector does not enable
``resource_to_telemetry_conversion``):

- ``service``: lowercase slug ``^[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$``, not one
  of ``CORE_SERVICES``.
- ``method``: uppercase HTTP method in ``ALLOWED_METHODS``.
- ``route``: normalized template starting with ``/`` (never concrete IDs,
  query strings, fragments, ``__unmatched__``, or probe/internal routes).
- ``status_code``: numeric HTTP status code (e.g. ``200``, ``503``).

Important ``honor_labels: true`` behavior verified against ``otelcol 0.162.0``
and ``prometheus 3.5.0``:

- Prometheus's own ``up`` metric keeps ``job="otel-collector"``.
- OTLP metric series keep the collector-exported ``job`` label derived from
  resource attributes: ``<service.namespace>/<service.name>`` when
  ``service.namespace`` is set (matching ``services/common/observability.py``
  using ``"sentinelops"``), or ``<service.name>`` when omitted.
- Demo apps MUST set ``service.name`` equal to the datapoint ``service`` label
  (and optionally ``service.namespace="sentinelops"``). This provider only
  accepts metric series whose ``job`` matches ``self.job`` (for
  ``honor_labels: false``), ``service``, or ``<service_namespace>/<service>``,
  rejecting ``unknown_service:*``, mismatched ``job`` spoofs, core services,
  probe routes, and unexpected labels.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
import json
import math
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from sentinelops.admin.registry import (
    CORE_SERVICES,
    EXCLUDED_ROUTE_PREFIXES,
    EXCLUDED_ROUTES,
    HTTP_METHODS as ALLOWED_METHODS,
    ROUTE_RE as _ROUTE_RE,
    SERVICE_NAME_RE as _SERVICE_RE,
    ServiceValidationError,
    validate_endpoint,
)
from sentinelops.telemetry.core import BUSINESS_ROUTES, histogram_quantile, timestamp
from sentinelops.telemetry.prometheus import DURATION, DURATION_COUNT, DURATION_SUM, REQUESTS

REQUEST_METRIC = "sentinelops_http_requests"
DURATION_METRIC = "sentinelops_http_request_duration_ms"
ERROR_METRIC = "sentinelops_http_errors"
PROMETHEUS_REQUESTS = REQUESTS
PROMETHEUS_DURATION_BUCKETS = DURATION
PROMETHEUS_ERRORS = "sentinelops_http_errors_total"
DURATION_HISTOGRAM_BOUNDARIES_MS = (
    0, 5, 10, 25, 50, 75, 100, 250, 500, 750, 1000,
    1250, 1500, 2000, 2500, 4000, 5000, 7500, 10000,
)

DEFAULT_JOB = "otel-collector"
DEFAULT_SERVICE_NAMESPACE = "sentinelops"
DEFAULT_SCRAPE_INTERVAL_SECONDS = 5
DEFAULT_WATERMARK_SECONDS = 30
DEFAULT_MAX_AGE_SECONDS = 120
DEFAULT_MINIMUM_REQUESTS = 30
DEFAULT_MINIMUM_COVERAGE = 0.8
DEFAULT_BUCKET_COUNT = 5

_JOB_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")


class TelemetrySourceError(RuntimeError):
    """Prometheus source is unavailable, returned warnings, or violated shape."""


def _validate_endpoint(endpoint: str) -> str:
    if not isinstance(endpoint, str) or any(ch.isspace() or ord(ch) < 32 for ch in endpoint):
        raise ValueError("invalid Prometheus endpoint")
    parsed = urlsplit(endpoint)
    try:
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError("invalid Prometheus port")
    except ValueError:
        raise ValueError("invalid Prometheus port") from None
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Prometheus endpoint must be a credential-free HTTP(S) URL without query or fragment")
    return endpoint.rstrip("/")


def _is_valid_service(name: Any, *, allow_core: bool = False) -> bool:
    return (
        isinstance(name, str)
        and 1 <= len(name) <= 63
        and bool(_SERVICE_RE.fullmatch(name))
        and (allow_core or name not in CORE_SERVICES)
    )


def _is_valid_method(method: Any) -> bool:
    return isinstance(method, str) and method in ALLOWED_METHODS


def _is_valid_route(route: Any) -> bool:
    if not isinstance(route, str) or not 1 <= len(route) <= 256:
        return False
    if route in EXCLUDED_ROUTES or any(route.startswith(prefix) for prefix in EXCLUDED_ROUTE_PREFIXES):
        return False
    if not _ROUTE_RE.fullmatch(route) or "//" in route or ".." in route.split("/"):
        return False
    return True


def _validate_endpoint_labels(name: str, method: str, route: str, *, allow_core: bool = False) -> None:
    if allow_core:
        if not _is_valid_service(name, allow_core=True):
            raise ValueError("name must be a lowercase slug (1-63 chars)")
        if not _is_valid_method(method):
            raise ValueError("method must be an uppercase HTTP method")
        if not _is_valid_route(route):
            raise ValueError("route must be a valid path starting with '/'")
        if name in CORE_SERVICES and (method, route) != BUSINESS_ROUTES[name]:
            raise ValueError("core service identity must match BUSINESS_ROUTES")
        return
    try:
        validate_endpoint(name, method, route)
    except ServiceValidationError as exc:
        raise ValueError(str(exc)) from None


def _latest_completed_bucket(now: datetime, watermark_seconds: int) -> datetime:
    timestamp(now)
    cutoff = int((now - timedelta(seconds=watermark_seconds)).timestamp())
    return datetime.fromtimestamp(cutoff // 60 * 60, timezone.utc)


def _epoch_to_utc(epoch: float) -> str:
    return timestamp(datetime.fromtimestamp(epoch, timezone.utc))


def _selector(job_selector: str, name: str, method: str, route: str) -> str:
    extra = ",".join(
        f"{key}={json.dumps(value)}"
        for key, value in (("service", name), ("method", method), ("route", route))
    )
    return f"{job_selector},{extra}"


def _allowed_jobs(job: str, name: str, service_namespace: str | None) -> frozenset[str]:
    allowed = {job, name}
    if service_namespace:
        allowed.add(f"{service_namespace}/{name}")
    return frozenset(allowed)


def _job_selector(job: str, name: str, service_namespace: str | None) -> str:
    allowed = [job, name]
    if service_namespace:
        allowed.append(f"{service_namespace}/{name}")
    unique = list(dict.fromkeys(allowed))
    if len(unique) == 1:
        return f"job={json.dumps(unique[0])}"
    pattern = "|".join(re.escape(item) for item in unique)
    return f"job=~{json.dumps(pattern)}"


def _parse_vector(body: Any, *, max_timestamp: float) -> list[tuple[dict[str, str], float]]:
    if not isinstance(body, dict) or body.get("status") != "success" or body.get("warnings"):
        raise TelemetrySourceError("Prometheus query failed or returned warnings")
    data = body.get("data")
    if not isinstance(data, dict) or data.get("resultType") != "vector":
        raise TelemetrySourceError("expected a Prometheus instant vector")
    raw_result = data.get("result")
    if not isinstance(raw_result, list):
        raise TelemetrySourceError("invalid Prometheus vector result")
    items: list[tuple[dict[str, str], float]] = []
    for series in raw_result:
        if not isinstance(series, dict):
            raise TelemetrySourceError("invalid Prometheus series entry")
        labels = series.get("metric", {})
        if not isinstance(labels, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in labels.items()
        ):
            raise TelemetrySourceError("invalid Prometheus metric labels")
        sample = series.get("value")
        if not isinstance(sample, list) or len(sample) != 2:
            raise TelemetrySourceError("invalid Prometheus sample tuple")
        try:
            sample_time = float(sample[0])
            value = float(sample[1])
        except (TypeError, ValueError) as exc:
            raise TelemetrySourceError("non-numeric Prometheus sample") from exc
        if not math.isfinite(sample_time) or not math.isfinite(value) or value < 0:
            raise TelemetrySourceError("non-finite or negative Prometheus sample")
        if sample_time > max_timestamp:
            raise TelemetrySourceError("Prometheus returned a future sample")
        items.append((labels, value))
    return items


def _scalar(samples: list[tuple[dict[str, str], float]], key: str) -> float | None:
    if len(samples) > 1:
        raise TelemetrySourceError(f"expected at most one aggregate sample for {key}")
    if not samples:
        return None
    labels, value = samples[0]
    if labels:
        raise TelemetrySourceError(f"unexpected labels in aggregate sample for {key}")
    return value


def _compute_p95_ms(
    samples: list[tuple[dict[str, str], float]],
    requests: float,
) -> float | None:
    if not samples:
        return None
    buckets: list[tuple[float, float]] = []
    seen_bounds: set[float] = set()
    for labels, value in samples:
        if set(labels) != {"le"}:
            raise TelemetrySourceError("unexpected labels in histogram bucket response")
        try:
            bound = float(labels["le"])
        except ValueError:
            return None
        if math.isnan(bound) or bound < 0 or bound in seen_bounds:
            return None
        seen_bounds.add(bound)
        buckets.append((bound, value))
    ordered = tuple(sorted(buckets, key=lambda item: item[0]))
    try:
        p95 = histogram_quantile(ordered, 0.95)
    except ValueError:
        return None
    total = ordered[-1][1]
    if abs(total - requests) > max(1.0, requests * 0.02):
        return None
    return p95


def _coverage_ratio(
    *,
    up: float | None,
    scrapes: float | None,
    series_scrapes: float | None,
    hist_scrapes: float | None,
    expected_scrapes: float,
) -> float:
    if up != 1 or expected_scrapes <= 0:
        return 0.0
    if scrapes is None or series_scrapes is None or hist_scrapes is None:
        return 0.0
    return min(1.0, scrapes / expected_scrapes, series_scrapes / expected_scrapes, hist_scrapes / expected_scrapes)


async def bounded_body(response: httpx.Response, limit: int) -> bytes:
    """Read only identity responses so compressed data cannot bypass the cap."""
    response.raise_for_status()
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise httpx.DecodingError("unexpected telemetry encoding")
    length = response.headers.get("content-length", "0")
    if not re.fullmatch("[0-9]{1,20}", length):
        raise httpx.DecodingError("invalid telemetry content length")
    if int(length) > limit:
        raise ValueError("telemetry response too large")
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > limit:
            raise ValueError("telemetry response too large")
        body.extend(chunk)
    return bytes(body)


class PrometheusAdminTelemetry:
    """Async Prometheus telemetry provider for Admin discovery, verify, and 60s buckets."""

    def __init__(
        self,
        endpoint: str = "http://127.0.0.1:9090",
        *,
        job: str = DEFAULT_JOB,
        service_namespace: str | None = DEFAULT_SERVICE_NAMESPACE,
        headers: Mapping[str, str] | None = None,
        timeout: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
        scrape_interval_seconds: int = DEFAULT_SCRAPE_INTERVAL_SECONDS,
        watermark_seconds: int = DEFAULT_WATERMARK_SECONDS,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
        minimum_requests: int = DEFAULT_MINIMUM_REQUESTS,
        minimum_coverage: float = DEFAULT_MINIMUM_COVERAGE,
        bucket_count: int = DEFAULT_BUCKET_COUNT,
        allow_core: bool = False,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.endpoint = _validate_endpoint(endpoint)
        if not isinstance(job, str) or not _JOB_RE.fullmatch(job):
            raise ValueError("invalid Prometheus job label")
        if service_namespace is not None and (not isinstance(service_namespace, str) or not _SERVICE_RE.fullmatch(service_namespace)):
            raise ValueError("invalid service_namespace")
        if type(scrape_interval_seconds) is not int or not 1 <= scrape_interval_seconds <= 60 or 60 % scrape_interval_seconds:
            raise ValueError("scrape_interval_seconds must divide 60")
        if type(watermark_seconds) is not int or not 0 <= watermark_seconds <= 300:
            raise ValueError("invalid watermark_seconds")
        if type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 3600:
            raise ValueError("invalid max_age_seconds")
        if type(minimum_requests) is not int or minimum_requests < 1:
            raise ValueError("invalid minimum_requests")
        if isinstance(minimum_coverage, bool) or not math.isfinite(minimum_coverage) or not 0 < minimum_coverage <= 1:
            raise ValueError("invalid minimum_coverage")
        if type(bucket_count) is not int or not 1 <= bucket_count <= 60:
            raise ValueError("bucket_count must be between 1 and 60")
        self.job = job
        self.service_namespace = service_namespace
        self.scrape_interval_seconds = scrape_interval_seconds
        self.expected_scrapes = 60 / scrape_interval_seconds
        self.watermark_seconds = watermark_seconds
        self.max_age_seconds = max_age_seconds
        self.minimum_requests = minimum_requests
        self.minimum_coverage = minimum_coverage
        self.bucket_count = bucket_count
        self.allow_core = allow_core
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._source_policy: Callable[[], Mapping[str, bool]] | None = None
        self._slots = asyncio.Semaphore(8)
        self._timeout = timeout
        self._scrapes = {}
        self._coverage_locks = [asyncio.Lock() for _ in range(2 * bucket_count)]
        self._client = httpx.AsyncClient(
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
            headers=dict(headers) if headers else None,
            transport=transport,
        )

    async def __aenter__(self) -> PrometheusAdminTelemetry:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    def set_source_policy(self, callback: Callable[[], Mapping[str, bool]] | None) -> None:
        self._source_policy = callback

    def _check_metrics_enabled(self) -> None:
        if self._source_policy is None:
            return
        try:
            policy = self._source_policy()
        except Exception as exc:
            raise TelemetrySourceError("source policy unavailable") from exc
        if (
            not isinstance(policy, Mapping)
            or not isinstance(policy.get("prometheus"), bool)
            or not isinstance(policy.get("otel"), bool)
        ):
            raise TelemetrySourceError("invalid source policy")
        if not policy["prometheus"] or not policy["otel"]:
            raise TelemetrySourceError("telemetry source disabled by policy")

    def _now(self) -> datetime:
        current = self._clock()
        timestamp(current)
        # Prometheus evaluates instant queries at millisecond precision and may
        # round fractional microseconds up, tripping strict future-sample checks.
        return datetime.fromtimestamp(math.floor(current.timestamp() * 1000) / 1000, timezone.utc)

    async def _query(self, expression: str, at: datetime) -> list[tuple[dict[str, str], float]]:
        eval_time = math.floor(at.timestamp() * 1000) / 1000
        try:
            async with self._slots, asyncio.timeout(self._timeout):
                async with self._client.stream(
                    "GET", f"{self.endpoint}/api/v1/query",
                    params={"query": expression, "time": f"{eval_time:.3f}"},
                    headers={"Accept-Encoding": "identity"},
                ) as response:
                    body = json.loads(await bounded_body(response, 1024 * 1024))
        except (httpx.HTTPError, TimeoutError, ValueError, RecursionError) as exc:
            raise TelemetrySourceError(f"Prometheus query failed: {type(exc).__name__}") from exc
        return _parse_vector(body, max_timestamp=eval_time)

    async def _minute_range(self, expression: str, start: int, end: int) -> dict[int, float]:
        """One bounded scalar series at UTC minute ends, with no interpolation across missing points."""
        try:
            async with self._slots, asyncio.timeout(self._timeout):
                async with self._client.stream(
                    "GET", f"{self.endpoint}/api/v1/query_range",
                    params={"query": expression, "start": start, "end": end, "step": 60},
                    headers={"Accept-Encoding": "identity"},
                ) as response:
                    body = json.loads(await bounded_body(response, 64 * 1024))
            data = body["data"]
            series = data["result"]
            if (body["status"] != "success" or body.get("warnings") or data["resultType"] != "matrix"
                    or not isinstance(series, list) or len(series) > 1):
                raise ValueError
            if not series:
                return {}
            values = series[0]["values"]
            if series[0]["metric"] != {} or not isinstance(values, list) or len(values) > 65:
                raise ValueError
            points = {}
            for ts, raw in values:
                value = float(raw)
                if (not start <= ts <= end or ts % 60 or ts in points or not math.isfinite(value) or value < 0):
                    raise ValueError
                points[ts] = value
            return points
        except (httpx.HTTPError, TimeoutError, TypeError, KeyError, ValueError, OverflowError, RecursionError) as exc:
            raise TelemetrySourceError("Invalid Prometheus minute range") from exc

    async def latency_history(self, name, method, route, *, effective_at, end):
        _validate_endpoint_labels(name, method, route, allow_core=self.allow_core)
        self._check_metrics_enabled()
        last = int(end.timestamp())
        first = max(last - 64 * 60, math.ceil(effective_at.timestamp() / 60) * 60 + 60)
        if first > last:
            return {}
        selector = self._endpoint_selector(name, method, route)
        queries = self._bucket_queries(name, method, route)
        coverage = ("up", "scrapes", "series_scrapes", "hist_scrapes")
        expressions = [queries[key] for key in (*coverage, "requests")]
        expressions.extend(f"sum(increase({metric}{{{selector}}}[60s]))" for metric in (DURATION_SUM, DURATION_COUNT))
        *health, counts, totals, histogram = await asyncio.gather(
            *(self._minute_range(q, first, last) for q in expressions))
        observations = {}
        for ts in range(last, first - 1, -60):
            ratio = _coverage_ratio(expected_scrapes=self.expected_scrapes,
                                    **{k: values.get(ts) for k, values in zip(coverage, health)})
            n, duration = counts.get(ts, 0), totals.get(ts, 0)
            if (ratio < self.minimum_coverage or n < self.minimum_requests or duration <= 0
                    or not math.isclose(n, histogram.get(ts, 0), abs_tol=1e-6)):
                break
            observations[ts // 60] = (duration / n, n)
        return observations

    async def _bucket_query(self, key: str, expression: str, end: datetime):
        # The collector's closed-minute coverage is identical across endpoints.
        if key not in ("up", "scrapes"):
            return await self._query(expression, end)
        cache_key = key, end
        slot = 2 * (int(end.timestamp()) // 60 % self.bucket_count) + int(key == "up")
        async with self._coverage_locks[slot]:
            if cache_key in self._scrapes:
                return self._scrapes[cache_key]
            value = await self._query(expression, end)
            if value:
                if len(self._scrapes) >= self.bucket_count * 2:
                    self._scrapes.pop(next(iter(self._scrapes)))
                self._scrapes[cache_key] = value
            return value

    def _endpoint_selector(self, name: str, method: str, route: str) -> str:
        return _selector(_job_selector(self.job, name, self.service_namespace), name, method, route)

    def _bucket_queries(self, name: str, method: str, route: str) -> dict[str, str]:
        sel = self._endpoint_selector(name, method, route)
        job_sel = f"job={json.dumps(self.job)}"
        return {
            "requests": f"sum(increase({REQUESTS}{{{sel}}}[60s]))",
            "errors": f'sum(increase({REQUESTS}{{{sel},status_code=~"5[0-9][0-9]"}}[60s])) or vector(0)',
            "buckets": f"sum by (le) (increase({DURATION}{{{sel}}}[60s]))",
            "up": f"min(min_over_time(up{{{job_sel}}}[60s]))",
            "scrapes": f"min(count_over_time(up{{{job_sel}}}[60s]))",
            # Use max across sub-series so a new status_code/bucket appearing
            # mid-minute does not falsely drop endpoint scrape coverage.
            "series_scrapes": f"max(count_over_time({REQUESTS}{{{sel}}}[60s]))",
            "hist_scrapes": f"max(count_over_time({DURATION}{{{sel}}}[60s]))",
        }

    async def _fetch_bucket(self, name: str, method: str, route: str, end: datetime) -> dict[str, Any]:
        expressions = self._bucket_queries(name, method, route)
        keys = tuple(expressions)
        results = await asyncio.gather(*(self._bucket_query(key, expressions[key], end) for key in keys))
        decoded = dict(zip(keys, results))
        raw_requests = _scalar(decoded["requests"], "requests")
        raw_errors = _scalar(decoded["errors"], "errors")
        coverage = _coverage_ratio(
            up=_scalar(decoded["up"], "up"),
            scrapes=_scalar(decoded["scrapes"], "scrapes"),
            series_scrapes=_scalar(decoded["series_scrapes"], "series_scrapes"),
            hist_scrapes=_scalar(decoded["hist_scrapes"], "hist_scrapes"),
            expected_scrapes=self.expected_scrapes,
        )
        return {
            "end": end,
            "raw_requests": raw_requests,
            "raw_errors": raw_errors,
            "buckets": decoded["buckets"],
            "coverage": coverage,
            "up": _scalar(decoded["up"], "up"),
        }

    async def discover(self) -> list[dict[str, str]]:
        """Discover HTTP endpoints with valid canonical labels."""
        self._check_metrics_enabled()
        now = self._now()
        expression = f"max by (job, service, method, route) (timestamp({REQUESTS}))"
        samples = await self._query(expression, now)
        discovered: dict[tuple[str, str, str], float] = {}
        now_ts = now.timestamp()
        for labels, seen_ts in samples:
            if set(labels) != {"job", "service", "method", "route"}:
                continue
            job_label, name, method, route = labels["job"], labels["service"], labels["method"], labels["route"]
            if not (
                _is_valid_service(name, allow_core=self.allow_core)
                and _is_valid_method(method)
                and _is_valid_route(route)
            ):
                continue
            if name in CORE_SERVICES and (method, route) != BUSINESS_ROUTES[name]:
                continue
            if job_label not in _allowed_jobs(self.job, name, self.service_namespace):
                continue
            if seen_ts <= 0 or seen_ts > now_ts:
                continue
            key = (name, method, route)
            if key not in discovered or seen_ts > discovered[key]:
                discovered[key] = seen_ts
        return [
            {"name": name, "method": method, "route": route, "last_seen": _epoch_to_utc(seen_ts)}
            for (name, method, route), seen_ts in sorted(discovered.items())
        ]

    async def verify(self, name: str, method: str, route: str) -> dict[str, Any]:
        """Verify telemetry freshness and completeness for one endpoint."""
        _validate_endpoint_labels(name, method, route, allow_core=self.allow_core)
        self._check_metrics_enabled()
        now = self._now()
        sel = self._endpoint_selector(name, method, route)
        last_seen_expr = f"max(timestamp({REQUESTS}{{{sel}}}))"
        hist_seen_expr = f"max(timestamp({DURATION}{{{sel}}}))"
        bucket_end = _latest_completed_bucket(now, self.watermark_seconds)
        req_seen_samples, hist_seen_samples, bucket = await asyncio.gather(
            self._query(last_seen_expr, now),
            self._query(hist_seen_expr, now),
            self._fetch_bucket(name, method, route, bucket_end),
        )
        req_seen_ts = _scalar(req_seen_samples, "last_seen")
        hist_seen_ts = _scalar(hist_seen_samples, "hist_last_seen")
        now_ts = now.timestamp()
        if req_seen_ts is not None and (req_seen_ts <= 0 or req_seen_ts > now_ts):
            raise TelemetrySourceError("invalid request telemetry timestamp")
        if hist_seen_ts is not None and (hist_seen_ts <= 0 or hist_seen_ts > now_ts):
            raise TelemetrySourceError("invalid histogram telemetry timestamp")

        last_seen = _epoch_to_utc(req_seen_ts) if req_seen_ts is not None else None
        if req_seen_ts is None or (now_ts - req_seen_ts) > self.max_age_seconds or bucket["up"] != 1:
            return {"status": "waiting", "last_seen": last_seen, "requests": 0}

        raw_requests = bucket["raw_requests"]
        raw_errors = bucket["raw_errors"]
        if raw_requests is None or raw_errors is None:
            return {"status": "insufficient", "last_seen": last_seen, "requests": 0}

        requests_count = round(raw_requests)
        if hist_seen_ts is None or (now_ts - hist_seen_ts) > self.max_age_seconds:
            return {"status": "insufficient", "last_seen": last_seen, "requests": requests_count}
        if bucket["coverage"] < self.minimum_coverage:
            return {"status": "insufficient", "last_seen": last_seen, "requests": requests_count}
        if requests_count < self.minimum_requests or raw_errors > raw_requests + 1e-6:
            return {"status": "insufficient", "last_seen": last_seen, "requests": requests_count}
        if _compute_p95_ms(bucket["buckets"], raw_requests) is None:
            return {"status": "insufficient", "last_seen": last_seen, "requests": requests_count}
        return {"status": "ready", "last_seen": last_seen, "requests": requests_count}

    async def buckets(self, name: str, method: str, route: str) -> list[dict[str, Any]]:
        """Return valid completed 60s buckets in ascending ``end_at`` order."""
        _validate_endpoint_labels(name, method, route, allow_core=self.allow_core)
        self._check_metrics_enabled()
        now = self._now()
        latest = _latest_completed_bucket(now, self.watermark_seconds)
        ends = [latest - timedelta(minutes=offset) for offset in range(self.bucket_count - 1, -1, -1)]
        fetched = await asyncio.gather(*(self._fetch_bucket(name, method, route, end) for end in ends))
        items: list[dict[str, Any]] = []
        for bucket in fetched:
            raw_requests = bucket["raw_requests"]
            raw_errors = bucket["raw_errors"]
            if bucket["coverage"] < self.minimum_coverage:
                continue
            if raw_requests is None or raw_errors is None or raw_requests <= 0:
                continue
            if raw_errors > raw_requests + 1e-6:
                continue
            p95_ms = _compute_p95_ms(bucket["buckets"], raw_requests)
            if p95_ms is None:
                continue
            requests_count = round(raw_requests)
            if requests_count <= 0:
                continue
            errors_count = min(requests_count, round(raw_errors))
            items.append({
                "end_at": timestamp(bucket["end"]),
                "requests": requests_count,
                "errors": errors_count,
                "p95_ms": p95_ms,
            })
        return items
