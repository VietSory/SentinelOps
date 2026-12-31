"""Loopback-only Vietnamese ecommerce demo storefront BFF (stdlib only).

Serves a static retail UI and proxies read-only inventory lookups and real
checkout requests to local `inventory-service` and `checkout-service` ports
on `127.0.0.1` with strict Host, Origin, JSON, catalog price lookup, and
double-submit guards.
"""

from __future__ import annotations

import argparse
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import socket
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/static/desk.webp": ("desk.webp", "image/webp"),
    "/static/app.js": ("app.js", "application/javascript; charset=utf-8"),
    **{f"/static/{sku}.webp": (f"{sku}.webp", "image/webp") for sku in ("sku-001", "sku-002", "sku-003")},
}

MAX_REQUEST_BYTES = 8192
MAX_RESPONSE_BYTES = 65536
DEFAULT_TIMEOUT_SECONDS = 5.0
READY_TIMEOUT_SECONDS = 2.0
IDEMPOTENCY_TTL_SECONDS = 300.0
IDEMPOTENCY_MAX_ENTRIES = 256
CLIENT_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")

# Controlled catalog derived from infra/local/init.sql seeded SKUs.
# Prices are looked up strictly server-side; client-submitted amounts are rejected.
CATALOG: dict[str, dict[str, Any]] = {
    "sku-001": {
        "sku": "sku-001",
        "name": "Bàn phím cơ Frost 60",
        "english_name": "Mechanical Keyboard",
        "category": "Bàn phím",
        "badge": "Cơ học",
        "description": "Phím bấm cơ học đầm tay, khung nhôm gọn gàng cho bàn làm việc hiện đại.",
        "price_vnd": 1_290_000,
        "price_usd": 52.00,
        "art": "keyboard",
    },
    "sku-002": {
        "sku": "sku-002",
        "name": "Chuột không dây Air",
        "english_name": "Wireless Mouse",
        "category": "Chuột",
        "badge": "Gọn nhẹ",
        "description": "Cảm biến quang học chính xác, thiết kế công thái học êm tay cả ngày dài.",
        "price_vnd": 590_000,
        "price_usd": 24.00,
        "art": "mouse",
    },
    "sku-003": {
        "sku": "sku-003",
        "name": "Hub USB-C Graphite",
        "english_name": "USB-C Dock",
        "category": "Phụ kiện",
        "badge": "Đa cổng",
        "description": "Mở rộng HDMI, USB 3.0 và sạc nhanh PD qua một sợi cáp duy nhất.",
        "price_vnd": 1_490_000,
        "price_usd": 60.00,
        "art": "dock",
    },
}

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; "
        "img-src 'self' data:; "
        "style-src 'self'; "
        "script-src 'self'; "
        "connect-src 'self'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    ),
}


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = build_opener(ProxyHandler({}), _NoRedirectHandler())


