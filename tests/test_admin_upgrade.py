"""Upgrade, durable marker, fail-closed, and >100/archived seeding regression tests."""
from __future__ import annotations

import os

from fastapi.testclient import TestClient
import pytest

from sentinelops.admin.migration import prepare_pair, slo_path
from sentinelops.admin.registry import (
    AdminServiceRegistry,
    ServiceNotFound,
    ServiceValidationError,
    endpoint_id,
)
from sentinelops.eks_workspace import EDUCATION_ENDPOINTS, _education_registry, create_eks_app
from sentinelops.telemetry.core import BUSINESS_ROUTES
from sentinelops.workspace_directory import WorkspaceDirectory
from sentinelops.workspaces import ECOMMERCE_ADMIN_MARKER, WorkspaceServer, prepare_workspaces

PROFILES = [
    {"id": "ecommerce", "name": "E-commerce", "kind": "ecommerce", "port": 8011},
    {"id": "education", "name": "Education", "kind": "education", "port": 8012, "prometheus_port": 19092, "jaeger_port": 16682},
]


def _env() -> dict[str, str]:
    env = {}
    for item in PROFILES:
        prefix = "SENTINELOPS_" + item["id"].upper() + "_"
        env[prefix + "ADMIN_TOKEN"] = f"fixture-{item['id']}-admin-" + "a" * 32
        env[prefix + "OPERATOR_TOKEN"] = f"fixture-{item['id']}-operator-" + "o" * 32
    return env


