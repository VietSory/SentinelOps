"""API boundary and isolation tests for local multi-workspace launcher."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
import pytest

from sentinelops.admin.evaluation import DynamicSloEvaluator
from sentinelops.admin.migration import slo_path, verify_pair
from sentinelops.telemetry.core import timestamp
from sentinelops.workspaces import WorkspaceServer, prepare_workspaces

PROFILES = [
    {"id": "ecommerce", "name": "E-commerce", "kind": "ecommerce", "port": 8011},
    {"id": "education", "name": "Education", "kind": "education", "port": 8012, "prometheus_port": 19092, "jaeger_port": 16682},
    {"id": "labs", "name": "Labs", "kind": "external", "port": 8013, "prometheus_port": 19093, "jaeger_port": 16683},
]
ENDPOINT = {"name": "student-api", "method": "POST", "route": "/v1/student/enroll", "p95_ms": 200.0, "error_rate_pct": 5.0, "enabled": True}


def _env() -> dict[str, str]:
    env = {}
    for item in PROFILES:
        prefix = "SENTINELOPS_" + item["id"].upper() + "_"
        env[prefix + "ADMIN_TOKEN"] = f"fixture-{item['id']}-admin-" + "a" * 32
        env[prefix + "OPERATOR_TOKEN"] = f"fixture-{item['id']}-operator-" + "o" * 32
    return env


def _bearer(env: dict[str, str], ws_id: str, role: str) -> dict[str, str]:
    token = env[f"SENTINELOPS_{ws_id.upper()}_{role.upper()}_TOKEN"]
    return {"Authorization": f"Bearer {token}"}


def _seed_incident(root, ws_id: str, endpoint: dict) -> str:
    admin_db = root / ws_id / "admin.db"
    pair_id = verify_pair(admin_db)
    start = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=2)
    cfg = {k: endpoint[k] for k in ("name", "method", "route", "p95_ms", "error_rate_pct", "enabled", "revision")}
    buckets = [{"end_at": timestamp(start + timedelta(minutes=i)), "requests": 60, "errors": 20, "p95_ms": 500} for i in (0, 1)]
    with DynamicSloEvaluator(slo_path(admin_db), pair_id=pair_id) as evaluator:
        opened = evaluator.evaluate_buckets(cfg, buckets, evaluated_at=timestamp(start + timedelta(minutes=1, seconds=30)))["opened_incidents"]
    assert len(opened) == 1
    return opened[0]


def _client(server: WorkspaceServer, port: int) -> TestClient:
    return TestClient(server, base_url=f"http://127.0.0.1:{port}")


@contextmanager
def _open_clients(server: WorkspaceServer):
    # Enter lifespan once so all three workspace apps share a single event loop.
    with _client(server, 8011) as shop:
        edu, labs = _client(server, 8012), _client(server, 8013)
        try:
            yield shop, edu, labs
        finally:
            edu.close()
            labs.close()


def test_prepare_workspaces_rejects_shared_tokens_and_ports(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    shared_env = _env()
    shared_env["SENTINELOPS_LABS_ADMIN_TOKEN"] = shared_env["SENTINELOPS_EDUCATION_ADMIN_TOKEN"]
    with pytest.raises(ValueError, match="distinct"):
        prepare_workspaces(PROFILES, tmp_path / "data1", dist, shared_env)

    dup_port = [PROFILES[0], PROFILES[1], {**PROFILES[2], "jaeger_port": 16682}]
    with pytest.raises(ValueError, match="distinct port"):
        prepare_workspaces(dup_port, tmp_path / "data2", dist, _env())


@pytest.mark.parametrize("alias", ["symlink", "hardlink", "missing"])
def test_restart_rejects_linked_or_missing_stores(tmp_path, alias):
    root = tmp_path / "data"
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    prepare_workspaces(PROFILES, root, dist, _env())
    labs = root / "labs"
    labs.rename(root / "offline")
    if alias != "missing":
        labs.mkdir()
        for name in ("admin.db", "admin.slo.db", "admin.db.pair.json"):
            target = root / "education" / name
            link = labs / name
            if alias == "symlink":
                link.symlink_to(target)
            else:
                link.hardlink_to(target)
    with pytest.raises(ValueError, match="linked|missing"):
        prepare_workspaces(PROFILES, root, dist, _env())
    assert (root / "offline" / "admin.db").is_file()
    if alias == "missing":
        assert not labs.exists()


def test_workspace_api_isolation_auth_host_rename_and_restart(tmp_path):
    root, dist, env = tmp_path / "data", tmp_path / "dist", _env()
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")

    server = WorkspaceServer(prepare_workspaces(PROFILES, root, dist, env))
    with _open_clients(server) as (shop, edu, labs):
        # Auth config and ecommerce/external route boundaries.
        shop_cfg = shop.get("/ui/auth-config").json()
        assert shop_cfg["workspace"]["id"] == "ecommerce" and "external_only" not in shop_cfg
        assert shop_cfg["endpoints_enabled"] is True
        assert shop_cfg["external_incidents_enabled"] is True
        assert all(shop_cfg[key] is False for key in (
            "commerce_feed_configured", "commerce_observability_configured", "commerce_proposals_configured",
            "commerce_actions_configured",
        ))
        ops = "/v1/operations/workspace"
        assert shop.get(ops, headers=_bearer(env, "ecommerce", "operator")).json() == shop_cfg["workspace"]
        assert shop.get(ops, headers=_bearer(env, "ecommerce", "admin")).status_code == 401
        assert shop.get(ops, headers=_bearer(env, "education", "operator")).status_code == 401
        assert shop.get("/v1/admin/endpoints", headers=_bearer(env, "ecommerce", "admin")).status_code == 200
        assert (root / "ecommerce" / "admin.db").is_file()
        assert (root / "ecommerce" / "admin.slo.db").is_file()
        assert edu.get("/ui/auth-config").json()["external_only"] is True
        assert labs.get("/v1/incidents", headers=_bearer(env, "labs", "operator")).status_code == 404

        # Wrong Host header fails closed with 421.
        assert shop.get("/v1/admin/workspace", headers={**_bearer(env, "ecommerce", "admin"), "Host": "127.0.0.1:8012"}).status_code == 421
        assert edu.get("/v1/admin/workspace", headers={**_bearer(env, "education", "admin"), "Host": "evil.example:8012"}).status_code == 421

        # Cross-workspace tokens and operator tokens are rejected on admin endpoints.
        assert labs.get("/v1/admin/workspace", headers=_bearer(env, "education", "admin")).status_code == 401
        assert edu.get("/v1/admin/workspace", headers=_bearer(env, "ecommerce", "admin")).status_code == 401
        assert edu.get("/v1/admin/workspace", headers=_bearer(env, "education", "operator")).status_code == 403

        # Client-supplied workspace header never switches the bound listener workspace.
        spoof = edu.get("/v1/admin/workspace", headers={**_bearer(env, "education", "admin"), "X-Workspace": "labs", "X-Workspace-Id": "labs"})
        assert spoof.status_code == 200 and spoof.json()["id"] == "education"

        # Same service/method/route in education and labs stay isolated in config, revision, and history.
        edu_ep = edu.post("/v1/admin/endpoints", headers=_bearer(env, "education", "admin"), json=ENDPOINT)
        labs_ep = labs.post("/v1/admin/endpoints", headers=_bearer(env, "labs", "admin"), json={**ENDPOINT, "p95_ms": 400.0})
        assert edu_ep.status_code == 201 and labs_ep.status_code == 201
        ep_id = edu_ep.json()["endpoint_id"]
        assert labs_ep.json()["endpoint_id"] == ep_id

        edu_v2 = edu.put(
            f"/v1/admin/endpoints/{ep_id}",
            headers={**_bearer(env, "education", "admin"), "If-Match": '"1"'},
            json={**ENDPOINT, "endpoint_id": ep_id, "p95_ms": 150.0},
        )
        assert edu_v2.status_code == 200 and edu_v2.json()["revision"] == 2
        assert labs.get("/v1/admin/endpoints", headers=_bearer(env, "labs", "admin")).json()["items"][0]["p95_ms"] == 400.0
        assert labs.get("/v1/admin/endpoints", headers=_bearer(env, "labs", "admin")).json()["items"][0]["revision"] == 1
        edu_hist = edu.get(f"/v1/admin/endpoints/{ep_id}/history", headers=_bearer(env, "education", "admin")).json()["items"]
        labs_hist = labs.get(f"/v1/admin/endpoints/{ep_id}/history", headers=_bearer(env, "labs", "admin")).json()["items"]
        assert [row["revision"] for row in edu_hist] == [2, 1]
        assert [row["revision"] for row in labs_hist] == [1]

        # Incident recorded in education DB is invisible to labs (list, detail, investigation).
        inc_id = _seed_incident(root, "education", edu_v2.json())
        assert edu.get("/v1/operations/external-incidents", headers=_bearer(env, "education", "operator")).json()["total"] == 1
        assert edu.get(f"/v1/operations/external-incidents/{inc_id}", headers=_bearer(env, "education", "operator")).status_code == 200
        assert labs.get("/v1/operations/external-incidents", headers=_bearer(env, "labs", "operator")).json()["total"] == 0
        assert labs.get(f"/v1/operations/external-incidents/{inc_id}", headers=_bearer(env, "labs", "operator")).status_code == 404
        assert labs.get(f"/v1/operations/external-incidents/{inc_id}/investigation", headers=_bearer(env, "labs", "operator")).status_code == 404

        # Rename validation and conflicts on the shared directory.
        renamed = shop.put("/v1/admin/workspace", headers=_bearer(env, "ecommerce", "admin"), json={"name": "  Shop Demo  ", "revision": 1})
        assert renamed.status_code == 200 and renamed.json() == {"id": "ecommerce", "name": "Shop Demo", "kind": "ecommerce", "port": 8011, "revision": 2}
        assert shop.put("/v1/admin/workspace", headers=_bearer(env, "ecommerce", "admin"), json={"name": "Stale", "revision": 1}).status_code == 409
        assert shop.put("/v1/admin/workspace", headers=_bearer(env, "ecommerce", "admin"), json={"name": "education", "revision": 2}).status_code == 409
        assert shop.put("/v1/admin/workspace", headers=_bearer(env, "ecommerce", "admin"), json={"name": "<bad>", "revision": 2}).status_code == 422

    # Restart on the same data root preserves directory rename, endpoint revisions, and incident isolation.
    restarted = WorkspaceServer(prepare_workspaces(PROFILES, root, dist, env))
    with _open_clients(restarted) as (shop, edu, labs):
        assert shop.get("/v1/admin/workspace", headers=_bearer(env, "ecommerce", "admin")).json()["name"] == "Shop Demo"
        assert shop.get("/v1/admin/workspace", headers=_bearer(env, "ecommerce", "admin")).json()["revision"] == 2
        assert edu.get("/v1/admin/endpoints", headers=_bearer(env, "education", "admin")).json()["items"][0]["revision"] == 2
        assert labs.get("/v1/admin/endpoints", headers=_bearer(env, "labs", "admin")).json()["items"][0]["revision"] == 1
        assert edu.get(f"/v1/operations/external-incidents/{inc_id}", headers=_bearer(env, "education", "operator")).status_code == 200
        assert labs.get("/v1/operations/external-incidents", headers=_bearer(env, "labs", "operator")).json()["total"] == 0
        assert labs.get(f"/v1/operations/external-incidents/{inc_id}", headers=_bearer(env, "labs", "operator")).status_code == 404
        assert labs.get(f"/v1/operations/external-incidents/{inc_id}/investigation", headers=_bearer(env, "labs", "operator")).status_code == 404


def test_local_ecommerce_proxies_education_prefix_with_strict_isolation(tmp_path):
    from sentinelops.workspaces import strip_education_proxy_prefix

    assert strip_education_proxy_prefix("GET", "/v1/workspaces/education/ui/auth-config",
                                        b"/v1/workspaces/education/ui/auth-config") == ("/ui/auth-config", b"/ui/auth-config")
    assert strip_education_proxy_prefix("GET", "/v1/workspaces/education/v1/admin/workspace",
                                        b"/v1/workspaces/education/v1/admin/workspace") == ("/v1/admin/workspace", b"/v1/admin/workspace")
    assert strip_education_proxy_prefix("POST", "/v1/workspaces/education/ui/auth-config",
                                        b"/v1/workspaces/education/ui/auth-config") is None
    assert strip_education_proxy_prefix("GET", "/v1/workspaces/education/v1/admin/../incidents",
                                        b"/v1/workspaces/education/v1/admin/../incidents") is None
    assert strip_education_proxy_prefix("GET", "/v1/workspaces/education/v1/admin/x",
                                        b"/v1/workspaces/education/v1/admin/%2e%2e/x") is None
    assert strip_education_proxy_prefix("GET", "/v1/workspaces/education/v1/admin/x",
                                        b"/v1/workspaces/education/v1/admin/%2f..%2fx") is None
    assert strip_education_proxy_prefix("GET", "/v1/workspaces/education/v1/operations/a/b",
                                        b"/v1/workspaces/education/v1/operations/a%5cb") is None

    root, dist, env = tmp_path / "data", tmp_path / "dist", _env()
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    server = WorkspaceServer(prepare_workspaces(PROFILES, root, dist, env))
    prefix = "/v1/workspaces/education"

    with _open_clients(server) as (shop, edu, labs):
        # Allowed suffixes on canonical ecommerce listener dispatch to education app.
        cfg = shop.get(f"{prefix}/ui/auth-config")
        assert cfg.status_code == 200 and cfg.json()["workspace"]["id"] == "education"
        assert cfg.json()["external_only"] is True
        assert shop.get(f"{prefix}/v1/admin/workspace", headers=_bearer(env, "education", "admin")).json()["id"] == "education"
        assert shop.post(f"{prefix}/v1/admin/endpoints", headers=_bearer(env, "education", "admin"), json=ENDPOINT).status_code == 201
        assert shop.get(f"{prefix}/v1/operations/external-incidents", headers=_bearer(env, "education", "operator")).status_code == 200

        # No token crossover across workspaces or roles.
        assert shop.get(f"{prefix}/v1/admin/workspace", headers=_bearer(env, "ecommerce", "admin")).status_code == 401
        assert shop.get(f"{prefix}/v1/operations/external-incidents", headers=_bearer(env, "ecommerce", "operator")).status_code == 401
        assert shop.get(f"{prefix}/v1/admin/workspace", headers=_bearer(env, "education", "operator")).status_code == 403
        assert shop.get("/v1/admin/workspace", headers=_bearer(env, "education", "admin")).status_code == 401

        # Wrong Host fails closed with 421.
        assert shop.get(f"{prefix}/ui/auth-config", headers={"Host": "127.0.0.1:8012"}).status_code == 421
        assert shop.get(f"{prefix}/ui/auth-config", headers={"Host": "evil.example:8011"}).status_code == 421

        # Disallowed methods, suffixes, and traversal fail closed with 404.
        assert shop.post(f"{prefix}/ui/auth-config").status_code == 404
        for bad in (
            f"{prefix}", f"{prefix}/", f"{prefix}/ui/", f"{prefix}/ui/admin/",
            f"{prefix}/ui/auth-config/", f"{prefix}/v1/admin", f"{prefix}/v1/operations",
            f"{prefix}/v1/incidents", f"{prefix}/health", f"{prefix}/v1/admin/../incidents",
            f"{prefix}/v1/admin/%2e%2e/incidents", f"{prefix}/v1/admin/%2fx",
        ):
            assert shop.get(bad, headers=_bearer(env, "education", "admin")).status_code == 404, bad

        # Non-ecommerce listeners never serve the prefixed proxy route.
        assert edu.get(f"{prefix}/ui/auth-config").status_code == 404
        assert labs.get(f"{prefix}/ui/auth-config").status_code == 404

    # Legacy ecommerce-only launcher returns 404 for the education prefix.
    legacy = WorkspaceServer(prepare_workspaces([PROFILES[0]], tmp_path / "legacy", dist, env))
    with _client(legacy, 8011) as legacy_shop:
        assert legacy_shop.get("/ui/auth-config").status_code == 200
        assert legacy_shop.get(f"{prefix}/ui/auth-config").status_code == 404


def test_ecommerce_profile_defaults_and_optional_telemetry_ports(tmp_path):
    dist, env = tmp_path / "dist", _env()
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")

    # Old profile without telemetry ports uses defaults 9092 / 16688.
    default_bindings = prepare_workspaces([PROFILES[0]], tmp_path / "default", dist, env)
    _, default_settings = default_bindings[8011]
    assert default_settings.admin_endpoints_enabled is True
    assert default_settings.admin_database_path == str((tmp_path / "default" / "ecommerce" / "admin.db").resolve())
    assert default_settings.admin_prometheus_url == "http://127.0.0.1:9092"
    assert default_settings.admin_jaeger_url == "http://127.0.0.1:16688"

    # Optional telemetry ports in profile override defaults.
    custom = {**PROFILES[0], "prometheus_port": 19091, "jaeger_port": 16681}
    custom_bindings = prepare_workspaces([custom], tmp_path / "custom", dist, env)
    _, custom_settings = custom_bindings[8011]
    assert custom_settings.admin_prometheus_url == "http://127.0.0.1:19091"
    assert custom_settings.admin_jaeger_url == "http://127.0.0.1:16681"
