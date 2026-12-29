"""Authorization, opt-in and failed model admission without fabricated predictions."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import secrets
import sys
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import httpx

from sentinelops.admin import latency_routes
from sentinelops.admin.migration import prepare_pair
from sentinelops.admin.registry import AdminServiceRegistry
from sentinelops.api import create_app
from sentinelops.api_http import ApiError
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


def _setup_latency_app(tmp_path, monkeypatch, provider, clock=None):
    db = tmp_path / "admin.db"
    prepare_pair(db)
    registry = AdminServiceRegistry(db, endpoints_enabled=True)
    alpha = registry.save_endpoint(
        {"name": "alpha", "method": "GET", "route": "/alpha", "p95_ms": 200, "error_rate_pct": 1.0,
         "enabled": True, "revision": 0}, actor="op")
    beta = registry.save_endpoint(
        {"name": "beta", "method": "GET", "route": "/beta", "p95_ms": 200, "error_rate_pct": 1.0,
         "enabled": True, "revision": 0}, actor="op")
    if clock is not None:
        class FakeDateTime:
            @staticmethod
            def now(tz=None):
                return clock["now"] if tz is None else clock["now"].astimezone(tz)

        monkeypatch.setattr(latency_routes, "datetime", FakeDateTime)

    state_lock = threading.Lock()
    stats = {"load_calls": 0, "predict_calls": 0, "active_predict": 0, "max_active_predict": 0}
    bundle = ({"provenance": {"config": {"baseline": {"min_minutes": 1}, "window_minutes": 1}}}, object(), object())

    def load_external_bundle(_path):
        with state_lock:
            stats["load_calls"] += 1
        return bundle

    def latest_prediction(_bundle, _lane_b, _endpoint_id, _observations):
        with state_lock:
            stats["predict_calls"] += 1
            stats["active_predict"] += 1
            stats["max_active_predict"] = max(stats["max_active_predict"], stats["active_predict"])
        try:
            return {"risk_state": "watch", "xgboost_score": 0.42, "lane_b": {"adsketch_flag": False}}
        finally:
            with state_lock:
                stats["active_predict"] -= 1

    fake_model = SimpleNamespace(
        load_external_bundle=load_external_bundle,
        load_lane_b=lambda _root: None,
        latest_prediction=latest_prediction,
        describe=lambda result, _bundle, _lane_b: result,
    )
    monkeypatch.setitem(sys.modules, "sentinelops.admin.latency_model", fake_model)

    settings = Settings(admin_enabled=True, admin_endpoints_enabled=True, admin_database_path=str(db),
                        admin_prometheus_url="http://127.0.0.1:9090", external_ml_bundle=str(tmp_path),
                        external_lane_b_root=str(tmp_path), operator_token=secrets.token_urlsafe(),
                        admin_token=secrets.token_urlsafe())
    app = FastAPI()

    @app.exception_handler(ApiError)
    async def api_error(_request, exc):
        return JSONResponse(status_code=exc.status, content={"code": exc.code, "message": exc.message})

    latency_routes.install_latency_routes(app, settings, registry, provider, lambda: "op")
    return app, registry, alpha, beta, stats


class _FakeProvider:
    watermark_seconds = 30

    def __init__(self, hooks=None):
        self.calls = []
        self.hooks = hooks or {}

    async def latency_history(self, name, method, route, *, effective_at, end):
        self.calls.append((name, end.isoformat()))
        if hook := self.hooks.get(name):
            await hook()
        bucket = int(end.timestamp()) // 60
        return {bucket - 1: (12.0, 1.0), bucket: (15.0, 1.0)}


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def test_valid_cache_hit_bypasses_other_endpoint_collect(tmp_path, monkeypatch):
    async def run():
        clock = {"now": datetime(2026, 12, 29, 12, 1, 40, tzinfo=timezone.utc)}
        alpha_started = asyncio.Event()
        alpha_release = asyncio.Event()

        async def block_alpha():
            alpha_started.set()
            await alpha_release.wait()

        provider = _FakeProvider({"alpha": block_alpha})
        app, _registry, alpha, beta, stats = _setup_latency_app(tmp_path, monkeypatch, provider, clock)
        root = "/v1/operations/latency-signals"
        async with _client(app) as client:
            warm = await client.get(f"{root}/{beta['endpoint_id']}")
            assert warm.status_code == 200
            assert warm.json()["prediction"]["risk_state"] == "watch"
            assert len(provider.calls) == 1 and stats["load_calls"] == 1

            task_a = asyncio.create_task(client.get(f"{root}/{alpha['endpoint_id']}"))
            await asyncio.wait_for(alpha_started.wait(), timeout=2.0)

            hit = await asyncio.wait_for(client.get(f"{root}/{beta['endpoint_id']}"), timeout=1.0)
            assert hit.status_code == 200
            assert hit.json()["revision"] == beta["revision"]
            assert hit.json()["prediction"]["risk_state"] == "watch"
            assert not alpha_release.is_set()
            assert [name for name, _ in provider.calls].count("beta") == 1
            assert stats["predict_calls"] == 1

            clock["now"] = datetime(2026, 12, 29, 12, 2, 10, tzinfo=timezone.utc)
            expired = await asyncio.wait_for(client.get(f"{root}/{beta['endpoint_id']}"), timeout=1.0)
            assert expired.status_code == 200
            assert expired.json()["prediction"]["risk_state"] is None
            assert expired.json()["prediction"]["xgboost_score"] is None
            assert [name for name, _ in provider.calls].count("beta") == 1

            alpha_release.set()
            res_a = await asyncio.wait_for(task_a, timeout=2.0)
            assert res_a.status_code == 200
            assert stats["load_calls"] == 1 and stats["max_active_predict"] == 1

    asyncio.run(run())


def test_revision_change_and_expiry_boundary_invalidate_cache_hit(tmp_path, monkeypatch):
    async def run():
        clock = {"now": datetime(2026, 12, 29, 12, 1, 40, tzinfo=timezone.utc)}
        alpha_started = asyncio.Event()
        alpha_release = asyncio.Event()
        stale_rev_checked = asyncio.Event()
        loop = asyncio.get_running_loop()

        async def block_alpha():
            alpha_started.set()
            await alpha_release.wait()

        provider = _FakeProvider({"alpha": block_alpha})
        app, registry, alpha, beta, _stats = _setup_latency_app(tmp_path, monkeypatch, provider, clock)
        root = "/v1/operations/latency-signals"
        orig_current = registry.current_revision_at
        expire_on_check = {"enabled": False}

        def wrapped_current(name, revision):
            result = orig_current(name, revision)
            if expire_on_check["enabled"]:
                clock["now"] = datetime(2026, 12, 29, 12, 2, 5, tzinfo=timezone.utc)
            if name == beta["endpoint_id"] and revision == 1 and result is None:
                loop.call_soon_threadsafe(stale_rev_checked.set)
            return result

        monkeypatch.setattr(registry, "current_revision_at", wrapped_current)

        async with _client(app) as client:
            assert (await client.get(f"{root}/{beta['endpoint_id']}")).status_code == 200

            expire_on_check["enabled"] = True
            crossed = await client.get(f"{root}/{beta['endpoint_id']}")
            expire_on_check["enabled"] = False
            assert crossed.status_code == 200
            assert crossed.json()["prediction"]["risk_state"] is None
            assert crossed.json()["prediction"]["xgboost_score"] is None
            assert [name for name, _ in provider.calls].count("beta") == 1

            clock["now"] = datetime(2026, 12, 29, 12, 2, 40, tzinfo=timezone.utc)
            rolled = await client.get(f"{root}/{beta['endpoint_id']}")
            assert rolled.status_code == 200
            assert rolled.json()["end_utc"] == "2026-12-29T12:02:00+00:00"
            assert rolled.json()["prediction"]["risk_state"] == "watch"
            assert [name for name, _ in provider.calls].count("beta") == 2

            updated = registry.save_endpoint(
                {"name": "beta", "method": "GET", "route": "/beta", "p95_ms": 250, "error_rate_pct": 1.0,
                 "enabled": True, "revision": beta["revision"]}, actor="op")
            assert updated["revision"] == 2

            task_a = asyncio.create_task(client.get(f"{root}/{alpha['endpoint_id']}"))
            await asyncio.wait_for(alpha_started.wait(), timeout=2.0)

            task_b = asyncio.create_task(client.get(f"{root}/{beta['endpoint_id']}"))
            await asyncio.wait_for(stale_rev_checked.wait(), timeout=2.0)
            assert not task_b.done()

            alpha_release.set()
            res_a, res_b = await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=2.0)
            assert res_a.status_code == 200 and res_b.status_code == 200
            assert res_b.json()["revision"] == 2

    asyncio.run(run())


def test_concurrent_misses_load_models_once_and_serialize_inference(tmp_path, monkeypatch):
    async def run():
        clock = {"now": datetime(2026, 12, 29, 12, 1, 40, tzinfo=timezone.utc)}
        alpha_started = asyncio.Event()
        alpha_release = asyncio.Event()
        beta_started = asyncio.Event()

        async def block_alpha():
            alpha_started.set()
            await alpha_release.wait()

        async def mark_beta():
            beta_started.set()

        provider = _FakeProvider({"alpha": block_alpha, "beta": mark_beta})
        app, _registry, alpha, beta, stats = _setup_latency_app(tmp_path, monkeypatch, provider, clock)
        root = "/v1/operations/latency-signals"
        async with _client(app) as client:
            task_a = asyncio.create_task(client.get(f"{root}/{alpha['endpoint_id']}"))
            await asyncio.wait_for(alpha_started.wait(), timeout=2.0)
            task_b = asyncio.create_task(client.get(f"{root}/{beta['endpoint_id']}"))
            task_a2 = asyncio.create_task(client.get(f"{root}/{alpha['endpoint_id']}"))
            await asyncio.sleep(0)
            assert not beta_started.is_set() and not task_b.done() and not task_a2.done()

            alpha_release.set()
            res_a, res_b, res_a2 = await asyncio.wait_for(asyncio.gather(task_a, task_b, task_a2), timeout=2.0)
            assert res_a.status_code == res_b.status_code == res_a2.status_code == 200
            assert stats["load_calls"] == 1
            assert stats["max_active_predict"] == 1
            assert [name for name, _ in provider.calls].count("alpha") == 1
            assert [name for name, _ in provider.calls].count("beta") == 1

    asyncio.run(run())


def test_cache_hit_path_respects_timeout(tmp_path, monkeypatch):
    async def run():
        clock = {"now": datetime(2026, 12, 29, 12, 1, 40, tzinfo=timezone.utc)}
        provider = _FakeProvider()
        app, registry, _alpha, beta, _stats = _setup_latency_app(tmp_path, monkeypatch, provider, clock)
        root = "/v1/operations/latency-signals"
        release = threading.Event()
        real_timeout = asyncio.timeout
        monkeypatch.setattr(
            latency_routes, "asyncio",
            SimpleNamespace(Lock=asyncio.Lock, sleep=asyncio.sleep, timeout=lambda _s: real_timeout(0.05)),
        )
        orig_current = registry.current_revision_at

        async with _client(app) as client:
            assert (await client.get(f"{root}/{beta['endpoint_id']}")).status_code == 200

            def blocked_current(name, revision):
                release.wait(timeout=2.0)
                return orig_current(name, revision)

            monkeypatch.setattr(registry, "current_revision_at", blocked_current)
            try:
                response = await client.get(f"{root}/{beta['endpoint_id']}")
                assert response.status_code == 503 and response.json()["code"] == "signal_unavailable"
            finally:
                release.set()

    asyncio.run(run())