class UpstreamError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _validate_port(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise ValueError(f"{name} must be an integer between 1 and 65535")
    return value


def _loopback_url(port: int, path: str) -> str:
    if not path.startswith("/") or ".." in path or "\\" in path:
        raise ValueError("invalid upstream path")
    return f"http://127.0.0.1:{port}{path}"


def _http_json(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[int, dict[str, Any]]:
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=req_headers, method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            status = resp.status
    except HTTPError as exc:
        raw = exc.read(MAX_RESPONSE_BYTES + 1)
        status = exc.code
    except (TimeoutError, socket.timeout) as exc:
        raise UpstreamError(
            HTTPStatus.GATEWAY_TIMEOUT,
            "upstream_timeout",
            "Phản hồi chậm hơn dự kiến. Vui lòng kiểm tra lại đơn hàng.",
        ) from exc
    except URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise UpstreamError(
                HTTPStatus.GATEWAY_TIMEOUT,
                "upstream_timeout",
                "Phản hồi chậm hơn dự kiến. Vui lòng kiểm tra lại đơn hàng.",
            ) from exc
        raise UpstreamError(
            HTTPStatus.BAD_GATEWAY,
            "upstream_unavailable",
            "Mất kết nối. Vui lòng thử lại sau.",
        ) from exc
    except OSError as exc:
        raise UpstreamError(
            HTTPStatus.BAD_GATEWAY,
            "upstream_unavailable",
            "Mất kết nối. Vui lòng thử lại sau.",
        ) from exc

    if len(raw) > MAX_RESPONSE_BYTES:
        raise UpstreamError(
            HTTPStatus.BAD_GATEWAY,
            "upstream_response_too_large",
            "Chưa thể tải thông tin. Vui lòng thử lại sau.",
        )
    if not raw:
        return status, {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpstreamError(
            HTTPStatus.BAD_GATEWAY,
            "invalid_upstream_json",
            "Chưa thể xác nhận thông tin. Vui lòng thử lại sau.",
        ) from exc
    if not isinstance(parsed, dict):
        raise UpstreamError(
            HTTPStatus.BAD_GATEWAY,
            "invalid_upstream_json",
            "Chưa thể xác nhận thông tin. Vui lòng thử lại sau.",
        )
    return status, parsed


class IdempotencyGuard:
    """Thread-safe guard preventing duplicate in-flight or retried submissions."""

    def __init__(self, ttl: float = IDEMPOTENCY_TTL_SECONDS, max_entries: int = IDEMPOTENCY_MAX_ENTRIES):
        self._lock = threading.Lock()
        self._ttl = ttl
        self._max_entries = max_entries
        self._inflight: set[str] = set()
        self._completed: OrderedDict[str, tuple[float, int, dict[str, Any]]] = OrderedDict()

    def _prune(self, now: float) -> None:
        expired = [k for k, (ts, _, _) in self._completed.items() if now - ts >= self._ttl]
        for key in expired:
            del self._completed[key]
        while len(self._completed) > self._max_entries:
            self._completed.popitem(last=False)

    def acquire(self, key: str) -> tuple[str, tuple[int, dict[str, Any]] | None]:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            if key in self._inflight:
                return "inflight", None
            if key in self._completed:
                _, status, body = self._completed[key]
                return "replay", (status, body)
            self._inflight.add(key)
            return "acquired", None

    def complete(self, key: str, status: int, body: dict[str, Any]) -> None:
        now = time.monotonic()
        with self._lock:
            self._inflight.discard(key)
            if 200 <= status < 300 or status >= 500:
                self._completed[key] = (now, status, body)
                self._completed.move_to_end(key)
                self._prune(now)

    def release(self, key: str) -> None:
        with self._lock:
            self._inflight.discard(key)


class StorefrontBackend:
    """Encapsulates controlled catalog lookup and loopback upstream calls."""

    def __init__(
        self,
        *,
        checkout_port: int,
        inventory_port: int,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        catalog: dict[str, dict[str, Any]] | None = None,
    ):
        self.checkout_port = _validate_port(checkout_port, "checkout_port")
        self.inventory_port = _validate_port(inventory_port, "inventory_port")
        self.timeout = float(timeout)
        self.catalog = dict(CATALOG if catalog is None else catalog)
        self.guard = IdempotencyGuard()

    def inventory_url(self, sku: str) -> str:
        return _loopback_url(self.inventory_port, f"/v1/inventory/{sku}")

    def checkout_url(self) -> str:
        return _loopback_url(self.checkout_port, "/v1/checkout")

    def check_status(self) -> dict[str, Any]:
        services: dict[str, dict[str, Any]] = {}
        for name, port in (
            ("inventory-service", self.inventory_port),
            ("checkout-service", self.checkout_port),
        ):
            try:
                code, _ = _http_json(
                    "GET",
                    _loopback_url(port, "/ready"),
                    timeout=READY_TIMEOUT_SECONDS,
                )
                services[name] = {
                    "port": port,
                    "ready": code == 200,
                    "http_status": code,
                }
            except UpstreamError as exc:
                services[name] = {
                    "port": port,
                    "ready": False,
                    "error": exc.code,
                }
        all_ready = all(info["ready"] for info in services.values())
        return {
            "service": "commerce-demo-storefront",
            "demo_only": True,
            "real_money": False,
            "status": "ready" if all_ready else "degraded",
            "services": services,
        }

    def get_catalog(self) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        any_error = False
        for sku, meta in self.catalog.items():
            item = dict(meta)
            try:
                code, data = _http_json(
                    "GET",
                    self.inventory_url(sku),
                    timeout=self.timeout,
                )
                if code == 200 and isinstance(data.get("quantity"), int) and not isinstance(data.get("quantity"), bool):
                    qty = max(0, data["quantity"])
                    item.update(
                        {
                            "upstream_name": data.get("name", meta["english_name"]),
                            "stock": qty,
                            "available": qty > 0,
                            "stock_status": "in_stock" if qty > 0 else "out_of_stock",
                        }
                    )
                elif code == 404:
                    item.update(
                        {
                            "upstream_name": None,
                            "stock": 0,
                            "available": False,
                            "stock_status": "not_seeded",
                            "stock_note": "Sản phẩm chưa mở bán.",
                        }
                    )
                else:
                    any_error = True
                    item.update(
                        {
                            "upstream_name": None,
                            "stock": None,
                            "available": False,
                            "stock_status": "unavailable",
                            "stock_note": "Chưa cập nhật được tồn kho.",
                        }
                    )
            except UpstreamError as exc:
                any_error = True
                item.update(
                    {
                        "upstream_name": None,
                        "stock": None,
                        "available": False,
                        "stock_status": "unavailable",
                        "stock_note": exc.message,
                    }
                )
            items.append(item)
        return {
            "demo_only": True,
            "currency_display": "VND",
            "currency_api": "USD",
            "inventory_degraded": any_error,
            "items": items,
        }

    def checkout(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        status, result = self._checkout(body)
        if status >= 500 and body.get("client_request_id"):
            # Payment may have completed. Keep the guard and tell the UI to pause
            # new submissions for this product, even if the quantity changes.
            return status, {
                **result,
                "order_hold_seconds": IDEMPOTENCY_TTL_SECONDS,
                "message": "Chưa xác nhận được đơn hàng. Vui lòng kiểm tra giao dịch trước khi đặt lại.",
            }
        return status, result

    def _checkout(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        allowed_keys = {"sku", "quantity", "client_request_id"}
        extra_keys = set(body.keys()) - allowed_keys
        if extra_keys:
            return HTTPStatus.UNPROCESSABLE_ENTITY, {
                "code": "unexpected_fields",
                "message": "Yêu cầu chứa trường không hợp lệ. Giá do máy chủ quyết định.",
            }

        sku = body.get("sku")
        if not isinstance(sku, str) or sku not in self.catalog:
            return HTTPStatus.NOT_FOUND, {
                "code": "sku_not_found",
                "message": "Sản phẩm không có trong danh mục.",
            }

        quantity = body.get("quantity")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 100:
            return HTTPStatus.UNPROCESSABLE_ENTITY, {
                "code": "invalid_quantity",
                "message": "Số lượng phải là số nguyên từ 1 đến 100.",
            }

        req_id = body.get("client_request_id")
        if req_id is not None:
            if not isinstance(req_id, str) or not CLIENT_REQUEST_ID_RE.fullmatch(req_id):
                return HTTPStatus.UNPROCESSABLE_ENTITY, {
                    "code": "invalid_request_id",
                    "message": "Mã chống gửi lặp không hợp lệ.",
                }
            state, cached = self.guard.acquire(req_id)
            if state == "inflight":
                return HTTPStatus.CONFLICT, {
                    "code": "duplicate_in_flight",
                    "message": "Yêu cầu đặt hàng đang được xử lý. Vui lòng không bấm lại.",
                }
            if state == "replay" and cached is not None:
                status, cached_body = cached
                if status == 200 and (cached_body["sku"], cached_body["quantity"]) != (sku, quantity):
                    return HTTPStatus.CONFLICT, {
                        "code": "request_mismatch", "message": "Mã yêu cầu đã dùng cho đơn hàng khác.",
                    }
                return status, {**cached_body, "replayed": True}

        meta = self.catalog[sku]
        total_vnd = int(meta["price_vnd"]) * quantity
        total_usd = round(float(meta["price_usd"]) * quantity, 2)
        correlation_id = f"demo-{uuid4().hex}"

        try:
            code, upstream = _http_json(
                "POST",
                self.checkout_url(),
                payload={
                    "sku": sku,
                    "quantity": quantity,
                    "amount": total_usd,
                    "currency": "USD",
                },
                headers={"x-correlation-id": correlation_id},
                timeout=self.timeout,
            )
        except UpstreamError as exc:
            body = {"code": exc.code, "message": exc.message}
            if req_id is not None:
                self.guard.complete(req_id, exc.status, body)
            return exc.status, body

        if code == 200:
            checkout_id = upstream.get("checkout_id")
            payment_id = upstream.get("payment_id")
            status_val = upstream.get("status")
            if (
                not isinstance(checkout_id, str)
                or not checkout_id
                or not isinstance(payment_id, str)
                or not payment_id
                or status_val != "completed"
            ):
                body = {"code": "invalid_upstream_order", "message": "Chưa xác nhận được mã đơn hàng."}
                if req_id is not None:
                    self.guard.complete(req_id, HTTPStatus.BAD_GATEWAY, body)
                return HTTPStatus.BAD_GATEWAY, body
            receipt = {
                "checkout_id": checkout_id,
                "payment_id": payment_id,
                "correlation_id": upstream.get("correlation_id", correlation_id),
                "status": status_val,
                "sku": sku,
                "name": meta["name"],
                "quantity": quantity,
                "unit_price_vnd": meta["price_vnd"],
                "total_vnd": total_vnd,
                "unit_price_usd": meta["price_usd"],
                "total_usd": total_usd,
                "currency": "USD",
                "demo_only": True,
                "replayed": False,
            }
            if req_id is not None:
                self.guard.complete(req_id, HTTPStatus.OK, receipt)
            return HTTPStatus.OK, receipt

        # A gateway failure can happen after payment. Keep the uncertain result
        # for the same request ID so a retry cannot submit a second charge.
        if req_id is not None:
            if code >= 500:
                self.guard.complete(req_id, code, {
                    "code": "order_unconfirmed", "message": "Chưa xác nhận được đơn hàng.",
                })
            else:
                self.guard.release(req_id)

        detail = upstream.get("detail")
        if code == 404:
            return HTTPStatus.NOT_FOUND, {
                "code": "sku_not_found",
                "message": "Không tìm thấy sản phẩm.",
            }
        if code == 409:
            msg = "Không đủ tồn kho cho số lượng bạn chọn."
            if isinstance(detail, str) and "insufficient inventory" not in detail.lower():
                msg = "Chưa thể xác nhận đơn hàng."
            return HTTPStatus.CONFLICT, {"code": "checkout_conflict", "message": msg}
        if code == 504:
            return HTTPStatus.GATEWAY_TIMEOUT, {
                "code": "upstream_timeout",
                "message": "Chưa nhận được xác nhận đơn hàng.",
            }
        return HTTPStatus.BAD_GATEWAY, {
            "code": "upstream_error",
            "message": "Chưa thể xử lý đơn hàng. Vui lòng kiểm tra lại sau.",
        }


def make_handler(backend: StorefrontBackend, bound_port: int) -> type[BaseHTTPRequestHandler]:
    expected_host = f"127.0.0.1:{bound_port}".encode("ascii")
    expected_origin = f"http://127.0.0.1:{bound_port}"

    class StorefrontHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: object) -> None:
            # Keep server output minimal and free of request payloads.
            return

        def _send_bytes(self, status: int, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            for key, value in SECURITY_HEADERS.items():
                self.send_header(key, value)
            self.end_headers()
            if data:
                self.wfile.write(data)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._send_bytes(status, "application/json; charset=utf-8", data)

        def _valid_host(self) -> bool:
            hosts = self.headers.get_all("Host") or []
            if len(hosts) != 1:
                return False
            return hosts[0].strip().lower().encode("ascii", errors="ignore") == expected_host

        def _read_json_body(self) -> tuple[dict[str, Any] | None, tuple[int, dict[str, Any]] | None]:
            origins = self.headers.get_all("Origin") or []
            if len(origins) != 1 or origins[0].strip() != expected_origin:
                return None, (
                    HTTPStatus.FORBIDDEN,
                    {"code": "invalid_origin", "message": "Origin không hợp lệ."},
                )
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                return None, (
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    {"code": "json_required", "message": "Yêu cầu phải dùng Content-Type: application/json."},
                )
            length_header = self.headers.get("Content-Length")
            if length_header is None:
                return None, (
                    HTTPStatus.LENGTH_REQUIRED,
                    {"code": "length_required", "message": "Thiếu Content-Length."},
                )
            try:
                length = int(length_header)
            except ValueError:
                return None, (
                    HTTPStatus.BAD_REQUEST,
                    {"code": "invalid_length", "message": "Content-Length không hợp lệ."},
                )
            if length < 0 or length > MAX_REQUEST_BYTES:
                return None, (
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {"code": "payload_too_large", "message": "Dữ liệu gửi lên quá lớn."},
                )
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return None, (
                    HTTPStatus.BAD_REQUEST,
                    {"code": "invalid_json", "message": "JSON không hợp lệ."},
                )
            if not isinstance(parsed, dict):
                return None, (
                    HTTPStatus.BAD_REQUEST,
                    {"code": "invalid_json", "message": "JSON phải là đối tượng."},
                )
            return parsed, None

        def do_GET(self) -> None:
            if not self._valid_host():
                self._send_json(
                    HTTPStatus.MISDIRECTED_REQUEST,
                    {"code": "wrong_origin", "message": "Host header không được phép."},
                )
                return
            path = self.path.split("?", 1)[0]
            if path in STATIC_FILES:
                filename, content_type = STATIC_FILES[path]
                file_path = STATIC_DIR / filename
                if not file_path.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"code": "not_found", "message": "Thiếu tệp giao diện."})
                    return
                self._send_bytes(HTTPStatus.OK, content_type, file_path.read_bytes())
                return
            if path == "/api/status":
                self._send_json(HTTPStatus.OK, backend.check_status())
                return
            if path == "/api/catalog":
                self._send_json(HTTPStatus.OK, backend.get_catalog())
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"code": "not_found", "message": "Không tìm thấy đường dẫn."})

        def do_POST(self) -> None:
            if not self._valid_host():
                self._send_json(
                    HTTPStatus.MISDIRECTED_REQUEST,
                    {"code": "wrong_origin", "message": "Host header không được phép."},
                )
                return
            path = self.path.split("?", 1)[0]
            if path != "/api/checkout":
                self._send_json(HTTPStatus.NOT_FOUND, {"code": "not_found", "message": "Không tìm thấy đường dẫn."})
                return
            body, error = self._read_json_body()
            if error is not None:
                status, payload = error
                self._send_json(status, payload)
                return
            assert body is not None
            status, payload = backend.checkout(body)
            self._send_json(status, payload)

        def do_PUT(self) -> None:
            self._method_not_allowed()

        def do_PATCH(self) -> None:
            self._method_not_allowed()

        def do_DELETE(self) -> None:
            self._method_not_allowed()

        def do_OPTIONS(self) -> None:
            self._method_not_allowed()

        def _method_not_allowed(self) -> None:
            if not self._valid_host():
                self._send_json(
                    HTTPStatus.MISDIRECTED_REQUEST,
                    {"code": "wrong_origin", "message": "Host header không được phép."},
                )
                return
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED,
                {"code": "method_not_allowed", "message": "Phương thức HTTP không được hỗ trợ."},
            )

    return StorefrontHandler


def create_server(
    *,
    port: int = 8200,
    checkout_port: int = 8201,
    inventory_port: int = 8203,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> ThreadingHTTPServer:
    _validate_port(checkout_port, "checkout_port")
    _validate_port(inventory_port, "inventory_port")
    if port != 0:
        _validate_port(port, "port")
    if port != 0 and port in (checkout_port, inventory_port):
        raise ValueError("storefront port must be distinct from upstream ports")
    backend = StorefrontBackend(
        checkout_port=checkout_port,
        inventory_port=inventory_port,
        timeout=timeout,
    )
    server = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    actual_port = server.server_address[1]
    server.RequestHandlerClass = make_handler(backend, actual_port)
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Vietnamese ecommerce demo storefront (127.0.0.1 only)")
    parser.add_argument("--port", type=int, default=8200)
    parser.add_argument("--checkout-port", type=int, default=8201)
    parser.add_argument("--inventory-port", type=int, default=8203)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    args = parser.parse_args()
    server = create_server(
        port=args.port,
        checkout_port=args.checkout_port,
        inventory_port=args.inventory_port,
        timeout=args.timeout,
    )
    host, actual_port = server.server_address
    print(f"Storefront demo listening on http://{host}:{actual_port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
