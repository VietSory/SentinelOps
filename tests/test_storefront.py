from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from scripts.commerce_demo.storefront import CATALOG, create_server


def _start_mock(handler_cls: type[BaseHTTPRequestHandler]) -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _request(
    port: int,
    method: str,
    path: str,
    *,
    body: dict | str | None = None,
    headers: dict[str, str] | None = None,
    origin: str | None = None,
    content_type: str | None = "application/json",
    host: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req_headers: dict[str, str] = {}
    if host is not None:
        req_headers["Host"] = host
    if origin is not None:
        req_headers["Origin"] = origin
    data = None
    if body is not None:
        if isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = json.dumps(body).encode("utf-8")
        if content_type is not None:
            req_headers["Content-Type"] = content_type
    if headers:
        req_headers.update(headers)
    req = Request(f"http://127.0.0.1:{port}{path}", data=data, headers=req_headers, method=method)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read()


class StorefrontTest(unittest.TestCase):
    def setUp(self) -> None:
        self.inventory_state = {
            "ready": True,
            "items": {
                "sku-001": {"sku": "sku-001", "name": "Mechanical Keyboard", "quantity": 12},
                "sku-002": {"sku": "sku-002", "name": "Wireless Mouse", "quantity": 0},
                # sku-003 intentionally missing (404 not_seeded)
            },
            "status_override": None,
        }
        self.checkout_state = {
            "ready": True,
            "calls": [],
            "delay": 0.0,
            "response": None,
            "status": 200,
        }
        self.slow_event = threading.Event()
        inv_state = self.inventory_state
        chk_state = self.checkout_state
        slow_event = self.slow_event

        class MockInventory(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                if self.path == "/ready":
                    code = 200 if inv_state["ready"] else 503
                    self._json(code, {"status": "ready" if code == 200 else "unavailable"})
                    return
                if self.path.startswith("/v1/inventory/"):
                    if inv_state["status_override"] is not None:
                        self._json(inv_state["status_override"], {"detail": "forced error"})
                        return
                    sku = self.path.split("/v1/inventory/", 1)[1]
                    item = inv_state["items"].get(sku)
                    if item is None:
                        self._json(404, {"detail": "sku not found"})
                    else:
                        self._json(200, item)
                    return
                self._json(404, {"detail": "not found"})

            def _json(self, code, payload):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        class MockCheckout(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                if self.path == "/ready":
                    code = 200 if chk_state["ready"] else 503
                    self._json(code, {"status": "ready" if code == 200 else "unavailable"})
                    return
                self._json(404, {"detail": "not found"})

            def do_POST(self):
                if self.path != "/v1/checkout":
                    self._json(404, {"detail": "not found"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                chk_state["calls"].append(
                    {"payload": payload, "correlation_id": self.headers.get("x-correlation-id")}
                )
                if chk_state["delay"] > 0:
                    slow_event.set()
                    time.sleep(chk_state["delay"])
                if chk_state["response"] is not None:
                    self._json(chk_state["status"], chk_state["response"])
                    return
                self._json(
                    chk_state["status"],
                    {
                        "checkout_id": "CHK-REAL001122",
                        "payment_id": "PAY-REAL334455",
                        "sku": payload["sku"],
                        "quantity": payload["quantity"],
                        "status": "completed",
                        "correlation_id": self.headers.get("x-correlation-id") or "cid",
                    },
                )

            def _json(self, code, payload):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.inv_srv, self.inv_port = _start_mock(MockInventory)
        self.chk_srv, self.chk_port = _start_mock(MockCheckout)
        self.srv = create_server(
            port=0,
            checkout_port=self.chk_port,
            inventory_port=self.inv_port,
            timeout=1.5,
        )
        self.port = self.srv.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.srv_thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.srv_thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.inv_srv.shutdown()
        self.inv_srv.server_close()
        self.chk_srv.shutdown()
        self.chk_srv.server_close()

    def test_static_pages_and_security_headers(self) -> None:
        for path, mime in (
            ("/", "text/html"),
            ("/static/styles.css", "text/css"),
            ("/static/desk.webp", "image/webp"),
            ("/static/app.js", "application/javascript"),
            *((f"/static/{sku}.webp", "image/webp") for sku in CATALOG),
        ):
            status, headers, raw = _request(self.port, "GET", path)
            self.assertEqual(status, 200)
            self.assertIn(mime, headers.get("Content-Type", ""))
            self.assertEqual(headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
            self.assertIn("default-src 'self'", headers.get("Content-Security-Policy", ""))
            self.assertTrue(len(raw) > 50)
        _, _, html = _request(self.port, "GET", "/")
        self.assertIn('id="product-grid"', html.decode())
        self.assertNotRegex(html.decode().lower(), r"demo|localhost|cục bộ|dịch vụ nội bộ")
        self.assertIn('/static/desk.webp', html.decode())
        _, _, js = _request(self.port, "GET", "/static/app.js")
        for sku in CATALOG:
            self.assertIn(f'/static/{sku}.webp', js.decode())

    def test_host_origin_json_and_method_guards(self) -> None:
        status, _, _ = _request(self.port, "GET", "/api/status", host="evil.example:8200")
        self.assertEqual(status, 421)

        status, _, _ = _request(self.port, "POST", "/api/checkout", body={"sku": "sku-001", "quantity": 1})
        self.assertEqual(status, 403)

        status, _, _ = _request(
            self.port,
            "POST",
            "/api/checkout",
            body={"sku": "sku-001", "quantity": 1},
            origin="http://evil.example",
        )
        self.assertEqual(status, 403)

        status, _, _ = _request(
            self.port,
            "POST",
            "/api/checkout",
            body='{"sku":"sku-001","quantity":1}',
            origin=self.origin,
            content_type="text/plain",
        )
        self.assertEqual(status, 415)

        status, _, _ = _request(self.port, "PUT", "/api/checkout")
        self.assertEqual(status, 405)

        status, _, _ = _request(self.port, "GET", "/static/../storefront.py")
        self.assertEqual(status, 404)

    def test_status_endpoint_ready_and_degraded(self) -> None:
        status, _, raw = _request(self.port, "GET", "/api/status")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["status"], "ready")
        self.assertTrue(data["demo_only"])
        self.assertFalse(data["real_money"])

        self.checkout_state["ready"] = False
        status, _, raw = _request(self.port, "GET", "/api/status")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["status"], "degraded")
        self.assertFalse(data["services"]["checkout-service"]["ready"])

    def test_catalog_reads_live_inventory_and_handles_missing_sku(self) -> None:
        status, _, raw = _request(self.port, "GET", "/api/catalog")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertFalse(data["inventory_degraded"])
        by_sku = {item["sku"]: item for item in data["items"]}
        self.assertEqual(by_sku["sku-001"]["stock"], 12)
        self.assertTrue(by_sku["sku-001"]["available"])
        self.assertEqual(by_sku["sku-001"]["stock_status"], "in_stock")
        self.assertEqual(by_sku["sku-002"]["stock"], 0)
        self.assertFalse(by_sku["sku-002"]["available"])
        self.assertEqual(by_sku["sku-002"]["stock_status"], "out_of_stock")
        self.assertFalse(by_sku["sku-003"]["available"])
        self.assertEqual(by_sku["sku-003"]["stock_status"], "not_seeded")

        self.inventory_state["status_override"] = 503
        status, _, raw = _request(self.port, "GET", "/api/catalog")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertTrue(data["inventory_degraded"])
        self.assertTrue(all(not x["available"] for x in data["items"]))
        self.assertTrue(all(x["stock"] is None for x in data["items"]))

    def test_checkout_server_price_lookup_and_validation(self) -> None:
        # Reject client-supplied amount
        status, _, raw = _request(
            self.port,
            "POST",
            "/api/checkout",
            body={"sku": "sku-001", "quantity": 1, "amount": 0.01},
            origin=self.origin,
        )
        self.assertEqual(status, 422)
        self.assertEqual(json.loads(raw)["code"], "unexpected_fields")

        # Reject unknown SKU
        status, _, _ = _request(
            self.port,
            "POST",
            "/api/checkout",
            body={"sku": "sku-999", "quantity": 1},
            origin=self.origin,
        )
        self.assertEqual(status, 404)

        # Reject invalid quantities
        for bad_qty in (0, -2, 101, True, "2"):
            status, _, _ = _request(
                self.port,
                "POST",
                "/api/checkout",
                body={"sku": "sku-001", "quantity": bad_qty},
                origin=self.origin,
            )
            self.assertEqual(status, 422)

        # Valid checkout computes server-side price
        status, _, raw = _request(
            self.port,
            "POST",
            "/api/checkout",
            body={"sku": "sku-001", "quantity": 3, "client_request_id": "req-test-123456"},
            origin=self.origin,
        )
        self.assertEqual(status, 200)
        receipt = json.loads(raw)
        self.assertEqual(receipt["checkout_id"], "CHK-REAL001122")
        self.assertEqual(receipt["payment_id"], "PAY-REAL334455")
        self.assertEqual(receipt["total_vnd"], CATALOG["sku-001"]["price_vnd"] * 3)
        self.assertEqual(receipt["total_usd"], round(CATALOG["sku-001"]["price_usd"] * 3, 2))
        self.assertFalse(receipt["replayed"])
        self.assertEqual(len(self.checkout_state["calls"]), 1)
        sent = self.checkout_state["calls"][0]["payload"]
        self.assertEqual(sent, {"sku": "sku-001", "quantity": 3, "amount": 156.0, "currency": "USD"})

        # Replay with same client_request_id does not call checkout-service again
        status, _, raw = _request(
            self.port,
            "POST",
            "/api/checkout",
            body={"sku": "sku-001", "quantity": 3, "client_request_id": "req-test-123456"},
            origin=self.origin,
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["replayed"])
        self.assertEqual(len(self.checkout_state["calls"]), 1)

    def test_checkout_double_submit_inflight_and_upstream_errors(self) -> None:
        self.checkout_state["delay"] = 0.5
        results: list[int] = []

        def first_call():
            st, _, _ = _request(
                self.port,
                "POST",
                "/api/checkout",
                body={"sku": "sku-001", "quantity": 1, "client_request_id": "req-inflight-001"},
                origin=self.origin,
            )
            results.append(st)

        t = threading.Thread(target=first_call)
        t.start()
        self.assertTrue(self.slow_event.wait(timeout=2.0))
        st_dup, _, raw_dup = _request(
            self.port,
            "POST",
            "/api/checkout",
            body={"sku": "sku-001", "quantity": 1, "client_request_id": "req-inflight-001"},
            origin=self.origin,
        )
        self.assertEqual(st_dup, 409)
        self.assertEqual(json.loads(raw_dup)["code"], "duplicate_in_flight")
        t.join(timeout=3.0)
        self.assertEqual(results, [200])

        # Timeout does not fabricate an order
        self.checkout_state["delay"] = 2.0
        st_to, _, raw_to = _request(
            self.port,
            "POST",
            "/api/checkout",
            body={"sku": "sku-001", "quantity": 1, "client_request_id": "req-timeout-001"},
            origin=self.origin,
        )
        self.assertEqual(st_to, 504)
        self.assertEqual(json.loads(raw_to)["code"], "upstream_timeout")
        self.assertEqual(json.loads(raw_to)["order_hold_seconds"], 300)

        sent = len(self.checkout_state["calls"])
        retry, _, data = _request(
            self.port, "POST", "/api/checkout", origin=self.origin,
            body={"sku": "sku-001", "quantity": 1, "client_request_id": "req-timeout-001"},
        )
        self.assertEqual(retry, 504)
        self.assertTrue(json.loads(data)["replayed"])
        self.assertEqual(len(self.checkout_state["calls"]), sent)

        # Malformed upstream 200 without order IDs fails closed
        self.checkout_state["delay"] = 0.0
        self.checkout_state["status"] = 200
        self.checkout_state["response"] = {"status": "completed"}
        st_bad, _, raw_bad = _request(
            self.port,
            "POST",
            "/api/checkout",
            body={"sku": "sku-001", "quantity": 1, "client_request_id": "req-badresp-001"},
            origin=self.origin,
        )
        self.assertEqual(st_bad, 502)
        self.assertEqual(json.loads(raw_bad)["code"], "invalid_upstream_order")

        # Upstream 409 insufficient inventory propagates cleanly
        self.checkout_state["status"] = 409
        self.checkout_state["response"] = {"detail": "insufficient inventory"}
        st_cf, _, _ = _request(
            self.port,
            "POST",
            "/api/checkout",
            body={"sku": "sku-001", "quantity": 1, "client_request_id": "req-conflict-001"},
            origin=self.origin,
        )
        self.assertEqual(st_cf, 409)


if __name__ == "__main__":
    unittest.main()
