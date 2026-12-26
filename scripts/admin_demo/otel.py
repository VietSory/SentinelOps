"""Minimal stdlib OpenTelemetry HTTP (OTLP/JSON) exporter and fault controller."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import random
import secrets
import threading
import time
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen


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


class OTelHttpEmitter:
    """Buffers HTTP request telemetry and optionally exports OTLP/HTTP JSON."""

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
        self._lock = threading.Lock()
        self._records: deque[dict[str, Any]] = deque(maxlen=max_records)
        self._export_errors = 0
        self._exported_count = 0

    def record(
        self,
        *,
        method: str,
        route: str,
        status: int,
        start_ns: int,
        end_ns: int,
    ) -> dict[str, Any]:
        latency_ms = max(0.0, (end_ns - start_ns) / 1_000_000.0)
        entry = {
            "service.name": self.service_name,
            "method": method,
            "route": route,
            "status": status,
            "latency_ms": round(latency_ms, 3),
            "at": utc_now_iso(),
        }
        with self._lock:
            self._records.append(entry)

        if self.otlp_endpoint:
            self._export_otlp(method=method, route=route, status=status, start_ns=start_ns, end_ns=end_ns, latency_ms=latency_ms)
        return entry

    def recent(self, limit: int = 50) -> dict[str, Any]:
        with self._lock:
            items = list(self._records)[-max(1, limit) :]
            return {
                "service.name": self.service_name,
                "otlp_endpoint": self.otlp_endpoint,
                "exported_count": self._exported_count,
                "export_errors": self._export_errors,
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
    ) -> dict[str, Any]:
        span_attrs = {
            "http.request.method": method,
            "http.route": route,
            "http.response.status_code": status,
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
                                    "traceId": secrets.token_hex(16),
                                    "spanId": secrets.token_hex(8),
                                    "name": f"{method} {route}",
                                    "kind": 2,  # SPAN_KIND_SERVER
                                    "startTimeUnixNano": str(start_ns),
                                    "endTimeUnixNano": str(end_ns),
                                    "attributes": _attributes(span_attrs),
                                    "status": span_status,
                                }
                            ],
                        }
                    ],
                }
            ]
        }

    def _build_metric_payload(
        self,
        *,
        method: str,
        route: str,
        status: int,
        start_ns: int,
        end_ns: int,
        latency_ms: float,
    ) -> dict[str, Any]:
        attrs = _attributes(
            {
                "http.request.method": method,
                "http.route": route,
                "http.response.status_code": status,
            }
        )
        duration_s = latency_ms / 1000.0
        return {
            "resourceMetrics": [
                {
                    "resource": {
                        "attributes": _attributes({"service.name": self.service_name}),
                    },
                    "scopeMetrics": [
                        {
                            "scope": {"name": "admin_demo.http", "version": "1.0.0"},
                            "metrics": [
                                {
                                    "name": "http.server.request.duration",
                                    "unit": "s",
                                    "histogram": {
                                        "aggregationTemporality": 1,  # DELTA
                                        "dataPoints": [
                                            {
                                                "startTimeUnixNano": str(start_ns),
                                                "timeUnixNano": str(end_ns),
                                                "count": "1",
                                                "sum": duration_s,
                                                "bucketCounts": ["1"],
                                                "explicitBounds": [],
                                                "attributes": attrs,
                                            }
                                        ],
                                    },
                                }
                            ],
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
        latency_ms: float,
    ) -> None:
        assert self.otlp_endpoint is not None
        ok_trace = self._post_json(
            f"{self.otlp_endpoint}/v1/traces",
            self._build_trace_payload(
                method=method,
                route=route,
                status=status,
                start_ns=start_ns,
                end_ns=end_ns,
            ),
        )
        ok_metric = self._post_json(
            f"{self.otlp_endpoint}/v1/metrics",
            self._build_metric_payload(
                method=method,
                route=route,
                status=status,
                start_ns=start_ns,
                end_ns=end_ns,
                latency_ms=latency_ms,
            ),
        )
        with self._lock:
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
