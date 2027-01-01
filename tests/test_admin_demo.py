"""Isolated offline tests for scripts/admin_demo standalone services."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from scripts.admin_demo import shipping_service, student_api, traffic


def _attrs_to_dict(items: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for entry in items:
        val = entry["value"]
        if "stringValue" in val:
            out[entry["key"]] = val["stringValue"]
        elif "intValue" in val:
            out[entry["key"]] = int(val["intValue"])
        elif "doubleValue" in val:
            out[entry["key"]] = float(val["doubleValue"])
        elif "boolValue" in val:
            out[entry["key"]] = bool(val["boolValue"])
    return out


class _FakeOtlpCollector:
    def __init__(self) -> None:
        self.traces: list[dict[str, Any]] = []
        self.metrics: list[dict[str, Any]] = []
        self._cond = threading.Condition()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                with parent._cond:
                    if self.path == "/v1/traces":
                        parent.traces.append(payload)
                    elif self.path == "/v1/metrics":
                        parent.metrics.append(payload)
                    parent._cond.notify_all()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def wait_for(self, traces: int, metrics: int, timeout: float = 2.0) -> None:
        with self._cond:
            self._cond.wait_for(
                lambda: len(self.traces) >= traces and len(self.metrics) >= metrics,
                timeout=timeout,
            )

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _http_get(url: str) -> tuple[int, str]:
    try:
        with urlopen(url, timeout=2.0) as resp:
            return resp.status, resp.read().decode("utf-8")
    except HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def _http_post_json(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    req = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=2.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class AdminDemoTest(unittest.TestCase):
    def setUp(self) -> None:
        self.collector = _FakeOtlpCollector()
        self.student_server, _, _ = student_api.create_server(
            host="127.0.0.1", port=0, otlp_endpoint=self.collector.url
        )
        self.shipping_server, _, _ = shipping_service.create_server(
            host="127.0.0.1", port=0, otlp_endpoint=self.collector.url
        )
        self.student_url = f"http://127.0.0.1:{self.student_server.server_address[1]}"
        self.shipping_url = f"http://127.0.0.1:{self.shipping_server.server_address[1]}"
        threading.Thread(target=self.student_server.serve_forever, daemon=True).start()
        threading.Thread(target=self.shipping_server.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.student_server.shutdown()
        self.student_server.server_close()
        self.shipping_server.shutdown()
        self.shipping_server.server_close()
        self.collector.close()

    def test_distributed_enrollment_preserves_trace_and_metric_continuity(self) -> None:
        from tempfile import TemporaryDirectory

        def serve(**kwargs):
            server, _, _ = student_api.create_server(port=0, otlp_endpoint=self.collector.url, **kwargs)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return server.server_address[1]

        database = self.enterContext(TemporaryDirectory())
        course = serve(service="course-service", database=f"{database}/course.db")
        grade = serve(service="grade-service")
        student = serve(course_port=course, grade_port=grade)
        urls = [f"http://127.0.0.1:{port}" for port in (student, course, grade)]

        def flush():
            for url in urls:
                code, body = _http_get(url + "/_demo/flush")
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(body)["export_errors"], 0)

        self.assertEqual(_http_get(urls[0] + "/")[0], 200)
        payload = {"code": "INT305", "action": "enroll"}
        request = Request(
            urls[0] + "/v1/student/enroll",
            data=json.dumps(payload).encode(),
            headers={"traceparent": f"00-{'a'*32}-{'b'*16}-01", "Content-Type": "application/json"},
        )
        with urlopen(request, timeout=3) as response:
            self.assertEqual(json.load(response)["course"]["seats_used"], 39)
        flush()
        self.assertEqual(len(self.collector.traces), 2)
        spans = [span for trace in self.collector.traces
                 for span in trace["resourceSpans"][0]["scopeSpans"][0]["spans"]]
        self.assertEqual(len(spans), 4)
        by_parent = {s["parentSpanId"]: s for s in spans}
        parent = "b" * 16
        for name, kind in (("POST /v1/student/enroll", 2), ("POST /v1/courses/enroll", 3),
                           ("POST /v1/courses/enroll", 2), ("UPDATE courses", 3)):
            span = by_parent[parent]
            self.assertEqual((span["traceId"], span["kind"], span["name"]), ("a" * 32, kind, name))
            parent = span["spanId"]
        self.assertEqual(_attrs_to_dict(span["attributes"])["db.system.name"], "sqlite")

        self.assertEqual(_http_post_json(urls[1] + "/_demo/telemetry-control", {"drop_traces": True})[0], 200)
        status, result = _http_post_json(urls[0] + "/v1/student/enroll", payload)
        self.assertEqual((status, result["course"]["seats_used"]), (200, 39))
        flush()
        self.assertEqual((len(self.collector.traces), len(self.collector.metrics)), (3, 4))
        self.assertEqual(json.loads(_http_get(urls[1] + "/_demo/flush")[1])["traces_dropped"], 1)
        _http_post_json(urls[1] + "/_demo/fault", {"enabled": True})
        self.assertEqual(_http_post_json(urls[0] + "/v1/student/enroll", payload)[0], 503)
        self.assertEqual(_http_get(urls[0] + "/v1/student/grades")[0], 200)
        flush()

    def test_tuition_tracks_course_enrollment_and_outages(self) -> None:
        from tempfile import TemporaryDirectory

        def serve(**kwargs):
            server, _, _ = student_api.create_server(port=0, **kwargs)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return server.server_port

        directory = self.enterContext(TemporaryDirectory())
        course = serve(service="course-service", database=f"{directory}/course.db")
        tuition = serve(service="tuition-service", course_port=course)
        url = f"http://127.0.0.1:{tuition}/v1/tuition/estimate"
        origin = f"http://127.0.0.1:{course}"
        for action, credits in [(None, 5), ("enroll", 8), ("drop", 5)]:
            if action:
                result = _http_post_json(origin + "/v1/courses/enroll", {"code": "INT312", "action": action})
                self.assertEqual(result[0], 200)
            with urlopen(url, timeout=3) as response:
                body = response.read()
                self.assertEqual(int(response.headers["Content-Length"]), len(body))
                self.assertEqual(json.loads(body), {"service": "tuition-service", "credits": credits,
                                                    "amount_vnd": credits * 450_000})
        _http_post_json(origin + "/_demo/fault", {"enabled": True})
        self.assertEqual(_http_get(url)[0], 503)

    def test_balanced_academic_traffic(self) -> None:
        summary = traffic.run_traffic(target="academic", count=9, student_url=self.student_url)
        self.assertEqual(summary["statuses"], {"200": 9})
        self.assertEqual(summary["routes"], {
            "student-api GET /v1/student/grades": 3,
            "student-api GET /v1/student/courses": 3,
            "student-api POST /v1/student/enroll": 3,
        })
        self.assertEqual(_http_get(self.student_url + "/_demo/flush")[0], 200)

    def test_student_portal_html_and_apis(self) -> None:
        code, html = _http_get(f"{self.student_url}/")
        self.assertEqual(code, 200)
        self.assertIn('lang="vi"', html)
        self.assertIn("Xem điểm", html)
        self.assertIn("Đăng ký học phần", html)
        self.assertIn("prefers-reduced-motion", html)
        self.assertNotIn("https://fonts.googleapis.com", html)

        code, body = _http_get(f"{self.student_url}/v1/student/grades")
        self.assertEqual(code, 200)
        grades = json.loads(body)
        self.assertEqual(grades["service"], "student-api")
        self.assertGreater(len(grades["items"]), 0)
        self.assertIn("gpa_10", grades["summary"])

        code, body = _http_get(f"{self.student_url}/v1/student/courses")
        self.assertEqual(code, 200)
        courses = json.loads(body)
        self.assertTrue(any(c["code"] == "INT305" and not c["enrolled"] for c in courses["items"]))

        code, enrolled = _http_post_json(
            f"{self.student_url}/v1/student/enroll",
            {"code": "INT305", "action": "enroll"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(enrolled["course"]["enrolled"])

        code, dropped = _http_post_json(
            f"{self.student_url}/v1/student/enroll",
            {"code": "INT305", "action": "drop"},
        )
        self.assertEqual(code, 200)
        self.assertFalse(dropped["course"]["enrolled"])

        code, err = _http_post_json(
            f"{self.student_url}/v1/student/enroll",
            {"code": "INT999", "action": "enroll"},
        )
        self.assertEqual(code, 404)
        self.assertEqual(err["error"], "not_found")

    def test_shipping_quote_and_validation(self) -> None:
        code, body = _http_get(
            f"{self.shipping_url}/v1/shipping/quote?from=HoChiMinh&to=Hanoi&weight_kg=2.0&tier=express"
        )
        self.assertEqual(code, 200)
        quote = json.loads(body)
        self.assertEqual(quote["service"], "shipping-service")
        self.assertEqual(quote["currency"], "VND")
        self.assertGreater(quote["fee_vnd"], 0)
        self.assertTrue(quote["computed_at"].endswith("Z"))

        code, body = _http_get(
            f"{self.shipping_url}/v1/shipping/quote?from=HoChiMinh&to=Hanoi&weight_kg=0&tier=standard"
        )
        self.assertEqual(code, 400)
        self.assertEqual(json.loads(body)["error"], "invalid_request")

    def test_controlled_local_503_fault_and_recovery(self) -> None:
        code, cfg = _http_post_json(
            f"{self.shipping_url}/_demo/fault",
            {"enabled": True, "error_rate": 1.0, "route": "/v1/shipping/quote"},
        )
        self.assertEqual(code, 200)
        self.assertTrue(cfg["enabled"])

        code, body = _http_get(f"{self.shipping_url}/v1/shipping/quote")
        self.assertEqual(code, 503)
        self.assertEqual(json.loads(body)["error"], "service_unavailable")

        _http_post_json(f"{self.shipping_url}/_demo/fault", {"enabled": False})
        code, _ = _http_get(f"{self.shipping_url}/v1/shipping/quote")
        self.assertEqual(code, 200)

        _http_post_json(
            f"{self.student_url}/_demo/fault",
            {"enabled": True, "error_rate": 1.0, "route": "/v1/student/grades"},
        )
        code, _ = _http_get(f"{self.student_url}/v1/student/grades")
        self.assertEqual(code, 503)

    def test_otel_http_export_fields(self) -> None:
        _http_get(f"{self.student_url}/v1/student/grades")
        _http_get(f"{self.shipping_url}/v1/shipping/quote?from=DaNang&to=Hanoi&weight_kg=1.0")
        _http_get(f"{self.shipping_url}/v1/shipping/quote?from=DaNang&to=Hanoi&weight_kg=2.0")
        # Unmatched 404 must not pollute telemetry/discovery.
        code_404, _ = _http_get(f"{self.shipping_url}/unknown/path")
        self.assertEqual(code_404, 404)
        # Controlled 503 must emit sentinelops_http_errors counter.
        _http_post_json(
            f"{self.shipping_url}/_demo/fault",
            {"enabled": True, "error_rate": 1.0, "route": "/v1/shipping/quote"},
        )
        code_503, _ = _http_get(f"{self.shipping_url}/v1/shipping/quote?from=DaNang&to=Hanoi&weight_kg=1.0")
        self.assertEqual(code_503, 503)
        self.collector.wait_for(traces=4, metrics=4)

        self.assertEqual(len(self.collector.traces), 4)
        self.assertEqual(len(self.collector.metrics), 4)

        seen_services = set()
        for trace in self.collector.traces:
            rs = trace["resourceSpans"][0]
            r_attrs = _attrs_to_dict(rs["resource"]["attributes"])
            span = rs["scopeSpans"][0]["spans"][0]
            s_attrs = _attrs_to_dict(span["attributes"])
            seen_services.add(r_attrs["service.name"])
            self.assertIn("http.request.method", s_attrs)
            self.assertIn("http.route", s_attrs)
            self.assertIn("http.response.status_code", s_attrs)
            self.assertEqual(s_attrs["service"], r_attrs["service.name"])
            self.assertGreaterEqual(int(span["endTimeUnixNano"]), int(span["startTimeUnixNano"]))

        self.assertEqual(seen_services, {"student-api", "shipping-service"})

        expected_bounds = [
            0, 5, 10, 25, 50, 75, 100, 250, 500, 750, 1000,
            1250, 1500, 2000, 2500, 4000, 5000, 7500, 10000,
        ]
        shipping_200_counts: list[int] = []
        shipping_503_errors: list[int] = []

        for payload in self.collector.metrics:
            rm = payload["resourceMetrics"][0]
            r_service = _attrs_to_dict(rm["resource"]["attributes"])["service.name"]
            by_name = {m["name"]: m for m in rm["scopeMetrics"][0]["metrics"]}

            self.assertIn("sentinelops_http_requests", by_name)
            self.assertIn("sentinelops_http_request_duration_ms", by_name)

            req_metric = by_name["sentinelops_http_requests"]
            self.assertEqual(req_metric["unit"], "{request}")
            self.assertEqual(req_metric["sum"]["aggregationTemporality"], 2)  # CUMULATIVE
            self.assertTrue(req_metric["sum"]["isMonotonic"])
            req_dp = req_metric["sum"]["dataPoints"][0]
            req_attrs = _attrs_to_dict(req_dp["attributes"])
            self.assertEqual(set(req_attrs), {"service", "method", "route", "status_code"})
            self.assertEqual(req_attrs["service"], r_service)
            self.assertIsInstance(req_attrs["status_code"], int)
            self.assertTrue(req_attrs["route"].startswith("/"))
            req_val = int(req_dp["asInt"])

            dur_metric = by_name["sentinelops_http_request_duration_ms"]
            self.assertEqual(dur_metric["unit"], "ms")
            self.assertEqual(dur_metric["histogram"]["aggregationTemporality"], 2)  # CUMULATIVE
            dur_dp = dur_metric["histogram"]["dataPoints"][0]
            dur_attrs = _attrs_to_dict(dur_dp["attributes"])
            self.assertEqual(dur_attrs, req_attrs)
            self.assertEqual(dur_dp["explicitBounds"], expected_bounds)
            bucket_counts = [int(c) for c in dur_dp["bucketCounts"]]
            self.assertEqual(len(bucket_counts), len(expected_bounds) + 1)
            self.assertEqual(sum(bucket_counts), req_val)
            self.assertEqual(int(dur_dp["count"]), req_val)
            self.assertGreaterEqual(dur_dp["sum"], 0.0)

            if req_attrs["status_code"] >= 500:
                self.assertIn("sentinelops_http_errors", by_name)
                err_metric = by_name["sentinelops_http_errors"]
                self.assertEqual(err_metric["unit"], "{error}")
                self.assertEqual(err_metric["sum"]["aggregationTemporality"], 2)
                self.assertTrue(err_metric["sum"]["isMonotonic"])
                err_dp = err_metric["sum"]["dataPoints"][0]
                self.assertEqual(_attrs_to_dict(err_dp["attributes"]), req_attrs)
                shipping_503_errors.append(int(err_dp["asInt"]))
            else:
                self.assertNotIn("sentinelops_http_errors", by_name)

            if r_service == "shipping-service" and req_attrs["status_code"] == 200:
                shipping_200_counts.append(req_val)

        # Cumulative counter must grow 1 -> 2 across the two shipping 200 requests.
        self.assertEqual(sorted(shipping_200_counts), [1, 2])
        self.assertEqual(shipping_503_errors, [1])

    def test_provider_convention_constants(self) -> None:
        from scripts.admin_demo import otel

        self.assertEqual(otel.REQUEST_METRIC, "sentinelops_http_requests")
        self.assertEqual(otel.DURATION_METRIC, "sentinelops_http_request_duration_ms")
        self.assertEqual(otel.ERROR_METRIC, "sentinelops_http_errors")
        self.assertEqual(otel.AGGREGATION_TEMPORALITY_CUMULATIVE, 2)
        self.assertEqual(
            otel.DURATION_HISTOGRAM_BOUNDARIES_MS,
            (
                0, 5, 10, 25, 50, 75, 100, 250, 500, 750, 1000,
                1250, 1500, 2000, 2500, 4000, 5000, 7500, 10000,
            ),
        )
        # Verify bucket placement boundary semantics (<= bound).
        self.assertEqual(otel._bucket_index(0), 0)
        self.assertEqual(otel._bucket_index(5), 1)
        self.assertEqual(otel._bucket_index(5.1), 2)
        self.assertEqual(otel._bucket_index(10000), 18)
        self.assertEqual(otel._bucket_index(10001), 19)

    def test_reproducible_traffic_plan_and_run(self) -> None:
        plan_a = traffic.build_plan(
            target="both",
            count=12,
            seed=99,
            student_url=self.student_url,
            shipping_url=self.shipping_url,
        )
        plan_b = traffic.build_plan(
            target="both",
            count=12,
            seed=99,
            student_url=self.student_url,
            shipping_url=self.shipping_url,
        )
        self.assertEqual(plan_a, plan_b)

        summary = traffic.run_traffic(
            target="both",
            count=12,
            seed=99,
            student_url=self.student_url,
            shipping_url=self.shipping_url,
        )
        self.assertEqual(summary["total"], 12)
        self.assertEqual(summary["statuses"], {"200": 12})
        self.assertGreaterEqual(summary["p95_ms"], 0.0)

    def test_timeout_commits_after_504_and_retry_is_idempotent(self) -> None:
        from tempfile import TemporaryDirectory

        servers = []
        try:
            with TemporaryDirectory() as tmp:
                def serve(**kwargs):
                    srv, _, _ = student_api.create_server(port=0, **kwargs)
                    servers.append(srv)
                    threading.Thread(target=srv.serve_forever, daemon=True).start()
                    return srv.server_address[1]

                course_port = serve(service="course-service", database=f"{tmp}/courses.db")
                grade_port = serve(service="grade-service")
                student_port = serve(course_port=course_port, grade_port=grade_port)
                tuition_port = serve(service="tuition-service", course_port=course_port)
                course_url = f"http://127.0.0.1:{course_port}"
                student_url = f"http://127.0.0.1:{student_port}"
                tuition_url = f"http://127.0.0.1:{tuition_port}"

                _http_post_json(course_url + "/_demo/fault", {
                    "enabled": True, "route": "/v1/courses/enroll", "error_rate": 0.0, "delay_ms": 3500
                })
                req = Request(
                    student_url + "/v1/student/enroll",
                    data=json.dumps({"code": "INT312", "action": "enroll"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(req, timeout=6.0)
                self.assertEqual(ctx.exception.code, 504)
                ctx.exception.read()
                _http_post_json(course_url + "/_demo/fault", {"enabled": False})

                deadline = 2.5
                step = 0.25
                tuition = {}
                while deadline > 0:
                    _, body = _http_get(tuition_url + "/v1/tuition/estimate")
                    tuition = json.loads(body)
                    if tuition["credits"] == 8:
                        break
                    threading.Event().wait(step)
                    deadline -= step
                self.assertEqual(tuition, {"service": "tuition-service", "credits": 8, "amount_vnd": 3_600_000})

                status, retried = _http_post_json(student_url + "/v1/student/enroll", {"code": "INT312", "action": "enroll"})
                self.assertEqual(status, 200)
                self.assertEqual(retried["course"]["seats_used"], 30)
                self.assertEqual(retried["enrolled_credits"], 8)
        finally:
            for srv in reversed(servers):
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()


def test_education_traffic_source_counts_and_expiry(monkeypatch):
    from scripts.admin_demo import otel

    emitter = otel.OTelHttpEmitter("course-service", otlp_endpoint="http://offline.invalid")
    packets = {}
    monkeypatch.setattr(emitter, "_post_json", lambda url, payload: not packets.update({url.split("/")[-1]: payload}))
    now = [100]
    monkeypatch.setattr(otel, "time", type("Clock", (), {"monotonic": lambda: now[0]}))

    def record(source, status):
        emitter.record(method="GET", route="/v1/courses", status=status, start_ns=10, end_ns=20,
                       trace=otel.RequestTrace(source=source))
        return {m["name"]: m for m in packets["metrics"]["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]}

    def counts(metrics, kind):
        points = metrics["sentinelops_education_" + kind + "_60s"]["gauge"]["dataPoints"]
        return {_attrs_to_dict(p["attributes"])["traffic_source"]: int(p["asInt"]) for p in points}

    for _ in range(120):
        metrics = record("synthetic", 200)
    assert int(metrics[otel.REQUEST_METRIC]["sum"]["dataPoints"][0]["asInt"]) == 120
    metrics = record("portal", 503)
    assert counts(metrics, "requests") == {"portal": 1, "synthetic": 120, "unknown": 0}
    assert counts(metrics, "errors") == {"portal": 1, "synthetic": 0, "unknown": 0}
    assert int(metrics[otel.ERROR_METRIC]["sum"]["dataPoints"][0]["asInt"]) == 1
    now[0] += 60
    metrics = record("unknown", 200)
    assert counts(metrics, "requests") == {"portal": 0, "synthetic": 0, "unknown": 1}
    assert int(metrics[otel.REQUEST_METRIC]["sum"]["dataPoints"][0]["asInt"]) == 121


def test_portal_overrides_incoming_source_and_propagates_it_to_grades():
    from contextlib import ExitStack
    from scripts.admin_demo.otel import FaultController, OTelHttpEmitter

    with ExitStack() as stack:
        def serve(server):
            stack.callback(server.server_close)
            stack.callback(server.shutdown)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return server.server_port

        collector = _FakeOtlpCollector()
        stack.callback(collector.close)
        grade = serve(student_api.create_server(port=0, service="grade-service", otlp_endpoint=collector.url)[0])
        emitter = OTelHttpEmitter("student-api", otlp_endpoint=collector.url)
        for key, expected in [("fixture", "portal"), (None, "synthetic")]:
            handler = student_api.make_handler(student_api.StudentStore(), emitter, FaultController(),
                                               {"grade-service": grade}, portal_key=key)
            port = serve(ThreadingHTTPServer(("127.0.0.1", 0), handler))
            request = Request(f"http://127.0.0.1:{port}/v1/student/grades",
                              headers={"Authorization": "Bearer fixture", "X-SentinelOps-Demo": "1"})
            with urlopen(request, timeout=5) as response:
                assert response.status == 200
            total = 2 if key else 4
            collector.wait_for(traces=total, metrics=total)
            assert len(collector.traces) == total
            for trace in collector.traces[-2:]:
                for span in trace["resourceSpans"][0]["scopeSpans"][0]["spans"]:
                    assert _attrs_to_dict(span["attributes"])["traffic_source"] == expected
