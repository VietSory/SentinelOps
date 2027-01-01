"""Minimal stdlib OpenTelemetry HTTP (OTLP/JSON) exporter and fault controller.

Locked metric convention matching ``sentinelops.admin.telemetry``:
- Counter ``sentinelops_http_requests`` (``unit="{request}"``, CUMULATIVE)
- Histogram ``sentinelops_http_request_duration_ms`` (``unit="ms"``, CUMULATIVE,
  ``DURATION_HISTOGRAM_BOUNDARIES_MS``)
- Counter ``sentinelops_http_errors`` (``unit="{error}"``, CUMULATIVE) on 5xx

The original HTTP metrics retain their canonical attributes:
``service``, ``method``, ``route``, ``status_code``.
"""

from __future__ import annotations

from collections import Counter, deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import random
import re
import secrets
import threading
import time
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

REQUEST_METRIC = "sentinelops_http_requests"
DURATION_METRIC = "sentinelops_http_request_duration_ms"
ERROR_METRIC = "sentinelops_http_errors"

DURATION_HISTOGRAM_BOUNDARIES_MS: tuple[float, ...] = (
    0, 5, 10, 25, 50, 75, 100, 250, 500, 750, 1000,
    1250, 1500, 2000, 2500, 4000, 5000, 7500, 10000,
)

# OTLP AggregationTemporality: 2 = AGGREGATION_TEMPORALITY_CUMULATIVE
AGGREGATION_TEMPORALITY_CUMULATIVE = 2


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _attr_value(value: str | int | float | bool) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    return {"stringValue": str(value)}


def _attributes(items: dict[str, str | int | float | bool]) -> list[dict[str, Any]]:
    return [{"key": k, "value": _attr_value(v)} for k, v in items.items()]


def _bucket_index(value_ms: float, bounds: tuple[float, ...] = DURATION_HISTOGRAM_BOUNDARIES_MS) -> int:
    for idx, bound in enumerate(bounds):
        if value_ms <= bound:
            return idx
    return len(bounds)


@dataclass
class FaultState:
    enabled: bool = False
    error_rate: float = 1.0
    delay_ms: int = 0
    route: str | None = None
    status_code: int = 503
    seed: int = 42


