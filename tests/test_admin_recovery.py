"""Phase 3 recovery tests: telemetry disconnect/reconnect, restart, and Phase 2 pair backup/restore."""
from __future__ import annotations

import asyncio
from contextlib import closing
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
ENROLL_CONFIG = {
    "name": "student-api",
    "method": "POST",
    "route": "/v1/student/enroll",
    "p95_ms": 200.0,
    "error_rate_pct": 5.0,
    "enabled": True,
}
GRADES_CONFIG = {
    "name": "student-api",
    "method": "GET",
    "route": "/v1/student/grades",
    "p95_ms": 200.0,
    "error_rate_pct": 5.0,
    "enabled": True,
}


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> datetime:
        self.now = self.now + timedelta(**kwargs)
        return self.now


class ControllablePrometheus:
    """Prometheus MockTransport supporting normal data, disconnects, 503s, and collector downtime."""

    def __init__(self) -> None:
        self.mode = "online"
        self.series: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        self.transport = httpx.MockTransport(self._handle)

    def put_bucket(
        self,
        config: dict[str, Any],
        end_at: str,
        *,
        requests: int = 60,
        errors: int = 0,
        slow: bool = False,
    ) -> None:
        self.series[(config["name"], config["method"], config["route"], end_at)] = {
            "requests": requests,
            "errors": errors,
            "slow": slow,
        }

    def _vector(self, samples: list[tuple[dict[str, str], float]]) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [{"metric": labels, "value": [1, str(value)]} for labels, value in samples],
                },
            },
        )

    def _histogram(self, requests: int, slow: bool) -> list[tuple[dict[str, str], float]]:
        target = 500.0 if slow else 75.0
        samples = [
            ({"le": str(bound)}, float(requests if bound >= target else 0))
            for bound in DURATION_HISTOGRAM_BOUNDARIES_MS
        ]
        samples.append(({"le": "+Inf"}, float(requests)))
        return samples

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.mode == "connect_error":
            raise httpx.ConnectError("connection refused", request=request)
        if self.mode == "http_503":
            return httpx.Response(503, text="prometheus unavailable")

        query = request.url.params["query"]
        eval_dt = datetime.fromtimestamp(float(request.url.params["time"]), timezone.utc)
        end_at = timestamp(eval_dt)

        if "min_over_time(up" in query:
            return self._vector([({}, 0.0 if self.mode == "collector_down" else 1.0)])
        if "count_over_time(up" in query:
            return self._vector([({}, 0.0 if self.mode == "collector_down" else 12.0)])
        if self.mode == "collector_down":
            return self._vector([])

        for (service, method, route, bucket_end), bucket in self.series.items():
            if (
                bucket_end == end_at
                and f'service="{service}"' in query
                and f'method="{method}"' in query
                and f'route="{route}"' in query
            ):
                if "count_over_time(" in query:
                    return self._vector([({}, 12.0)])
                if 'status_code=~"5[0-9][0-9]"' in query:
                    return self._vector([({}, float(bucket["errors"]))])
                if "sum by (le)" in query:
                    return self._vector(self._histogram(bucket["requests"], bucket["slow"]))
                if "sum(increase(" in query:
                    return self._vector([({}, float(bucket["requests"]))])
        return self._vector([])


def _build_app(
    db_path: Path,
    prom: ControllablePrometheus,
    clock: FakeClock,
    *,
    poll_interval_seconds: float | None = None,
):
    provider = PrometheusAdminTelemetry(
        "http://prom.local:9090",
        transport=prom.transport,
        clock=clock,
        watermark_seconds=30,
        bucket_count=5,
    )
    settings = Settings(
        environment="local",
        admin_enabled=True,
        admin_endpoints_enabled=True,
        admin_token=ADMIN,
        operator_token=OPERATOR,
        admin_database_path=str(db_path),
    )
    app = create_app(settings, admin_provider=provider)
    runtime = app.state.dynamic_slo_runtime
    assert runtime is not None
    runtime._clock = clock
    runtime.poll_interval_seconds = poll_interval_seconds
    return app, runtime, provider


def _poll(api: TestClient, runtime: DynamicSloRuntime) -> dict[str, Any]:
    return api.portal.call(runtime.run_once)


