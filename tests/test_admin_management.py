"""Integration tests for unified workspace management, logical child spaces, preferences, and audit APIs."""
from __future__ import annotations

from contextlib import contextmanager

from fastapi.testclient import TestClient

from sentinelops.workspaces import WorkspaceServer, prepare_workspaces

PROFILES = [
    {"id": "ecommerce", "name": "E-commerce", "kind": "ecommerce", "port": 8011},
    {"id": "education", "name": "Education", "kind": "education", "port": 8012, "prometheus_port": 19092, "jaeger_port": 16682},
]
ENDPOINT = {
    "name": "space-orders-api",
    "method": "GET",
    "route": "/v1/space/orders",
    "p95_ms": 250.0,
    "error_rate_pct": 2.0,
    "enabled": True,
}
AUDIT_KEYS = {"at", "actor", "revision", "resource", "before", "after"}


def _env() -> dict[str, str]:
    env = {}
    for item in PROFILES:
        prefix = "SENTINELOPS_" + item["id"].upper() + "_"
        env[prefix + "ADMIN_TOKEN"] = f"fixture-{item['id']}-admin-" + "a" * 32
        env[prefix + "OPERATOR_TOKEN"] = f"fixture-{item['id']}-operator-" + "o" * 32
    return env


def _bearer(env: dict[str, str], ws_id: str, role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {env[f'SENTINELOPS_{ws_id.upper()}_{role.upper()}_TOKEN']}"}


def _client(server: WorkspaceServer, port: int) -> TestClient:
    return TestClient(server, base_url=f"http://127.0.0.1:{port}")


@contextmanager
def _open_clients(server: WorkspaceServer):
    with _client(server, 8011) as shop:
        edu = _client(server, 8012)
        try:
            yield shop, edu
        finally:
            edu.close()


def _make_dist(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    return dist


def test_parent_auth_config_spaces_crud_child_isolation_and_restart(tmp_path):
    root, dist, env = tmp_path / "data", _make_dist(tmp_path), _env()
    server = WorkspaceServer(prepare_workspaces(PROFILES, root, dist, env))

    with _open_clients(server) as (shop, edu):
        # Parent auth-config exposes management_enabled and active spaces.
        cfg = shop.get("/ui/auth-config").json()
        assert cfg["management_enabled"] is True
        assert cfg["spaces"] == []

        # Create a logical child space under ecommerce.
        created = shop.post(
            "/v1/admin/spaces",
            headers=_bearer(env, "ecommerce", "admin"),
            json={"slug": "lab-one", "name": "Lab One"},
        )
        assert created.status_code == 200
        space = created.json()
        space_id = space["id"]
        assert space["parent_id"] == "ecommerce"
        assert space["name"] == "Lab One"
        assert space["revision"] == 1
        assert space["archived"] is False

        # Active child appears in parent auth-config.
        cfg_after = shop.get("/ui/auth-config").json()
        assert [row["id"] for row in cfg_after["spaces"]] == [space_id]

        # Rename child space and reject stale revision with 409.
        renamed = shop.put(
            f"/v1/admin/spaces/{space_id}",
            headers=_bearer(env, "ecommerce", "admin"),
            json={"revision": 1, "name": "Lab One Renamed", "archived": False},
        )
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "Lab One Renamed"
        assert renamed.json()["revision"] == 2
        stale = shop.put(
            f"/v1/admin/spaces/{space_id}",
            headers=_bearer(env, "ecommerce", "admin"),
            json={"revision": 1, "name": "Stale", "archived": False},
        )
        assert stale.status_code == 409

        # Child workspace metadata available to both admin and operator roles.
        ws_admin = shop.get(f"/v1/admin/space/{space_id}/workspace", headers=_bearer(env, "ecommerce", "admin"))
        ws_ops = shop.get(f"/v1/operations/space/{space_id}/workspace", headers=_bearer(env, "ecommerce", "operator"))
        assert ws_admin.status_code == 200 and ws_admin.json()["id"] == space_id
        assert ws_ops.status_code == 200 and ws_ops.json()["id"] == space_id

        # No nested spaces inside a child space.
        assert shop.get(f"/v1/admin/space/{space_id}/spaces", headers=_bearer(env, "ecommerce", "admin")).status_code == 404
        assert shop.post(
            f"/v1/admin/space/{space_id}/spaces",
            headers=_bearer(env, "ecommerce", "admin"),
            json={"slug": "nested", "name": "Nested"},
        ).status_code == 404

        # No cross-parent access from education listener or education credentials.
        assert edu.get(f"/v1/admin/space/{space_id}/workspace", headers=_bearer(env, "education", "admin")).status_code == 404
        assert edu.get(f"/v1/admin/space/{space_id}/endpoints", headers=_bearer(env, "education", "admin")).status_code == 404
        assert shop.get(f"/v1/admin/space/{space_id}/workspace", headers=_bearer(env, "education", "admin")).status_code == 401

        # Child endpoint CRUD stays isolated from parent ecommerce endpoints.
        ep_create = shop.post(
            f"/v1/admin/space/{space_id}/endpoints",
            headers=_bearer(env, "ecommerce", "admin"),
            json=ENDPOINT,
        )
        assert ep_create.status_code == 201
        ep_id = ep_create.json()["endpoint_id"]
        assert ep_create.json()["revision"] == 1

        parent_eps = shop.get("/v1/admin/endpoints", headers=_bearer(env, "ecommerce", "admin")).json()["items"]
        assert ep_id not in {row["endpoint_id"] for row in parent_eps}

        ep_update = shop.put(
            f"/v1/admin/space/{space_id}/endpoints/{ep_id}",
            headers={**_bearer(env, "ecommerce", "admin"), "If-Match": '"1"'},
            json={**ENDPOINT, "endpoint_id": ep_id, "p95_ms": 180.0},
        )
        assert ep_update.status_code == 200 and ep_update.json()["revision"] == 2

        ep_list = shop.get(f"/v1/admin/space/{space_id}/endpoints", headers=_bearer(env, "ecommerce", "admin"))
        assert ep_list.status_code == 200
        assert len(ep_list.json()["items"]) == 1 and ep_list.json()["items"][0]["p95_ms"] == 180.0

        # Education spaces list never includes ecommerce's child space.
        edu_spaces = edu.get("/v1/admin/spaces", headers=_bearer(env, "education", "admin")).json()["items"]
        assert edu_spaces == []

    # Restart preserves child space metadata and child endpoint revisions.
    restarted = WorkspaceServer(prepare_workspaces(PROFILES, root, dist, env))
    with _open_clients(restarted) as (shop, _edu):
        child_eps = shop.get(f"/v1/admin/space/{space_id}/endpoints", headers=_bearer(env, "ecommerce", "admin")).json()["items"]
        assert len(child_eps) == 1 and child_eps[0]["revision"] == 2 and child_eps[0]["p95_ms"] == 180.0

        # Archive child space; workspace endpoints return 404 while GET /v1/admin/spaces still lists it.
        archived = shop.put(
            f"/v1/admin/spaces/{space_id}",
            headers=_bearer(env, "ecommerce", "admin"),
            json={"revision": 2, "name": "Lab One Renamed", "archived": True},
        )
        assert archived.status_code == 200 and archived.json()["archived"] is True

        all_spaces = shop.get("/v1/admin/spaces", headers=_bearer(env, "ecommerce", "admin")).json()["items"]
        assert any(row["id"] == space_id and row["archived"] is True for row in all_spaces)
        assert shop.get("/ui/auth-config").json()["spaces"] == []
        assert shop.get(f"/v1/admin/space/{space_id}/workspace", headers=_bearer(env, "ecommerce", "admin")).status_code == 404
        assert shop.get(f"/v1/operations/space/{space_id}/workspace", headers=_bearer(env, "ecommerce", "operator")).status_code == 404


        auth = _bearer(env, "ecommerce", "admin")
        pair = root / "ecommerce" / "spaces" / space_id / "admin.slo.db"
        held = pair.rename(pair.with_suffix(".offline"))
        restore = {"revision": 3, "name": "Lab One Renamed", "archived": False}
        assert shop.put(f"/v1/admin/spaces/{space_id}", headers=auth, json=restore).status_code == 503
        assert shop.get("/ui/auth-config").json()["spaces"] == []
        held.rename(pair)
        assert shop.put(f"/v1/admin/spaces/{space_id}", headers=auth, json=restore).status_code == 200
        assert shop.get(f"/v1/admin/space/{space_id}/endpoints", headers=auth).json()["items"] == child_eps
        assert shop.get(f"/v1/admin/space/{space_id}%2Fworkspace", headers=auth).status_code == 404


def test_source_status_handles_missing_and_malformed_samples():
    from sentinelops.admin.management import source_status

    metrics = {"status": "success", "data": {"result": [{"value": []}, None]}}
    assert source_status(metrics, {}) == {"prometheus": True, "otel": False, "jaeger": False}
    metrics["data"]["result"].append({"value": [123, "1"]})
    assert all(source_status(metrics, {"services": ["checkout-service"]}).values())


def test_preferences_and_audit_endpoints(tmp_path):
    root, dist, env = tmp_path / "data", _make_dist(tmp_path), _env()
    server = WorkspaceServer(prepare_workspaces(PROFILES, root, dist, env))

    with _open_clients(server) as (shop, _edu):
        # Auth gates apply to preferences and audit endpoints.
        assert shop.get("/v1/admin/preferences").status_code == 401
        assert shop.get("/v1/admin/audit").status_code == 401
        assert shop.get("/v1/admin/preferences", headers=_bearer(env, "ecommerce", "operator")).status_code == 403
        assert shop.get("/v1/admin/audit", headers=_bearer(env, "ecommerce", "operator")).status_code == 403

        # GET returns envelope with actor, oidc, sns_configured, connections, preferences.
        resp = shop.get("/v1/admin/preferences", headers=_bearer(env, "ecommerce", "admin"))
        assert resp.status_code == 200
        body = resp.json()
        assert {"actor", "oidc", "sns_configured", "connections", "preferences"} <= set(body)
        prefs = body["preferences"]
        assert prefs["revision"] == 1

        # PUT accepts bare preferences payload (not wrapped envelope).
        updated_payload = {
            **prefs,
            "sources": {**prefs["sources"], "otel": False},
        }
        put_resp = shop.put(
            "/v1/admin/preferences",
            headers=_bearer(env, "ecommerce", "admin"),
            json=updated_payload,
        )
        assert put_resp.status_code == 200
        assert put_resp.json()["preferences"]["revision"] == 2
        assert put_resp.json()["preferences"]["sources"]["otel"] is False

        # Audit returns merged newest-first items including preferences update.
        audit = shop.get("/v1/admin/audit", headers=_bearer(env, "ecommerce", "admin"))
        assert audit.status_code == 200
        items = audit.json()["items"]
        assert items and all(set(item) == AUDIT_KEYS for item in items)
        assert any(item["resource"] == "preferences" and item["revision"] == 2 for item in items)
        assert not any(item["resource"] == "workspace:education" for item in items)
