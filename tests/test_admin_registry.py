from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import threading

import pytest

from sentinelops.admin.registry import (
    AdminServiceRegistry,
    RegistryIntegrityError,
    ServiceConflict,
    ServiceNotFound,
    ServiceValidationError,
)
from sentinelops.telemetry.core import BUSINESS_ROUTES


def service_payload(**overrides):
    data = {
        "name": "orders-service",
        "method": "POST",
        "route": "/v1/orders",
        "p95_ms": 400,
        "error_rate_pct": 1.5,
        "enabled": True,
        "revision": 0,
    }
    data.update(overrides)
    return data


def test_create_update_restart_and_restore_preserve_atomic_history(tmp_path):
    db_path = tmp_path / "admin" / "services.db"
    reg1 = AdminServiceRegistry(db_path)
    assert reg1.list_services() == []

    created = reg1.put_service("orders-service", service_payload(), actor="admin-1", at="2026-12-26T10:00:00Z")
    assert created == {
        "name": "orders-service",
        "method": "POST",
        "route": "/v1/orders",
        "p95_ms": 400.0,
        "error_rate_pct": 1.5,
        "enabled": True,
        "revision": 1,
    }

    updated = reg1.put_service(
        "orders-service",
        service_payload(p95_ms=800, error_rate_pct=5.0, enabled=False, revision=1),
        actor="admin-2",
        at="2026-12-26T10:05:00Z",
    )
    assert updated["revision"] == 2 and updated["p95_ms"] == 800.0 and updated["enabled"] is False

    # Simulate process restart with a brand new registry instance.
    reg2 = AdminServiceRegistry(db_path)
    assert reg2.list_services() == [updated]
    hist = reg2.history("orders-service")
    assert [h["config"]["revision"] for h in hist] == [2, 1]
    assert [h["actor"] for h in hist] == ["admin-2", "admin-1"]
    assert [h["at"] for h in hist] == ["2026-12-26T10:05:00Z", "2026-12-26T10:00:00Z"]

    # Restore revision 1 values via PUT with current revision 2.
    old = hist[-1]["config"]
    restored = reg2.put_service(
        "orders-service",
        {**old, "revision": updated["revision"]},
        actor="admin-3",
        at="2026-12-26T10:10:00Z",
    )
    assert restored == {**old, "revision": 3}
    hist_after = reg2.history("orders-service")
    assert [h["config"]["revision"] for h in hist_after] == [3, 2, 1]
    assert hist_after[0]["actor"] == "admin-3"
    assert hist_after[2]["config"] == old


def test_stale_revision_and_missing_history_raise_expected_errors(tmp_path):
    reg = AdminServiceRegistry(tmp_path / "admin.db")
    with pytest.raises(ServiceConflict):
        reg.put_service("orders-service", service_payload(revision=1), actor="admin-1")
    with pytest.raises(ServiceNotFound):
        reg.history("orders-service")

    reg.put_service("orders-service", service_payload(revision=0), actor="admin-1")
    with pytest.raises(ServiceConflict):
        reg.put_service("orders-service", service_payload(revision=0), actor="admin-1")

    reg.put_service("orders-service", service_payload(p95_ms=500, revision=1), actor="admin-1")
    with pytest.raises(ServiceConflict):
        reg.put_service("orders-service", service_payload(p95_ms=600, revision=1), actor="admin-2")
    assert reg.list_services()[0]["p95_ms"] == 500.0


def test_concurrent_creates_and_updates_allow_exactly_one_winner(tmp_path):
    db_path = tmp_path / "concurrent.db"

    def create_attempt(idx):
        reg = AdminServiceRegistry(db_path)
        try:
            return reg.put_service("orders-service", service_payload(p95_ms=100 + idx, revision=0), actor=f"a-{idx}")
        except ServiceConflict:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(create_attempt, range(6)))
    winners = [r for r in results if r is not None]
    assert len(winners) == 1 and winners[0]["revision"] == 1

    def update_attempt(idx):
        reg = AdminServiceRegistry(db_path)
        try:
            return reg.put_service("orders-service", service_payload(p95_ms=500 + idx, revision=1), actor=f"b-{idx}")
        except ServiceConflict:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        update_results = list(pool.map(update_attempt, range(6)))
    update_winners = [r for r in update_results if r is not None]
    assert len(update_winners) == 1 and update_winners[0]["revision"] == 2

    final = AdminServiceRegistry(db_path)
    assert len(final.history("orders-service")) == 2