def _minute_after_now(minutes: int = 3) -> datetime:
    base = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    return base + timedelta(minutes=minutes)


def _backup_pair_offline(admin_db: Path, backup_dir: Path) -> None:
    """Copy a quiesced Phase 2 pair with SQLite backup API and its manifest without overwriting."""
    backup_dir.mkdir(parents=True, exist_ok=False)
    for src_path in (admin_db, slo_path(admin_db)):
        dst_path = backup_dir / src_path.name
        with closing(sqlite3.connect(src_path.resolve().as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(dst_path)) as dst:
                src.backup(dst)
                assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                assert dst.execute("PRAGMA foreign_key_check").fetchone() is None
    dst_manifest = backup_dir / _manifest(admin_db).name
    with dst_manifest.open("x", encoding="utf-8") as out:
        out.write(_manifest(admin_db).read_text(encoding="utf-8"))


def _restore_pair_offline(backup_dir: Path, target_admin: Path) -> None:
    """Restore a Phase 2 backup into an empty target path without overwriting existing files."""
    target_manifest = _manifest(target_admin)
    for path in (target_admin, slo_path(target_admin), target_manifest):
        if path.exists():
            raise FileExistsError(f"refusing to overwrite existing path: {path}")
    target_admin.parent.mkdir(parents=True, exist_ok=True)
    for src_name, dst_path in (
        (target_admin.name, target_admin),
        (slo_path(target_admin).name, slo_path(target_admin)),
    ):
        with closing(sqlite3.connect((backup_dir / src_name).resolve().as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(dst_path)) as dst:
                src.backup(dst)
                assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                assert dst.execute("PRAGMA foreign_key_check").fetchone() is None
    with target_manifest.open("x", encoding="utf-8") as out:
        out.write((backup_dir / target_manifest.name).read_text(encoding="utf-8"))


def _move_pair_aside(admin_db: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=False)
    for path in (
        admin_db,
        Path(f"{admin_db}-wal"),
        Path(f"{admin_db}-shm"),
        slo_path(admin_db),
        Path(f"{slo_path(admin_db)}-wal"),
        Path(f"{slo_path(admin_db)}-shm"),
        _manifest(admin_db),
    ):
        if path.exists():
            path.rename(dest_dir / path.name)


def _sqlite_count(db_path: Path, query: str) -> int:
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return int(conn.execute(query).fetchone()[0])


def test_telemetry_disconnect_and_reconnect_preserve_incident_without_fake_recovery(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    start_minute = _minute_after_now(3)
    clock = FakeClock(start_minute + timedelta(seconds=30))
    prom = ControllablePrometheus()
    app, runtime, provider = _build_app(target, prom, clock)

    try:
        with TestClient(app) as api:
            enroll = api.post("/v1/admin/endpoints", headers=ADMIN_HEADERS, json=ENROLL_CONFIG).json()
            grades = api.post("/v1/admin/endpoints", headers=ADMIN_HEADERS, json=GRADES_CONFIG).json()
            enroll_id = enroll["endpoint_id"]

            # Open incident on enroll with 2 consecutive breach buckets; keep grades healthy.
            for offset in (-1, 0):
                end_at = timestamp(start_minute + timedelta(minutes=offset))
                prom.put_bucket(ENROLL_CONFIG, end_at, errors=12, slow=True)
                prom.put_bucket(GRADES_CONFIG, end_at, errors=0, slow=False)
            opened_summary = _poll(api, runtime)
            assert opened_summary["errors"] == {}
            opened_ids = opened_summary["services"][enroll_id]["result"]["opened_incidents"]
            assert len(opened_ids) == 1
            inc_id = opened_ids[0]

            # One healthy bucket puts the incident into recovering (1/2) without closing it.
            clock.advance(minutes=1)
            t1 = timestamp(start_minute + timedelta(minutes=1))
            prom.put_bucket(ENROLL_CONFIG, t1)
            prom.put_bucket(GRADES_CONFIG, t1)
            _poll(api, runtime)
            before_outage = api.get(
                f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS
            ).json()
            assert before_outage["status"] == "open"
            assert before_outage["state"] == "recovering"
            assert before_outage["recovery_buckets"] == 1
            assert before_outage["endpoint_id"] == enroll_id

            # Disconnect modes: TCP error, HTTP 503, and collector down (up == 0).
            # Incident must stay open, evidence must not change, and operator read API must stay 200.
            for mode in ("connect_error", "http_503", "collector_down"):
                prom.mode = mode
                outage_summary = _poll(api, runtime)
                if mode == "collector_down":
                    assert outage_summary["errors"] == {}
                    assert outage_summary["services"][enroll_id]["result"]["processed"] == 0
                else:
                    assert enroll_id in outage_summary["errors"]
                    assert outage_summary["errors"][enroll_id].startswith("TelemetrySourceError:")
                listing = api.get("/v1/operations/external-incidents", headers=OPERATOR_HEADERS)
                assert listing.status_code == 200
                assert listing.json()["total"] == 1
                detail = api.get(
                    f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS
                ).json()
                assert detail == before_outage

            # Reconnect after missing minute +2 (gap of 120s).
            # The gap resets clear_streak so a single healthy bucket at +3 cannot close the incident.
            prom.mode = "online"
            clock.advance(minutes=2)
            t3 = timestamp(start_minute + timedelta(minutes=3))
            prom.put_bucket(ENROLL_CONFIG, t3)
            prom.put_bucket(GRADES_CONFIG, t3)
            reconnect_summary = _poll(api, runtime)
            assert reconnect_summary["errors"] == {}
            assert reconnect_summary["services"][enroll_id]["result"]["gaps"] == 1
            assert reconnect_summary["services"][enroll_id]["result"]["skipped_duplicates"] >= 1
            assert reconnect_summary["services"][enroll_id]["result"]["recovered_incidents"] == []

            after_reconnect = api.get(
                f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS
            ).json()
            assert after_reconnect["status"] == "open"
            assert after_reconnect["state"] == "recovering"
            assert after_reconnect["recovery_buckets"] == 1
            assert any(ev["kind"] == "gap_detected" for ev in after_reconnect["evidence"])

            # Repeating poll at the same clock is idempotent and does not advance recovery.
            replay = _poll(api, runtime)
            assert replay["services"][enroll_id]["result"]["processed"] == 0
            assert api.get(
                f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS
            ).json() == after_reconnect

            # Second consecutive healthy bucket (+4) naturally recovers the SAME incident ID.
            clock.advance(minutes=1)
            t4 = timestamp(start_minute + timedelta(minutes=4))
            prom.put_bucket(ENROLL_CONFIG, t4)
            prom.put_bucket(GRADES_CONFIG, t4)
            recovered_summary = _poll(api, runtime)
            assert recovered_summary["services"][enroll_id]["result"]["recovered_incidents"] == [inc_id]

            final_detail = api.get(
                f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS
            ).json()
            assert final_detail["status"] == "recovered"
            assert final_detail["recovery_source"] == "natural"
            assert final_detail["recovery_buckets"] == 2
            assert final_detail["opened_revision"] == final_detail["recovered_revision"] == 1
            assert final_detail["evidence"][: len(before_outage["evidence"])] == before_outage["evidence"]
            assert [ev["seq"] for ev in final_detail["evidence"]] == list(
                range(1, final_detail["evidence_count"] + 1)
            )
            assert api.get("/v1/admin/endpoints", headers=ADMIN_HEADERS).json()["total"] == 2
            final_listing = api.get("/v1/operations/external-incidents", headers=OPERATOR_HEADERS).json()
            assert final_listing["total"] == 1
            assert final_listing["items"][0]["incident_id"] == inc_id
            assert final_listing["items"][0]["endpoint_id"] == enroll_id
            assert grades["endpoint_id"] != enroll_id
    finally:
        asyncio.run(provider.aclose())


def test_phase2_api_and_runtime_restart_preserve_ids_and_evidence(tmp_path):
    target = tmp_path / "admin.db"
    pair_id = prepare_pair(target)
    start_minute = _minute_after_now(3)
    clock = FakeClock(start_minute + timedelta(seconds=30))
    prom = ControllablePrometheus()

    app1, runtime1, provider1 = _build_app(target, prom, clock)
    try:
        with TestClient(app1) as api:
            enroll = api.post("/v1/admin/endpoints", headers=ADMIN_HEADERS, json=ENROLL_CONFIG).json()
            grades = api.post("/v1/admin/endpoints", headers=ADMIN_HEADERS, json=GRADES_CONFIG).json()
            for offset in (-1, 0):
                end_at = timestamp(start_minute + timedelta(minutes=offset))
                prom.put_bucket(ENROLL_CONFIG, end_at, errors=10, slow=True)
                prom.put_bucket(GRADES_CONFIG, end_at)
            first = _poll(api, runtime1)
            inc_id = first["services"][enroll["endpoint_id"]]["result"]["opened_incidents"][0]

            clock.advance(minutes=1)
            t1 = timestamp(start_minute + timedelta(minutes=1))
            prom.put_bucket(ENROLL_CONFIG, t1)
            prom.put_bucket(GRADES_CONFIG, t1)
            _poll(api, runtime1)

            endpoints_before = api.get("/v1/admin/endpoints", headers=ADMIN_HEADERS).json()
            detail_before = api.get(
                f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS
            ).json()
            assert detail_before["status"] == "open"
            assert detail_before["state"] == "recovering"
            assert detail_before["recovery_buckets"] == 1
        assert not runtime1.running
    finally:
        asyncio.run(provider1.aclose())

    # Restart with fresh app, registry, runtime, and telemetry provider on the same DB pair.
    app2, runtime2, provider2 = _build_app(target, prom, clock)
    try:
        assert app2.state.admin_registry.pair_id == pair_id
        with TestClient(app2) as api:
            assert api.get("/v1/admin/endpoints", headers=ADMIN_HEADERS).json() == endpoints_before
            assert (
                api.get(f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS).json()
                == detail_before
            )

            # Replaying pre-restart buckets must not overwrite evidence or open duplicates.
            replay = _poll(api, runtime2)
            assert replay["services"][enroll["endpoint_id"]]["result"]["processed"] == 0
            assert replay["services"][enroll["endpoint_id"]]["result"]["opened_incidents"] == []
            assert (
                api.get(f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS).json()
                == detail_before
            )

            # Next consecutive healthy bucket recovers the exact same incident ID.
            clock.advance(minutes=1)
            t2 = timestamp(start_minute + timedelta(minutes=2))
            prom.put_bucket(ENROLL_CONFIG, t2)
            prom.put_bucket(GRADES_CONFIG, t2)
            recovered = _poll(api, runtime2)
            assert recovered["services"][enroll["endpoint_id"]]["result"]["recovered_incidents"] == [inc_id]

            detail_after = api.get(
                f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS
            ).json()
            assert detail_after["status"] == "recovered"
            assert detail_after["endpoint_id"] == enroll["endpoint_id"]
            assert detail_after["evidence"][: len(detail_before["evidence"])] == detail_before["evidence"]
            assert [ev["seq"] for ev in detail_after["evidence"]] == list(
                range(1, detail_after["evidence_count"] + 1)
            )
            listing = api.get("/v1/operations/external-incidents", headers=OPERATOR_HEADERS).json()
            assert listing["total"] == 1
            assert listing["items"][0]["service"] == "student-api"
            assert listing["items"][0]["endpoint_id"] == enroll["endpoint_id"]
            assert grades["endpoint_id"] != detail_after["endpoint_id"]
    finally:
        asyncio.run(provider2.aclose())


def test_phase2_backup_restore_with_manifest_when_writers_stopped(tmp_path):
    source = tmp_path / "phase1" / "admin.db"
    target = tmp_path / "live" / "admin.db"
    backup_dir = tmp_path / "backup"
    quarantine_dir = tmp_path / "quarantine"
    AdminServiceRegistry(source).check_ready()
    source_digest = _snapshot(source)
    pair_id = prepare_pair(target, source)

    start_minute = _minute_after_now(3)
    clock = FakeClock(start_minute + timedelta(seconds=30))
    prom = ControllablePrometheus()

    # Phase A: write active endpoint + open incident, then stop writers.
    app1, runtime1, provider1 = _build_app(target, prom, clock)
    try:
        with TestClient(app1) as api:
            enroll = api.post("/v1/admin/endpoints", headers=ADMIN_HEADERS, json=ENROLL_CONFIG).json()
            enroll_id = enroll["endpoint_id"]
            for offset in (-1, 0):
                end_at = timestamp(start_minute + timedelta(minutes=offset))
                prom.put_bucket(ENROLL_CONFIG, end_at, errors=12, slow=True)
            opened = _poll(api, runtime1)
            inc_id = opened["services"][enroll_id]["result"]["opened_incidents"][0]
            detail_backup = api.get(
                f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS
            ).json()
            endpoints_backup = api.get("/v1/admin/endpoints", headers=ADMIN_HEADERS).json()
        assert not runtime1.running
    finally:
        asyncio.run(provider1.aclose())

    # Capture a consistent backup using SQLite backup API while writers are stopped.
    _backup_pair_offline(target, backup_dir)
    expected_admin_digest = _snapshot(target)
    expected_slo_digest = _snapshot(slo_path(target))
    assert _snapshot(backup_dir / target.name) == expected_admin_digest
    assert _snapshot(backup_dir / slo_path(target).name) == expected_slo_digest

    # Manifest is bound to the original target path; opening backup directly at another path fails closed.
    with pytest.raises(RegistryIntegrityError, match="manifest"):
        _build_app(backup_dir / target.name, prom, clock)

    # Re-running prepare_pair with the same source is idempotent and never overwrites;
    # a different source is rejected.
    assert prepare_pair(target, source) == pair_id
    with pytest.raises(RegistryIntegrityError, match="different"):
        prepare_pair(target)
    assert _snapshot(target) == expected_admin_digest
    assert _snapshot(slo_path(target)) == expected_slo_digest

    # Phase B: diverge the live pair with post-backup writes and verify Phase 1 source stays untouched.
    app2, runtime2, provider2 = _build_app(target, prom, clock)
    try:
        with TestClient(app2) as api:
            waitlist = api.post(
                "/v1/admin/endpoints",
                headers=ADMIN_HEADERS,
                json={**ENROLL_CONFIG, "route": "/v1/student/waitlist"},
            )
            assert waitlist.status_code == 201
            paused = api.put(
                f"/v1/admin/endpoints/{enroll_id}",
                headers={**ADMIN_HEADERS, "If-Match": '"1"'},
                json={**ENROLL_CONFIG, "endpoint_id": enroll_id, "enabled": False},
            )
            assert paused.status_code == 200 and paused.json()["revision"] == 2
        assert not runtime2.running
    finally:
        asyncio.run(provider2.aclose())

    assert not can_rollback(target)
    assert _snapshot(source) == source_digest

    # Restore must refuse to overwrite an occupied target.
    with pytest.raises(FileExistsError):
        _restore_pair_offline(backup_dir, target)

    # Move diverged live pair aside (no deletion/overwrite), then restore backup to original target path.
    _move_pair_aside(target, quarantine_dir)
    _restore_pair_offline(backup_dir, target)
    assert verify_pair(target) == pair_id
    assert _snapshot(target) == expected_admin_digest
    assert _snapshot(slo_path(target)) == expected_slo_digest
    assert _sqlite_count(quarantine_dir / target.name, "SELECT COUNT(*) FROM admin_endpoints") == 2

    # Phase C: start real API/runtime on restored target and verify IDs, evidence, no fake recovery, then recovery.
    app3, runtime3, provider3 = _build_app(target, prom, clock)
    try:
        with TestClient(app3) as api:
            assert api.get("/v1/admin/endpoints", headers=ADMIN_HEADERS).json() == endpoints_backup
            assert (
                api.get(f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS).json()
                == detail_backup
            )

            # Outage right after restore must keep the incident open with unchanged evidence.
            prom.mode = "connect_error"
            outage = _poll(api, runtime3)
            assert enroll_id in outage["errors"]
            assert (
                api.get(f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS).json()
                == detail_backup
            )

            # Two consecutive healthy buckets recover the restored incident naturally.
            prom.mode = "online"
            for offset in (1, 2):
                clock.advance(minutes=1)
                prom.put_bucket(ENROLL_CONFIG, timestamp(start_minute + timedelta(minutes=offset)))
                result = _poll(api, runtime3)
                assert result["errors"] == {}
            assert result["services"][enroll_id]["result"]["recovered_incidents"] == [inc_id]

            restored_final = api.get(
                f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS
            ).json()
            assert restored_final["status"] == "recovered"
            assert restored_final["recovery_source"] == "natural"
            assert restored_final["evidence"][: len(detail_backup["evidence"])] == detail_backup["evidence"]
    finally:
        asyncio.run(provider3.aclose())


def test_restore_rejects_mismatched_pair_or_invalid_manifest_without_fake_state(tmp_path):
    pair_a = tmp_path / "pair-a" / "admin.db"
    pair_b = tmp_path / "pair-b" / "admin.db"
    backup_a = tmp_path / "backup-a"
    prepare_pair(pair_a)
    prepare_pair(pair_b)

    start_minute = _minute_after_now(3)
    clock = FakeClock(start_minute + timedelta(seconds=30))
    prom = ControllablePrometheus()

    app, runtime, provider = _build_app(pair_a, prom, clock)
    try:
        with TestClient(app) as api:
            enroll = api.post("/v1/admin/endpoints", headers=ADMIN_HEADERS, json=ENROLL_CONFIG).json()
            for offset in (-1, 0):
                prom.put_bucket(ENROLL_CONFIG, timestamp(start_minute + timedelta(minutes=offset)), errors=12, slow=True)
            opened = _poll(api, runtime)
            inc_id = opened["services"][enroll["endpoint_id"]]["result"]["opened_incidents"][0]
            detail_a = api.get(
                f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS
            ).json()
    finally:
        asyncio.run(provider.aclose())

    _backup_pair_offline(pair_a, backup_a)

    # Swapped SLO DB from pair_b fails closed at both API startup and runtime start.
    swapped_dir = tmp_path / "swapped"
    swapped_admin = swapped_dir / "admin.db"
    _restore_pair_offline(backup_a, pair_a_copy := swapped_admin)
    manifest_data = json.loads(_manifest(pair_a_copy).read_text(encoding="utf-8"))
    manifest_data["target"] = str(pair_a_copy.resolve())
    _manifest(pair_a_copy).write_text(json.dumps(manifest_data), encoding="utf-8")
    slo_path(pair_b).replace(slo_path(pair_a_copy))
    with pytest.raises(RegistryIntegrityError, match="mismatched"):
        _build_app(pair_a_copy, prom, clock)

    # Even with a valid registry object holding pair_a's pair_id, DynamicSloRuntime refuses pair_b's SLO DB.
    reg_a = AdminServiceRegistry(pair_a, endpoints_enabled=True)
    bad_provider = PrometheusAdminTelemetry("http://prom.local:9090", transport=prom.transport, clock=clock)
    bad_runtime = DynamicSloRuntime(db_path=slo_path(pair_a_copy), registry=reg_a, provider=bad_provider)
    try:
        with pytest.raises(ValueError, match="mismatched"):
            asyncio.run(bad_runtime.start())
    finally:
        asyncio.run(bad_provider.aclose())

    # Corrupted manifest fails closed instead of creating empty state.
    saved_manifest = _manifest(pair_a).read_text(encoding="utf-8")
    _manifest(pair_a).write_text("{not-json", encoding="utf-8")
    with pytest.raises(RegistryIntegrityError, match="manifest"):
        _build_app(pair_a, prom, clock)

    # Missing manifest fails closed instead of creating empty state.
    _manifest(pair_a).unlink()
    with pytest.raises(RegistryIntegrityError, match="manifest"):
        _build_app(pair_a, prom, clock)

    # Restoring the intact manifest preserves the original incident and evidence unchanged.
    _manifest(pair_a).write_text(saved_manifest, encoding="utf-8")
    recovered_app, _, recovered_provider = _build_app(pair_a, prom, clock)
    try:
        with TestClient(recovered_app) as api:
            assert (
                api.get(f"/v1/operations/external-incidents/{inc_id}", headers=OPERATOR_HEADERS).json()
                == detail_a
            )
    finally:
        asyncio.run(recovered_provider.aclose())
