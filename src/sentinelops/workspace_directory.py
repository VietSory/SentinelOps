"""Standalone SQLite directory for workspace catalog metadata.

Stores only workspace ``{id, name, kind, port, revision}`` records and rename
audit rows in ``workspace_audit``. No tokens, telemetry URLs, endpoints, or
incident records belong in this database.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any
from unicodedata import category, normalize

ALLOWED_KINDS = frozenset({"ecommerce", "education", "external"})
PROFILE_KEYS = frozenset({"id", "name", "kind", "port"})
WORKSPACE_ID_RE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
FORBIDDEN_NAME_CHARS = frozenset({"<", ">"})
FORBIDDEN_UNICODE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
MAX_ID_LENGTH = 63
MAX_NAME_LENGTH = 80
MAX_ACTOR_LENGTH = 256
MAX_REVISION = 2**63 - 2
BUSY_TIMEOUT_MS = 5000


class WorkspaceConflict(Exception):
    """Workspace name collision or stale revision conflict."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate_path(path: str | Path) -> Path:
    raw = str(path)
    if not raw.strip() or raw == ":memory:" or "://" in raw or "\x00" in raw:
        raise ValueError("workspace directory requires a local SQLite file path")
    return Path(raw)


def _validate_id(workspace_id: Any) -> str:
    if (not isinstance(workspace_id, str)
            or not 1 <= len(workspace_id) <= MAX_ID_LENGTH
            or not WORKSPACE_ID_RE.fullmatch(workspace_id)):
        raise ValueError("workspace id must be a lowercase slug (1-63 chars)")
    return workspace_id


def _normalize_name(raw: Any) -> tuple[str, str]:
    if not isinstance(raw, str):
        raise ValueError("workspace name must be a string")
    if any(category(ch) in FORBIDDEN_UNICODE_CATEGORIES or ch in FORBIDDEN_NAME_CHARS for ch in raw):
        raise ValueError("workspace name contains forbidden characters")
    cleaned = " ".join(normalize("NFC", raw).split())
    if not cleaned or len(cleaned) > MAX_NAME_LENGTH:
        raise ValueError(f"workspace name must be 1-{MAX_NAME_LENGTH} characters after normalization")
    return cleaned, cleaned.casefold()


def _validate_actor(actor: Any) -> str:
    if not isinstance(actor, str):
        raise ValueError("actor must be a string")
    if any(category(ch) in FORBIDDEN_UNICODE_CATEGORIES for ch in actor):
        raise ValueError("actor contains forbidden characters")
    cleaned = actor.strip()
    if not 1 <= len(cleaned) <= MAX_ACTOR_LENGTH:
        raise ValueError(f"actor must be 1-{MAX_ACTOR_LENGTH} characters")
    return cleaned


def _validate_revision(revision: Any) -> int:
    if type(revision) is not int or not 1 <= revision <= MAX_REVISION:
        raise ValueError("revision must be an integer >= 1")
    return revision


def _validate_profiles(profiles: Any) -> list[dict[str, Any]]:
    if not isinstance(profiles, (list, tuple)) or not profiles:
        raise ValueError("profiles must be a non-empty list of dicts")
    validated: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_ports: set[int] = set()
    seen_names: set[str] = set()
    for item in profiles:
        if not isinstance(item, dict) or set(item) != PROFILE_KEYS:
            raise ValueError("each profile must contain exactly id, name, kind, port")
        workspace_id = _validate_id(item["id"])
        name, name_key = _normalize_name(item["name"])
        kind = item["kind"]
        if not isinstance(kind, str) or kind not in ALLOWED_KINDS:
            raise ValueError(f"workspace kind must be one of {sorted(ALLOWED_KINDS)}")
        port = item["port"]
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("workspace port must be an integer in [1, 65535]")
        if workspace_id in seen_ids:
            raise ValueError(f"duplicate workspace id in profiles: {workspace_id}")
        if port in seen_ports:
            raise ValueError(f"duplicate workspace port in profiles: {port}")
        if name_key in seen_names:
            raise ValueError(f"duplicate workspace name in profiles: {name}")
        seen_ids.add(workspace_id)
        seen_ports.add(port)
        seen_names.add(name_key)
        validated.append({
            "id": workspace_id,
            "name": name,
            "name_key": name_key,
            "kind": kind,
            "port": port,
        })
    return validated


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "port": int(row["port"]),
        "revision": int(row["revision"]),
    }


def _ensure_wal(conn: sqlite3.Connection) -> None:
    deadline = time.monotonic() + (BUSY_TIMEOUT_MS / 1000.0)
    delay = 0.005
    while True:
        try:
            current = conn.execute("PRAGMA journal_mode").fetchone()
            if current and str(current[0]).lower() == "wal":
                return
            updated = conn.execute("PRAGMA journal_mode = WAL").fetchone()
            if updated and str(updated[0]).lower() == "wal":
                return
            raise sqlite3.OperationalError(
                f"failed to enable WAL journal mode (got {updated[0] if updated else None!r})"
            )
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" not in msg and "busy" not in msg) or time.monotonic() >= deadline:
                raise
            time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
            delay = min(delay * 2, 0.05)