def test_history_failure_rolls_back_service_mutation(tmp_path):
    db_path = tmp_path / "atomic.db"
    reg = AdminServiceRegistry(db_path)
    reg.check_ready()

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TRIGGER fail_history BEFORE INSERT ON admin_service_history "
            "BEGIN SELECT RAISE(ABORT, 'history write failed'); END;"
        )

    with pytest.raises(sqlite3.IntegrityError):
        reg.put_service("orders-service", service_payload(revision=0), actor="admin-1")
    assert reg.list_services() == []

    # Allow rev 1, then fail rev 2 insert into history.
    with sqlite3.connect(db_path) as conn:
        conn.execute("DROP TRIGGER fail_history;")
    reg.put_service("orders-service", service_payload(revision=0), actor="admin-1")
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TRIGGER fail_history_2 BEFORE INSERT ON admin_service_history "
            "BEGIN SELECT RAISE(ABORT, 'history write failed'); END;"
        )
    with pytest.raises(sqlite3.IntegrityError):
        reg.put_service("orders-service", service_payload(p95_ms=999, revision=1), actor="admin-2")
    assert reg.list_services()[0]["revision"] == 1
    assert reg.list_services()[0]["p95_ms"] == 400.0
    assert len(reg.history("orders-service")) == 1


def test_core_services_and_internal_routes_are_rejected(tmp_path):
    reg = AdminServiceRegistry(tmp_path / "core.db")
    for name, (method, route) in BUSINESS_ROUTES.items():
        with pytest.raises(ServiceValidationError, match="core services"):
            reg.put_service(
                name,
                service_payload(name=name, method=method, route=route, p95_ms=750, error_rate_pct=5.0, revision=0),
                actor="admin-1",
            )
    for bad_route in ("__unmatched__", "/health", "/healthz", "/ready", "/readyz", "/livez", "/metrics", "/internal", "/internal/debug"):
        with pytest.raises(ServiceValidationError):
            reg.put_service(
                "orders-service",
                service_payload(route=bad_route, revision=0),
                actor="admin-1",
            )
    for bad_slug in ("a--b", "orders-", "a" * 64):
        with pytest.raises(ServiceValidationError):
            reg.put_service(
                bad_slug,
                service_payload(name=bad_slug, revision=0),
                actor="admin-1",
            )


@pytest.mark.parametrize("override", [
    {"name": "BadName"},
    {"name": "../escape"},
    {"name": "orders-service", "method": "get"},
    {"name": "orders-service", "method": "TRACE"},
    {"route": "v1/orders"},
    {"route": "/v1/../secret"},
    {"route": "/v1//orders"},
    {"route": "/v1/orders?x=1"},
    {"p95_ms": 0},
    {"p95_ms": -10},
    {"p95_ms": float("nan")},
    {"p95_ms": float("inf")},
    {"p95_ms": True},
    {"error_rate_pct": -0.01},
    {"error_rate_pct": 100.01},
    {"error_rate_pct": float("nan")},
    {"error_rate_pct": False},
    {"enabled": 1},
    {"revision": -1},
    {"revision": True},
    {"revision": 1.5},
    {"actor": "spoofed"},
])
def test_invalid_service_payloads_are_rejected(tmp_path, override):
    reg = AdminServiceRegistry(tmp_path / "validation.db")
    payload = service_payload(**override)
    with pytest.raises(ServiceValidationError):
        reg.put_service("orders-service", payload, actor="admin-1")


def test_corrupted_history_raises_integrity_error(tmp_path):
    db_path = tmp_path / "corrupt.db"
    reg = AdminServiceRegistry(db_path)
    reg.put_service("orders-service", service_payload(), actor="admin-1")
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE admin_service_history SET config_json = ? WHERE service_name = ?", ("{bad", "orders-service"))
    with pytest.raises(RegistryIntegrityError):
        reg.history("orders-service")


def test_registry_rejects_non_local_sqlite_paths():
    for bad in ("", "   ", ":memory:", "postgresql://u:p@host/db", "/tmp/a\x00b.db"):
        with pytest.raises(ValueError):
            AdminServiceRegistry(bad)


def test_error_rate_pct_boundaries_are_accepted(tmp_path):
    reg = AdminServiceRegistry(tmp_path / "bounds.db")
    created = reg.put_service("orders-service", service_payload(error_rate_pct=0, revision=0), actor="admin-1")
    assert created["error_rate_pct"] == 0.0
    updated = reg.put_service("orders-service", service_payload(error_rate_pct=100, revision=1), actor="admin-1")
    assert updated["error_rate_pct"] == 100.0
    assert json.loads(json.dumps(updated)) == updated


def test_concurrent_wal_initialization_barrier_repeats_cleanly(tmp_path):
    # Reproduces issue #0111: 6 separate registry instances racing to initialize
    # a brand-new SQLite database with PRAGMA journal_mode=WAL.
    for iteration in range(30):
        db_path = tmp_path / f"race_{iteration}.db"
        barrier = threading.Barrier(6)

        def create_attempt(idx):
            reg = AdminServiceRegistry(db_path)
            barrier.wait(timeout=5.0)
            try:
                return reg.put_service(
                    "orders-service",
                    service_payload(p95_ms=100 + idx, revision=0),
                    actor=f"a-{idx}",
                )
            except ServiceConflict:
                return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(create_attempt, range(6)))

        winners = [r for r in results if r is not None]
        assert len(winners) == 1 and winners[0]["revision"] == 1
        final = AdminServiceRegistry(db_path)
        assert len(final.history("orders-service")) == 1
        with sqlite3.connect(db_path) as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