class FaultController:
    """Thread-safe local fault injection controller for demo verification."""

    def __init__(self, state: FaultState | None = None) -> None:
        self._lock = threading.Lock()
        self._state = state or FaultState()
        self._rng = random.Random(self._state.seed)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._state.enabled,
                "error_rate": self._state.error_rate,
                "delay_ms": self._state.delay_ms,
                "route": self._state.route,
                "status_code": self._state.status_code,
                "seed": self._state.seed,
            }

    def update(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "enabled" in payload:
                self._state.enabled = bool(payload["enabled"])
            if "error_rate" in payload:
                rate = float(payload["error_rate"])
                if not 0.0 <= rate <= 1.0:
                    raise ValueError("error_rate must be between 0.0 and 1.0")
                self._state.error_rate = rate
            if "delay_ms" in payload:
                delay = int(payload["delay_ms"])
                if not 0 <= delay <= 10000:
                    raise ValueError("delay_ms must be between 0 and 10000")
                self._state.delay_ms = delay
            if "route" in payload:
                route = payload["route"]
                self._state.route = str(route) if route else None
            if "status_code" in payload:
                code = int(payload["status_code"])
                if code not in (500, 502, 503, 504):
                    raise ValueError("status_code must be one of 500, 502, 503, 504")
                self._state.status_code = code
            if "seed" in payload:
                self._state.seed = int(payload["seed"])
                self._rng = random.Random(self._state.seed)
            return {
                "enabled": self._state.enabled,
                "error_rate": self._state.error_rate,
                "delay_ms": self._state.delay_ms,
                "route": self._state.route,
                "status_code": self._state.status_code,
                "seed": self._state.seed,
            }

    def maybe_inject(self, route: str) -> tuple[int | None, int]:
        """Return (status_code_or_none, delay_ms) for the given route."""
        with self._lock:
            if not self._state.enabled:
                return None, 0
            if self._state.route and self._state.route != route:
                return None, 0
            delay_ms = self._state.delay_ms
            hit = self._state.error_rate >= 1.0 or (
                self._state.error_rate > 0.0 and self._rng.random() < self._state.error_rate
            )
            code = self._state.status_code if hit else None
            return code, delay_ms


class RequestTrace:
    """A server span and its local children. Propagate W3C version 00 only."""

    def __init__(self, traceparent: str = "", *, source: str | None = None) -> None:
        if source not in (None, "portal", "synthetic", "unknown"):
            raise ValueError("invalid traffic source")
        self.source = source
        match = re.fullmatch(r"00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})", traceparent)
        self.parent_id = None
        self.flags = "01"
        if match and int(match[1], 16) and int(match[2], 16):
            self.trace_id, self.parent_id, self.flags = match.groups()
        else:
            self.trace_id = secrets.token_hex(16)
        self.server_id = secrets.token_hex(8)
        self.children: list[dict[str, Any]] = []

    def source_attributes(self):
        return {"traffic_source": self.source} if self.source else {}

    def child(self, span_id: str, name: str, start_ns: int, attributes: dict, status: int) -> None:
        self.children.append({
            "traceId": self.trace_id,
            "spanId": span_id,
            "parentSpanId": self.server_id,
            "name": name,
            "kind": 3,
            "startTimeUnixNano": str(start_ns),
            "endTimeUnixNano": str(time.time_ns()),
            "attributes": _attributes({**attributes, **self.source_attributes()}),
            "status": {"code": 2 if status >= 500 else 1},
        })


class OTelHttpEmitter:
    """Buffers HTTP request telemetry and optionally exports cumulative OTLP/HTTP JSON."""

    def __init__(
        self,
        service_name: str,
        otlp_endpoint: str | None = None,
        max_records: int = 200,
        export_timeout: float = 1.0,
    ) -> None:
        self.service_name = service_name
        self.otlp_endpoint = otlp_endpoint.rstrip("/") if otlp_endpoint else None
        self.export_timeout = export_timeout
        self._start_ns = time.time_ns()
        self._lock = threading.Lock()
        self._records: deque[dict[str, Any]] = deque(maxlen=max_records)
        self._req_counts: dict[tuple[str, str, int], int] = {}
        self._err_counts: dict[tuple[str, str, int], int] = {}
        self._hist_counts: dict[tuple[str, str, int], int] = {}
        self._hist_sums_ms: dict[tuple[str, str, int], float] = {}
        self._hist_buckets: dict[tuple[str, str, int], list[int]] = {}
        self._pending = threading.Condition(self._lock)
        self._requests_in_flight = 0
        self._export_lock = threading.Lock()
        self._traffic = {}
        self._drop_traces = False
        self._trace_errors = self._metric_errors = self._traces_dropped = 0
        self._export_errors = 0
        self._exported_count = 0

    def _update_cumulative(
        self,
        *,
        method: str,
        route: str,
        status: int,
        latency_ms: float,
    ) -> tuple[int, int | None, int, float, list[int]]:
        key = (method, route, status)
        with self._lock:
            req_total = self._req_counts.get(key, 0) + 1
            self._req_counts[key] = req_total

            err_total: int | None = None
            if status >= 500:
                err_total = self._err_counts.get(key, 0) + 1
                self._err_counts[key] = err_total

            h_count = self._hist_counts.get(key, 0) + 1
            h_sum = self._hist_sums_ms.get(key, 0.0) + latency_ms
            buckets = self._hist_buckets.get(key)
            if buckets is None:
                buckets = [0] * (len(DURATION_HISTOGRAM_BOUNDARIES_MS) + 1)
                self._hist_buckets[key] = buckets
            buckets[_bucket_index(latency_ms)] += 1

            self._hist_counts[key] = h_count
            self._hist_sums_ms[key] = h_sum
            return req_total, err_total, h_count, h_sum, list(buckets)

    @contextmanager
    def request(self):
        # An HTTP response can reach the client before record() has started.
        with self._pending:
            self._requests_in_flight += 1
        try:
            yield
        finally:
            with self._pending:
                self._requests_in_flight -= 1
                self._pending.notify_all()

    def flush(self) -> bool:
        with self._pending:
            return self._pending.wait_for(lambda: not self._requests_in_flight, timeout=5)

    def set_drop_traces(self, drop: bool) -> None:
        with self._lock:
            self._drop_traces = drop

    def record(
        self,
        *,
        method: str,
        route: str,
        status: int,
        start_ns: int,
        end_ns: int,
        trace: RequestTrace | None = None,
    ) -> dict[str, Any]:
        method_up = method.upper()
        latency_ms = max(0.0, (end_ns - start_ns) / 1_000_000.0)
        entry = {
            "service": self.service_name,
            "service.name": self.service_name,
            "method": method_up,
            "route": route,
            "status_code": status,
            "latency_ms": round(latency_ms, 3),
            "at": utc_now_iso(),
        }
        # Keep cumulative samples in emission order even under concurrent load.
        with self._export_lock:
            cum = self._update_cumulative(
                method=method_up,
                route=route,
                status=status,
                latency_ms=latency_ms,
            )
            with self._lock:
                self._records.append(entry)

            if self.otlp_endpoint:
                self._export_otlp(
                    method=method_up,
                    route=route,
                    status=status,
                    start_ns=start_ns,
                    end_ns=end_ns,
                    cumulative=cum,
                    trace=trace or RequestTrace(),
                )
        return entry

    def recent(self, limit: int = 50) -> dict[str, Any]:
        with self._lock:
            items = list(self._records)[-max(1, limit) :]
            return {
                "service": self.service_name,
                "service.name": self.service_name,
                "otlp_endpoint": self.otlp_endpoint,
                "exported_count": self._exported_count,
                "export_errors": self._export_errors,
                "drop_traces": self._drop_traces,
                "trace_errors": self._trace_errors,
                "metric_errors": self._metric_errors,
                "traces_dropped": self._traces_dropped,
                "items": items,
            }

    def _build_trace_payload(
        self,
        *,
        method: str,
        route: str,
        status: int,
        start_ns: int,
        end_ns: int,
        trace: RequestTrace,
    ) -> dict[str, Any]:
        span_attrs = {
            "service": self.service_name,
            "method": method,
            "route": route,
            "status_code": status,
            "http.request.method": method,
            "http.route": route,
            "http.response.status_code": status,
            **trace.source_attributes(),
        }
        span_status = {"code": 2, "message": f"HTTP {status}"} if status >= 500 else {"code": 1}
        return {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": _attributes({"service.name": self.service_name}),
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": "admin_demo.http", "version": "1.0.0"},
                            "spans": [
                                {
                                    "traceId": trace.trace_id,
                                    "spanId": trace.server_id,
                                    **({"parentSpanId": trace.parent_id} if trace.parent_id else {}),
                                    "name": f"{method} {route}",
                                    "kind": 2,  # SPAN_KIND_SERVER
                                    "startTimeUnixNano": str(start_ns),
                                    "endTimeUnixNano": str(end_ns),
                                    "attributes": _attributes(span_attrs),
                                    "status": span_status,
                                },
                                *trace.children,
                            ],
                        }
                    ],
                }
            ]
        }

    def _traffic_gauges(self, method, route, status, source, end_ns):
        # Keep one slot per second, bounded by the academic route allowlist.
        # Export even the first 5xx. A counter delta would lose a new series' first sample.
        now = int(time.monotonic())
        slots = self._traffic.setdefault((method, route), deque(maxlen=60))
        if not slots or slots[-1][0] != now:
            slots.append((now, Counter()))
        while slots[0][0] <= now - 60:
            slots.popleft()
        slots[-1][1][source] += 1
        if status >= 500:
            slots[-1][1][source + "_errors"] += 1
        totals = Counter()
        for _, counts in slots:
            totals.update(counts)
        tags = {"service": self.service_name, "method": method, "route": route}
        for metric, suffix in (("requests", ""), ("errors", "_errors")):
            points = [{"attributes": _attributes({**tags, "traffic_source": name}),
                       "timeUnixNano": str(end_ns), "asInt": str(totals[name + suffix])}
                      for name in ("portal", "synthetic", "unknown")]
            yield {"name": "sentinelops_education_" + metric + "_60s", "gauge": {"dataPoints": points}}
        yield {"name": "sentinelops_education_observed_seconds", "gauge": {"dataPoints": [
            {"attributes": _attributes(tags), "timeUnixNano": str(end_ns), "asDouble": end_ns / 1e9}]}}

    def _build_metric_payload(
        self,
        *,
        method: str,
        route: str,
        status: int,
        end_ns: int,
        cumulative: tuple[int, int | None, int, float, list[int]],
    ) -> dict[str, Any]:
        req_total, err_total, h_count, h_sum_ms, buckets = cumulative
        dp_attrs = _attributes(
            {
                "service": self.service_name,
                "method": method,
                "route": route,
                "status_code": status,
            }
        )
        start_str = str(self._start_ns)
        end_str = str(end_ns)

        metrics: list[dict[str, Any]] = [
            {
                "name": REQUEST_METRIC,
                "unit": "{request}",
                "sum": {
                    "aggregationTemporality": AGGREGATION_TEMPORALITY_CUMULATIVE,
                    "isMonotonic": True,
                    "dataPoints": [
                        {
                            "startTimeUnixNano": start_str,
                            "timeUnixNano": end_str,
                            "asInt": str(req_total),
                            "attributes": dp_attrs,
                        }
                    ],
                },
            },
            {
                "name": DURATION_METRIC,
                "unit": "ms",
                "histogram": {
                    "aggregationTemporality": AGGREGATION_TEMPORALITY_CUMULATIVE,
                    "dataPoints": [
                        {
                            "startTimeUnixNano": start_str,
                            "timeUnixNano": end_str,
                            "count": str(h_count),
                            "sum": round(h_sum_ms, 6),
                            "bucketCounts": [str(c) for c in buckets],
                            "explicitBounds": list(DURATION_HISTOGRAM_BOUNDARIES_MS),
                            "attributes": dp_attrs,
                        }
                    ],
                },
            },
        ]

        if err_total is not None:
            metrics.append(
                {
                    "name": ERROR_METRIC,
                    "unit": "{error}",
                    "sum": {
                        "aggregationTemporality": AGGREGATION_TEMPORALITY_CUMULATIVE,
                        "isMonotonic": True,
                        "dataPoints": [
                            {
                                "startTimeUnixNano": start_str,
                                "timeUnixNano": end_str,
                                "asInt": str(err_total),
                                "attributes": dp_attrs,
                            }
                        ],
                    },
                }
            )

        return {
            "resourceMetrics": [
                {
                    "resource": {
                        "attributes": _attributes({"service.name": self.service_name}),
                    },
                    "scopeMetrics": [
                        {
                            "scope": {"name": "admin_demo.http", "version": "1.0.0"},
                            "metrics": metrics,
                        }
                    ],
                }
            ]
        }

    def _post_json(self, url: str, payload: dict[str, Any]) -> bool:
        data = json.dumps(payload).encode("utf-8")
        req = Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=self.export_timeout) as resp:
                resp.read()
                return 200 <= resp.status < 300
        except (URLError, TimeoutError, OSError):
            return False

    def _export_otlp(
        self,
        *,
        method: str,
        route: str,
        status: int,
        start_ns: int,
        end_ns: int,
        cumulative: tuple[int, int | None, int, float, list[int]],
        trace: RequestTrace,
    ) -> None:
        assert self.otlp_endpoint is not None
        with self._lock:
            dropped = self._drop_traces or not (int(trace.flags, 16) & 1)
        ok_trace = dropped or self._post_json(
            f"{self.otlp_endpoint}/v1/traces",
            self._build_trace_payload(
                method=method,
                route=route,
                status=status,
                start_ns=start_ns,
                end_ns=end_ns,
                trace=trace,
            ),
        )
        payload = self._build_metric_payload(method=method, route=route, status=status,
                                             end_ns=end_ns, cumulative=cumulative)
        if trace.source:
            payload["resourceMetrics"][0]["scopeMetrics"][0]["metrics"].extend(
                self._traffic_gauges(method, route, status, trace.source, end_ns))
        ok_metric = self._post_json(f"{self.otlp_endpoint}/v1/metrics", payload)
        with self._lock:
            self._trace_errors += int(not ok_trace)
            self._metric_errors += int(not ok_metric)
            self._traces_dropped += int(dropped)
            if ok_trace and ok_metric:
                self._exported_count += 1
            else:
                self._export_errors += 1


def now_ns() -> int:
    return time.time_ns()


def read_json_body(headers: Any, rfile: Any) -> dict[str, Any]:
    raw_len = headers.get("Content-Length")
    if not raw_len:
        return {}
    length = int(raw_len)
    if length <= 0:
        return {}
    raw = rfile.read(length)
    parsed = json.loads(raw.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("JSON body must be an object")
    return parsed
