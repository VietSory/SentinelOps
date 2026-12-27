from __future__ import annotations

from datetime import datetime, timedelta, timezone
import multiprocessing
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys

import pytest

from sentinelops.admin.evaluation import (
    DynamicSloEvaluator,
    DynamicSloPolicy,
    load_default_policy,
    validate_bucket,
    validate_service_config,
)
from sentinelops.telemetry.core import timestamp

BASE = datetime(2026, 12, 27, 0, 10, 0, tzinfo=timezone.utc)


def make_service(
    name: str = "billing-api",
    *,
    method: str = "POST",
    route: str = "/v1/invoices",
    p95_ms: float = 500.0,
    error_rate_pct: float = 5.0,
    enabled: bool = True,
    revision: int = 1,
) -> dict:
    return {
        "name": name,
        "method": method,
        "route": route,
        "p95_ms": p95_ms,
        "error_rate_pct": error_rate_pct,
        "enabled": enabled,
        "revision": revision,
    }


def make_bucket(
    minute: int,
    *,
    requests: int = 100,
    errors: int = 0,
    p95_ms: float = 120.0,
) -> dict:
    return {
        "end_at": timestamp(BASE + timedelta(minutes=minute)),
        "requests": requests,
        "errors": errors,
        "p95_ms": p95_ms,
    }


def bad_bucket(minute: int, *, requests: int = 100, errors: int = 10, p95_ms: float = 800.0) -> dict:
    return make_bucket(minute, requests=requests, errors=errors, p95_ms=p95_ms)


def test_default_policy_references_existing_slo_policy_with_two_bucket_recovery():
    policy = load_default_policy()
    assert policy.source_policy_version == "slo-health/local-v1"
    assert policy.bucket_seconds == 60
    assert policy.entry_buckets == 2
    assert policy.recovery_buckets == 2
    assert policy.minimum_requests == 30
    assert policy.maximum_lag_seconds == 60


@pytest.mark.parametrize(
    "patch",
    [
        {"name": ""},
        {"method": " "},
        {"route": "v1/no-slash"},
        {"p95_ms": 0},
        {"p95_ms": -10},
        {"p95_ms": float("inf")},
        {"p95_ms": True},
        {"error_rate_pct": -0.1},
        {"error_rate_pct": 100.1},
        {"error_rate_pct": float("nan")},
        {"enabled": 1},
        {"revision": 0},
        {"revision": True},
    ],
)
def test_validate_service_rejects_invalid_inputs(patch):
    service = make_service()
    service.update(patch)
    with pytest.raises(ValueError):
        validate_service_config(service)


@pytest.mark.parametrize(
    "bucket",
    [
        {"end_at": "2026-12-27T00:10:30Z", "requests": 50, "errors": 0, "p95_ms": 100},
        {"end_at": "2026-12-27T00:10:00+07:00", "requests": 50, "errors": 0, "p95_ms": 100},
        {"end_at": "2026-12-27T00:10:00Z", "requests": -1, "errors": 0, "p95_ms": 100},
        {"end_at": "2026-12-27T00:10:00Z", "requests": True, "errors": 0, "p95_ms": 100},
        {"end_at": "2026-12-27T00:10:00Z", "requests": 10, "errors": 11, "p95_ms": 100},
        {"end_at": "2026-12-27T00:10:00Z", "requests": 10, "errors": 0, "p95_ms": -5},
        {"end_at": "2026-12-27T00:10:00Z", "requests": 10, "errors": 0, "p95_ms": float("inf")},
    ],
)
def test_validate_bucket_rejects_invalid_inputs(bucket):
    with pytest.raises(ValueError):
        validate_bucket(bucket)


def test_exact_threshold_values_are_healthy():
    svc = make_service(p95_ms=500.0, error_rate_pct=7.0)
    with DynamicSloEvaluator(":memory:") as evaluator:
        result = evaluator.evaluate_buckets(
            svc,
            [
                make_bucket(0, requests=100, errors=7, p95_ms=500.0),
                make_bucket(1, requests=100, errors=7, p95_ms=500.0),
            ],
        )
        assert result["health_status"] == "healthy"
        assert result["opened_incidents"] == []
        assert evaluator.list_incidents()["total"] == 0


