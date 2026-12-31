"""Opt-in core service management and reversible soft delete (archive) for endpoints."""
from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3

from fastapi.testclient import TestClient
import pytest

from sentinelops.admin.migration import prepare_pair, slo_path
from sentinelops.admin.registry import (
    AdminServiceRegistry,
    CORE_DEFAULT_ERROR_RATE_PCT,
    CORE_DEFAULT_P95_MS,
    ServiceConflict,
    ServiceValidationError,
    endpoint_id,
)
from sentinelops.admin.runtime import DynamicSloRuntime
from sentinelops.api import create_app
from sentinelops.api_settings import Settings
from sentinelops.telemetry.core import BUSINESS_ROUTES, timestamp

ADMIN, OPERATOR = "a" * 40, "o" * 40
AUTH = {"Authorization": "Bearer " + ADMIN}
OP_AUTH = {"Authorization": "Bearer " + OPERATOR}
PATH = "/v1/admin/endpoints"
CUSTOM = dict(name="billing-api", method="POST", route="/v1/billing", p95_ms=250, error_rate_pct=2, enabled=True)
BASE = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def _client(target, *, allow_core=False):
    registry = AdminServiceRegistry(target, endpoints_enabled=True, allow_core=allow_core)
    settings = Settings(
        admin_enabled=True,
        admin_endpoints_enabled=True,
        admin_token=ADMIN,
        operator_token=OPERATOR,
        admin_database_path=str(target),
    )
    return TestClient(create_app(settings, admin_registry=registry)), registry


