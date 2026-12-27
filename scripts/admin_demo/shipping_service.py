"""Standalone shipping-service demo API (GET /v1/shipping/quote)."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from scripts.admin_demo.otel import (
    FaultController,
    OTelHttpEmitter,
    now_ns,
    read_json_body,
    utc_now_iso,
)

SERVICE_NAME = "shipping-service"

_ZONE_BASE_FEE_VND = {
    "Hanoi": 22000,
    "DaNang": 26000,
    "HoChiMinh": 24000,
    "CanTho": 28000,
    "HaiPhong": 23000,
}

_TIER_MULTIPLIER = {
    "standard": (1.0, 3, "VNP-Standard"),
    "express": (1.65, 1, "VNP-Express"),
}


def compute_quote(origin: str, destination: str, weight_kg: float, tier: str) -> dict[str, Any]:
    if weight_kg <= 0 or weight_kg > 100:
        raise ValueError("weight_kg must be in (0, 100]")
    if tier not in _TIER_MULTIPLIER:
        raise ValueError("tier must be 'standard' or 'express'")

    mult, base_days, carrier = _TIER_MULTIPLIER[tier]
    base = _ZONE_BASE_FEE_VND.get(origin, 25000)
    inter_city_surcharge = 0 if origin == destination else 12000
    weight_fee = round(weight_kg * 5500)
    fee_vnd = int(round((base + inter_city_surcharge + weight_fee) * mult, -3))
    eta_days = max(1, base_days if origin != destination else base_days - 1)
    quote_id = f"QT-{abs(hash((origin, destination, round(weight_kg, 2), tier))) % 1_000_000:06d}"

    return {
        "quote_id": quote_id,
        "service": SERVICE_NAME,
        "origin": origin,
        "destination": destination,
        "weight_kg": round(weight_kg, 2),
        "tier": tier,
        "carrier": carrier,
        "fee_vnd": fee_vnd,
        "currency": "VND",
        "eta_days": eta_days,
        "computed_at": utc_now_iso(),
    }


def make_handler(emitter: OTelHttpEmitter, faults: FaultController) -> type[BaseHTTPRequestHandler]:
    class ShippingHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            start = now_ns()
            parsed = urlparse(self.path)
            route = parsed.path
            status = 200
            record_telemetry = True

            try:
                if route == "/v1/shipping/quote":
                    fault_code, delay_ms = faults.maybe_inject(route)
                    if delay_ms:
                        time.sleep(delay_ms / 1000.0)
                    if fault_code is not None:
                        status = fault_code
                        self._send_json(
                            status,
                            {
                                "error": "service_unavailable",
                                "message": "Controlled local 503 fault injected",
                                "service": SERVICE_NAME,
                                "at": utc_now_iso(),
                            },
                        )
                    else:
                        qs = parse_qs(parsed.query)
                        origin = qs.get("from", ["HoChiMinh"])[0]
                        destination = qs.get("to", ["Hanoi"])[0]
                        tier = qs.get("tier", ["standard"])[0].lower()
                        try:
                            weight_kg = float(qs.get("weight_kg", ["1.5"])[0])
                            quote = compute_quote(origin, destination, weight_kg, tier)
                        except ValueError as exc:
                            status = 400
                            self._send_json(status, {"error": "invalid_request", "message": str(exc)})
                        else:
                            self._send_json(status, quote)
                elif route == "/_demo/fault":
                    record_telemetry = False
                    self._send_json(200, faults.snapshot())
                elif route == "/_demo/telemetry":
                    record_telemetry = False
                    qs = parse_qs(parsed.query)
                    limit = int(qs.get("limit", ["50"])[0])
                    self._send_json(200, emitter.recent(limit=limit))
                else:
                    record_telemetry = False
                    status = 404
                    self._send_json(status, {"error": "not_found", "route": route})
            finally:
                if record_telemetry:
                    emitter.record(
                        method="GET",
                        route=route,
                        status=status,
                        start_ns=start,
                        end_ns=now_ns(),
                    )

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/_demo/fault":
                try:
                    payload = read_json_body(self.headers, self.rfile)
                    updated = faults.update(payload)
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(400, {"error": "invalid_fault_config", "message": str(exc)})
                    return
                self._send_json(200, updated)
                return
            self._send_json(404, {"error": "not_found", "route": parsed.path})

    return ShippingHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8102,
    otlp_endpoint: str | None = None,
) -> tuple[ThreadingHTTPServer, OTelHttpEmitter, FaultController]:
    emitter = OTelHttpEmitter(SERVICE_NAME, otlp_endpoint=otlp_endpoint)
    faults = FaultController()
    server = ThreadingHTTPServer((host, port), make_handler(emitter, faults))
    return server, emitter, faults


def main() -> None:
    parser = argparse.ArgumentParser(description="Run standalone shipping-service demo API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8102)
    parser.add_argument(
        "--otlp-endpoint",
        default=os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"),
        help="Optional OTLP/HTTP base URL, e.g. http://127.0.0.1:4318",
    )
    args = parser.parse_args()
    server, _, _ = create_server(host=args.host, port=args.port, otlp_endpoint=args.otlp_endpoint)
    print(f"{SERVICE_NAME} listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
