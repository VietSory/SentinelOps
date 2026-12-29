"""Phase 3 recovery tests: telemetry disconnect/reconnect, restart, and Phase 2 pair backup/restore."""
from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest

from sentinelops.admin.migration import _manifest, _snapshot, can_rollback, prepare_pair, slo_path, verify_pair
from sentinelops.admin.registry import AdminServiceRegistry, RegistryIntegrityError
from sentinelops.admin.runtime import DynamicSloRuntime
from sentinelops.admin.telemetry import DURATION_HISTOGRAM_BOUNDARIES_MS, PrometheusAdminTelemetry
from sentinelops.api import create_app
from sentinelops.api_settings import Settings
from sentinelops.telemetry.core import timestamp

ADMIN = "fixture-admin-" + "a" * 40
OPERATOR = "fixture-operator-" + "o" * 40
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN}"}
OPERATOR_HEADERS = {"Authorization": f"Bearer {OPERATOR}"}
ENROLL = {
    "name": "student-api",
    "method": "POST",
    "route": "/v1/student/enroll",
    "p95_ms": 200.0,
    "error_rate_pct": 5.0,
    "enabled": True,
}
GRADES = {**ENROLL, "method": "GET", "route": "/v1/student/grades"}


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: int) -> None:
        self.now += timedelta(minutes=minutes)


class ControllablePrometheus:
    """Prometheus MockTransport supporting online, connect_error, http_503, and collector_down modes."""

    def __init__(self) -> None:
        self.mode = "online"
        self.series: dict[tuple[str, str, str, str], tuple[int, int, bool]] = {}
        self.transport = httpx.MockTransport(self._handle)

    def put(self, cfg: dict[str, Any], end_at: str, *, requests: int = 60, errors: int = 0, slow: bool = False) -> None:
        self.series[(cfg["name"], cfg["method"], cfg["route"], end_at)] = (requests, errors, slow)

    def _vector(self, samples: list[tuple[dict[str, str], float]]) -> httpx.Response:
        return httpx.Response(200, json={
            "status": "success",
            "data": {"resultType": "vector", "result": [{"metric": k, "value": [1, str(v)]} for k, v in samples]},
        })

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.mode == "connect_error":
            raise httpx.ConnectError("connection refused", request=request)
        if self.mode == "http_503":
            return httpx.Response(503, text="prometheus unavailable")

        query = request.url.params["query"]
        end_at = timestamp(datetime.fromtimestamp(float(request.url.params["time"]), timezone.utc))
        if "min_over_time(up" in query:
            return self._vector([({}, 0.0 if self.mode == "collector_down" else 1.0)])
        if "count_over_time(up" in query:
            return self._vector([({}, 0.0 if self.mode == "collector_down" else 12.0)])
        if self.mode == "collector_down":
            return self._vector([])

        for (service, method, route, bucket_end), (requests, errors, slow) in self.series.items():
            if (bucket_end == end_at and f'service="{service}"' in query
                    and f'method="{method}"' in query and f'route="{route}"' in query):
                if "count_over_time(" in query:
                    return self._vector([({}, 12.0)])
                if 'status_code=~"5[0-9][0-9]"' in query:
                    return self._vector([({}, float(errors))])
                if "sum by (le)" in query:
                    target = 500.0 if slow else 75.0
                    hist = [({"le": str(b)}, float(requests if b >= target else 0)) for b in DURATION_HISTOGRAM_BOUNDARIES_MS]
                    return self._vector([*hist, ({"le": "+Inf"}, float(requests))])
                if "sum(increase(" in query:
                    return self._vector([({}, float(requests))])
        return self._vector([])


def _future_minute(minutes: int = 3) -> datetime:
    return datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=minutes)


