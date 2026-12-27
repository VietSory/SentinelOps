"""Authorization, opt-in and failed model admission without fabricated predictions."""
from dataclasses import replace
import secrets

from fastapi.testclient import TestClient

from sentinelops.admin.migration import prepare_pair
from sentinelops.api import create_app
from sentinelops.api_settings import Settings


def test_signal_routes_require_both_paths_and_operator(tmp_path):
    db = tmp_path / "admin.db"
    prepare_pair(db)
    settings = Settings(admin_enabled=True, admin_endpoints_enabled=True,
                        admin_database_path=str(db), admin_prometheus_url="http://127.0.0.1:9090",
                        operator_token=secrets.token_urlsafe(), admin_token=secrets.token_urlsafe())
    root = "/v1/operations/latency-signals"
    operator = {"Authorization": "Bearer " + settings.operator_token}
    admin = {"Authorization": "Bearer " + settings.admin_token}
    for config in (settings, replace(settings, external_ml_bundle=str(tmp_path))):
        with TestClient(create_app(settings=config)) as client:
            assert "latency_signals_enabled" not in client.get("/ui/auth-config").json()
            assert client.get(root, headers=operator).status_code == 404
    configured = replace(settings, external_ml_bundle=str(tmp_path), external_lane_b_root=str(tmp_path))
    with TestClient(create_app(settings=configured)) as client:
        payload = client.get("/ui/auth-config").json()
        assert payload["latency_signals_enabled"] is True and str(tmp_path) not in str(payload)
        for path in (root, root + "/ep-" + "a" * 32):
            assert client.get(path).status_code == 401
            assert client.get(path, headers=admin).status_code == 401
            assert client.post(path, headers=operator).status_code == 405
        assert client.get(root, headers=operator).json() == {"items": []}
        result = client.get(path, headers=operator)
        assert result.status_code == 503 and result.json()["code"] == "model_unavailable"
        assert str(tmp_path) not in result.text