def test_two_breaches_open_one_incident_and_two_healthy_recover_it(tmp_path):
    db_path = tmp_path / "dynamic_slo.sqlite3"
    svc = make_service(p95_ms=500.0, error_rate_pct=5.0)

    with DynamicSloEvaluator(db_path) as evaluator:
        r1 = evaluator.evaluate_service(
            svc,
            lambda n, m, r: [make_bucket(0, errors=8, p95_ms=200.0)],
            evaluated_at=BASE + timedelta(seconds=15),
        )
        assert r1["health_status"] == "degrading"
        assert r1["breach_streak"] == 1
        assert r1["opened_incidents"] == []

        r2 = evaluator.evaluate_service(
            svc,
            lambda n, m, r: [make_bucket(1, errors=0, p95_ms=900.0)],
            evaluated_at=BASE + timedelta(minutes=1, seconds=15),
        )
        assert len(r2["opened_incidents"]) == 1
        inc_id = r2["opened_incidents"][0]
        assert r2["active_incident_id"] == inc_id
        assert r2["health_status"] == "incident"

        # 3rd consecutive breach updates same incident, does not open a second one
        r3 = evaluator.evaluate_service(
            svc,
            lambda n, m, r: [make_bucket(2, errors=20, p95_ms=1100.0)],
            evaluated_at=BASE + timedelta(minutes=2, seconds=15),
        )
        assert r3["opened_incidents"] == []
        assert evaluator.list_incidents()["total"] == 1

        # 1st healthy transitions to recovering, still open
        r4 = evaluator.evaluate_service(
            svc,
            lambda n, m, r: [make_bucket(3, errors=1, p95_ms=150.0)],
            evaluated_at=BASE + timedelta(minutes=3, seconds=15),
        )
        assert r4["health_status"] == "recovering"
        assert r4["active_incident_id"] == inc_id
        assert r4["recovered_incidents"] == []
        assert evaluator.get_incident(inc_id)["state"] == "recovering"
        assert evaluator.get_incident(inc_id)["status"] == "open"

        # 2nd consecutive healthy recovers
        r5 = evaluator.evaluate_service(
            svc,
            lambda n, m, r: [make_bucket(4, errors=0, p95_ms=120.0)],
            evaluated_at=BASE + timedelta(minutes=4, seconds=15),
        )
        assert r5["health_status"] == "healthy"
        assert r5["active_incident_id"] is None
        assert r5["recovered_incidents"] == [inc_id]

        detail = evaluator.get_incident(inc_id)
        assert detail["source"] == "dynamic-slo"
        assert detail["status"] == "recovered"
        assert detail["state"] == "recovered"
        assert detail["recovery_source"] == "natural"
        assert detail["started_at"] == timestamp(BASE - timedelta(minutes=1))
        assert detail["confirmed_at"] == timestamp(BASE + timedelta(minutes=1, seconds=15))
        assert detail["recovered_at"] == timestamp(BASE + timedelta(minutes=4, seconds=15))
        assert detail["breach_buckets"] == 3
        assert detail["recovery_buckets"] == 2
        assert detail["peak_p95_ms"] == 1100.0
        assert detail["peak_error_rate_pct"] == 20.0
        kinds = [ev["kind"] for ev in detail["evidence"]]
        assert kinds == [
            "bucket",
            "bucket",
            "incident_opened",
            "bucket",
            "bucket",
            "bucket",
            "incident_recovered",
        ]

        # Recurrence opens a distinct new incident
        r6 = evaluator.evaluate_buckets(svc, [bad_bucket(5), bad_bucket(6)])
        assert len(r6["opened_incidents"]) == 1
        assert r6["opened_incidents"][0] != inc_id
        listed = evaluator.list_incidents()
        assert listed["total"] == 2
        assert listed["items"][0]["incident_id"] == r6["opened_incidents"][0]
        assert listed["items"][1]["incident_id"] == inc_id

    assert db_path.is_file()


def test_duplicate_buckets_are_idempotent_and_conflicts_roll_back(tmp_path):
    db_path = tmp_path / "dup.sqlite3"
    svc = make_service()
    b0 = bad_bucket(0)
    b1 = bad_bucket(1)

    with DynamicSloEvaluator(db_path) as evaluator:
        first = evaluator.evaluate_buckets(svc, [b0, b1])
        assert len(first["opened_incidents"]) == 1
        inc_id = first["opened_incidents"][0]

        dup = evaluator.evaluate_buckets(svc, [b0, b1])
        assert dup["processed"] == 0
        assert dup["skipped_duplicates"] == 2
        assert dup["opened_incidents"] == []
        assert evaluator.list_incidents()["total"] == 1

        # Conflicting bucket with same end_at fails and does not persist b2
        with pytest.raises(ValueError, match="conflicting duplicate"):
            evaluator.evaluate_buckets(svc, [make_bucket(2), make_bucket(1, requests=100, errors=0, p95_ms=50)])

        detail = evaluator.get_incident(inc_id)
        assert detail["breach_buckets"] == 2
        assert detail["recovery_buckets"] == 0
        assert evaluator.get_service_state("billing-api")["last_bucket_end"] == b1["end_at"]