@contextmanager
def _open_app(db_path: Path, prom: ControllablePrometheus, clock: FakeClock):
    """Run API/runtime/provider lifecycle, closing provider even if create_app fails."""
    provider = PrometheusAdminTelemetry(
        "http://prom.local:9090", transport=prom.transport, clock=clock, watermark_seconds=30, bucket_count=5,
    )
    try:
        app = create_app(
            Settings(
                environment="local",
                admin_enabled=True,
                admin_endpoints_enabled=True,
                admin_token=ADMIN,
                operator_token=OPERATOR,
                admin_database_path=str(db_path),
            ),
            admin_provider=provider,
        )
        runtime = app.state.dynamic_slo_runtime
        assert runtime is not None
        runtime._clock = clock
        runtime.poll_interval_seconds = None
        with TestClient(app) as api:
            yield api, runtime
        assert not runtime.running
    finally:
        asyncio.run(provider.aclose())


def _poll(api: TestClient, runtime: DynamicSloRuntime) -> dict[str, Any]:
    return api.portal.call(runtime.run_once)


def _register(api: TestClient, cfg: dict[str, Any]) -> dict[str, Any]:
    resp = api.post("/v1/admin/endpoints", headers=ADMIN_HEADERS, json=cfg)
    assert resp.status_code == 201
    return resp.json()


def _open_incident(
    api: TestClient,
    runtime: DynamicSloRuntime,
    prom: ControllablePrometheus,
    cfg: dict[str, Any],
    endpoint_id: str,
    start_minute: datetime,
    *,
    control: dict[str, Any] | None = None,
) -> str:
    for offset in (-1, 0):
        end_at = timestamp(start_minute + timedelta(minutes=offset))
        prom.put(cfg, end_at, errors=12, slow=True)
        if control is not None:
            prom.put(control, end_at)
    summary = _poll(api, runtime)
    assert summary["errors"] == {}
    opened = summary["services"][endpoint_id]["result"]["opened_incidents"]
    assert len(opened) == 1
    return opened[0]


def _get_incident(api: TestClient, inc_id: str) -> dict[str, Any]:
    resp = api.get(f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS)
    assert resp.status_code == 200
    return resp.json()


def _list_incidents(api: TestClient) -> dict[str, Any]:
    resp = api.get("/v1/operations/external-incidents", headers=OPERATOR_HEADERS)
    assert resp.status_code == 200
    return resp.json()


def _assert_evidence_continuity(detail: dict[str, Any], prefix: list[dict[str, Any]]) -> None:
    assert detail["evidence"][: len(prefix)] == prefix
    assert [ev["seq"] for ev in detail["evidence"]] == list(range(1, detail["evidence_count"] + 1))


def _copy_pair_offline(src_admin: Path, dst_admin: Path) -> None:
    """Copy a quiesced Phase 2 pair via SQLite backup + manifest without overwriting."""
    src_manifest, dst_manifest = _manifest(src_admin), _manifest(dst_admin)
    for path in (dst_admin, slo_path(dst_admin), dst_manifest):
        if path.exists():
            raise FileExistsError(f"refusing to overwrite existing path: {path}")
    dst_admin.parent.mkdir(parents=True, exist_ok=True)
    for src, dst in ((src_admin, dst_admin), (slo_path(src_admin), slo_path(dst_admin))):
        with closing(sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)) as src_conn:
            with closing(sqlite3.connect(dst)) as dst_conn:
                src_conn.backup(dst_conn)
                assert dst_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                assert dst_conn.execute("PRAGMA foreign_key_check").fetchone() is None
    with dst_manifest.open("x", encoding="utf-8") as out:
        out.write(src_manifest.read_text(encoding="utf-8"))


def _move_pair_aside(admin_db: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=False)
    for base in (admin_db, slo_path(admin_db)):
        for suffix in ("", "-wal", "-shm"):
            path = Path(f"{base}{suffix}")
            if path.exists():
                path.rename(dest_dir / path.name)
    _manifest(admin_db).rename(dest_dir / _manifest(admin_db).name)


def _sqlite_count(db_path: Path, query: str) -> int:
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return int(conn.execute(query).fetchone()[0])


