"""Tests for opt-in on-demand child space latency ML reusing a single shared model bundle."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from sentinelops.admin.migration import prepare_pair
from sentinelops.admin.telemetry import PrometheusAdminTelemetry, _latest_completed_bucket
from sentinelops.api import create_app
from sentinelops.api_settings import Settings
from sentinelops.workspace_directory import WorkspaceDirectory
from sentinelops.workspaces import Workspace

ADMIN_TOKEN = "fixture-admin-" + "a" * 32
OPERATOR_TOKEN = "fixture-operator-" + "o" * 32
ENDPOINT = {
    "name": "space-ml-api",
    "method": "GET",
    "route": "/v1/space/items",
    "p95_ms": 250.0,
    "error_rate_pct": 2.0,
    "enabled": True,
}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _fake_bundle():
    manifest = {
        "model_version": "shadow-test-v1",
        "thresholds": {"isolation_forest": 0.5},
        "risk_thresholds": {"watch": 0.4, "degrading": 0.7},
        "provenance": {
            "config": {
                "baseline": {"min_minutes": 1},
                "window_minutes": 1,
                "serving": {"breach_latency_ms": 500},
            }
        },
    }
    return (manifest, object(), object()), None


def _build_app(tmp_path: Path, *, with_models: bool):
    admin_db = tmp_path / "admin.db"
    prepare_pair(admin_db)
    directory = WorkspaceDirectory(
        tmp_path / "directory.db",
        [{"id": "education", "name": "Education", "kind": "education", "port": 8012}],
    )
    workspace = Workspace(directory, "education", "education", ("education",))
    kwargs = {}
    if with_models:
        kwargs = dict(
            external_ml_bundle=str(tmp_path / "bundle"),
            external_lane_b_root=str(tmp_path / "lane-b"),
        )
    settings = Settings(
        admin_enabled=True,
        admin_endpoints_enabled=True,
        admin_token=ADMIN_TOKEN,
        operator_token=OPERATOR_TOKEN,
        admin_database_path=str(admin_db),
        admin_prometheus_url="http://127.0.0.1:19092",
        admin_jaeger_url="http://127.0.0.1:16682",
        **kwargs,
    )
    return create_app(settings, workspace=workspace)


def test_child_space_latency_disabled_without_model_paths(tmp_path):
    app = _build_app(tmp_path, with_models=False)
    with TestClient(app, base_url="http://127.0.0.1:8012") as client:
        space = client.post(
            "/v1/admin/spaces",
            headers=_bearer(ADMIN_TOKEN),
            json={"slug": "no-ml", "name": "No ML"},
        )
        assert space.status_code == 200
        space_id = space.json()["id"]
        ep = client.post(
            f"/v1/admin/space/{space_id}/endpoints",
            headers=_bearer(ADMIN_TOKEN),
            json=ENDPOINT,
        )
        assert ep.status_code == 201
        ep_id = ep.json()["endpoint_id"]
        assert client.get(
            f"/v1/operations/space/{space_id}/latency-signals/{ep_id}",
            headers=_bearer(OPERATOR_TOKEN),
        ).status_code == 404
        assert "latency_signals_enabled" not in client.get("/ui/auth-config").json()


def test_child_spaces_share_model_bundle_namespace_cache_and_spawn_no_poll_tasks(tmp_path):
    load_calls = 0
    history_calls: list[str] = []

    def fake_load_models(_settings):
        nonlocal load_calls
        load_calls += 1
        return _fake_bundle()

    async def fake_latency_history(self, name, method, route, *, effective_at, end):
        history_calls.append(f"{name}:{method}:{route}")
        minute = int(end.timestamp()) // 60
        return {minute - 1: (100.0, 50.0), minute: (120.0, 55.0)}

    def fake_latest_prediction(bundle, lane_b, endpoint_id, observations):
        return {
            "minute": max(observations),
            "baseline_ms": 100.0,
            "if_percentile": 0.2,
            "if_raw": 0.1,
            "if_anomaly": False,
            "xgboost_score": 0.15,
            "risk_state": "normal",
            "lane_b": {"adsketch_flag": False, "combo_flag": False},
        }

    # Ensure endpoint effective_at precedes the observed minutes.
    past = datetime.now(timezone.utc) - timedelta(minutes=10)
    app = _build_app(tmp_path, with_models=True)

    with (
        patch("sentinelops.admin.latency_routes._load_models", side_effect=fake_load_models),
        patch.object(PrometheusAdminTelemetry, "latency_history", fake_latency_history),
        patch("sentinelops.admin.latency_model.latest_prediction", side_effect=fake_latest_prediction),
        patch("sentinelops.admin.latency_routes.utc_time", side_effect=lambda value: past if value and value.endswith("Z") and "T" in value else datetime.fromisoformat(value.replace("Z", "+00:00"))),
        TestClient(app, base_url="http://127.0.0.1:8012") as client,
    ):
        assert client.get("/ui/auth-config").json()["latency_signals_enabled"] is True

        # Count background latency poll tasks BEFORE creating child spaces.
        async def poll_task_names():
            return sorted(t.get_name() for t in asyncio.all_tasks() if "latency" in t.get_name())

        before_tasks = client.portal.call(poll_task_names)

        # Create parent endpoint + two child spaces registering the exact same endpoint_id.
        parent_ep = client.post("/v1/admin/endpoints", headers=_bearer(ADMIN_TOKEN), json=ENDPOINT)
        assert parent_ep.status_code == 201
        ep_id = parent_ep.json()["endpoint_id"]

        space_a = client.post("/v1/admin/spaces", headers=_bearer(ADMIN_TOKEN), json={"slug": "space-a", "name": "Space A"}).json()["id"]
        space_b = client.post("/v1/admin/spaces", headers=_bearer(ADMIN_TOKEN), json={"slug": "space-b", "name": "Space B"}).json()["id"]

        ep_a = client.post(f"/v1/admin/space/{space_a}/endpoints", headers=_bearer(ADMIN_TOKEN), json=ENDPOINT)
        ep_b = client.post(f"/v1/admin/space/{space_b}/endpoints", headers=_bearer(ADMIN_TOKEN), json={**ENDPOINT, "p95_ms": 400.0})
        assert ep_a.status_code == 201 and ep_b.status_code == 201
        assert ep_a.json()["endpoint_id"] == ep_id
        assert ep_b.json()["endpoint_id"] == ep_id

        # No new latency polling tasks were created for child spaces.
        after_tasks = client.portal.call(poll_task_names)
        assert after_tasks == before_tasks

        # Auth gates on child latency endpoint.
        assert client.get(f"/v1/operations/space/{space_a}/latency-signals/{ep_id}").status_code == 401
        assert client.get(f"/v1/operations/space/{space_a}/latency-signals/{ep_id}", headers=_bearer(ADMIN_TOKEN)).status_code == 401

        # On-demand read on parent + child A + child B loads the shared model bundle ONLY ONCE.
        parent_sig = client.get(f"/v1/operations/latency-signals/{ep_id}", headers=_bearer(OPERATOR_TOKEN))
        sig_a = client.get(f"/v1/operations/space/{space_a}/latency-signals/{ep_id}", headers=_bearer(OPERATOR_TOKEN))
        sig_b = client.get(f"/v1/operations/space/{space_b}/latency-signals/{ep_id}", headers=_bearer(OPERATOR_TOKEN))
        assert parent_sig.status_code == 200
        assert sig_a.status_code == 200
        assert sig_b.status_code == 200
        assert load_calls == 1
        assert parent_sig.json()["actions_allowed"] is False
        assert sig_a.json()["actions_allowed"] is False
        assert sig_b.json()["actions_allowed"] is False

        # Child list endpoint reflects cached fresh adsketch_flag without touching another space.
        list_a = client.get(f"/v1/operations/space/{space_a}/latency-signals", headers=_bearer(OPERATOR_TOKEN))
        assert list_a.status_code == 200
        assert list_a.json()["items"][0]["endpoint_id"] == ep_id
        assert list_a.json()["items"][0]["adsketch_flag"] is False


def test_workspace_health_is_read_only_scoped_and_revision_checked(tmp_path):
    app = _build_app(tmp_path, with_models=False)
    admin = _bearer(ADMIN_TOKEN)
    op = _bearer(OPERATOR_TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8012") as client:
        assert client.get("/ui/auth-config").json()["workspace_operations_enabled"]
        child = client.post("/v1/admin/spaces", headers=admin, json={"name": "Lab", "slug": "lab"}).json()["id"]
        endpoint = client.post("/v1/admin/endpoints", headers=admin, json=ENDPOINT).json()
        runtime = app.state.dynamic_slo_runtime
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        buckets = [
            {"end_at": (now-timedelta(minutes=delta)).isoformat(), "requests": 100,
             "errors": 5, "p95_ms": 900.0}
            for delta in (60, 1, 0)
        ]
        evaluator = runtime._require_evaluator()
        runtime._locked(evaluator.evaluate_buckets, endpoint, buckets, evaluated_at=now)
        health = "/v1/operations/endpoint-health"
        assert client.get(health).status_code == 401
        # Read just after the minute turns, with both ends of the hour represented.
        with patch.object(runtime, "_clock", return_value=now + timedelta(microseconds=1)):
            row = client.get(health, headers=op).json()["items"][0]
        assert row["minutes"][0]["end_at"] == now.isoformat().replace("+00:00", "Z")
        assert row["minutes"][0]["outcome"] == "breach"
        assert len(row["minutes"]) == 2
        assert client.get(f"/v1/operations/space/{child}/endpoint-health", headers=op).json()["items"] == []
        traces = f"{health}/{endpoint['endpoint_id']}/traces?revision=1"
        assert client.get(traces).status_code == 401
        assert client.get(traces.replace("/operations/", f"/operations/space/{child}/"), headers=op).status_code == 404
        assert client.get(traces.replace("revision=1", "revision=2"), headers=op).status_code == 404
        assert client.post(health, headers=admin).status_code == 405
        assert client.put(f"/v1/admin/endpoints/{endpoint['endpoint_id']}",
                          headers={**admin, "If-Match": '"1"'},
                          json={**ENDPOINT, "endpoint_id": endpoint["endpoint_id"], "p95_ms": 300}).status_code == 200
        assert client.get(health, headers=op).json()["items"][0]["minutes"] == []