def test_gaps_reset_breach_and_recovery_streaks_without_false_recovery():
    svc = make_service()
    with DynamicSloEvaluator(":memory:") as evaluator:
        # Gap between two breaches does not open
        r1 = evaluator.evaluate_buckets(svc, [bad_bucket(0), bad_bucket(2)])
        assert r1["gaps"] == 1
        assert r1["opened_incidents"] == []
        assert r1["breach_streak"] == 1

        # Complete streak with minute 3 -> opens
        r2 = evaluator.evaluate_buckets(svc, [bad_bucket(3)])
        assert len(r2["opened_incidents"]) == 1
        inc_id = r2["opened_incidents"][0]

        # Healthy at 4, gap, healthy at 6 -> must NOT recover
        r3 = evaluator.evaluate_buckets(svc, [make_bucket(4), make_bucket(6)])
        assert r3["gaps"] == 1
        assert r3["recovered_incidents"] == []
        assert r3["active_incident_id"] == inc_id
        assert r3["health_status"] == "recovering"
        assert r3["clear_streak"] == 1

        kinds = [ev["kind"] for ev in evaluator.get_incident(inc_id)["evidence"]]
        assert "gap_detected" in kinds

        # Consecutive healthy at 7 recovers
        r4 = evaluator.evaluate_buckets(svc, [make_bucket(7)])
        assert r4["recovered_incidents"] == [inc_id]


def test_stale_cursor_stale_clock_and_future_buckets_do_not_corrupt_state():
    svc = make_service()
    with DynamicSloEvaluator(":memory:") as evaluator:
        r1 = evaluator.evaluate_buckets(
            svc,
            [bad_bucket(1), bad_bucket(2)],
            evaluated_at=BASE + timedelta(minutes=2, seconds=20),
        )
        inc_id = r1["opened_incidents"][0]

        # Late/out-of-order bucket older than cursor is skipped
        r2 = evaluator.evaluate_buckets(
            svc,
            [make_bucket(0)],
            evaluated_at=BASE + timedelta(minutes=2, seconds=25),
        )
        assert r2["skipped_stale"] == 1
        assert r2["processed"] == 0
        assert r2["active_incident_id"] == inc_id
        assert r2["last_bucket_end"] == timestamp(BASE + timedelta(minutes=2))

        # Future bucket is skipped and cursor does not advance
        r3 = evaluator.evaluate_buckets(
            svc,
            [make_bucket(4)],
            evaluated_at=BASE + timedelta(minutes=3, seconds=10),
        )
        assert r3["skipped_future"] == 1
        assert r3["processed"] == 0
        assert r3["last_bucket_end"] == timestamp(BASE + timedelta(minutes=2))

        # Stale clock batch (lag > 60s on latest bucket) must NOT recover
        r4 = evaluator.evaluate_buckets(
            svc,
            [make_bucket(3), make_bucket(4)],
            evaluated_at=BASE + timedelta(minutes=6, seconds=10),
        )
        assert r4["stale_data"] is True
        assert r4["recovered_incidents"] == []
        assert r4["active_incident_id"] == inc_id
        assert r4["clear_streak"] == 0
        assert r4["health_status"] == "incident"


def test_insufficient_traffic_resets_streaks_and_keeps_incident_open():
    svc = make_service()
    with DynamicSloEvaluator(":memory:") as evaluator:
        r1 = evaluator.evaluate_buckets(svc, [bad_bucket(0), make_bucket(1, requests=10, errors=5, p95_ms=999), bad_bucket(2)])
        assert r1["insufficient_traffic"] == 1
        assert r1["opened_incidents"] == []
        assert r1["breach_streak"] == 1

        r2 = evaluator.evaluate_buckets(svc, [bad_bucket(3)])
        inc_id = r2["opened_incidents"][0]

        r3 = evaluator.evaluate_buckets(svc, [make_bucket(4), make_bucket(5, requests=5, errors=0, p95_ms=50), make_bucket(6)])
        assert r3["recovered_incidents"] == []
        assert r3["active_incident_id"] == inc_id
        assert r3["clear_streak"] == 1
        assert "insufficient_traffic" in [ev["kind"] for ev in evaluator.get_incident(inc_id)["evidence"]]


