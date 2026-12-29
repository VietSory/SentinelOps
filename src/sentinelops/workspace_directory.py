"""Standalone SQLite directory for workspace catalog metadata.

Stores only ``{id, name, kind, port, revision}`` rows in ``workspaces`` and
rename history in ``workspace_audit``. No tokens, telemetry URLs, endpoints, or
incident records belong in this database.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import threading
from typing import Any
from unicodedata import category, normalize

from sentinelops.admin.registry import BUSY_TIMEOUT_MS, MAX_REVISION, SERVICE_NAME_RE, _ensure_wal

ALLOWED_KINDS = frozenset({"ecommerce", "education", "external"})
PROFILE_KEYS = frozenset({"id", "name", "kind", "port"})
FORBIDDEN_NAME_CHARS = frozenset({"<", ">"})
FORBIDDEN_UNICODE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
MAX_NAME_LENGTH = 80
MAX_ACTOR_LENGTH = 256
SELECT_WORKSPACE = "SELECT id, name, kind, port, revision FROM workspaces"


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
    if not isinstance(workspace_id, str) or not 1 <= len(workspace_id) <= 63 or not SERVICE_NAME_RE.fullmatch(workspace_id):
        raise ValueError("workspace id must be a lowercase slug (1-63 chars)")
    return workspace_id


def _validate_text(raw: Any, label: str, max_len: int, *, forbidden_chars: frozenset[str] = frozenset()) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{label} must be a string")
    if any(category(ch) in FORBIDDEN_UNICODE_CATEGORIES or ch in forbidden_chars for ch in raw):
        raise ValueError(f"{label} contains forbidden characters")
    cleaned = " ".join(normalize("NFC", raw).split())
    if not 1 <= len(cleaned) <= max_len:
        raise ValueError(f"{label} must be 1-{max_len} characters after normalization")
    return cleaned


def _normalize_name(raw: Any) -> tuple[str, str]:
    cleaned = _validate_text(raw, "workspace name", MAX_NAME_LENGTH, forbidden_chars=FORBIDDEN_NAME_CHARS)
    return cleaned, cleaned.casefold()


def _validate_profiles(profiles: Any) -> list[dict[str, Any]]:
    if not isinstance(profiles, (list, tuple)) or not profiles:
        raise ValueError("profiles must be a non-empty list of dicts")
    validated, seen = [], {"id": set(), "port": set(), "name_key": set()}
    for item in profiles:
        if not isinstance(item, dict) or set(item) != PROFILE_KEYS:
            raise ValueError("each profile must contain exactly id, name, kind, port")
        name, name_key = _normalize_name(item["name"])
        kind, port = item["kind"], item["port"]
        if not isinstance(kind, str) or kind not in ALLOWED_KINDS:
            raise ValueError(f"workspace kind must be one of {sorted(ALLOWED_KINDS)}")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("workspace port must be an integer in [1, 65535]")
        entry = {"id": _validate_id(item["id"]), "name": name, "name_key": name_key, "kind": kind, "port": port}
        for field, values in seen.items():
            if entry[field] in values:
                raise ValueError(f"duplicate workspace {field} in profiles: {entry[field]}")
            values.add(entry[field])
        validated.append(entry)
    return validated


def _check_unique(conn: sqlite3.Connection, *, column: str, value: Any, exclude_id: str | None = None) -> str | None:
    if exclude_id is None:
        row = conn.execute(f"SELECT id FROM workspaces WHERE {column} = ?", (value,)).fetchone()
    else:
        row = conn.execute(f"SELECT id FROM workspaces WHERE {column} = ? AND id != ?", (value, exclude_id)).fetchone()
    return row["id"] if row is not None else None


class WorkspaceDirectory:
    """Thread-safe and process-safe SQLite store for workspace catalog metadata."""

    def __init__(self, path: Path, profiles: list[dict[str, Any]]) -> None:
        self.path = _validate_path(path)
        validated = _validate_profiles(profiles)
        self._lock = threading.Lock()
        self.created_ids = self._seed(validated)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.path), timeout=BUSY_TIMEOUT_MS / 1000.0, isolation_level=None, check_same_thread=False
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA foreign_keys = ON")
            _ensure_wal(conn)
            conn.execute("PRAGMA synchronous = FULL")
            return conn
        except Exception:
            conn.close()
            raise

    def _seed(self, profiles: list[dict[str, Any]]) -> frozenset[str]:
        created = set()
        now = _utc_now()
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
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
                    "SELECT kind, port FROM workspaces WHERE id = ?", (profile["id"],)
                ).fetchone()
                if existing is not None:
                    if existing["kind"] != profile["kind"] or existing["port"] != profile["port"]:
                        raise ValueError(f"workspace {profile['id']} immutable kind/port mismatch on restart")
                    continue
                created.add(profile["id"])
                if owner := _check_unique(conn, column="port", value=profile["port"]):
                    raise ValueError(f"workspace port {profile['port']} already assigned to {owner}")
                if owner := _check_unique(conn, column="name_key", value=profile["name_key"]):
                    raise WorkspaceConflict(f"workspace name already assigned to {owner}")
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
        return frozenset(created)

    def list(self) -> list[dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            return [dict(row) for row in conn.execute(f"{SELECT_WORKSPACE} ORDER BY id ASC")]

    def get(self, workspace_id: str) -> dict[str, Any]:
        key = _validate_id(workspace_id)
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(f"{SELECT_WORKSPACE} WHERE id = ?", (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            return dict(row)

    def rename(self, workspace_id: str, name: str, revision: int, *, actor: str) -> dict[str, Any]:
        key = _validate_id(workspace_id)
        new_name, new_name_key = _normalize_name(name)
        if type(revision) is not int or not 1 <= revision <= MAX_REVISION:
            raise ValueError("revision must be an integer >= 1")
        clean_actor = _validate_text(actor, "actor", MAX_ACTOR_LENGTH)
        new_revision = revision + 1

        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(f"{SELECT_WORKSPACE} WHERE id = ?", (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            if row["revision"] != revision:
                raise WorkspaceConflict("stale workspace revision")
            if _check_unique(conn, column="name_key", value=new_name_key, exclude_id=key):
                raise WorkspaceConflict("workspace name already exists")
            try:
                cursor = conn.execute(
                    "UPDATE workspaces SET name = ?, name_key = ?, revision = ? WHERE id = ? AND revision = ?",
                    (new_name, new_name_key, new_revision, key, revision),
                )
            except sqlite3.IntegrityError:
                raise WorkspaceConflict("workspace name already exists") from None
            if cursor.rowcount != 1:
                raise WorkspaceConflict("stale workspace revision")
            conn.execute(
                "INSERT INTO workspace_audit (workspace_id, revision, previous_name, new_name, actor, at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, new_revision, row["name"], new_name, clean_actor, _utc_now()),
            )
            conn.execute("COMMIT")
            return {**dict(row), "name": new_name, "revision": new_revision}
