"""Tests for unified read-only management audit feed."""
from __future__ import annotations

from types import SimpleNamespace

from sentinelops.admin.audit import audit_items
from sentinelops.admin.migration import prepare_pair
from sentinelops.admin.preferences import AdminPreferences
from sentinelops.admin.registry import AdminServiceRegistry
from sentinelops.admin.spaces import SpaceCatalog
from sentinelops.workspace_directory import WorkspaceDirectory

EXPECTED_KEYS = {"at", "actor", "revision", "resource", "before", "after"}


def test_audit_items_merges_sources_newest_first_with_prev_join(tmp_path):
    admin_db = tmp_path / "admin.db"
    prepare_pair(admin_db)
    registry = AdminServiceRegistry(admin_db, endpoints_enabled=True)
    ep_v1 = registry.save_endpoint(
        dict(name="orders-api", method="GET", route="/v1/orders", p95_ms=300, error_rate_pct=1, enabled=True, revision=0),
        actor="admin-a",
        at="2026-12-31T01:00:00.100000Z",
    )
    registry.save_endpoint(
        dict(name="orders-api", method="GET", route="/v1/orders", p95_ms=200, error_rate_pct=1, enabled=True, revision=1),
        actor="admin-b",
        at="2026-12-31T01:05:00.200000Z",
    )

    prefs = AdminPreferences(tmp_path / "prefs.db")
    state = prefs.get()
    prefs.save({**state, "sources": {"prometheus": True, "jaeger": True, "otel": False}}, actor="admin-a")

    catalog = SpaceCatalog(tmp_path / "spaces.db", parent_id="ecommerce", port=8011)
    space = catalog.create("lab-a", "Lab A", actor="admin-a")
    catalog.update(space["id"], revision=1, name="Lab A Renamed", archived=False, actor="admin-b")

    directory = WorkspaceDirectory(
        tmp_path / "directory.db",
        [
            {"id": "ecommerce", "name": "Shop", "kind": "ecommerce", "port": 8011},
            {"id": "education", "name": "School", "kind": "education", "port": 8012},
        ],
    )
    directory.rename("ecommerce", "Shop v2", 1, actor="admin-a")
    directory.rename("education", "School v2", 1, actor="other-admin")

    workspace = SimpleNamespace(id="ecommerce", directory=directory)
    items = audit_items(registry, prefs, catalog, workspace)
    assert items and all(set(item) == EXPECTED_KEYS for item in items)

    # Never leak other workspace directory audit rows.
    resources = {item["resource"] for item in items}
    assert "workspace:ecommerce" in resources
    assert "workspace:education" not in resources
    assert "preferences" in resources
    assert space["id"] in resources
    assert f"endpoint:{ep_v1['endpoint_id']}" in resources

    # Endpoint self-join attaches exact previous revision as `before`.
    ep_rows = [item for item in items if item["resource"] == f"endpoint:{ep_v1['endpoint_id']}"]
    assert [row["revision"] for row in ep_rows] == [2, 1]
    assert ep_rows[0]["before"]["p95_ms"] == 300.0
    assert ep_rows[0]["after"]["p95_ms"] == 200.0
    assert ep_rows[1]["before"] is None
    assert ep_rows[1]["after"]["p95_ms"] == 300.0

    # Workspace audit includes seed + rename only for ecommerce.
    ws_rows = [item for item in items if item["resource"] == "workspace:ecommerce"]
    assert [row["revision"] for row in ws_rows] == [2, 1]
    assert ws_rows[0]["before"] == {"name": "Shop"}
    assert ws_rows[0]["after"] == {"name": "Shop v2"}

    # Items are sorted newest first by parsed UTC timestamp.
    from sentinelops.contracts import utc_time

    times = [utc_time(item["at"]) for item in items]
    assert times == sorted(times, reverse=True)


def test_audit_items_child_workspace_has_no_directory_or_catalog(tmp_path):
    admin_db = tmp_path / "child" / "admin.db"
    prepare_pair(admin_db)
    registry = AdminServiceRegistry(admin_db, endpoints_enabled=True)
    ep = registry.save_endpoint(
        dict(name="child-api", method="GET", route="/v1/child", p95_ms=150, error_rate_pct=1, enabled=True, revision=0),
        actor="child-admin",
    )
    prefs = AdminPreferences(tmp_path / "child" / "prefs.db")
    state = prefs.get()
    prefs.save({**state, "notifications": {"enabled": False, "events": []}}, actor="child-admin")

    child = SimpleNamespace(id="ecommerce--lab-a")
    items = audit_items(registry, prefs, None, child)
    resources = {item["resource"] for item in items}
    assert resources == {"preferences", f"endpoint:{ep['endpoint_id']}"}
    assert all(set(item) == EXPECTED_KEYS for item in items)


def test_audit_items_caps_merged_output_at_50(tmp_path):
    admin_db = tmp_path / "admin.db"
    prepare_pair(admin_db)
    registry = AdminServiceRegistry(admin_db, endpoints_enabled=True)
    for i in range(60):
        registry.save_endpoint(
            dict(name=f"svc-{i:03d}", method="GET", route=f"/v1/s/{i}", p95_ms=200, error_rate_pct=1, enabled=True, revision=0),
            actor="admin-a",
            at=f"2026-12-31T01:{i:02d}:00Z",
        )
    prefs = AdminPreferences(tmp_path / "prefs.db")
    state = prefs.get()
    prefs.save({**state, "sources": {"prometheus": False, "jaeger": True, "otel": True}}, actor="admin-a")

    items = audit_items(registry, prefs, None, None)
    assert len(items) == 50
    assert items[0]["resource"] == "preferences" or items[0]["at"] >= items[-1]["at"]


def test_audit_items_supports_legacy_service_history(tmp_path):
    admin_db = tmp_path / "legacy.db"
    registry = AdminServiceRegistry(admin_db, endpoints_enabled=False)
    registry.put_service(
        "orders-api",
        dict(name="orders-api", method="GET", route="/v1/orders", p95_ms=400, error_rate_pct=2, enabled=True, revision=0),
        actor="admin-a",
        at="2026-12-31T01:00:00Z",
    )
    registry.put_service(
        "orders-api",
        dict(name="orders-api", method="GET", route="/v1/orders", p95_ms=250, error_rate_pct=1, enabled=True, revision=1),
        actor="admin-b",
        at="2026-12-31T01:05:00Z",
    )
    items = audit_items(registry, None, None, None)
    assert [row["revision"] for row in items] == [2, 1]
    assert items[0]["resource"] == "service:orders-api"
    assert items[0]["before"]["p95_ms"] == 400.0
    assert items[0]["after"]["p95_ms"] == 250.0
    assert items[1]["before"] is None