def test_revision_change_resets_streaks_keeps_incident_open_and_rejects_stale_revision():
    svc_v1 = make_service(p95_ms=500.0, error_rate_pct=5.0, revision=1)
    svc_v2 = make_service(p95_ms=1000.0, error_rate_pct=15.0, revision=2)
    svc_v3_route = make_service(route="/v2/invoices", p95_ms=1000.0, error_rate_pct=15.0, revision=3)

    with DynamicSloEvaluator(":memory:") as evaluator:
        # Partial breach under rev 1 does not combine with rev 2
        r1 = evaluator.evaluate_buckets(svc_v1, [bad_bucket(0)])
        assert r1["breach_streak"] == 1

        r2 = evaluator.evaluate_buckets(svc_v2, [make_bucket(1, errors=20, p95_ms=1200.0)])
        assert r2["revision_changed"] is True
        assert r2["opened_incidents"] == []
        assert r2["breach_streak"] == 1

        # Open under rev 2
        r3 = evaluator.evaluate_buckets(svc_v2, [make_bucket(2, errors=20, p95_ms=1200.0)])
        inc_id = r3["opened_incidents"][0]

        # Same revision with changed threshold fails loudly
        with pytest.raises(ValueError, match="without incrementing revision"):
            evaluator.evaluate_buckets(make_service(p95_ms=1200.0, error_rate_pct=15.0, revision=2), [])

        # Stale revision fails loudly
        with pytest.raises(ValueError, match="stale service revision"):
            evaluator.evaluate_buckets(svc_v1, [make_bucket(3)])

        # 1 healthy under rev 2, then endpoint change on rev 3 -> stays open, resets clear_streak
        r4 = evaluator.evaluate_buckets(svc_v2, [make_bucket(3)])
        assert r4["clear_streak"] == 1
        r5 = evaluator.evaluate_buckets(svc_v3_route, [make_bucket(3), make_bucket(4)])
        assert r5["revision_changed"] is True
        assert r5["recovered_incidents"] == []
        assert evaluator.get_incident(inc_id)["status"] == "open"

        restored = {**svc_v2, "revision": 4}
        assert not evaluator.evaluate_buckets(restored, [make_bucket(5)])["recovered_incidents"]
        assert evaluator.evaluate_buckets(restored, [make_bucket(6)])["recovered_incidents"] == [inc_id]
        detail = evaluator.get_incident(inc_id)
        assert detail["opened_revision"] == 2
        assert detail["recovered_revision"] == 4
        assert detail["recovery_buckets"] == 2
        assert "revision_changed" in [ev["kind"] for ev in detail["evidence"]]


def test_disable_skips_buckets_and_never_emits_fake_recovery():
    svc_on = make_service(enabled=True, revision=1)
    svc_off = make_service(enabled=False, revision=2)
    svc_reenabled = make_service(enabled=True, revision=3)
    called = 0

    def provider(name: str, method: str, route: str) -> list[dict]:
        nonlocal called
        called += 1
        return []

    with DynamicSloEvaluator(":memory:") as evaluator:
        r_open = evaluator.evaluate_buckets(svc_on, [bad_bucket(0), bad_bucket(1)])
        inc_id = r_open["opened_incidents"][0]

        # 1 healthy before disable
        evaluator.evaluate_buckets(svc_on, [make_bucket(2)])
        r_off = evaluator.evaluate_service(svc_off, provider)
        assert called == 0
        assert r_off["health_status"] == "disabled"
        assert r_off["active_incident_id"] == inc_id
        assert r_off["recovered_incidents"] == []
        assert r_off["clear_streak"] == 0

        # Repeat polling while disabled stays idempotent and keeps incident open
        r_off2 = evaluator.evaluate_service(svc_off, provider)
        assert called == 0
        assert r_off2["active_incident_id"] == inc_id
        detail_off = evaluator.get_incident(inc_id)
        assert detail_off["status"] == "open"
        assert [ev["kind"] for ev in detail_off["evidence"]].count("service_disabled") == 1

        # Re-enable requires 2 fresh healthy buckets to recover
        r_re1 = evaluator.evaluate_buckets(svc_reenabled, [make_bucket(3)])
        assert r_re1["recovered_incidents"] == []
        assert r_re1["health_status"] == "recovering"
        assert r_re1["active_incident_id"] == inc_id

        r_re2 = evaluator.evaluate_buckets(svc_reenabled, [make_bucket(4)])
        assert r_re2["recovered_incidents"] == [inc_id]
        assert "service_enabled" in [ev["kind"] for ev in evaluator.get_incident(inc_id)["evidence"]]


