"""Exercise the three-process academic workload on an isolated telemetry stack."""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import httpx
import yaml

from sentinelops.admin.trace_rca import decode_search, rank


def _stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=6)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@contextmanager
def academic_stack(bin_dir: str | Path):
    """Start academic services and telemetry, yield loopback base URLs, then stop them."""
    with ExitStack() as stack:
        work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="academic-")))
        client = stack.enter_context(httpx.Client(trust_env=False, timeout=2))
        with ExitStack() as sockets:
            ports = {}
            for name in ("jaeger", "ingest", "query", "otel", "metrics", "prometheus", "student", "course", "grade", "tuition"):
                sock = sockets.enter_context(socket.socket())
                sock.bind(("127.0.0.1", 0))
                ports[name] = str(sock.getsockname()[1])
        addresses = {key: f"127.0.0.1:{value}" for key, value in ports.items()}
        urls = {key: f"http://{address}" for key, address in addresses.items()}

        def config(name: str, values: dict) -> str:
            path = work / f"{name}.yaml"
            path.write_text(yaml.safe_dump(values), encoding="utf-8")
            return str(path)

        def launch(name: str, args: list[str], health: str) -> None:
            log = work / f"{name}.log"
            output = stack.enter_context(log.open("wb"))
            # Keep Jaeger self-instrumentation away from any host collector.
            proc = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT,
                                    env={**os.environ, "OTEL_TRACES_EXPORTER": "none"})
            stack.callback(_stop, proc)
            deadline = time.monotonic() + 20
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    if client.get(health).is_success:
                        return
                except httpx.TransportError:
                    pass
                time.sleep(0.1)
            raise RuntimeError(f"{name} failed startup: {log.read_text(errors='replace')[-2000:]}")

        binaries = Path(bin_dir).resolve()
        telemetry = {"metrics": {"level": "none"}}
        jaeger = config("jaeger", {
            "extensions": {
                "jaeger_storage": {"backends": {"local": {"memory": {"max_traces": 1000}}}},
                "jaeger_query": {
                    "storage": {"traces": "local"},
                    "http": {"endpoint": addresses["jaeger"]},
                    "grpc": {"endpoint": addresses["query"]},
                },
            },
            "receivers": {"otlp": {"protocols": {"grpc": {"endpoint": addresses["ingest"]}}}},
            "exporters": {"jaeger_storage_exporter": {"trace_storage": "local"}},
            "service": {
                "telemetry": telemetry, "extensions": ["jaeger_storage", "jaeger_query"],
                "pipelines": {"traces": {"receivers": ["otlp"], "exporters": ["jaeger_storage_exporter"]}},
            },
        })
        launch("jaeger", [str(binaries / "jaeger"), "--config", jaeger], urls["jaeger"] + "/api/v3/services")
        collector = config("otel", {
            "receivers": {"otlp": {"protocols": {"http": {"endpoint": addresses["otel"]}}}},
            "processors": {"batch": {"timeout": "2s"}},
            "exporters": {
                "prometheus": {"endpoint": addresses["metrics"]},
                "otlp": {"endpoint": addresses["ingest"], "tls": {"insecure": True}},
            },
            "service": {"telemetry": telemetry, "pipelines": {
                "traces": {"receivers": ["otlp"], "processors": ["batch"], "exporters": ["otlp"]},
                "metrics": {"receivers": ["otlp"], "processors": [], "exporters": ["prometheus"]},
            }},
        })
        launch("otel", [str(binaries / "otelcol"), "--config", collector], urls["metrics"] + "/metrics")
        prometheus = config("prometheus", {
            "global": {"scrape_interval": "5s"},
            "scrape_configs": [{"job_name": "otel-collector", "honor_labels": True,
                                "static_configs": [{"targets": [addresses["metrics"]]}]}],
        })
        launch("prometheus", [
            str(binaries / "prometheus"), "--config.file=" + prometheus,
            "--web.listen-address=" + addresses["prometheus"], "--storage.tsdb.path=" + str(work / "data"),
        ], urls["prometheus"] + "/-/ready")
        for role, service, options in (
            ("course", "course-service", ["--database", str(work / "courses.db")]),
            ("grade", "grade-service", []),
            ("tuition", "tuition-service", ["--course-port", ports["course"]]),
            ("student", "student-api", ["--course-port", ports["course"], "--grade-port", ports["grade"]]),
        ):
            launch(role, [
                sys.executable, "-m", "scripts.admin_demo.student_api", "--service", service,
                "--port", ports[role], "--otlp-endpoint", urls["otel"], *options,
            ], urls[role] + "/_demo/health")
        yield urls


def _search(client, base, start, end, span_count):
    params = {
        "query.service_name": "student-api", "query.search_depth": 100,
        "query.start_time_min": datetime.fromtimestamp(start / 1e9, timezone.utc).isoformat(),
        "query.start_time_max": datetime.fromtimestamp(end / 1e9, timezone.utc).isoformat(),
    }
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(base + "/api/v3/traces", params=params)
        if response.status_code != 404:
            response.raise_for_status()
            traces = decode_search(response.content, time.time_ns())
            if sum(map(len, traces.values())) >= span_count:
                return traces
        time.sleep(0.25)
    raise AssertionError("Timed out waiting for Jaeger batches")


