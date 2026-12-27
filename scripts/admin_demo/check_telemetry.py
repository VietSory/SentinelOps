#!/usr/bin/env python3
"""Reproducible end-to-end check against real OTel Collector + Prometheus.

Spawns an isolated temporary OTel Collector (0.162.0) and Prometheus (3.5.0) on
ephemeral loopback ports mirroring ``observability/otel-collector-config.yaml``
and ``observability/prometheus.yml`` (``processors: []``, ``scrape_interval: 5s``,
``honor_labels: true``). Never touches running services or Docker.

Verifies:
1. Cumulative OTLP counter/histogram export and ``honor_labels: true`` ``job``
   label behavior (``up`` keeps ``job="otel-collector"`` while OTLP metrics
   carry ``<service.name>`` or ``<service.namespace>/<service.name>``).
2. ``discover()`` returns only the two valid external HTTP services, excluding
   core services, spoofed ``job`` labels, and missing ``service.name``.
3. ``verify()`` returns ``waiting`` for unseen endpoints and ``ready`` for both
   external services after completed 60s buckets pass the 30s watermark.
4. ``buckets()`` returns ascending aligned 60s windows with isolated
   ``requests``, ``errors``, and ``p95_ms`` per service (including a mid-minute
   503 series appearing on ``orders-api`` without dropping coverage).
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from sentinelops.admin.telemetry import (  # noqa: E402
    DURATION_HISTOGRAM_BOUNDARIES_MS,
    DURATION_METRIC,
    ERROR_METRIC,
    REQUEST_METRIC,
    PrometheusAdminTelemetry,
)
from sentinelops.contracts import utc_time  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _resolve_binary(value: str | None, name: str) -> Path:
    if value:
        path = Path(value)
        if path.is_file():
            return path
        raise SystemExit(f"{name} binary not found at --{name} {value}")
    found = shutil.which(name)
    if found:
        return Path(found)
    raise SystemExit(f"missing {name} binary; pass --{name} PATH or add {name} to PATH")


def _tail_log(log_path: Path | None, max_chars: int = 2000) -> str:
    if log_path is None or not log_path.is_file():
        return ""
    text = log_path.read_text(encoding="utf-8", errors="replace").strip()
    if not text:
        return ""
    return f"stderr/stdout:\n{text[-max_chars:]}"


def _wait_http(
    url: str,
    *,
    proc: subprocess.Popen | None = None,
    log_path: Path | None = None,
    name: str = "service",
    timeout_s: float = 15.0,
) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            detail = _tail_log(log_path)
            raise RuntimeError(
                f"{name} exited early (code {proc.returncode}) before {url} became ready"
                + (f"\n{detail}" if detail else "")
            )
        try:
            if httpx.get(url, timeout=1.0, trust_env=False).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    detail = _tail_log(log_path)
    raise RuntimeError(f"timed out waiting for {url}" + (f"\n{detail}" if detail else ""))


def _make_emitter(
    endpoint: str,
    resource_attrs: dict[str, str],
) -> tuple[MeterProvider, object, object, object]:
    provider = MeterProvider(
        resource=Resource.create(resource_attrs),
        metric_readers=[
            PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=endpoint, insecure=True),
                export_interval_millis=500,
            )
        ],
        views=[
            View(
                instrument_name=DURATION_METRIC,
                aggregation=ExplicitBucketHistogramAggregation(boundaries=DURATION_HISTOGRAM_BOUNDARIES_MS),
            )
        ],
    )
    meter = provider.get_meter("sentinelops.admin_demo", "1.0.0")
    req_c = meter.create_counter(REQUEST_METRIC, unit="{request}")
    dur_h = meter.create_histogram(DURATION_METRIC, unit="ms")
    err_c = meter.create_counter(ERROR_METRIC, unit="{error}")
    return provider, req_c, dur_h, err_c


def _record(req_c, dur_h, err_c, *, service: str, method: str, route: str, status_code: int, duration_ms: float) -> None:
    attrs = {"service": service, "method": method, "route": route, "status_code": status_code}
    req_c.add(1, attrs)
    dur_h.record(duration_ms, attrs)
    if status_code >= 500:
        err_c.add(1, attrs)


async def _run_check(otelcol_bin: Path, prometheus_bin: Path) -> dict:
    grpc_port = _free_port()
    metrics_port = _free_port()
    health_port = _free_port()
    prom_port = _free_port()
    otel_endpoint = f"http://127.0.0.1:{grpc_port}"
    prom_endpoint = f"http://127.0.0.1:{prom_port}"

    with tempfile.TemporaryDirectory(prefix="sentinelops-admin-check-") as td:
        root = Path(td)
        otel_cfg = root / "otel.yaml"
        otel_cfg.write_text(
            f"""