def test_restart_persistence_and_service_isolation(tmp_path):
    db_path = tmp_path / "restart.sqlite3"
    svc_a = make_service("orders-custom", route="/v1/orders")
    svc_b = make_service("search-custom", method="GET", route="/v1/search")

    with DynamicSloEvaluator(db_path) as ev1:
        ev1.evaluate_buckets(svc_a, [bad_bucket(0)])
        ev1.evaluate_buckets(svc_b, [make_bucket(0)])

    # Simulate restart on the same SQLite file
    with DynamicSloEvaluator(db_path) as ev2:
        r_a = ev2.evaluate_buckets(svc_a, [bad_bucket(1)])
        r_b = ev2.evaluate_buckets(svc_b, [bad_bucket(1)])
        assert len(r_a["opened_incidents"]) == 1
        assert r_b["opened_incidents"] == []
        inc_a = r_a["opened_incidents"][0]
        # Duplicate after restart is skipped
        dup = ev2.evaluate_buckets(svc_a, [bad_bucket(0), bad_bucket(1)])
        assert dup["skipped_duplicates"] == 2
        ev2.evaluate_buckets(svc_a, [make_bucket(2)])

    with DynamicSloEvaluator(db_path) as ev3:
        rec = ev3.evaluate_buckets(svc_a, [make_bucket(3)])
        assert rec["recovered_incidents"] == [inc_a]
        assert ev3.list_incidents(service="orders-custom", status="recovered")["total"] == 1
        assert ev3.list_incidents(service="search-custom")["total"] == 0
        assert ev3.get_incident("dslo-nonexistent") is None
        assert ev3.list_incidents(limit=1, offset=0)["total"] == 1

    # Verify standalone SQLite schema exists without external DB dependencies
    conn = sqlite3.connect(db_path)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {"service_states", "processed_buckets", "episodes", "episode_evidence"} <= tables


def test_module_isolation_and_custom_policy():
    policy = DynamicSloPolicy(entry_buckets=3, recovery_buckets=2, minimum_requests=10, maximum_lag_seconds=120)
    svc = make_service("isolated-service", route="/v1/custom")
    with DynamicSloEvaluator(":memory:", policy=policy) as evaluator:
        res = evaluator.evaluate_buckets(
            svc,
            [
                bad_bucket(0, requests=10),
                bad_bucket(1, requests=10),
                bad_bucket(2, requests=10),
            ],
        )
        assert len(res["opened_incidents"]) == 1

    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    check = (
        "import sys; "
        f"sys.path.insert(0, {src_dir!r}); "
        "import sentinelops.admin.evaluation; "
        "forbidden = {'sentinelops.api', 'sentinelops.incidents.repository', 'asyncpg', 'fastapi'}; "
        "leaked = sorted(forbidden & set(sys.modules)); "
        "assert not leaked, f'unexpected imports: {leaked}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", check],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


@pytest.mark.parametrize("change", [{"method": "GET"}, {"route": "/v2/invoices"}])
def test_endpoint_switch_keeps_open_incidents_separate_after_restart(tmp_path, change):
    db = tmp_path / "episodes.db"
    original = make_service()
    other = make_service(revision=2, **change)
    with DynamicSloEvaluator(db) as evaluator:
        first, = evaluator.evaluate_buckets(original, [bad_bucket(0), bad_bucket(1)])["opened_incidents"]
        second, = evaluator.evaluate_buckets(other, [bad_bucket(2), bad_bucket(3)])["opened_incidents"]
        assert first != second
    with DynamicSloEvaluator(db) as evaluator:
        restored = {**original, "revision": 3}
        result = evaluator.evaluate_buckets(restored, [make_bucket(4), make_bucket(5)])
        assert result["recovered_incidents"] == [first]
        assert evaluator.get_incident(second)["status"] == "open"
        assert evaluator.get_incident(first)["breach_buckets"] == 2


