"""Regression tests for offline endpoint pair migration (#0141)."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
from unittest.mock import patch

import pytest

from sentinelops.admin.evaluation import DynamicSloEvaluator
from sentinelops.admin.migration import can_rollback, prepare_pair, slo_path
from sentinelops.admin.registry import AdminServiceRegistry, RegistryIntegrityError
from sentinelops.telemetry.core import timestamp

BASE = datetime(2026, 12, 27, 4, 0, tzinfo=timezone.utc)
SERVICE = "student-api"
CONFIG = dict(name=SERVICE, method="GET", route="/courses", p95_ms=250, error_rate_pct=3, enabled=True)


def at(minute: int) -> str:
    return timestamp(BASE + timedelta(minutes=minute))


def bucket(minute: int, *, fail: bool = False) -> dict:
    return {"end_at": at(minute), "requests": 60, "errors": 20 if fail else 0, "p95_ms": 50}


def test_prepare_pair_rejects_overlapping_source_and_target_paths(tmp_path):
    source = tmp_path / "admin.db"
    AdminServiceRegistry(source).put_service(SERVICE, {**CONFIG, "revision": 0}, actor="a", at=at(0))

    # admin.db and admin.sqlite3 share slo_path() == admin.slo.db
    with pytest.raises(RegistryIntegrityError, match="overlap"):
        prepare_pair(tmp_path / "admin.sqlite3", source)
    assert not slo_path(source).exists()
    assert not (tmp_path / "admin.sqlite3").exists()

    with pytest.raises(RegistryIntegrityError, match="overlap"):
        prepare_pair(source, source)

    with pytest.raises(RegistryIntegrityError, match="overlap"):
        prepare_pair(slo_path(source), source)


def test_prepare_pair_cleans_partial_publish_and_allows_retry(tmp_path):
    source, target = tmp_path / "src.db", tmp_path / "dst.db"
    manifest = target.with_name(target.name + ".pair.json")
    AdminServiceRegistry(source).put_service(SERVICE, {**CONFIG, "revision": 0}, actor="a", at=at(0))

    # Pre-existing unrelated file must never be touched.
    unrelated = tmp_path / "keep.txt"
    unrelated.write_text("keep", encoding="utf-8")

    real_link = os.link
    for fail_at in (2, 3):
        calls = {"n": 0}

        def flaky_link(src_file, dst_file):
            calls["n"] += 1
            if calls["n"] == fail_at:
                raise OSError(f"injected link failure #{fail_at}")
            return real_link(src_file, dst_file)

        with patch("sentinelops.admin.migration.os.link", side_effect=flaky_link):
            with pytest.raises(OSError, match="injected link failure"):
                prepare_pair(target, source)
        assert not target.exists()
        assert not slo_path(target).exists()
        assert not manifest.exists()
        assert unrelated.read_text(encoding="utf-8") == "keep"

    pair = prepare_pair(target, source)
    assert pair and can_rollback(target)


def test_migration_preserves_processed_bucket_cursor_without_open_incident(tmp_path):
    source, target = tmp_path / "p1.db", tmp_path / "p2.db"
    legacy = AdminServiceRegistry(source)
    route_a = legacy.put_service(SERVICE, {**CONFIG, "route": "/a", "revision": 0}, actor="a", at=at(0))
    route_b = legacy.put_service(SERVICE, {**CONFIG, "route": "/b", "revision": 1}, actor="a", at=at(5))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        evaluator.evaluate_buckets(route_a, [bucket(3), bucket(4)])
        evaluator.evaluate_buckets(route_b, [bucket(5)])

    pair = prepare_pair(target, source)
    reg_v2 = AdminServiceRegistry(target, endpoints_enabled=True)
    with DynamicSloEvaluator(slo_path(target), pair_id=pair) as evaluator:
        state_a = evaluator.get_service_state(SERVICE, method="GET", route="/a")
        state_b = evaluator.get_service_state(SERVICE, method="GET", route="/b")
        assert state_a["last_bucket_end"] == at(4)
        assert state_b["last_bucket_end"] == at(5)

        a_ep = next(item for item in reg_v2.list_endpoints()["items"] if item["route"] == "/a")
        a_on = reg_v2.save_endpoint(
            {k: a_ep[k] for k in ("name", "method", "route", "p95_ms", "error_rate_pct", "revision")}
            | {"enabled": True},
            actor="operator",
            at=at(6),
        )
        res = evaluator.evaluate_buckets(a_on, [bucket(1, fail=True), bucket(2, fail=True)])
        assert res["opened_incidents"] == []
        assert res["skipped_stale"] == 2


@pytest.mark.parametrize("tamper", ["recovered_revision", "evidence_revision"])
def test_migration_rejects_invalid_recovered_and_evidence_revisions(tmp_path, tamper):
    source, target = tmp_path / "src.db", tmp_path / "dst.db"
    legacy = AdminServiceRegistry(source)
    s1 = legacy.put_service(SERVICE, {**CONFIG, "revision": 0}, actor="a", at=at(0))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        evaluator.evaluate_buckets(s1, [bucket(1, fail=True), bucket(2, fail=True)])
        evaluator.evaluate_buckets(s1, [bucket(3), bucket(4)])

    with closing(sqlite3.connect(slo_path(source))) as db:
        if tamper == "recovered_revision":
            db.execute("UPDATE episodes SET recovered_revision = 999")
        else:
            db.execute("UPDATE episode_evidence SET config_revision = 999 WHERE seq = 1")
        db.commit()

    with pytest.raises(RegistryIntegrityError, match="SLO"):
        prepare_pair(target, source)
    assert not target.exists()
    assert not slo_path(target).exists()


def test_migration_accepts_cross_route_evidence_revision_and_zero_write_rollback(tmp_path):
    source, target = tmp_path / "src.db", tmp_path / "dst.db"
    legacy = AdminServiceRegistry(source)
    s1 = legacy.put_service(SERVICE, {**CONFIG, "route": "/a", "revision": 0}, actor="a", at=at(0))
    s2 = legacy.put_service(SERVICE, {**CONFIG, "route": "/b", "revision": 1}, actor="a", at=at(3))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        evaluator.evaluate_buckets(s1, [bucket(1, fail=True), bucket(2, fail=True)])
        # Logs revision_changed with config_revision=2 (from route /b) on /a's episode.
        evaluator.evaluate_buckets(s2, [bucket(3)])

    pair = prepare_pair(target, source)
    assert can_rollback(target)
    AdminServiceRegistry(target, endpoints_enabled=True).check_ready()
    with DynamicSloEvaluator(slo_path(target), pair_id=pair):
        pass
    assert can_rollback(target)


def test_migration_records_migration_pause_reason_when_worker_behind(tmp_path):
    source, target = tmp_path / "p1.db", tmp_path / "p2.db"
    legacy = AdminServiceRegistry(source)
    legacy.put_service(SERVICE, {**CONFIG, "revision": 0}, actor="a", at=at(0))
    grades = legacy.put_service(SERVICE, {**CONFIG, "route": "/grades", "revision": 1}, actor="a", at=at(1))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        incident, = evaluator.evaluate_buckets(grades, [bucket(2, fail=True), bucket(3, fail=True)])["opened_incidents"]
    # A-B-A switch while worker is still on /grades rev 2.
    legacy.put_service(SERVICE, {**CONFIG, "revision": 2}, actor="a", at=at(4))

    pair = prepare_pair(target, source)
    reg = AdminServiceRegistry(target, endpoints_enabled=True)
    grades_ep = next(item for item in reg.list_endpoints()["items"] if item["route"] == "/grades")
    assert not grades_ep["enabled"] and grades_ep["revision"] == 4
    assert reg.endpoint_history(grades_ep["endpoint_id"])["items"][0]["actor"] == "migration_pause"

    with DynamicSloEvaluator(slo_path(target), pair_id=pair) as evaluator:
        detail = evaluator.get_incident(incident)
        assert detail["status"] == "open" and detail["last_revision"] == 4
        disabled = [ev for ev in detail["evidence"] if ev["kind"] == "service_disabled"]
        assert [(ev["config_revision"], ev["payload"]) for ev in disabled] == [
            (4, {"reason": "migration_pause", "incident_remains_open": True})
        ]
        assert any(ev["kind"] == "revision_changed" and ev["config_revision"] == 4 for ev in detail["evidence"])
    assert can_rollback(target)


def test_migration_records_migration_pause_reason_when_worker_moved_away(tmp_path):
    source, target = tmp_path / "p1.db", tmp_path / "p2.db"
    legacy = AdminServiceRegistry(source)
    legacy.put_service(SERVICE, {**CONFIG, "revision": 0}, actor="a", at=at(0))
    grades = legacy.put_service(SERVICE, {**CONFIG, "route": "/grades", "revision": 1}, actor="a", at=at(1))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        incident, = evaluator.evaluate_buckets(grades, [bucket(2, fail=True), bucket(3, fail=True)])["opened_incidents"]
    courses = legacy.put_service(SERVICE, {**CONFIG, "revision": 2}, actor="a", at=at(4))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        evaluator.evaluate_buckets(courses, [bucket(4)])

    pair = prepare_pair(target, source)
    reg = AdminServiceRegistry(target, endpoints_enabled=True)
    grades_ep = next(item for item in reg.list_endpoints()["items"] if item["route"] == "/grades")
    assert not grades_ep["enabled"] and grades_ep["revision"] == 4
    assert reg.endpoint_history(grades_ep["endpoint_id"])["items"][0]["actor"] == "migration_pause"

    with DynamicSloEvaluator(slo_path(target), pair_id=pair) as evaluator:
        detail = evaluator.get_incident(incident)
        assert detail["status"] == "open" and detail["last_revision"] == 4
        disabled = [ev for ev in detail["evidence"] if ev["kind"] == "service_disabled"]
        assert [(ev["config_revision"], ev["payload"]) for ev in disabled] == [
            (4, {"reason": "migration_pause", "incident_remains_open": True})
        ]
    assert can_rollback(target)


def test_migration_preserves_service_disabled_reason_when_already_disabled_before_switch(tmp_path):
    source, target = tmp_path / "p1.db", tmp_path / "p2.db"
    legacy = AdminServiceRegistry(source)
    grades = legacy.put_service(SERVICE, {**CONFIG, "route": "/grades", "revision": 0}, actor="a", at=at(0))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        incident, = evaluator.evaluate_buckets(grades, [bucket(1, fail=True), bucket(2, fail=True)])["opened_incidents"]
    # Operator disables /grades (rev 2), then switches to /courses (rev 3) before worker polls rev 2.
    legacy.put_service(SERVICE, {**CONFIG, "route": "/grades", "enabled": False, "revision": 1}, actor="operator", at=at(3))
    courses = legacy.put_service(SERVICE, {**CONFIG, "route": "/courses", "enabled": True, "revision": 2}, actor="operator", at=at(4))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        evaluator.evaluate_buckets(courses, [bucket(4)])

    pair = prepare_pair(target, source)
    reg = AdminServiceRegistry(target, endpoints_enabled=True)
    grades_ep = next(item for item in reg.list_endpoints()["items"] if item["route"] == "/grades")
    assert not grades_ep["enabled"] and grades_ep["revision"] == 2
    assert reg.endpoint_history(grades_ep["endpoint_id"])["items"][0]["actor"] == "operator"

    with DynamicSloEvaluator(slo_path(target), pair_id=pair) as evaluator:
        detail = evaluator.get_incident(incident)
        assert detail["status"] == "open" and detail["last_revision"] == 3
        disabled = [ev for ev in detail["evidence"] if ev["kind"] == "service_disabled"]
        assert [(ev["config_revision"], ev["payload"]) for ev in disabled] == [
            (2, {"reason": "service_disabled", "incident_remains_open": True})
        ]
        assert any(ev["kind"] == "revision_changed" and ev["config_revision"] == 3 for ev in detail["evidence"])
    assert can_rollback(target)


def test_migration_keeps_existing_service_disabled_and_distinct_later_migration_pause(tmp_path):
    source, target = tmp_path / "p1.db", tmp_path / "p2.db"
    legacy = AdminServiceRegistry(source)
    grades = legacy.put_service(SERVICE, {**CONFIG, "route": "/grades", "revision": 0}, actor="a", at=at(0))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        incident, = evaluator.evaluate_buckets(grades, [bucket(1, fail=True), bucket(2, fail=True)])["opened_incidents"]
    grades_off = legacy.put_service(SERVICE, {**CONFIG, "route": "/grades", "enabled": False, "revision": 1}, actor="operator", at=at(3))
    with DynamicSloEvaluator(slo_path(source)) as evaluator:
        evaluator.evaluate_buckets(grades_off, [])
    # Re-enable /grades (rev 3) and switch to /courses (rev 4) while worker is still at rev 2.
    legacy.put_service(SERVICE, {**CONFIG, "route": "/grades", "enabled": True, "revision": 2}, actor="operator", at=at(4))
    legacy.put_service(SERVICE, {**CONFIG, "route": "/courses", "enabled": True, "revision": 3}, actor="operator", at=at(5))

    pair = prepare_pair(target, source)
    reg = AdminServiceRegistry(target, endpoints_enabled=True)
    grades_ep = next(item for item in reg.list_endpoints()["items"] if item["route"] == "/grades")
    assert not grades_ep["enabled"] and grades_ep["revision"] == 5
    assert reg.endpoint_history(grades_ep["endpoint_id"])["items"][0]["actor"] == "migration_pause"

    with DynamicSloEvaluator(slo_path(target), pair_id=pair) as evaluator:
        detail = evaluator.get_incident(incident)
        assert detail["status"] == "open" and detail["last_revision"] == 5
        disabled = [ev for ev in detail["evidence"] if ev["kind"] == "service_disabled"]
        assert [(ev["config_revision"], ev["payload"]["reason"]) for ev in disabled] == [
            (2, "service_disabled"),
            (5, "migration_pause"),
        ]
    assert can_rollback(target)
