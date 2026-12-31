"""SQLite-backed audited workspace admin preferences and access limits store."""
from __future__ import annotations

from contextlib import closing
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any

from sentinelops.admin.registry import BUSY_TIMEOUT_MS, MAX_REVISION, _ensure_wal
from sentinelops.telemetry.core import timestamp

ALLOWED_ROLES = frozenset({"admin", "operator", "viewer"})
DEFAULT_EVENTS = (
    "early_warning",
    "warning_cleared",
    "incident_opened",
    "proposal_pending",
    "outcome",
)
ALLOWED_EVENTS = frozenset(DEFAULT_EVENTS)
SOURCE_KEYS = ("prometheus", "jaeger", "otel")
PAYLOAD_KEYS = frozenset({"revision", "roles", "notifications", "sources"})
NOTIFICATION_KEYS = frozenset({"enabled", "events"})
MAX_ROLES = 200
MAX_HISTORY_LIMIT = 500
# Non-email, non-URL, non-ARN opaque subject identifiers (e.g. Cognito sub UUIDs).
SUBJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class PreferenceConflict(Exception):
    """Expected revision does not match the stored workspace preferences revision."""


def _default_state() -> dict[str, Any]:
    return {
        "revision": 1,
        "roles": {},
        "notifications": {
            "enabled": True,
            "events": list(DEFAULT_EVENTS),
        },
        "sources": {key: True for key in SOURCE_KEYS},
    }


def _validate_subject(value: Any, label: str) -> str:
    if not isinstance(value, str) or not SUBJECT_RE.fullmatch(value):
        raise ValueError(f"{label} must be a non-email opaque subject identifier (1-128 chars)")
    return value


def _validate_payload(payload: Any, *, actor: Any) -> tuple[str, int, dict[str, Any]]:
    clean_actor = _validate_subject(actor, "actor")
    if not isinstance(payload, dict) or set(payload) != PAYLOAD_KEYS:
        raise ValueError("payload must contain exactly revision, roles, notifications, sources")

    revision = payload["revision"]
    if not isinstance(revision, int) or isinstance(revision, bool) or not 1 <= revision <= MAX_REVISION:
        raise ValueError("revision must be an integer >= 1 within bounds")

    raw_roles = payload["roles"]
    if not isinstance(raw_roles, dict):
        raise ValueError("roles must be a mapping of subject to workspace role")
    if len(raw_roles) > MAX_ROLES:
        raise ValueError(f"roles cannot exceed {MAX_ROLES} entries")
    roles: dict[str, str] = {}
    for subject, role in raw_roles.items():
        clean_subject = _validate_subject(subject, "role subject")
        if not isinstance(role, str) or role not in ALLOWED_ROLES:
            raise ValueError(f"role for {clean_subject} must be one of admin, operator, viewer")
        roles[clean_subject] = role

    if roles and roles.get(clean_actor) != "admin":
        raise ValueError("cannot remove or demote actor from admin role (self-lockout)")

    raw_notifications = payload["notifications"]
    if not isinstance(raw_notifications, dict) or set(raw_notifications) != NOTIFICATION_KEYS:
        raise ValueError("notifications must contain exactly enabled and events")
    enabled = raw_notifications["enabled"]
    if not isinstance(enabled, bool):
        raise ValueError("notifications.enabled must be a boolean")
    raw_events = raw_notifications["events"]
    if not isinstance(raw_events, list):
        raise ValueError("notifications.events must be a list")
    events: list[str] = []
    seen_events: set[str] = set()
    for event in raw_events:
        if not isinstance(event, str) or event not in ALLOWED_EVENTS:
            raise ValueError(f"unknown notification event: {event!r}")
        if event in seen_events:
            raise ValueError(f"duplicate notification event: {event!r}")
        seen_events.add(event)
        events.append(event)

    raw_sources = payload["sources"]
    if not isinstance(raw_sources, dict) or set(raw_sources) != set(SOURCE_KEYS):
        raise ValueError("sources must contain exactly prometheus, jaeger, otel")
    sources: dict[str, bool] = {}
    for key in SOURCE_KEYS:
        flag = raw_sources[key]
        if not isinstance(flag, bool):
            raise ValueError(f"sources.{key} must be a boolean")
        sources[key] = flag

    normalized = {
        "roles": dict(sorted(roles.items())),
        "notifications": {
            "enabled": enabled,
            "events": events,
        },
        "sources": sources,
    }
    return clean_actor, revision, normalized