def test_recovery_count_tracks_only_consecutive_healthy_windows():
    cfg = make_service()
    with DynamicSloEvaluator(":memory:") as evaluator:
        incident, = evaluator.evaluate_buckets(cfg, [bad_bucket(0), bad_bucket(1)])["opened_incidents"]
        evaluator.evaluate_buckets(cfg, [make_bucket(2), bad_bucket(3)])
        assert evaluator.get_incident(incident)["recovery_buckets"] == 0
        evaluator.evaluate_buckets(cfg, [make_bucket(4), make_bucket(6)])
        assert evaluator.get_incident(incident)["recovery_buckets"] == 1
        evaluator.evaluate_buckets(cfg, [make_bucket(7)])
        assert evaluator.get_incident(incident)["recovery_buckets"] == 2


def _eval_wal_init_worker(db_path: str, idx: int, barrier: object, out_queue: object) -> None:
    try:
        barrier.wait(timeout=30.0)
        with DynamicSloEvaluator(db_path) as evaluator:
            evaluator.evaluate_buckets(make_service(f"svc-{idx}", route=f"/v1/s{idx}", revision=1), [make_bucket(0)])
        out_queue.put("ok")
    except Exception as exc:
        out_queue.put(f"{type(exc).__name__}: {exc}")


def test_concurrent_multiprocess_wal_initialization_and_integrity(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    db_path = tmp_path / "eval_wal.db"
    barrier = ctx.Barrier(6)
    out_queue = ctx.Queue()
    procs = [
        ctx.Process(target=_eval_wal_init_worker, args=(str(db_path), idx, barrier, out_queue))
        for idx in range(6)
    ]
    try:
        for proc in procs:
            proc.start()
        for proc in procs:
            proc.join(timeout=30.0)
        results = []
        for _ in procs:
            try:
                results.append(out_queue.get(timeout=5.0))
            except queue.Empty:
                break
        assert all(proc.exitcode == 0 for proc in procs), [proc.exitcode for proc in procs]
        assert results == ["ok"] * 6, f"workers failed: {results}"
        with sqlite3.connect(db_path) as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            assert conn.execute("SELECT COUNT(*) FROM service_states").fetchone()[0] == 6
    finally:
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=5.0)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=5.0)
            if proc.pid is not None:
                proc.close()
        out_queue.cancel_join_thread()
        out_queue.close()


def test_endpoint_switch_back_disabled_records_revision_and_disable_evidence(tmp_path):
    db_path = tmp_path / "switch_back_disabled.db"
    a_v1 = make_service("ep-svc", method="POST", route="/v1/a", enabled=True, revision=1)
    b_v2 = make_service("ep-svc", method="GET", route="/v2/b", enabled=True, revision=2)
    a_v3_off = make_service("ep-svc", method="POST", route="/v1/a", enabled=False, revision=3)
    a_v4_on = make_service("ep-svc", method="POST", route="/v1/a", enabled=True, revision=4)

    with DynamicSloEvaluator(db_path) as evaluator:
        inc_a, = evaluator.evaluate_buckets(a_v1, [bad_bucket(0), bad_bucket(1)])["opened_incidents"]
        evaluator.evaluate_buckets(b_v2, [])
        res_off = evaluator.evaluate_buckets(a_v3_off, [])
        assert res_off["health_status"] == "disabled"
        assert res_off["active_incident_id"] == inc_a

        detail = evaluator.get_incident(inc_a)
        assert detail["status"] == "open"
        assert detail["last_revision"] == 3
        rev_events = [ev for ev in detail["evidence"] if ev["kind"] == "revision_changed"]
        assert [ev["config_revision"] for ev in rev_events] == [2, 3]
        assert [ev["bucket_end"] for ev in rev_events] == [
            timestamp(BASE + timedelta(minutes=1)),
            timestamp(BASE + timedelta(minutes=1)),
        ]
        disabled_events = [ev for ev in detail["evidence"] if ev["kind"] == "service_disabled"]
        assert [ev["config_revision"] for ev in disabled_events] == [3]

        evaluator.evaluate_buckets(a_v4_on, [make_bucket(2)])
        detail_on = evaluator.get_incident(inc_a)
        assert detail_on["status"] == "open"
        assert detail_on["last_revision"] == 4
        assert [ev["config_revision"] for ev in detail_on["evidence"] if ev["kind"] == "service_enabled"] == [4]
