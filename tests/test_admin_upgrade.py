"""Upgrade, durable marker, fail-closed, and >100/archived seeding regression tests."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from sentinelops.admin.migration import prepare_pair, slo_path
from sentinelops.admin.registry import AdminServiceRegistry, ServiceNotFound, endpoint_id
from sentinelops.eks_workspace import EDUCATION_ENDPOINTS, _education_registry, create_eks_app
from sentinelops.workspace_directory import WorkspaceDirectory
from sentinelops.workspaces import ECOMMERCE_ADMIN_MARKER, prepare_workspaces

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


def _install_allow_core_stub(monkeypatch):
    """Track allow_core=True calls on base trees where t2w's registry change is not yet merged."""
    calls: list[tuple[Path, bool, bool]] = []
    orig_init = AdminServiceRegistry.__init__

    class _Stub(AdminServiceRegistry):
        def __init__(self, path, *, endpoints_enabled=False, allow_core=False):
            calls.append((Path(path), endpoints_enabled, allow_core))
            self.allow_core = allow_core
            orig_init(self, path, endpoints_enabled=endpoints_enabled)

    monkeypatch.setattr("sentinelops.eks_workspace.AdminServiceRegistry", _Stub)
    monkeypatch.setattr("sentinelops.api.AdminServiceRegistry", _Stub)
    return calls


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

    # First upgrade start initializes ecommerce store once and writes marker.
    bindings = prepare_workspaces(PROFILES, root, dist, env)
    assert (root / "ecommerce" / "admin.db").is_file()
    assert slo_path(root / "ecommerce" / "admin.db").is_file()
    assert marker.is_file()
    assert bindings[8011][1].admin_prometheus_url == "http://127.0.0.1:9092"
    assert bindings[8011][1].admin_jaeger_url == "http://127.0.0.1:16688"

    # Subsequent restart succeeds against existing store.
    prepare_workspaces(PROFILES, root, dist, env)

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


def test_eks_ecommerce_upgrade_once_no_duplicate_seed_and_fail_closed(monkeypatch, tmp_path):
    _set_eks_env(monkeypatch, "ecommerce")
    calls = _install_allow_core_stub(monkeypatch)
    # Simulate legacy b61ecfc catalog without admin.db or marker.
    WorkspaceDirectory(tmp_path / "directory.db", [dict(id="ecommerce", kind="ecommerce", name="Ecommerce", port=443)])
    marker = tmp_path / ECOMMERCE_ADMIN_MARKER

    # Interrupted upgrade before marker write leaves no marker; retry resumes cleanly.
    with monkeypatch.context() as patch:
        def boom(path):
            raise OSError("interrupted")

        patch.setattr("sentinelops.eks_workspace._write_marker", boom)
        with pytest.raises(OSError, match="interrupted"):
            create_eks_app(root=tmp_path)
    assert (tmp_path / "admin.db").is_file()
    assert not marker.exists()

    app = create_eks_app(root=tmp_path)
    assert marker.is_file()
    assert calls and calls[0] == (tmp_path / "admin.db", True, True)
    with TestClient(app, base_url="https://d111aaa.cloudfront.net") as client:
        assert client.get("/health").status_code == 200
        # EKS ecommerce does NOT duplicate-seed core endpoints (registry owns seeding).
        assert app.state.admin_registry.list_endpoints()["items"] == []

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


def test_education_bootstrap_handles_over_100_endpoints_and_never_resurrects_archived_or_disabled(monkeypatch, tmp_path):
    db = tmp_path / "admin.db"
    registry = _education_registry(db, first_start=True)
    # Add 105 extra endpoints so default endpoints span past page 1 (>100 total).
    for i in range(105):
        registry.save_endpoint(
            dict(name=f"svc-{i:03d}", method="GET", route=f"/v1/svc/{i}", revision=0,
                 p95_ms=250, error_rate_pct=1, enabled=True),
            actor="fixture",
        )
    # Disable one education default.
    disabled_name, disabled_method, disabled_route = EDUCATION_ENDPOINTS[0]
    disabled_id = endpoint_id(disabled_name, disabled_method, disabled_route)
    registry.save_endpoint(
        dict(name=disabled_name, method=disabled_method, route=disabled_route, revision=1,
             p95_ms=300, error_rate_pct=1, enabled=False),
        actor="fixture",
    )

    # Simulate an archived default: hidden from list_endpoints, still present in endpoint_history.
    archived_name, archived_method, archived_route = EDUCATION_ENDPOINTS[1]
    archived_id = endpoint_id(archived_name, archived_method, archived_route)
    orig_list = AdminServiceRegistry.list_endpoints
    orig_history = AdminServiceRegistry.endpoint_history

    def list_hiding_archived(self, limit=100, offset=0):
        page = orig_list(self, limit=limit, offset=offset)
        return {
            "items": [row for row in page["items"] if row["endpoint_id"] != archived_id],
            "total": page["total"],
        }

    def history_with_archived(self, key, *, limit=50, after_revision=0, legacy=False):
        if key == archived_id:
            return {"items": [{"revision": 1, "actor": "fixture", "at": "2026-12-31T00:00:00Z", "config": {}}], "next_after_revision": None}
        return orig_history(self, key, limit=limit, after_revision=after_revision, legacy=legacy)

    monkeypatch.setattr(AdminServiceRegistry, "list_endpoints", list_hiding_archived)
    monkeypatch.setattr(AdminServiceRegistry, "endpoint_history", history_with_archived)

    saved_calls = []
    orig_save = AdminServiceRegistry.save_endpoint

    def track_save(self, payload, *, actor, at=None, legacy=False):
        saved_calls.append(payload)
        return orig_save(self, payload, actor=actor, at=at, legacy=legacy)

    monkeypatch.setattr(AdminServiceRegistry, "save_endpoint", track_save)

    # Re-running bootstrap must neither fail on >100 items nor resurrect disabled/archived defaults.
    again = _education_registry(db, first_start=False)
    assert saved_calls == []
    # Disabled default remains disabled.
    items = {}
    offset = 0
    while True:
        page = orig_list(again, limit=100, offset=offset)
        for row in page["items"]:
            items[row["endpoint_id"]] = row
        offset += len(page["items"])
        if not page["items"] or offset >= page["total"]:
            break
    assert len(items) == 105 + len(EDUCATION_ENDPOINTS)
    assert items[disabled_id]["enabled"] is False
    # Verify non-existent endpoint raises ServiceNotFound.
    with pytest.raises(ServiceNotFound):
        orig_history(again, "ep-missing", limit=1)
