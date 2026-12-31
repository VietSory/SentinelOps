"""Tests for the SQLite-backed workspace admin preferences store."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from sentinelops.admin.preferences import (
    DEFAULT_EVENTS,
    AdminPreferences,
    PreferenceConflict,
)

ADMIN_SUB = "11111111-2222-3333-4444-555555555555"
OPERATOR_SUB = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
VIEWER_SUB = "99999999-8888-7777-6666-555555555555"


def _payload(revision: int = 1, **overrides):
    data = {
        "revision": revision,
        "roles": {},
        "notifications": {
            "enabled": True,
            "events": list(DEFAULT_EVENTS),
        },
        "sources": {
            "prometheus": True,
            "jaeger": True,
            "otel": True,
        },
    }
    data.update(overrides)
    return data


def test_defaults_wal_and_persistence(tmp_path):
    db_path = tmp_path / "workspace-a" / "preferences.db"
    store = AdminPreferences(db_path)

    initial = store.get()
    assert initial == {
        "revision": 1,
        "roles": {},
        "notifications": {
            "enabled": True,
            "events": [
                "early_warning",
                "warning_cleared",
                "incident_opened",
                "proposal_pending",
                "outcome",
            ],
        },
        "sources": {
            "prometheus": True,
            "jaeger": True,
            "otel": True,
        },
    }
    assert store.history() == []

    with sqlite3.connect(db_path) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"

    saved = store.save(
        _payload(
            revision=1,
            roles={ADMIN_SUB: "admin", OPERATOR_SUB: "operator", VIEWER_SUB: "viewer"},
            notifications={"enabled": False, "events": ["incident_opened", "outcome"]},
            sources={"prometheus": True, "jaeger": False, "otel": True},
        ),
        actor=ADMIN_SUB,
    )
    assert saved["revision"] == 2

    reopened = AdminPreferences(db_path)
    assert reopened.get() == saved
    entries = reopened.history()
    assert len(entries) == 1
    assert entries[0]["revision"] == 2
    assert entries[0]["actor"] == ADMIN_SUB
    assert entries[0]["before"] == initial
    assert entries[0]["after"] == saved
    assert isinstance(entries[0]["at"], str) and entries[0]["at"]


def test_workspace_isolation(tmp_path):
    shop = AdminPreferences(tmp_path / "ecommerce" / "preferences.db")
    edu = AdminPreferences(tmp_path / "education" / "preferences.db")

    shop.save(_payload(revision=1, roles={ADMIN_SUB: "admin"}), actor=ADMIN_SUB)

    assert shop.get()["revision"] == 2
    assert edu.get()["revision"] == 1
    assert edu.get()["roles"] == {}
    assert edu.history() == []


def test_optimistic_revision_conflict_and_history_order(tmp_path):
    store = AdminPreferences(tmp_path / "preferences.db")

    r2 = store.save(
        _payload(revision=1, notifications={"enabled": True, "events": ["incident_opened"]}),
        actor=ADMIN_SUB,
    )
    r3 = store.save(
        _payload(revision=2, sources={"prometheus": True, "jaeger": True, "otel": False}),
        actor=ADMIN_SUB,
    )
    assert r2["revision"] == 2
    assert r3["revision"] == 3

    with pytest.raises(PreferenceConflict):
        store.save(_payload(revision=1), actor=ADMIN_SUB)
    with pytest.raises(PreferenceConflict):
        store.save(_payload(revision=2), actor=ADMIN_SUB)

    entries = store.history(limit=2)
    assert [e["revision"] for e in entries] == [3, 2]
    assert entries[0]["before"] == r2
    assert entries[0]["after"] == r3
    assert len(store.history(limit=1)) == 1


def test_full_replacement_and_reset_roles(tmp_path):
    store = AdminPreferences(tmp_path / "preferences.db")
    store.save(
        _payload(
            revision=1,
            roles={ADMIN_SUB: "admin", OPERATOR_SUB: "operator"},
            notifications={"enabled": False, "events": ["outcome"]},
            sources={"prometheus": False, "jaeger": False, "otel": False},
        ),
        actor=ADMIN_SUB,
    )

    reset = store.save(_payload(revision=2), actor=ADMIN_SUB)
    assert reset["revision"] == 3
    assert reset["roles"] == {}
    assert reset["notifications"]["enabled"] is True
    assert reset["sources"] == {"prometheus": True, "jaeger": True, "otel": True}


def test_prevent_self_lockout(tmp_path):
    store = AdminPreferences(tmp_path / "preferences.db")

    with pytest.raises(ValueError, match="self-lockout"):
        store.save(_payload(revision=1, roles={OPERATOR_SUB: "admin"}), actor=ADMIN_SUB)
    with pytest.raises(ValueError, match="self-lockout"):
        store.save(_payload(revision=1, roles={ADMIN_SUB: "operator"}), actor=ADMIN_SUB)
    with pytest.raises(ValueError, match="self-lockout"):
        store.save(_payload(revision=1, roles={ADMIN_SUB: "viewer"}), actor=ADMIN_SUB)

    store.save(
        _payload(revision=1, roles={ADMIN_SUB: "admin", OPERATOR_SUB: "admin"}),
        actor=ADMIN_SUB,
    )
    with pytest.raises(ValueError, match="self-lockout"):
        store.save(_payload(revision=2, roles={OPERATOR_SUB: "admin"}), actor=ADMIN_SUB)

    assert store.get()["revision"] == 2


@pytest.mark.parametrize("bad_path", ["", "   ", ":memory:", "file:///tmp/x.db", "a\x00b"])
def test_invalid_paths_rejected(bad_path):
    with pytest.raises(ValueError):
        AdminPreferences(bad_path)


@pytest.mark.parametrize(
    "bad_payload,actor",
    [
        (_payload(revision=0), ADMIN_SUB),
        (_payload(revision=True), ADMIN_SUB),
        ({**_payload(), "extra": 1}, ADMIN_SUB),
        ({"revision": 1, "roles": {}}, ADMIN_SUB),
        (_payload(roles={"admin@example.com": "admin"}), ADMIN_SUB),
        (_payload(roles={"https://example.com": "admin"}), ADMIN_SUB),
        (_payload(roles={"arn:aws:iam::123:user/a": "admin"}), ADMIN_SUB),
        (_payload(roles={ADMIN_SUB: "superadmin"}), ADMIN_SUB),
        (_payload(roles={ADMIN_SUB: "owner"}), ADMIN_SUB),
        (_payload(roles="bad"), ADMIN_SUB),
        (_payload(notifications={"enabled": True}), ADMIN_SUB),
        (_payload(notifications={"enabled": "yes", "events": []}), ADMIN_SUB),
        (_payload(notifications={"enabled": True, "events": ["unknown_event"]}), ADMIN_SUB),
        (_payload(notifications={"enabled": True, "events": ["outcome", "outcome"]}), ADMIN_SUB),
        (_payload(notifications={"enabled": True, "events": "outcome"}), ADMIN_SUB),
        (_payload(sources={"prometheus": True, "jaeger": True}), ADMIN_SUB),
        (_payload(sources={"prometheus": 1, "jaeger": True, "otel": True}), ADMIN_SUB),
        (_payload(), "admin@example.com"),
        (_payload(), ""),
        (_payload(), "https://evil.example"),
    ],
)
def test_strict_validation_rejects_bad_inputs(tmp_path, bad_payload, actor):
    store = AdminPreferences(tmp_path / "preferences.db")
    with pytest.raises(ValueError):
        store.save(bad_payload, actor=actor)
    assert store.get()["revision"] == 1
    assert store.history() == []


def test_history_limit_validation(tmp_path):
    store = AdminPreferences(tmp_path / "preferences.db")
    for bad in (0, -1, 501, True, "10"):
        with pytest.raises(ValueError):
            store.history(limit=bad)


def test_concurrent_writes_exactly_one_wins(tmp_path):
    store = AdminPreferences(tmp_path / "preferences.db")

    def attempt(idx: int):
        return store.save(
            _payload(
                revision=1,
                notifications={"enabled": idx % 2 == 0, "events": ["incident_opened"]},
            ),
            actor=f"sub-{idx}",
        )

    wins = 0
    conflicts = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(attempt, i) for i in range(6)]
        for fut in futures:
            try:
                fut.result()
                wins += 1
            except PreferenceConflict:
                conflicts += 1

    assert wins == 1
    assert conflicts == 5
    assert store.get()["revision"] == 2
    assert len(store.history()) == 1