class WorkspaceDirectory:
    """Thread-safe and process-safe SQLite store for workspace catalog metadata."""

    def __init__(self, path: Path, profiles: list[dict[str, Any]]) -> None:
        self.path = _validate_path(path)
        validated = _validate_profiles(profiles)
        self._lock = threading.Lock()
        self._seed(validated)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.path),
            timeout=BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys = ON")
        _ensure_wal(conn)
        conn.execute("PRAGMA synchronous = FULL")
        return conn

    def _seed(self, profiles: list[dict[str, Any]]) -> None:
        now = _utc_now()
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS workspaces (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        name_key TEXT NOT NULL UNIQUE,
                        kind TEXT NOT NULL CHECK (kind IN ('ecommerce', 'education', 'external')),
                        port INTEGER NOT NULL UNIQUE CHECK (port BETWEEN 1 AND 65535),
                        revision INTEGER NOT NULL CHECK (revision >= 1)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS workspace_audit (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        workspace_id TEXT NOT NULL REFERENCES workspaces(id),
                        revision INTEGER NOT NULL CHECK (revision >= 1),
                        previous_name TEXT,
                        new_name TEXT NOT NULL,
                        actor TEXT NOT NULL,
                        at TEXT NOT NULL,
                        UNIQUE (workspace_id, revision)
                    )
                    """
                )
                for profile in profiles:
                    existing = conn.execute(
                        "SELECT id, kind, port FROM workspaces WHERE id = ?",
                        (profile["id"],),
                    ).fetchone()
                    if existing is not None:
                        if existing["kind"] != profile["kind"] or int(existing["port"]) != profile["port"]:
                            raise ValueError(
                                f"workspace {profile['id']} immutable kind/port mismatch on restart"
                            )
                        continue
                    port_owner = conn.execute(
                        "SELECT id FROM workspaces WHERE port = ?",
                        (profile["port"],),
                    ).fetchone()
                    if port_owner is not None:
                        raise ValueError(
                            f"workspace port {profile['port']} already assigned to {port_owner['id']}"
                        )
                    name_owner = conn.execute(
                        "SELECT id FROM workspaces WHERE name_key = ?",
                        (profile["name_key"],),
                    ).fetchone()
                    if name_owner is not None:
                        raise WorkspaceConflict(
                            f"workspace name already assigned to {name_owner['id']}"
                        )
                    conn.execute(
                        "INSERT INTO workspaces (id, name, name_key, kind, port, revision) VALUES (?, ?, ?, ?, ?, 1)",
                        (profile["id"], profile["name"], profile["name_key"], profile["kind"], profile["port"]),
                    )
                    conn.execute(
                        "INSERT INTO workspace_audit (workspace_id, revision, previous_name, new_name, actor, at) "
                        "VALUES (?, 1, NULL, ?, 'seed', ?)",
                        (profile["id"], profile["name"], now),
                    )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def list(self) -> list[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, name, kind, port, revision FROM workspaces ORDER BY id ASC"
            ).fetchall()
            return [_row_to_dict(row) for row in rows]

    def get(self, workspace_id: str) -> dict[str, Any]:
        key = _validate_id(workspace_id)
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id, name, kind, port, revision FROM workspaces WHERE id = ?",
                (key,),
            ).fetchone()
            if row is None:
                raise KeyError(key)
            return _row_to_dict(row)

    def rename(self, workspace_id: str, name: str, revision: int, *, actor: str) -> dict[str, Any]:
        key = _validate_id(workspace_id)
        new_name, new_name_key = _normalize_name(name)
        expected_revision = _validate_revision(revision)
        clean_actor = _validate_actor(actor)
        new_revision = expected_revision + 1
        recorded_at = _utc_now()

        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT id, name, kind, port, revision FROM workspaces WHERE id = ?",
                    (key,),
                ).fetchone()
                if row is None:
                    raise KeyError(key)
                if int(row["revision"]) != expected_revision:
                    raise WorkspaceConflict("stale workspace revision")
                collision = conn.execute(
                    "SELECT id FROM workspaces WHERE name_key = ? AND id != ?",
                    (new_name_key, key),
                ).fetchone()
                if collision is not None:
                    raise WorkspaceConflict("workspace name already exists")
                try:
                    cursor = conn.execute(
                        "UPDATE workspaces SET name = ?, name_key = ?, revision = ? WHERE id = ? AND revision = ?",
                        (new_name, new_name_key, new_revision, key, expected_revision),
                    )
                except sqlite3.IntegrityError:
                    raise WorkspaceConflict("workspace name already exists") from None
                if cursor.rowcount != 1:
                    raise WorkspaceConflict("stale workspace revision")
                conn.execute(
                    "INSERT INTO workspace_audit (workspace_id, revision, previous_name, new_name, actor, at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (key, new_revision, row["name"], new_name, clean_actor, recorded_at),
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            return {
                "id": row["id"],
                "name": new_name,
                "kind": row["kind"],
                "port": int(row["port"]),
                "revision": new_revision,
            }
