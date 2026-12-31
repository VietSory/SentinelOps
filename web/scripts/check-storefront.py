"""Minimal Playwright integration check for scripts.commerce_demo.storefront.

Exercises multi-item partial failure handling and retry client_request_id reuse
after a network failure using loopback mock inventory and checkout servers.
No external network calls and no .webp asset presence assertions.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
import threading

from playwright.sync_api import expect, sync_playwright

from scripts.commerce_demo.storefront import create_server


def _start_mocks():
    inv_data = {
        "sku-001": {"sku": "sku-001", "name": "Mechanical Keyboard", "quantity": 10},
        "sku-002": {"sku": "sku-002", "name": "Wireless Mouse", "quantity": 10},
        "sku-003": {"sku": "sku-003", "name": "USB-C Dock", "quantity": 10},
    }
    chk_rules: dict[str, tuple[int, dict]] = {}
    chk_calls: list[dict] = []

    class MockInventory(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_GET(self):
            if self.path == "/ready":
                self._json(200, {"status": "ready"})
                return
            sku = self.path.split("/v1/inventory/", 1)[-1]
            if self.server.inventory_down:
                self._json(503, {"detail": "unavailable"})
            elif sku in inv_data:
                self._json(200, inv_data[sku])
            else:
                self._json(404, {"detail": "sku not found"})

        def _json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    class MockCheckout(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_GET(self):
            self._json(200 if self.path == "/ready" else 404, {"status": "ready"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            chk_calls.append(body)
            sku = body["sku"]
            if sku in chk_rules:
                code, resp = chk_rules[sku]
                self._json(code, resp)
                return
            self._json(
                200,
                {
                    "checkout_id": f"CHK-{sku.upper()}",
                    "payment_id": f"PAY-{sku.upper()}",
                    "sku": sku,
                    "quantity": body["quantity"],
                    "status": "completed",
                    "correlation_id": self.headers.get("x-correlation-id", "cid"),
                },
            )

        def _json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    inv_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockInventory)
    inv_srv.inventory_down = False
    chk_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockCheckout)
    for srv in (inv_srv, chk_srv):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    return inv_srv, chk_srv, chk_rules, chk_calls


def check_partial_failure(page, chk_rules: dict) -> None:
    """When item 1 succeeds and item 2 fails, modal closes or shows only item 2."""
    chk_rules["sku-002"] = (409, {"detail": "insufficient inventory"})

    cards = page.locator(".product-card")
    cards.nth(0).locator(".btn-add").click()
    cards.nth(1).locator(".btn-add").click()
    assert page.locator("#cart-count").inner_text() == "2"

    page.locator("#cart-toggle").click()
    page.locator("#open-confirm-btn").click()
    assert page.locator("#confirm-modal").is_visible()
    page.locator("#confirm-submit-btn").click()
    page.locator("#orders .receipt-card").first.wait_for(state="visible", timeout=5000)
    page.wait_for_timeout(400)

    assert page.locator("#cart-count").inner_text() == "1"
    receipts = page.locator("#orders .receipt-card")
    assert receipts.count() == 2
    assert page.locator("#orders .receipt-error").count() == 1

    if page.locator("#confirm-modal").is_visible():
        confirm_text = page.locator("#confirm-items").inner_text()
        assert "Bàn phím cơ Frost 60" not in confirm_text, (
            f"confirm modal still shows already-completed item: {confirm_text!r}"
        )
        assert "Chuột không dây Air" in confirm_text, (
            f"confirm modal missing remaining failed item: {confirm_text!r}"
        )
        page.locator("#confirm-cancel-btn").click()

    page.locator("#clear-receipts-btn").click()
    chk_rules.clear()


def check_retry_reuses_client_request_id(page, base_url: str) -> None:
    """After a network abort on /api/checkout, retry must reuse client_request_id."""
    seen_ids: list[str] = []
    aborted_once = {"done": False}

    def handle_checkout(route):
        if route.request.method.upper() != "POST":
            route.continue_()
            return
        body = json.loads(route.request.post_data or "{}")
        req_id = body.get("client_request_id")
        seen_ids.append(req_id)
        if not aborted_once["done"]:
            aborted_once["done"] = True
            route.abort("failed")
            return
        route.continue_()

    page.route(f"{base_url}/api/checkout", handle_checkout)
    try:
        # Add sku-002 fresh for this isolated test
        cards = page.locator(".product-card")
        cards.nth(1).locator(".btn-add").click()
        assert page.locator("#cart-count").inner_text() == "1"
        page.locator("#cart-toggle").click()
        page.locator("#open-confirm-btn").click()
        page.locator("#confirm-submit-btn").click()
        page.locator("#confirm-error").wait_for(state="visible", timeout=5000)

        # Retry the same failed line
        page.locator("#confirm-submit-btn").click()
        page.locator("#orders .receipt-card:not(.receipt-error)").first.wait_for(
            state="visible", timeout=5000
        )
        page.wait_for_timeout(300)

        assert len(seen_ids) == 2, f"expected 2 checkout attempts, got {seen_ids!r}"
        assert seen_ids[0] and seen_ids[0] == seen_ids[1], (
            f"retry did not reuse client_request_id: {seen_ids!r}"
        )
        assert page.locator("#cart-count").inner_text() == "0"
    finally:
        page.unroute(f"{base_url}/api/checkout", handle_checkout)


def check_inventory_recovery(page, inventory, rules, calls) -> None:
    """A failed order and inventory outage must not erase the cart or resend payment."""
    page.locator(".product-card .btn-add").first.click()
    page.locator("#cart-toggle").click()
    page.locator("#open-confirm-btn").click()
    submit = page.locator("#confirm-submit-btn")
    original_total = page.locator("#confirm-vnd").inner_text()
    page.clock.install()
    prior_count = len(calls)
    posts = []
    page.on("request", lambda request: posts.append(request.method) if request.method == "POST" else None)
    inventory.inventory_down = True
    rules["sku-001"] = (503, {"detail": "unavailable"})
    try:
        submit.click()
        expect(submit).to_have_text("Cập nhật tồn kho")
        expect(page.locator("#confirm-error")).to_contain_text("kiểm tra giao dịch")
        expect(page.locator("#confirm-error")).to_contain_text("Giỏ hàng vẫn được giữ")
        expect(page.locator("#cart-count")).to_have_text("1")
        expect(page.locator("#confirm-vnd")).to_have_text(original_total)
        assert len(calls) == prior_count + 1
    finally:
        inventory.inventory_down = False
        rules.clear()
    submit.click()
    expect(submit).to_have_text("Chờ xác nhận")
    expect(submit).to_be_disabled()
    expect(page.locator("#confirm-vnd")).to_have_text(original_total)
    expect(page.locator("#confirm-error")).not_to_contain_text("tồn kho")
    page.locator("#confirm-cancel-btn").click()
    page.locator("#cart-toggle").click()
    page.locator("#cart-items .qty-btn").last.click()
    page.locator("#open-confirm-btn").click()
    expect(page.locator("#cart-count")).to_have_text("2")
    expect(submit).to_be_disabled()
    assert len(calls) == prior_count + 1
    page.clock.fast_forward(301000)
    expect(submit).to_be_enabled()
    expect(page.locator("#confirm-error")).to_contain_text("kiểm tra giao dịch")
    assert posts == ["POST"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def main() -> int:
    inv_srv, chk_srv, chk_rules, chk_calls = _start_mocks()
    sf_srv = create_server(
        port=0,
        checkout_port=chk_srv.server_address[1],
        inventory_port=inv_srv.server_address[1],
        timeout=2.0,
    )
    threading.Thread(target=sf_srv.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{sf_srv.server_address[1]}"

    failures: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            for name, fn in (
                ("partial_failure", lambda pg: check_partial_failure(pg, chk_rules)),
                ("inventory_recovery", lambda pg: check_inventory_recovery(pg, inv_srv, chk_rules, chk_calls)),
                ("retry_idempotency", lambda pg: check_retry_reuses_client_request_id(pg, base_url)),
            ):
                ctx = browser.new_context(locale="vi-VN", viewport={"width": 1280, "height": 800})
                page = ctx.new_page()
                # Loopback-only guard; ignore missing .webp asset 404s.
                page.route(
                    "**/*",
                    lambda r: r.continue_()
                    if r.request.url.startswith(base_url + "/")
                    else r.abort(),
                )
                try:
                    page.goto(base_url + "/", wait_until="networkidle", timeout=15000)
                    page.locator(".product-card").first.wait_for(state="visible", timeout=5000)
                    fn(page)
                    print(f"PASS {name}")
                except AssertionError as exc:
                    failures.append(f"FAIL {name}: {exc}")
                    print(f"FAIL {name}: {exc}")
                finally:
                    chk_rules.clear()
                    ctx.close()

            browser.close()
    finally:
        for srv in (sf_srv, chk_srv, inv_srv):
            srv.shutdown()
            srv.server_close()

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
