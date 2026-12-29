"""Multi-endpoint API, SLO isolation and offline upgrade safety."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import pytest

from sentinelops.admin.evaluation import DynamicSloEvaluator
from sentinelops.admin.migration import can_rollback, prepare_pair, slo_path
from sentinelops.admin.registry import AdminServiceRegistry, RegistryIntegrityError, ServiceConflict
from sentinelops.admin.runtime import DynamicSloRuntime
from sentinelops.api import create_app
from sentinelops.api_settings import Settings
from sentinelops.telemetry.core import timestamp

BASE = datetime(2026, 12, 27, 4, 0, tzinfo=timezone.utc)
SERVICE = "student-api"
CONFIG = dict(name=SERVICE, method="GET", route="/courses", p95_ms=250, error_rate_pct=3, enabled=True)
ADMIN, OPERATOR = "a" * 40, "o" * 40
AUTH = {"Authorization": "Bearer " + ADMIN}
PATH = "/v1/admin/endpoints"


def at(minute):
    return timestamp(BASE + timedelta(minutes=minute))


def bucket(minute, fail=False):
    return {"end_at": at(minute), "requests": 60, "errors": 20 if fail else 0, "p95_ms": 50}


def test_external_only_requires_standalone_endpoint_runtime(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    settings = Settings(admin_enabled=True, admin_endpoints_enabled=True, operator_token=OPERATOR,
                        admin_database_path=str(target), admin_prometheus_url="http://127.0.0.1:9090")
    for repository in (None, object()):
        with TestClient(create_app(settings, repository=repository)) as api:
            config = api.get("/ui/auth-config").json()
            assert config["external_incidents_enabled"]
            assert config.get("external_only", False) is (repository is None)


def test_api_isolation_revision_history_and_legacy_guard(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    settings = Settings(admin_enabled=True, admin_endpoints_enabled=True, admin_token=ADMIN,
                        operator_token=OPERATOR, admin_database_path=str(target))
    with TestClient(create_app(settings)) as api:
        assert api.get("/ui/auth-config").json()["endpoints_enabled"]
        assert api.get(PATH).status_code == 401
        assert api.post(PATH, headers={"Authorization": "Bearer " + OPERATOR}, json=CONFIG).status_code == 403
        assert api.post(PATH, headers=AUTH, json={**CONFIG, "revision": 0}).status_code == 422
        response = api.post(PATH, headers=AUTH, json=CONFIG)
        assert response.status_code == 201 and response.headers["etag"] == '"1"'
        key = response.json()["endpoint_id"]
        assert api.post(PATH, headers=AUTH, json=CONFIG).status_code == 409
        old = "/v1/admin/services/" + SERVICE
        assert api.put(old, headers=AUTH, json=dict(CONFIG, revision=1)).json()["revision"] == 2
        for change in ({"method": "POST"}, {"route": "/courses/"}):
            assert api.post(PATH, headers=AUTH, json={**CONFIG, **change}).status_code == 201
        page = api.get(PATH + "?limit=2", headers=AUTH).json()
        assert page["total"] == 3 and len(page["items"]) == 2
        assert len(api.get(PATH + "?offset=2", headers=AUTH).json()["items"]) == 1
        assert api.put(old, headers=AUTH, json=dict(CONFIG, revision=2)).status_code == 409
        assert api.get(old + "/history", headers=AUTH).status_code == 409
        assert api.get("/v1/admin/services", headers=AUTH).status_code == 409
        url = PATH + "/" + key
        h = {**AUTH, "If-Match": '"2"'}
        body = dict(CONFIG, endpoint_id=key, enabled=False)
        assert api.put(url, headers=AUTH, json=body).status_code == 428
        assert api.put(url, headers=h, json={**body, "route": "/other"}).status_code == 409
        assert api.put(url, headers=h, json=body).headers["etag"] == '"3"'
        assert api.put(url, headers=h, json=body).status_code == 412
        history = api.get(url + "/history?limit=2", headers=AUTH).json()
        assert [x["revision"] for x in history["items"]] == [3, 2]
        assert history["next_after_revision"] == 2
        page = api.get(url + "/history?after_revision=2", headers=AUTH).json()
        assert page["next_after_revision"] is None
        original = page["items"][0]["config"]
        assert original.pop("revision") == 1
        restored = api.put(url, headers={**AUTH, "If-Match": '"3"'}, json=original).json()
        assert restored == {**CONFIG, "revision": 4, "endpoint_id": key}


def test_concurrent_write_only_one_revision_wins(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    reg = AdminServiceRegistry(target, endpoints_enabled=True)
    reg.save_endpoint(dict(CONFIG, revision=0), actor="author")

    def save(p95):
        other = AdminServiceRegistry(target, endpoints_enabled=True)
        try:
            return other.save_endpoint(dict(CONFIG, p95_ms=p95, revision=1), actor="editor")["revision"]
        except ServiceConflict:
            return -1

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, [200, 300])) == [-1, 2]


def test_independent_runtime_and_recovery_after_restart(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    reg = AdminServiceRegistry(target, endpoints_enabled=True)
    configs = [dict(CONFIG, revision=0, **change) for change in ({}, {"route": "/grades"}, {"method": "POST"})]
    keys = [reg.save_endpoint(x, actor="operator", at=at(0))["endpoint_id"] for x in configs]

    class Provider:
        async def buckets(self, name, method, route):
            return [bucket(i, route == "/courses" and (i <= 2 or method == "POST")) for i in (minute-1, minute)]

    async def cycle():
        async with DynamicSloRuntime(
            db_path=slo_path(target), registry=reg, provider=Provider(),
            poll_interval_seconds=None, clock=lambda: BASE + timedelta(minutes=minute),
        ) as runtime:
            result = await runtime.run_once()
            assert not result["errors"] and set(result["services"]) == set(keys)
            return {item["endpoint_id"]: item for item in runtime.list_incidents()["items"]}

    minute = 2
    first = asyncio.run(cycle())
    assert set(first) == {keys[0], keys[2]}
    reg.save_endpoint(dict(configs[2], enabled=False, revision=1), actor="operator", at=at(2))
    minute = 4
    second = asyncio.run(cycle())
    assert second[keys[0]]["status"] == "recovered"
    assert second[keys[2]]["status"] == "open"
    with DynamicSloEvaluator(slo_path(target), pair_id=reg.pair_id) as evaluator:
        incident = second[keys[0]]["incident_id"]
        first_page = evaluator.get_incident(incident, limit=2)
        assert first_page["next_after_seq"] == 2
        rest = evaluator.get_incident(incident, after_seq=2)
        assert rest["next_after_seq"] is None and rest["evidence"][0]["seq"] == 3
        assert len(rest["evidence"]) + 2 == rest["evidence_count"]


def seed_legacy(source: Path):
    legacy = AdminServiceRegistry(source)
    legacy.put_service(SERVICE, dict(CONFIG, revision=0), actor="a", at=at(0))
    grades = legacy.put_service(SERVICE, dict(CONFIG, route="/grades", revision=1), actor="a", at=at(1))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        incident, = evaluator.evaluate_buckets(grades, [bucket(2, True), bucket(3, True)])["opened_incidents"]
    # A-B-A, with the polling worker behind by one revision.
    legacy.put_service(SERVICE, dict(CONFIG, revision=2), actor="a", at=at(3))
    return incident


def test_migration_preserves_paused_evidence_and_blocks_slo_only_rollback(tmp_path):
    source, target = tmp_path / "p1.db", tmp_path / "p2.db"
    incident = seed_legacy(source)
    pair = prepare_pair(target, source)
    assert prepare_pair(target, source) == pair
    with pytest.raises(RegistryIntegrityError):
        AdminServiceRegistry(source, endpoints_enabled=True)
    with pytest.raises(RegistryIntegrityError):
        AdminServiceRegistry(target).check_ready()
    with pytest.raises(ValueError):
        DynamicSloEvaluator(slo_path(target))
    reg = AdminServiceRegistry(target, endpoints_enabled=True)
    courses, grades = reg.list_endpoints()["items"]
    assert courses["enabled"] and courses["revision"] == 3
    assert not grades["enabled"] and grades["revision"] == 4
    assert reg.endpoint_history(grades["endpoint_id"])["items"][0]["actor"] == "migration_pause"
    with DynamicSloEvaluator(slo_path(target), pair_id=pair) as ev:
        detail = ev.get_incident(incident)
        assert detail["status"] == "open" and detail["endpoint_id"] == grades["endpoint_id"]
        assert sum(e["kind"] == "service_disabled" for e in detail["evidence"]) == 1
        assert detail["last_revision"] == 4
    assert can_rollback(target)
    with closing(sqlite3.connect(slo_path(target))) as db:
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = slo_path(target).read_bytes()
        db.execute("UPDATE episodes SET recovery_buckets=recovery_buckets+1")
        db.commit()
        assert slo_path(target).read_bytes() == before and not can_rollback(target)
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert not can_rollback(target)
    assert AdminServiceRegistry(source).list_services() == [dict(CONFIG, revision=3)]


@pytest.mark.parametrize("corrupt", ["orphan", "ahead", "history"])
def test_upgrade_fails_closed_without_publishing(tmp_path, corrupt):
    src, dst = tmp_path / "src.db", tmp_path / "dst.db"
    seed_legacy(src)
    with closing(sqlite3.connect(slo_path(src) if corrupt == "ahead" else src)) as db:
        db.execute({
            "orphan": "DELETE FROM admin_service_history",
            "ahead": "UPDATE episodes SET last_revision=4",
            "history": "DELETE FROM admin_service_history WHERE revision=2",
        }[corrupt])
        db.commit()
    with pytest.raises(RegistryIntegrityError):
        prepare_pair(dst, src)
    assert not dst.exists() and not slo_path(dst).exists()


def test_rollback_blocks_changed_admin_missing_manifest_and_swapped_slo(tmp_path):
    source, target = tmp_path / "old.db", tmp_path / "new.db"
    AdminServiceRegistry(source).check_ready()
    prepare_pair(target, source)
    assert can_rollback(target)
    AdminServiceRegistry(target, endpoints_enabled=True).save_endpoint(dict(CONFIG, revision=0), actor="a")
    assert not can_rollback(target)
    another = tmp_path / "other.db"
    prepare_pair(another)
    slo_path(another).replace(slo_path(target))
    with pytest.raises(RegistryIntegrityError):
        AdminServiceRegistry(target, endpoints_enabled=True)
    assert not can_rollback(target)
    target.with_name(target.name + ".pair.json").rename(tmp_path / "moved.json")
    with pytest.raises(RegistryIntegrityError):
        AdminServiceRegistry(target, endpoints_enabled=True)


def test_one_slow_endpoint_does_not_hold_up_others(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    registry = AdminServiceRegistry(target, endpoints_enabled=True)
    ids = [registry.save_endpoint(dict(CONFIG, route=f"/route{i}", revision=0), actor="a", at=at(0))["endpoint_id"]
           for i in range(6)]

    class Provider:
        pending = peak = 0

        async def buckets(self, name, method, route):
            self.pending += 1
            self.peak = max(self.peak, self.pending)
            try:
                if route == "/route0":
                    await asyncio.wait_for(self.release.wait(), timeout=3)
                    raise TimeoutError("source unavailable")
                await asyncio.sleep(.01)
                if route == "/route5":
                    self.release.set()
                return [bucket(1, True), bucket(2, True)]
            finally:
                self.pending -= 1

    async def run():
        provider = Provider()
        provider.release = asyncio.Event()
        async with DynamicSloRuntime(db_path=slo_path(target), registry=registry, provider=provider,
                                     poll_interval_seconds=None, clock=lambda: BASE + timedelta(minutes=2)) as runtime:
            result = await runtime.run_once()
            assert result["errors"] == {ids[0]: "TimeoutError: source unavailable"}
            assert 1 < provider.peak <= 4 and runtime.list_incidents()["total"] == 5

    asyncio.run(run())