def test_telemetry_disconnect_and_reconnect_preserve_incident_without_fake_recovery(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    start_minute = _future_minute()
    clock, prom = FakeClock(start_minute + timedelta(seconds=30)), ControllablePrometheus()

    with _open_app(target, prom, clock) as (api, runtime):
        enroll_id = _register(api, ENROLL)["endpoint_id"]
        grades_id = _register(api, GRADES)["endpoint_id"]
        inc_id = _open_incident(api, runtime, prom, ENROLL, enroll_id, start_minute, control=GRADES)

        # One healthy bucket -> recovering (1/2), still open.
        clock.advance(1)
        t1 = timestamp(start_minute + timedelta(minutes=1))
        prom.put(ENROLL, t1)
        prom.put(GRADES, t1)
        _poll(api, runtime)
        before_outage = _get_incident(api, inc_id)
        assert (before_outage["status"], before_outage["state"], before_outage["recovery_buckets"]) == (
            "open", "recovering", 1,
        )
        assert before_outage["endpoint_id"] == enroll_id

        # TCP error, HTTP 503, and collector down (up == 0) must not close or mutate the incident.
        for mode in ("connect_error", "http_503", "collector_down"):
            prom.mode = mode
            outage = _poll(api, runtime)
            if mode == "collector_down":
                assert outage["errors"] == {}
                assert outage["services"][enroll_id]["result"]["processed"] == 0
            else:
                assert outage["errors"][enroll_id].startswith("TelemetrySourceError:")
            assert _list_incidents(api)["total"] == 1
            assert _get_incident(api, inc_id) == before_outage

        # Reconnect after missing minute +2: gap resets streak so one healthy bucket stays open.
        prom.mode = "online"
        clock.advance(2)
        t3 = timestamp(start_minute + timedelta(minutes=3))
        prom.put(ENROLL, t3)
        prom.put(GRADES, t3)
        reconnect = _poll(api, runtime)
        assert reconnect["errors"] == {}
        assert reconnect["services"][enroll_id]["result"]["gaps"] == 1
        assert reconnect["services"][enroll_id]["result"]["skipped_duplicates"] >= 1
        assert reconnect["services"][enroll_id]["result"]["recovered_incidents"] == []

        after_reconnect = _get_incident(api, inc_id)
        assert (after_reconnect["status"], after_reconnect["state"], after_reconnect["recovery_buckets"]) == (
            "open", "recovering", 1,
        )
        assert any(ev["kind"] == "gap_detected" for ev in after_reconnect["evidence"])

        # Replaying at the same clock is idempotent.
        assert _poll(api, runtime)["services"][enroll_id]["result"]["processed"] == 0
        assert _get_incident(api, inc_id) == after_reconnect

        # Second consecutive healthy bucket recovers the exact same incident ID.
        clock.advance(1)
        t4 = timestamp(start_minute + timedelta(minutes=4))
        prom.put(ENROLL, t4)
        prom.put(GRADES, t4)
        assert _poll(api, runtime)["services"][enroll_id]["result"]["recovered_incidents"] == [inc_id]

        final_detail = _get_incident(api, inc_id)
        assert (final_detail["status"], final_detail["recovery_source"], final_detail["recovery_buckets"]) == (
            "recovered", "natural", 2,
        )
        assert final_detail["opened_revision"] == final_detail["recovered_revision"] == 1
        _assert_evidence_continuity(final_detail, before_outage["evidence"])
        assert api.get("/v1/admin/endpoints", headers=ADMIN_HEADERS).json()["total"] == 2
        listing = _list_incidents(api)
        assert listing["total"] == 1 and listing["items"][0]["endpoint_id"] == enroll_id != grades_id


def test_phase2_api_and_runtime_restart_preserve_ids_and_evidence(tmp_path):
    target = tmp_path / "admin.db"
    pair_id = prepare_pair(target)
    start_minute = _future_minute()
    clock, prom = FakeClock(start_minute + timedelta(seconds=30)), ControllablePrometheus()

    with _open_app(target, prom, clock) as (api, runtime):
        enroll_id = _register(api, ENROLL)["endpoint_id"]
        grades_id = _register(api, GRADES)["endpoint_id"]
        inc_id = _open_incident(api, runtime, prom, ENROLL, enroll_id, start_minute, control=GRADES)
        clock.advance(1)
        t1 = timestamp(start_minute + timedelta(minutes=1))
        prom.put(ENROLL, t1)
        prom.put(GRADES, t1)
        _poll(api, runtime)
        endpoints_before = api.get("/v1/admin/endpoints", headers=ADMIN_HEADERS).json()
        detail_before = _get_incident(api, inc_id)
        assert (detail_before["status"], detail_before["state"], detail_before["recovery_buckets"]) == (
            "open", "recovering", 1,
        )

    with _open_app(target, prom, clock) as (api, runtime):
        assert api.app.state.admin_registry.pair_id == pair_id
        assert api.get("/v1/admin/endpoints", headers=ADMIN_HEADERS).json() == endpoints_before
        assert _get_incident(api, inc_id) == detail_before

        # Replaying pre-restart buckets creates no duplicates and does not alter evidence.
        replay = _poll(api, runtime)["services"][enroll_id]["result"]
        assert replay["processed"] == 0 and replay["opened_incidents"] == []
        assert _get_incident(api, inc_id) == detail_before

        clock.advance(1)
        t2 = timestamp(start_minute + timedelta(minutes=2))
        prom.put(ENROLL, t2)
        prom.put(GRADES, t2)
        assert _poll(api, runtime)["services"][enroll_id]["result"]["recovered_incidents"] == [inc_id]

        detail_after = _get_incident(api, inc_id)
        assert detail_after["status"] == "recovered" and detail_after["endpoint_id"] == enroll_id
        _assert_evidence_continuity(detail_after, detail_before["evidence"])
        listing = _list_incidents(api)
        assert listing["total"] == 1 and listing["items"][0]["endpoint_id"] == enroll_id != grades_id


def test_phase2_backup_restore_with_manifest_when_writers_stopped(tmp_path):
    source, target = tmp_path / "phase1" / "admin.db", tmp_path / "live" / "admin.db"
    backup_admin, quarantine_dir = tmp_path / "backup" / "admin.db", tmp_path / "quarantine"
    AdminServiceRegistry(source).check_ready()
    source_digest = _snapshot(source)
    pair_id = prepare_pair(target, source)
    start_minute = _future_minute()
    clock, prom = FakeClock(start_minute + timedelta(seconds=30)), ControllablePrometheus()

    with _open_app(target, prom, clock) as (api, runtime):
        enroll_id = _register(api, ENROLL)["endpoint_id"]
        inc_id = _open_incident(api, runtime, prom, ENROLL, enroll_id, start_minute)
        endpoints_backup = api.get("/v1/admin/endpoints", headers=ADMIN_HEADERS).json()
        detail_backup = _get_incident(api, inc_id)

    _copy_pair_offline(target, backup_admin)
    expected_admin, expected_slo = _snapshot(target), _snapshot(slo_path(target))
    assert (_snapshot(backup_admin), _snapshot(slo_path(backup_admin))) == (expected_admin, expected_slo)

    # Manifest binds to target path; opening backup at a different path fails closed.
    with pytest.raises(RegistryIntegrityError, match="manifest"):
        with _open_app(backup_admin, prom, clock):
            pass

    # Same-source prepare_pair is idempotent; different source is rejected without overwrite.
    assert prepare_pair(target, source) == pair_id
    with pytest.raises(RegistryIntegrityError, match="different"):
        prepare_pair(target)
    assert (_snapshot(target), _snapshot(slo_path(target))) == (expected_admin, expected_slo)

    # Diverge live pair post-backup; Phase 1 source stays untouched and rollback is blocked.
    with _open_app(target, prom, clock) as (api, _runtime):
        _register(api, {**ENROLL, "route": "/v1/student/waitlist"})
        paused = api.put(
            f"/v1/admin/endpoints/{enroll_id}",
            headers={**ADMIN_HEADERS, "If-Match": '"1"'},
            json={**ENROLL, "endpoint_id": enroll_id, "enabled": False},
        )
        assert paused.status_code == 200 and paused.json()["revision"] == 2
    assert not can_rollback(target) and _snapshot(source) == source_digest

    # Restore refuses to overwrite an occupied target; move diverged live pair to quarantine first.
    with pytest.raises(FileExistsError):
        _copy_pair_offline(backup_admin, target)
    _move_pair_aside(target, quarantine_dir)
    _copy_pair_offline(backup_admin, target)
    assert verify_pair(target) == pair_id
    assert (_snapshot(target), _snapshot(slo_path(target))) == (expected_admin, expected_slo)
    assert _sqlite_count(quarantine_dir / target.name, "SELECT COUNT(*) FROM admin_endpoints") == 2

    with _open_app(target, prom, clock) as (api, runtime):
        assert api.get("/v1/admin/endpoints", headers=ADMIN_HEADERS).json() == endpoints_backup
        assert _get_incident(api, inc_id) == detail_backup

        prom.mode = "connect_error"
        assert enroll_id in _poll(api, runtime)["errors"]
        assert _get_incident(api, inc_id) == detail_backup

        prom.mode = "online"
        for offset in (1, 2):
            clock.advance(1)
            prom.put(ENROLL, timestamp(start_minute + timedelta(minutes=offset)))
            result = _poll(api, runtime)
            assert result["errors"] == {}
        assert result["services"][enroll_id]["result"]["recovered_incidents"] == [inc_id]
        restored_final = _get_incident(api, inc_id)
        assert (restored_final["status"], restored_final["recovery_source"]) == ("recovered", "natural")
        _assert_evidence_continuity(restored_final, detail_backup["evidence"])


def test_restore_rejects_mismatched_pair_or_invalid_manifest_without_fake_state(tmp_path):
    pair_a, pair_b = tmp_path / "pair-a" / "admin.db", tmp_path / "pair-b" / "admin.db"
    backup_a, swapped_admin = tmp_path / "backup-a" / "admin.db", tmp_path / "swapped" / "admin.db"
    prepare_pair(pair_a)
    prepare_pair(pair_b)
    start_minute = _future_minute()
    clock, prom = FakeClock(start_minute + timedelta(seconds=30)), ControllablePrometheus()

    with _open_app(pair_a, prom, clock) as (api, runtime):
        enroll_id = _register(api, ENROLL)["endpoint_id"]
        inc_id = _open_incident(api, runtime, prom, ENROLL, enroll_id, start_minute)
        detail_a = _get_incident(api, inc_id)
    _copy_pair_offline(pair_a, backup_a)

    # Swapped SLO DB from pair_b fails closed at both API startup and runtime start.
    _copy_pair_offline(backup_a, swapped_admin)
    manifest = json.loads(_manifest(swapped_admin).read_text(encoding="utf-8"))
    manifest["target"] = str(swapped_admin.resolve())
    _manifest(swapped_admin).write_text(json.dumps(manifest), encoding="utf-8")
    slo_path(pair_b).replace(slo_path(swapped_admin))
    with pytest.raises(RegistryIntegrityError, match="mismatched"):
        with _open_app(swapped_admin, prom, clock):
            pass

    bad_provider = PrometheusAdminTelemetry("http://prom.local:9090", transport=prom.transport, clock=clock)
    bad_runtime = DynamicSloRuntime(
        db_path=slo_path(swapped_admin),
        registry=AdminServiceRegistry(pair_a, endpoints_enabled=True),
        provider=bad_provider,
    )
    try:
        with pytest.raises(ValueError, match="mismatched"):
            asyncio.run(bad_runtime.start())
    finally:
        asyncio.run(bad_provider.aclose())

    # Corrupted and missing manifests fail closed without creating empty state.
    saved_manifest = _manifest(pair_a).read_text(encoding="utf-8")
    for raw in ("{not-json", None):
        if raw is None:
            _manifest(pair_a).unlink()
        else:
            _manifest(pair_a).write_text(raw, encoding="utf-8")
        with pytest.raises(RegistryIntegrityError, match="manifest"):
            with _open_app(pair_a, prom, clock):
                pass

    _manifest(pair_a).write_text(saved_manifest, encoding="utf-8")
    with _open_app(pair_a, prom, clock) as (api, _runtime):
        assert _get_incident(api, inc_id) == detail_a
