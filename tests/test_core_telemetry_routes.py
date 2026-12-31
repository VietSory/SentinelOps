"""HTTP tests for discovery/verify respecting registry.allow_core."""
from __future__ import annotations

from fastapi.testclient import TestClient

from sentinelops.admin.migration import prepare_pair
from sentinelops.admin.registry import AdminServiceRegistry
from sentinelops.api import create_app
from sentinelops.api_settings import Settings
from sentinelops.telemetry.core import BUSINESS_ROUTES

ADMIN, OPERATOR = "a" * 40, "o" * 40
AUTH = {"Authorization": "Bearer " + ADMIN}
PAYMENT_METHOD, PAYMENT_ROUTE = BUSINESS_ROUTES["payment-service"]


class _FakeProvider:
    def __init__(self, items):
        self._items = items

    async def discover(self):
        return self._items

    async def verify(self, name, method, route):
        return {"status": "ready", "last_seen": "2026-12-30T12:00:00Z", "requests": 42}


def _make_client(tmp_path, *, allow_core: bool, items):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    registry = AdminServiceRegistry(target, endpoints_enabled=True, allow_core=allow_core)
    settings = Settings(
        admin_enabled=True,
        admin_endpoints_enabled=True,
        admin_token=ADMIN,
        operator_token=OPERATOR,
        admin_database_path=str(target),
    )
    return TestClient(create_app(settings, admin_registry=registry, admin_provider=_FakeProvider(items)))


def test_discovery_and_verify_allow_exact_core_when_enabled(tmp_path):
    items = [
        {
            "name": "payment-service",
            "method": PAYMENT_METHOD,
            "route": PAYMENT_ROUTE,
            "last_seen": "2026-12-30T12:00:00Z",
        },
        {
            "name": "student-api",
            "method": "GET",
            "route": "/v1/courses",
            "last_seen": "2026-12-30T12:00:00Z",
        },
    ]
    with _make_client(tmp_path, allow_core=True, items=items) as api:
        disc = api.get("/v1/admin/discovery", headers=AUTH)
        assert disc.status_code == 200
        assert len(disc.json()["items"]) == 2

        ok = api.post(
            "/v1/admin/verify",
            headers=AUTH,
            json={"name": "payment-service", "method": PAYMENT_METHOD, "route": PAYMENT_ROUTE},
        )
        assert ok.status_code == 200
        assert ok.json()["status"] == "ready"

        mismatch = api.post(
            "/v1/admin/verify",
            headers=AUTH,
            json={"name": "payment-service", "method": "GET", "route": "/v1/other"},
        )
        assert mismatch.status_code == 422


def test_discovery_and_verify_reject_core_when_disabled(tmp_path):
    items = [
        {
            "name": "payment-service",
            "method": PAYMENT_METHOD,
            "route": PAYMENT_ROUTE,
            "last_seen": "2026-12-30T12:00:00Z",
        },
    ]
    with _make_client(tmp_path, allow_core=False, items=items) as api:
        disc = api.get("/v1/admin/discovery", headers=AUTH)
        assert disc.status_code == 503
        assert disc.json()["code"] == "invalid_telemetry_response"

        bad = api.post(
            "/v1/admin/verify",
            headers=AUTH,
            json={"name": "payment-service", "method": PAYMENT_METHOD, "route": PAYMENT_ROUTE},
        )
        assert bad.status_code == 422