def _bearer(env: dict[str, str], ws_id: str, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {env[f'SENTINELOPS_{ws_id.upper()}_{role.upper()}_TOKEN']}"}


def _set_eks_env(monkeypatch, workspace_id: str) -> None:
    for name in list(os.environ):
        if name.startswith("SENTINELOPS_") or name == "CONTROL_DATABASE_URL":
            monkeypatch.delenv(name)
    monkeypatch.setenv("SENTINELOPS_ENV", "dev")
    monkeypatch.setenv("SENTINELOPS_WORKSPACE_ID", workspace_id)
    monkeypatch.setenv("SENTINELOPS_ECOMMERCE_DOMAIN", "d111aaa.cloudfront.net")
    monkeypatch.setenv("SENTINELOPS_EDUCATION_DOMAIN", "d222bbb.cloudfront.net")
    monkeypatch.setenv("SENTINELOPS_OIDC_ISSUER", "https://cognito-idp.ap-southeast-1.amazonaws.com/ap-southeast-1_Test")
    monkeypatch.setenv("SENTINELOPS_OIDC_AUDIENCE", f"{workspace_id}-client")
    monkeypatch.setenv(
        "SENTINELOPS_OIDC_JWKS_URL",
        "https://cognito-idp.ap-southeast-1.amazonaws.com/ap-southeast-1_Test/.well-known/jwks.json",
    )
    monkeypatch.setenv("SENTINELOPS_OIDC_AUDIENCE_CLAIM", "client_id")
    monkeypatch.setenv("SENTINELOPS_OIDC_LOGIN_DOMAIN", "https://sentinelops-dev-operators.auth.ap-southeast-1.amazoncognito.com")
    if workspace_id == "ecommerce":
        monkeypatch.setenv("CONTROL_DATABASE_URL", "postgresql://user:pass@127.0.0.1:5432/sentinelops_control")


def _all_endpoints(registry: AdminServiceRegistry, *, archived: bool = False) -> dict[str, dict]:
    found: dict[str, dict] = {}
    offset = 0
    while True:
        page = registry.list_endpoints(limit=100, offset=offset, archived=archived)
        items = page["items"]
        for row in items:
            found[row["endpoint_id"]] = row
        offset += len(items)
        if not items or offset >= page["total"]:
            return found


def test_local_upgrade_bootstraps_ecommerce_once_and_fails_closed_after(tmp_path):
    root, dist, env = tmp_path / "data", tmp_path / "dist", _env()
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")

    # Simulate legacy b61ecfc catalog: both workspaces exist in directory.db,
    # education has its DB pair, ecommerce has NO admin.db and NO marker.
    WorkspaceDirectory(
        root / "directory.db",
        [{k: p[k] for k in ("id", "name", "kind", "port")} for p in PROFILES],
    )
    prepare_pair(root / "education" / "admin.db")
    marker = root / ECOMMERCE_ADMIN_MARKER
    assert not (root / "ecommerce" / "admin.db").exists()
    assert not marker.exists()

    # First upgrade start initializes ecommerce store once, seeds core routes, writes marker.
    bindings = prepare_workspaces(PROFILES, root, dist, env)
    assert (root / "ecommerce" / "admin.db").is_file()
    assert slo_path(root / "ecommerce" / "admin.db").is_file()
    assert marker.is_file()
    assert bindings[8011][1].admin_prometheus_url == "http://127.0.0.1:9092"
    assert bindings[8011][1].admin_jaeger_url == "http://127.0.0.1:16688"

    server = WorkspaceServer(bindings)
    with TestClient(server, base_url="http://127.0.0.1:8011") as shop:
        listed = shop.get("/v1/admin/endpoints", headers=_bearer(env, "ecommerce", "admin"))
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert {row["name"] for row in items} == set(BUSINESS_ROUTES)
        assert all(row["revision"] == 1 for row in items)

        # Real edit of seeded core endpoint persists across restart.
        checkout = next(row for row in items if row["name"] == "checkout-service")
        updated = shop.put(
            f"/v1/admin/endpoints/{checkout['endpoint_id']}",
            headers={**_bearer(env, "ecommerce", "admin"), "If-Match": '"1"'},
            json={k: checkout[k] for k in ("endpoint_id", "name", "method", "route", "error_rate_pct", "enabled")}
            | {"p95_ms": 450.0},
        )
        assert updated.status_code == 200 and updated.json()["revision"] == 2

        # Real create + archive of an extra endpoint.
        created = shop.post(
            "/v1/admin/endpoints",
            headers=_bearer(env, "ecommerce", "admin"),
            json={"name": "orders-api", "method": "GET", "route": "/v1/orders",
                  "p95_ms": 200.0, "error_rate_pct": 1.0, "enabled": True},
        )
        assert created.status_code == 201
        extra_id = created.json()["endpoint_id"]
        archived = shop.delete(
            f"/v1/admin/endpoints/{extra_id}",
            headers={**_bearer(env, "ecommerce", "admin"), "If-Match": '"1"'},
        )
        assert archived.status_code == 200 and archived.json()["archived"] is True

    # Subsequent restart preserves core edits and archived state without resurrecting.
    restarted = WorkspaceServer(prepare_workspaces(PROFILES, root, dist, env))
    with TestClient(restarted, base_url="http://127.0.0.1:8011") as shop:
        active = shop.get("/v1/admin/endpoints", headers=_bearer(env, "ecommerce", "admin")).json()["items"]
        assert {row["name"] for row in active} == set(BUSINESS_ROUTES)
        assert next(row for row in active if row["name"] == "checkout-service")["p95_ms"] == 450.0
        archived_items = shop.get(
            "/v1/admin/endpoints?archived=true", headers=_bearer(env, "ecommerce", "admin")
        ).json()["items"]
        assert [row["endpoint_id"] for row in archived_items] == [extra_id]

    # Removing ecommerce folder after marker exists MUST fail closed (no silent recreate).
    (root / "ecommerce").rename(root / "ecommerce-offline")
    with pytest.raises(ValueError, match="missing for ecommerce"):
        prepare_workspaces(PROFILES, root, dist, env)
    assert not (root / "ecommerce" / "admin.db").exists()

    # Restore ecommerce, then verify education still fails closed when missing.
    (root / "ecommerce-offline").rename(root / "ecommerce")
    (root / "education").rename(root / "education-offline")
    with pytest.raises(ValueError, match="missing for education"):
        prepare_workspaces(PROFILES, root, dist, env)
    assert not (root / "education" / "admin.db").exists()


def test_local_upgrade_rejects_partial_ecommerce_pair_without_marker(tmp_path):
    root, dist, env = tmp_path / "data", tmp_path / "dist", _env()
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    WorkspaceDirectory(
        root / "directory.db",
        [{k: p[k] for k in ("id", "name", "kind", "port")} for p in PROFILES[:1]],
    )
    (root / "ecommerce").mkdir(parents=True)
    slo_path(root / "ecommerce" / "admin.db").write_bytes(b"partial")

    with pytest.raises(ValueError, match="missing for ecommerce"):
        prepare_workspaces(PROFILES[:1], root, dist, env)
    assert not (root / "ecommerce" / "admin.db").exists()
    assert not (root / ECOMMERCE_ADMIN_MARKER).exists()


def test_eks_ecommerce_upgrade_once_seeds_core_and_fails_closed(monkeypatch, tmp_path):
    _set_eks_env(monkeypatch, "ecommerce")
    # Simulate legacy b61ecfc catalog without admin.db or marker.
    WorkspaceDirectory(tmp_path / "directory.db", [dict(id="ecommerce", kind="ecommerce", name="Ecommerce", port=443)])
    marker = tmp_path / ECOMMERCE_ADMIN_MARKER

    app = create_eks_app(root=tmp_path)
    assert marker.is_file()
    with TestClient(app, base_url="https://d111aaa.cloudfront.net") as client:
        assert client.get("/health").status_code == 200
        registry = app.state.admin_registry
        assert registry.allow_core is True
        items = registry.list_endpoints()["items"]
        assert {row["name"] for row in items} == set(BUSINESS_ROUTES)
        assert all(row["revision"] == 1 for row in items)
        # Core seeding comes strictly from AdminServiceRegistry, with a single history entry.
        for row in items:
            hist = registry.endpoint_history(row["endpoint_id"])["items"]
            assert len(hist) == 1 and hist[0]["actor"] == "ecommerce-bootstrap"
        # Real edit of core endpoint persists, archiving core endpoint is rejected.
        checkout = next(row for row in items if row["name"] == "checkout-service")
        with pytest.raises(ServiceValidationError, match="core services cannot be archived"):
            registry.archive_endpoint(checkout["endpoint_id"], 1, actor="operator")
        saved = registry.save_endpoint(
            {k: checkout[k] for k in ("name", "method", "route", "error_rate_pct", "enabled")}
            | {"revision": 1, "p95_ms": 500.0},
            actor="operator",
        )
        assert saved["revision"] == 2

    # Restart preserves the core edit without re-seeding.
    restarted = create_eks_app(root=tmp_path)
    with TestClient(restarted, base_url="https://d111aaa.cloudfront.net"):
        rows = restarted.state.admin_registry.list_endpoints()["items"]
        assert next(r for r in rows if r["name"] == "checkout-service")["revision"] == 2
        assert next(r for r in rows if r["name"] == "checkout-service")["p95_ms"] == 500.0

    # Deleting admin.db after marker exists MUST fail closed.
    (tmp_path / "admin.db").rename(tmp_path / "admin.offline.db")
    with pytest.raises(ValueError, match="missing"):
        create_eks_app(root=tmp_path)
    assert not (tmp_path / "admin.db").exists()


def test_eks_education_stays_fail_closed_with_existing_catalog(monkeypatch, tmp_path):
    _set_eks_env(monkeypatch, "education")
    WorkspaceDirectory(tmp_path / "directory.db", [dict(id="education", kind="education", name="Education", port=443)])
    with pytest.raises(ValueError, match="Education workspace store missing"):
        create_eks_app(root=tmp_path)
    assert not (tmp_path / "admin.db").exists()


def test_education_bootstrap_handles_over_100_endpoints_and_never_resurrects_archived_or_disabled(tmp_path):
    db = tmp_path / "admin.db"
    registry = _education_registry(db, first_start=True)
    # Add 105 extra endpoints so default endpoints span past page 1 (>100 total).
    for i in range(105):
        registry.save_endpoint(
            dict(name=f"svc-{i:03d}", method="GET", route=f"/v1/svc/{i}", revision=0,
                 p95_ms=250, error_rate_pct=1, enabled=True),
            actor="fixture",
        )
    # Real disable of one education default.
    disabled_name, disabled_method, disabled_route = EDUCATION_ENDPOINTS[0]
    disabled_id = endpoint_id(disabled_name, disabled_method, disabled_route)
    registry.save_endpoint(
        dict(name=disabled_name, method=disabled_method, route=disabled_route, revision=1,
             p95_ms=300, error_rate_pct=1, enabled=False),
        actor="fixture",
    )
    # Real archive of a second education default.
    archived_name, archived_method, archived_route = EDUCATION_ENDPOINTS[1]
    archived_id = endpoint_id(archived_name, archived_method, archived_route)
    archived = registry.archive_endpoint(archived_id, 1, actor="fixture")
    assert archived["archived"] is True and archived["revision"] == 2

    # Re-running bootstrap must neither fail on >100 items nor resurrect disabled/archived defaults.
    again = _education_registry(db, first_start=False)
    active = _all_endpoints(again, archived=False)
    archived_rows = _all_endpoints(again, archived=True)
    assert len(active) == 105 + len(EDUCATION_ENDPOINTS) - 1
    assert archived_id not in active
    assert archived_id in archived_rows and archived_rows[archived_id]["revision"] == 2
    assert active[disabled_id]["enabled"] is False and active[disabled_id]["revision"] == 2
    with pytest.raises(ServiceNotFound):
        again.endpoint_history("ep-missing", limit=1)
