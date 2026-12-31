# Commerce Demo Storefront (Phím & Gear)

Standalone loopback Vietnamese retail demo storefront (`127.0.0.1` only) for exercising real `inventory-service` reads and `checkout-service` orders without exposing credentials or live user data.

## Launch Command

Forward or start `checkout-service` and `inventory-service` on loopback first, then run from repo root:

```bash
python3 -m scripts.commerce_demo.storefront \
  --port 8200 \
  --checkout-port 8201 \
  --inventory-port 8203
```

Open `http://127.0.0.1:8200/`.

Optional flags:
- `--port` (default `8200`, must be distinct from upstream ports)
- `--checkout-port` (default `8201`)
- `--inventory-port` (default `8203`)
- `--timeout` (default `5.0` seconds)

## Scope

- Serves static Vietnamese UI (`/`, `/static/styles.css`, `/static/app.js`) with bundled WebP images and zero external assets.
- `GET /api/status`: read-only readiness probe of `inventory-service/ready` and `checkout-service/ready`.
- `GET /api/catalog`: reads live stock for the controlled SKU catalog (`sku-001`, `sku-002`, `sku-003` from `infra/local/init.sql`). Missing SKUs (`404`) render as `Chưa mở bán` (`not_seeded`); unreachable inventory renders as `unavailable`.
- `POST /api/checkout`: server-side price lookup only (rejects client-supplied `amount`/`currency`), calls `POST /v1/checkout`, returns real `checkout_id`, `payment_id`, `correlation_id`, and computed totals. Never fabricates orders on error or timeout.

## Dependencies

- Storefront server: Python 3.11+ standard library only (`http.server`, `urllib`, `json`, `threading`). No third-party packages, no AWS SDK, no external network calls.
- Upstream services: running `inventory-service` (`GET /ready`, `GET /v1/inventory/{sku}`) and `checkout-service` (`GET /ready`, `POST /v1/checkout`) reachable on `127.0.0.1`.
- Optional database seed: `infra/local/init.sql` (`sku-001`, `sku-002`, `sku-003`).

## Limitations

- **No real money / no PII**: synthetic demo orders only.
- **Display vs. API currency**: UI displays fixed VND catalog prices alongside USD amounts sent to `checkout-service` (`currency="USD"`, matching `CheckoutRequest` default). Fixed demo conversion rates (~24,800 VND/USD) are hardcoded in `CATALOG`; no live FX lookup exists.
- **No stock decrement**: `services/checkout/app.py` checks `inventory.quantity` via `GET` but does not reserve or decrement stock in Postgres.
- **Per-SKU checkout**: `checkout-service` accepts one SKU per `POST /v1/checkout`, so multi-item carts submit sequentially per line item (not atomic across SKUs).
- **In-memory idempotency**: `client_request_id` replay/in-flight guard lives only in process memory (TTL 300s, max 256 entries).
- **No auth on upstream commerce services**: keep `inventory-service`, `payment-service`, and `checkout-service` off public networks.

## Localhost & Safety

- Binds strictly to `127.0.0.1`; rejects mismatched `Host` headers (`421`).
- `POST /api/checkout` requires exact `Origin: http://127.0.0.1:<port>` (`403`), `Content-Type: application/json` (`415`), and body <= 8 KB (`413`).
- Hardcoded `http://127.0.0.1:<port>` upstream URLs with `ProxyHandler({})` and redirects disabled (no arbitrary destinations / SSRF).
- Strict CSP (`default-src 'self'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`.
- Never exposes `payment-service`, `/internal/faults`, `/docs`, `/metrics`, or any `SENTINELOPS_*` credentials.

## Verification

```bash
PYTHONPATH=src:. python3 -m unittest -v tests/test_storefront.py
```