def _check_metrics(client, base):
    expected = {
        ("student-api", "/v1/student/enroll", "200"): 9,
        ("student-api", "/v1/student/enroll", "503"): 9,
        ("student-api", "/v1/student/grades", "200"): 18,
        ("course-service", "/v1/courses/enroll", "200"): 9,
        ("course-service", "/v1/courses/enroll", "503"): 6,
        ("grade-service", "/v1/grades", "200"): 18,
    }
    def query(expression):
        result = client.get(base + "/api/v1/query", params={"query": expression}).raise_for_status()
        values = {}
        for row in result.json()["data"]["result"]:
            labels = row["metric"]
            key = labels["service"], labels["route"], labels["status_code"]
            values[key] = float(row["value"][1])
        return values

    deadline = time.monotonic() + 15
    histogram = "sentinelops_http_request_duration_ms_milliseconds"
    while time.monotonic() < deadline:
        if query("sentinelops_http_requests_total") == expected and query(histogram + "_count") == expected:
            below = query(histogram + '_bucket{le=~"250([.]0)?"}')
            assert below["course-service", "/v1/courses/enroll", "200"] == 6, below
            return
        time.sleep(0.5)
    raise AssertionError("Missing Prometheus counters or histogram samples")


def check(urls: dict[str, str]) -> dict:
    """Exercise six scenarios on a fresh stack with no competing traffic."""
    enroll = dict(service="student-api", route="/v1/student/enroll", method="POST", thresholds={"p95_ms": 200})
    grades = {**enroll, "route": "/v1/student/grades", "method": "GET"}
    windows = {}
    with httpx.Client(trust_env=False, timeout=8) as client:
        for case in ("healthy", "course_error", "slow", "missing", "local_error", "recovered"):
            course_fault = dict(enabled=case in ("course_error", "slow", "missing"),
                                error_rate=0 if case == "slow" else 1, delay_ms=320 if case == "slow" else 0)
            local_fault = dict(enabled=case == "local_error", route=enroll["route"])
            client.post(urls["course"] + "/_demo/fault", json=course_fault).raise_for_status()
            client.post(urls["student"] + "/_demo/fault", json=local_fault).raise_for_status()
            client.post(urls["course"] + "/_demo/telemetry-control", json={"drop_traces": case == "missing"}).raise_for_status()
            start = time.time_ns()
            for _ in range(3):
                res = client.post(urls["student"] + enroll["route"], json={"code": "INT305", "action": "enroll"})
                if case in ("course_error", "missing", "local_error"):
                    assert res.status_code == 503
                else:
                    assert res.status_code == 200 and res.json()["course"]["seats_used"] == 39
                client.get(urls["student"] + grades["route"]).raise_for_status()
            windows[case] = start, time.time_ns()
            for role in ("student", "course", "grade", "tuition"):
                flushed = client.get(urls[role] + "/_demo/flush").raise_for_status().json()
                assert not flushed["metric_errors"] and not flushed["trace_errors"], flushed

        # Grade always has three spans. Successful enrollment also has SQLite.
        sizes = dict(healthy=4, course_error=3, slow=4, missing=2, local_error=1, recovered=4)
        span_count = sum((n + 3) * 3 for n in sizes.values())
        traces = _search(client, urls["jaeger"], windows["healthy"][0], windows["recovered"][1], span_count)
        assert len(traces) == 36 and sum(map(len, traces.values())) == span_count
        for spans in traces.values():
            assert all(not s.parent or s.parent in spans for s in spans.values())
            root, = (s for s in spans.values() if not s.parent)
            case, = (k for k, (a, b) in windows.items() if a <= root.start < b)
            if root.route == grades["route"]:
                assert {s.service for s in spans.values()} == {"student-api", "grade-service"}
                assert len(spans) == 3
            else:
                assert len(spans) == sizes[case]
                assert sum(s.kind == "database" for s in spans.values()) == (sizes[case] == 4)
        results = {}
        for case, (start, end) in windows.items():
            verdict = rank(traces, enroll, start, end)
            control = rank(traces, grades, start, end)
            assert control["trace_count"] == 3 and control["status"] == "no_violation", control
            expected = {"slow": "course-service", "course_error": "course-service", "local_error": "student-api"}
            assert verdict["trace_count"] == 3 and verdict["qualified_root"] == expected.get(case), verdict
            if case == "missing":
                assert verdict["status"] == "abstained" and not verdict["edges"], verdict
            if case in ("healthy", "recovered"):
                assert verdict["status"] == "no_violation", verdict
            results[case] = {k: verdict[k] for k in ("status", "qualified_root", "abstention_reasons")}
        _check_metrics(client, urls["prometheus"])
        return dict(cases=results, traces=len(traces), spans=span_count, metrics="ok")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin-dir", required=True, help="Directory containing jaeger, otelcol and prometheus")
    with academic_stack(parser.parse_args().bin_dir) as endpoints:
        print(json.dumps(check(endpoints), indent=2))