extensions:
  health_check:
    endpoint: 127.0.0.1:{health_port}
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 127.0.0.1:{grpc_port}
exporters:
  prometheus:
    endpoint: 127.0.0.1:{metrics_port}
service:
  telemetry:
    metrics:
      level: none
  extensions: [health_check]
  pipelines:
    metrics:
      receivers: [otlp]
      processors: []
      exporters: [prometheus]
""",
            encoding="utf-8",
        )
        prom_cfg = root / "prometheus.yml"
        prom_cfg.write_text(
            f"""
global:
  scrape_interval: 5s
  evaluation_interval: 5s
scrape_configs:
  - job_name: otel-collector
    honor_labels: true
    static_configs:
      - targets: ['127.0.0.1:{metrics_port}']
""",
            encoding="utf-8",
        )

        otel_log_path = root / "otelcol.log"
        prom_log_path = root / "prometheus.log"
        otel_log = otel_log_path.open("w+", encoding="utf-8")
        prom_log = prom_log_path.open("w+", encoding="utf-8")
        otel = subprocess.Popen(
            [str(otelcol_bin), f"--config={otel_cfg}"],
            stdout=otel_log,
            stderr=subprocess.STDOUT,
        )
        prom = subprocess.Popen(
            [
                str(prometheus_bin),
                f"--config.file={prom_cfg}",
                f"--storage.tsdb.path={root / 'tsdb'}",
                f"--web.listen-address=127.0.0.1:{prom_port}",
            ],
            stdout=prom_log,
            stderr=subprocess.STDOUT,
        )
        emitters: list[MeterProvider] = []
        try:
            _wait_http(
                f"http://127.0.0.1:{health_port}/",
                proc=otel,
                log_path=otel_log_path,
                name="otelcol",
            )
            _wait_http(
                f"{prom_endpoint}/-/ready",
                proc=prom,
                log_path=prom_log_path,
                name="prometheus",
            )

            # Service A: no service.namespace -> job="orders-api".
            orders_mp, orders_req, orders_dur, orders_err = _make_emitter(
                otel_endpoint, {"service.name": "orders-api"}
            )
            # Service B: service.namespace="sentinelops" -> job="sentinelops/billing-api".
            billing_mp, billing_req, billing_dur, billing_err = _make_emitter(
                otel_endpoint, {"service.name": "billing-api", "service.namespace": "sentinelops"}
            )
            # Core service (must be excluded).
            core_mp, core_req, core_dur, core_err = _make_emitter(
                otel_endpoint, {"service.name": "payment-service", "service.namespace": "sentinelops"}
            )
            # Spoofed service.name claiming datapoint service="orders-api" (must be excluded).
            spoof_mp, spoof_req, spoof_dur, spoof_err = _make_emitter(
                otel_endpoint, {"service.name": "evil-app"}
            )
            # Missing service.name -> job="unknown_service:python" (must be excluded).
            nores_mp, nores_req, nores_dur, nores_err = _make_emitter(otel_endpoint, {})
            emitters.extend([orders_mp, billing_mp, core_mp, spoof_mp, nores_mp])

            start_ts = time.time()
            # Two FULL aligned 60s windows after the current partial minute + 30s watermark.
            first_full_start = (int(start_ts) // 60 + 1) * 60
            second_full_end = first_full_start + 120
            ready_ts = second_full_end + 33

            tick = 0
            while time.time() < ready_ts:
                now_ts = time.time()
                # Introduce a brand-new 503 series mid-way through window 2 on orders-api
                # to prove max(count_over_time) keeps scrape coverage intact.
                orders_status = 503 if (now_ts >= first_full_start + 90 and tick % 5 == 0) else 200
                _record(
                    orders_req, orders_dur, orders_err,
                    service="orders-api", method="GET", route="/v1/orders/{id}",
                    status_code=orders_status, duration_ms=120.0,
                )
                billing_status = 503 if tick % 8 == 0 else 200
                _record(
                    billing_req, billing_dur, billing_err,
                    service="billing-api", method="POST", route="/v1/invoices",
                    status_code=billing_status, duration_ms=850.0,
                )
                _record(
                    core_req, core_dur, core_err,
                    service="payment-service", method="POST", route="/v1/payments/charge",
                    status_code=200, duration_ms=50.0,
                )
                _record(
                    spoof_req, spoof_dur, spoof_err,
                    service="orders-api", method="GET", route="/v1/orders/{id}",
                    status_code=503, duration_ms=9000.0,
                )
                _record(
                    nores_req, nores_dur, nores_err,
                    service="nores-api", method="GET", route="/v1/nores",
                    status_code=200, duration_ms=40.0,
                )
                for mp in emitters:
                    mp.force_flush()
                tick += 1
                time.sleep(1.0)

            # Confirm raw collector exposition is cumulative counters + histogram.
            raw_metrics = httpx.get(f"http://127.0.0.1:{metrics_port}/metrics", timeout=2.0, trust_env=False).text
            assert "# TYPE sentinelops_http_requests_total counter" in raw_metrics
            assert "# TYPE sentinelops_http_request_duration_ms_milliseconds histogram" in raw_metrics
            assert "# TYPE sentinelops_http_errors_total counter" in raw_metrics

            # Confirm honor_labels: true behavior in Prometheus 3.5.0.
            up_res = httpx.get(f"{prom_endpoint}/api/v1/query", params={"query": "up"}, timeout=2.0, trust_env=False).json()
            assert [s["metric"]["job"] for s in up_res["data"]["result"]] == ["otel-collector"]
            bad_job_res = httpx.get(
                f"{prom_endpoint}/api/v1/query",
                params={"query": 'sentinelops_http_requests_total{job="otel-collector"}'},
                timeout=2.0,
                trust_env=False,
            ).json()
            assert bad_job_res["data"]["result"] == [], "expected empty result for job='otel-collector' under honor_labels: true"

            raw_req_res = httpx.get(
                f"{prom_endpoint}/api/v1/query",
                params={"query": "sentinelops_http_requests_total"},
                timeout=2.0,
                trust_env=False,
            ).json()
            observed_jobs = sorted({s["metric"]["job"] for s in raw_req_res["data"]["result"]})

            async with PrometheusAdminTelemetry(prom_endpoint, bucket_count=5) as provider:
                discovered = await provider.discover()
                assert [(d["name"], d["method"], d["route"]) for d in discovered] == [
                    ("billing-api", "POST", "/v1/invoices"),
                    ("orders-api", "GET", "/v1/orders/{id}"),
                ], f"unexpected discover output: {discovered}"

                missing_verify = await provider.verify("missing-api", "GET", "/v1/missing")
                assert missing_verify == {"status": "waiting", "last_seen": None, "requests": 0}

                orders_verify = await provider.verify("orders-api", "GET", "/v1/orders/{id}")
                billing_verify = await provider.verify("billing-api", "POST", "/v1/invoices")
                assert orders_verify["status"] == "ready" and orders_verify["requests"] >= 30, orders_verify
                assert billing_verify["status"] == "ready" and billing_verify["requests"] >= 30, billing_verify

                orders_buckets = await provider.buckets("orders-api", "GET", "/v1/orders/{id}")
                billing_buckets = await provider.buckets("billing-api", "POST", "/v1/invoices")

            for label, items in (("orders-api", orders_buckets), ("billing-api", billing_buckets)):
                assert len(items) >= 2, f"{label} expected >=2 completed buckets, got {items}"
                ends = [utc_time(b["end_at"]) for b in items]
                assert ends == sorted(ends) and len(set(ends)) == len(ends), f"{label} buckets not strictly ascending"
                assert all(e.timestamp() % 60 == 0 for e in ends), f"{label} buckets not 60s aligned"

            # orders-api must stay around (100, 250] ms (not contaminated by evil-app 9000ms or billing 850ms).
            assert all(100.0 < b["p95_ms"] <= 250.0 for b in orders_buckets), orders_buckets
            assert any(b["errors"] > 0 for b in orders_buckets), f"expected mid-minute 503 bucket on orders-api: {orders_buckets}"
            # billing-api must stay around (750, 1000] ms and have errors on completed windows.
            assert all(750.0 < b["p95_ms"] <= 1000.0 for b in billing_buckets), billing_buckets
            assert all(b["errors"] > 0 for b in billing_buckets), billing_buckets

            return {
                "checked_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "observed_jobs": observed_jobs,
                "honor_labels_job_otel_collector_empty": True,
                "discovered": discovered,
                "verify": {"missing": missing_verify, "orders-api": orders_verify, "billing-api": billing_verify},
                "buckets": {"orders-api": orders_buckets, "billing-api": billing_buckets},
            }
        finally:
            for mp in emitters:
                mp.shutdown()
            otel.terminate()
            prom.terminate()
            otel.wait(timeout=5)
            prom.wait(timeout=5)
            otel_log.close()
            prom_log.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify admin telemetry against real OTel Collector + Prometheus")
    parser.add_argument("--otelcol", help="Path to otelcol binary (defaults to PATH)")
    parser.add_argument("--prometheus", help="Path to prometheus binary (defaults to PATH)")
    args = parser.parse_args()
    otelcol_bin = _resolve_binary(args.otelcol, "otelcol")
    prometheus_bin = _resolve_binary(args.prometheus, "prometheus")
    summary = asyncio.run(_run_check(otelcol_bin, prometheus_bin))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