def test_default_registry_rejects_core_including_legacy(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    reg = AdminServiceRegistry(target, endpoints_enabled=True)
    assert reg.list_endpoints()["total"] == 0
    for name, (method, route) in BUSINESS_ROUTES.items():
        payload = dict(name=name, method=method, route=route, p95_ms=500, error_rate_pct=1, enabled=True, revision=0)
        with pytest.raises(ServiceValidationError):
            reg.save_endpoint(payload, actor="admin")
        with pytest.raises(ServiceValidationError):
            reg.put_service(name, payload, actor="admin")


def test_allow_core_seeds_idempotently_and_protects_core(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    api, reg = _client(target, allow_core=True)
    with api:
        page = api.get(PATH, headers=AUTH).json()
        assert page["total"] == len(BUSINESS_ROUTES)
        by_name = {item["name"]: item for item in page["items"]}
        for name, (method, route) in BUSINESS_ROUTES.items():
            item = by_name[name]
            assert (item["method"], item["route"]) == (method, route)
            assert item["p95_ms"] == CORE_DEFAULT_P95_MS
            assert item["error_rate_pct"] == CORE_DEFAULT_ERROR_RATE_PCT
            assert item["enabled"] is True
            assert item["revision"] == 1
            assert "archived" not in item

        # Non-matching identity for a core service name is rejected.
        bad = dict(name="payment-service", method="GET", route="/v1/other", p95_ms=500, error_rate_pct=1, enabled=True)
        assert api.post(PATH, headers=AUTH, json=bad).status_code == 422

        # Legacy PUT rejects core even when allow_core=True.
        with pytest.raises(ServiceValidationError):
            reg.put_service(
                "payment-service",
                dict(
                    name="payment-service",
                    method=BUSINESS_ROUTES["payment-service"][0],
                    route=BUSINESS_ROUTES["payment-service"][1],
                    p95_ms=400,
                    error_rate_pct=1,
                    enabled=True,
                    revision=1,
                ),
                actor="admin",
            )

        payment = by_name["payment-service"]
        key = payment["endpoint_id"]
        url = f"{PATH}/{key}"

        # Protect core from DELETE, disable, and identity change.
        assert api.delete(url, headers={**AUTH, "If-Match": '"1"'}).status_code == 422
        disable_body = {
            "endpoint_id": key,
            "name": payment["name"],
            "method": payment["method"],
            "route": payment["route"],
            "p95_ms": 500,
            "error_rate_pct": 2,
            "enabled": False,
        }
        assert api.put(url, headers={**AUTH, "If-Match": '"1"'}, json=disable_body).status_code == 422
        assert api.put(url, headers={**AUTH, "If-Match": '"1"'}, json={**disable_body, "enabled": True, "route": "/other"}).status_code == 422

        # Allow p95/error_rate_pct edit and keep history.
        edit_body = {**disable_body, "enabled": True, "p95_ms": 420.0, "error_rate_pct": 2.5}
        resp = api.put(url, headers={**AUTH, "If-Match": '"1"'}, json=edit_body)
        assert resp.status_code == 200 and resp.headers["etag"] == '"2"'
        updated = resp.json()
        assert updated["p95_ms"] == 420.0 and updated["error_rate_pct"] == 2.5 and updated["revision"] == 2
        history = api.get(f"{url}/history", headers=AUTH).json()
        assert [row["revision"] for row in history["items"]] == [2, 1]

        # Non-core endpoint can be added alongside core.
        assert api.post(PATH, headers=AUTH, json=CUSTOM).status_code == 201

    # Re-opening with allow_core=True is idempotent and preserves revision 2 edit.
    reopened = AdminServiceRegistry(target, endpoints_enabled=True, allow_core=True)
    items = {item["name"]: item for item in reopened.list_endpoints()["items"]}
    assert items["payment-service"]["revision"] == 2
    assert items["payment-service"]["p95_ms"] == 420.0
    assert reopened.list_endpoints()["total"] == len(BUSINESS_ROUTES) + 1


def test_soft_delete_archive_list_filter_runtime_and_restore(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    api, reg = _client(target, allow_core=False)
    with api:
        created = api.post(PATH, headers=AUTH, json=CUSTOM).json()
        key = created["endpoint_id"]
        url = f"{PATH}/{key}"

        # Auth and precondition guards.
        assert api.delete(url, headers={"If-Match": '"1"'}).status_code == 401
        assert api.delete(url, headers={**OP_AUTH, "If-Match": '"1"'}).status_code == 403
        assert api.delete(url, headers=AUTH).status_code == 428
        assert api.delete(url, headers={**AUTH, "If-Match": '"0"'}).status_code == 412
        assert api.delete(url, headers={**AUTH, "If-Match": '"9"'}).status_code == 412
        assert api.delete(f"{PATH}/ep-{'0' * 32}", headers={**AUTH, "If-Match": '"1"'}).status_code == 404

        # Soft delete returns 200 with archived:true, enabled:false, bumped revision.
        deleted = api.delete(url, headers={**AUTH, "If-Match": '"1"'})
        assert deleted.status_code == 200 and deleted.headers["etag"] == '"2"'
        body = deleted.json()
        assert body == {**CUSTOM, "endpoint_id": key, "enabled": False, "archived": True, "revision": 2}

        # Double DELETE is rejected with 412.
        assert api.delete(url, headers={**AUTH, "If-Match": '"2"'}).status_code == 412

        # Normal list hides archived; ?archived=true returns archived only.
        assert api.get(PATH, headers=AUTH).json() == {"items": [], "total": 0}
        archived_page = api.get(PATH + "?archived=true", headers=AUTH).json()
        assert archived_page == {"items": [body], "total": 1}

        # Audit history preserves both revisions.
        hist = api.get(f"{url}/history", headers=AUTH).json()["items"]
        assert [row["revision"] for row in hist] == [2, 1]
        assert hist[0]["config"]["archived"] is True and hist[0]["config"]["enabled"] is False
        assert "archived" not in hist[1]["config"]

        # Runtime evaluator skips archived endpoint.
        polled = []

        class Provider:
            async def buckets(self, name, method, route):
                polled.append((name, method, route))
                return [{"end_at": timestamp(BASE), "requests": 60, "errors": 0, "p95_ms": 50}]

        async def run_eval():
            async with DynamicSloRuntime(
                db_path=slo_path(target),
                registry=reg,
                provider=Provider(),
                poll_interval_seconds=None,
                clock=lambda: BASE + timedelta(minutes=1),
            ) as runtime:
                return await runtime.run_once()

        asyncio.run(run_eval())
        assert polled == []

        # PUT with matching key and revision restores the endpoint.
        restore = api.put(url, headers={**AUTH, "If-Match": '"2"'}, json={**CUSTOM, "endpoint_id": key})
        assert restore.status_code == 200 and restore.headers["etag"] == '"3"'
        assert restore.json() == {**CUSTOM, "endpoint_id": key, "revision": 3}
        assert api.get(PATH, headers=AUTH).json()["total"] == 1
        assert api.get(PATH + "?archived=true", headers=AUTH).json() == {"items": [], "total": 0}


def test_archive_upgrades_legacy_v2_table_without_archived_column(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    # Simulate an older v2 admin_endpoints table lacking the archived column.
    with closing(sqlite3.connect(target)) as conn:
        conn.execute("ALTER TABLE admin_endpoints DROP COLUMN archived")
        conn.commit()
    reg = AdminServiceRegistry(target, endpoints_enabled=True)
    created = reg.save_endpoint(dict(CUSTOM, revision=0), actor="author")
    key = created["endpoint_id"]
    assert reg.list_endpoints()["total"] == 1
    assert reg.list_endpoints(archived=True)["total"] == 0
    archived = reg.archive_endpoint(key, 1, actor="author")
    assert archived["archived"] is True and archived["enabled"] is False and archived["revision"] == 2
    assert reg.list_endpoints()["total"] == 0
    assert reg.list_endpoints(archived=True)["total"] == 1
    with pytest.raises(ServiceConflict):
        reg.archive_endpoint(key, 2, actor="author")
