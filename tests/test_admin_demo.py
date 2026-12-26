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
        self.collector.wait_for(traces=2, metrics=2)

        self.assertEqual(len(self.collector.traces), 2)
        self.assertEqual(len(self.collector.metrics), 2)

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
            self.assertGreaterEqual(int(span["endTimeUnixNano"]), int(span["startTimeUnixNano"]))

        self.assertEqual(seen_services, {"student-api", "shipping-service"})

        metric = self.collector.metrics[0]["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]
        self.assertEqual(metric["name"], "http.server.request.duration")
        dp = metric["histogram"]["dataPoints"][0]
        self.assertGreaterEqual(dp["sum"], 0.0)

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


if __name__ == "__main__":
    unittest.main()