class AdminPreferences:
    """Thread-safe and process-safe SQLite WAL store for one workspace's admin preferences."""

    def __init__(self, path: str | Path):
        raw = str(path)
        if not raw.strip() or raw == ":memory:" or "://" in raw or "\x00" in raw:
            raise ValueError("admin preferences requires a local SQLite file path")
        self.path = Path(raw)
        self._lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.path),
            timeout=BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys = ON")
        _ensure_wal(conn)
        conn.execute("PRAGMA synchronous = FULL")
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        if self._initialized:
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS admin_preferences (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    revision INTEGER NOT NULL CHECK (revision >= 1),
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    updated_by TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS admin_preferences_history (
                    revision INTEGER PRIMARY KEY CHECK (revision >= 2),
                    actor TEXT NOT NULL,
                    at TEXT NOT NULL,
                    before_json TEXT NOT NULL,
                    after_json TEXT NOT NULL
                )
                """
            )
            exists = conn.execute("SELECT 1 FROM admin_preferences WHERE id = 1").fetchone()
            if not exists:
                default = _default_state()
                conn.execute(
                    """
                    INSERT INTO admin_preferences (id, revision, state_json, updated_at, updated_by)
                    VALUES (1, ?, ?, ?, ?)
                    """,
                    (
                        default["revision"],
                        json.dumps(default, sort_keys=True),
                        timestamp(datetime.now(timezone.utc)),
                        "system",
                    ),
                )
            conn.execute("COMMIT")
            self._initialized = True
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def get(self) -> dict[str, Any]:
        """Return the current workspace preferences snapshot."""
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            row = conn.execute("SELECT state_json FROM admin_preferences WHERE id = 1").fetchone()
            return copy.deepcopy(json.loads(row["state_json"]))

    def save(self, payload: dict[str, Any], *, actor: str) -> dict[str, Any]:
        """Atomically replace workspace preferences with optimistic revision check."""
        clean_actor, expected_revision, normalized = _validate_payload(payload, actor=actor)
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT revision, state_json FROM admin_preferences WHERE id = 1"
                ).fetchone()
                current_revision = int(row["revision"])
                if expected_revision != current_revision:
                    raise PreferenceConflict(
                        f"stale revision: expected {expected_revision}, current is {current_revision}"
                    )
                if current_revision >= MAX_REVISION:
                    raise ValueError("revision limit reached")
                before = json.loads(row["state_json"])
                new_revision = current_revision + 1
                after = {"revision": new_revision, **normalized}
                now = timestamp(datetime.now(timezone.utc))
                before_json = json.dumps(before, sort_keys=True)
                after_json = json.dumps(after, sort_keys=True)
                conn.execute(
                    """
                    UPDATE admin_preferences
                    SET revision = ?, state_json = ?, updated_at = ?, updated_by = ?
                    WHERE id = 1
                    """,
                    (new_revision, after_json, now, clean_actor),
                )
                conn.execute(
                    """
                    INSERT INTO admin_preferences_history (revision, actor, at, before_json, after_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (new_revision, clean_actor, now, before_json, after_json),
                )
                conn.execute("COMMIT")
                return copy.deepcopy(after)
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def history(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return newest-first audit history entries."""
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_HISTORY_LIMIT:
            raise ValueError(f"limit must be an integer between 1 and {MAX_HISTORY_LIMIT}")
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            rows = conn.execute(
                """
                SELECT revision, actor, at, before_json, after_json
                FROM admin_preferences_history
                ORDER BY revision DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [
                {
                    "revision": int(row["revision"]),
                    "actor": row["actor"],
                    "at": row["at"],
                    "before": json.loads(row["before_json"]),
                    "after": json.loads(row["after_json"]),
                }
                for row in rows
            ]
