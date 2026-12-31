"""Independent SQLite WAL catalog for logical child workspaces (spaces) under a parent."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any

from sentinelops.admin.registry import BUSY_TIMEOUT_MS, MAX_REVISION, _ensure_wal
from sentinelops.workspace_directory import (
    MAX_ACTOR_LENGTH,
    _normalize_name,
    _utc_now,
    _validate_id,
    _validate_path,
    _validate_text,
)

MAX_SPACES = 12
MAX_SLUG_LENGTH = 32
SLUG_RE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
SELECT_SPACE = "SELECT id, parent_id, slug, name, archived, revision FROM spaces"


class SpaceConflict(Exception):
    """Space slug/name collision, capacity limit, or stale revision conflict."""


def _validate_slug(raw: Any) -> str:
    if not isinstance(raw, str) or not 1 <= len(raw) <= MAX_SLUG_LENGTH or not SLUG_RE.fullmatch(raw):
        raise ValueError("slug must be 1-32 lowercase letters, digits, or single hyphens")
    return raw


def _validate_origin(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw or any(ord(ch) < 33 or ord(ch) == 127 for ch in raw):
        raise ValueError("origin must be a non-empty string without control chars or whitespace")
    return raw


class SpaceCatalog:
    """Thread-safe and process-safe SQLite store for logical child spaces."""

    def __init__(self, path: Path, parent_id: str, port: int, origin: str | None = None) -> None:
        self.path = _validate_path(path)
        self.parent_id = _validate_id(parent_id)
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("port must be an integer in [1, 65535]")
        self.port = port
        self.origin = _validate_origin(origin)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.path),
            timeout=BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
            check_same_thread=False,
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

    def _init_schema(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS spaces (
                        id TEXT PRIMARY KEY,
                        parent_id TEXT NOT NULL,
                        slug TEXT NOT NULL UNIQUE,
                        name TEXT NOT NULL,
                        name_key TEXT NOT NULL UNIQUE,
                        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
                        revision INTEGER NOT NULL CHECK (revision >= 1)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS space_audit (
                        seq INTEGER PRIMARY KEY AUTOINCREMENT,
                        at TEXT NOT NULL,
                        actor TEXT NOT NULL,
                        resource TEXT NOT NULL REFERENCES spaces(id),
                        revision INTEGER NOT NULL CHECK (revision >= 1),
                        before_json TEXT,
                        after_json TEXT NOT NULL,
                        UNIQUE (resource, revision)
                    )
                    """
                )
                conn.execute(
                    "CREATE TRIGGER IF NOT EXISTS spaces_no_delete BEFORE DELETE ON spaces "
                    "BEGIN SELECT RAISE(ABORT, 'space deletion is disabled'); END"
                )
                conn.execute(
                    "CREATE TRIGGER IF NOT EXISTS space_audit_no_delete BEFORE DELETE ON space_audit "
                    "BEGIN SELECT RAISE(ABORT, 'space audit deletion is disabled'); END"
                )
                conn.execute(
                    "CREATE TRIGGER IF NOT EXISTS space_audit_no_update BEFORE UPDATE ON space_audit "
                    "BEGIN SELECT RAISE(ABORT, 'space audit updates are disabled'); END"
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def _to_public(self, row: sqlite3.Row) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "id": row["id"],
            "parent_id": row["parent_id"],
            "name": row["name"],
            "kind": "external",
            "revision": int(row["revision"]),
            "port": self.port,
            "archived": bool(row["archived"]),
        }
        if self.origin is not None:
            doc["origin"] = self.origin
        return doc

    def list(self, archived: bool = False) -> list[dict[str, Any]]:
        if not isinstance(archived, bool):
            raise ValueError("archived must be a boolean")
        flag = 1 if archived else 0
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                f"{SELECT_SPACE} WHERE parent_id = ? AND archived = ? ORDER BY id ASC",
                (self.parent_id, flag),
            ).fetchall()
            return [self._to_public(row) for row in rows]

    def get(self, space_id: str) -> dict[str, Any]:
        if not isinstance(space_id, str) or not space_id:
            raise KeyError(space_id)
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                f"{SELECT_SPACE} WHERE id = ? AND parent_id = ?",
                (space_id, self.parent_id),
            ).fetchone()
            if row is None:
                raise KeyError(space_id)
            return self._to_public(row)

    def create(self, slug: str, name: str, *, actor: str, initialize=None) -> dict[str, Any]:
        clean_slug = _validate_slug(slug)
        clean_name, name_key = _normalize_name(name)
        clean_actor = _validate_text(actor, "actor", MAX_ACTOR_LENGTH)
        space_id = f"{self.parent_id}--{clean_slug}"
        now = _utc_now()
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if conn.execute("SELECT 1 FROM spaces WHERE id = ? OR slug = ?", (space_id, clean_slug)).fetchone():
                    raise SpaceConflict("space slug already exists")
                if conn.execute("SELECT 1 FROM spaces WHERE name_key = ?", (name_key,)).fetchone():
                    raise SpaceConflict("space name already exists")
                total = conn.execute("SELECT COUNT(*) FROM spaces WHERE parent_id = ?", (self.parent_id,)).fetchone()[0]
                if total >= MAX_SPACES:
                    raise SpaceConflict(f"maximum of {MAX_SPACES} spaces reached")
                try:
                    conn.execute(
                        "INSERT INTO spaces (id, parent_id, slug, name, name_key, archived, revision) "
                        "VALUES (?, ?, ?, ?, ?, 0, 1)",
                        (space_id, self.parent_id, clean_slug, clean_name, name_key),
                    )
                except sqlite3.IntegrityError:
                    raise SpaceConflict("space slug or name already exists") from None
                if initialize is not None:
                    initialize(space_id)
                row = conn.execute(f"{SELECT_SPACE} WHERE id = ?", (space_id,)).fetchone()
                after = self._to_public(row)
                conn.execute(
                    "INSERT INTO space_audit (at, actor, resource, revision, before_json, after_json) "
                    "VALUES (?, ?, ?, 1, NULL, ?)",
                    (now, clean_actor, space_id, json.dumps(after, sort_keys=True)),
                )
                conn.execute("COMMIT")
                return after
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def update(
        self,
        space_id: str,
        *,
        revision: int,
        name: str,
        archived: bool,
        actor: str,
    ) -> dict[str, Any]:
        if type(revision) is not int or not 1 <= revision <= MAX_REVISION:
            raise ValueError("revision must be an integer >= 1")
        if not isinstance(archived, bool):
            raise ValueError("archived must be a boolean")
        clean_name, name_key = _normalize_name(name)
        clean_actor = _validate_text(actor, "actor", MAX_ACTOR_LENGTH)
        new_revision = revision + 1
        now = _utc_now()
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    f"{SELECT_SPACE} WHERE id = ? AND parent_id = ?",
                    (space_id, self.parent_id),
                ).fetchone()
                if row is None:
                    raise KeyError(space_id)
                if int(row["revision"]) != revision:
                    raise SpaceConflict("stale space revision")
                if conn.execute(
                    "SELECT 1 FROM spaces WHERE name_key = ? AND id != ?",
                    (name_key, space_id),
                ).fetchone():
                    raise SpaceConflict("space name already exists")
                before = self._to_public(row)
                try:
                    cursor = conn.execute(
                        "UPDATE spaces SET name = ?, name_key = ?, archived = ?, revision = ? "
                        "WHERE id = ? AND parent_id = ? AND revision = ?",
                        (clean_name, name_key, int(archived), new_revision, space_id, self.parent_id, revision),
                    )
                except sqlite3.IntegrityError:
                    raise SpaceConflict("space name already exists") from None
                if cursor.rowcount != 1:
                    raise SpaceConflict("stale space revision")
                updated_row = conn.execute(f"{SELECT_SPACE} WHERE id = ?", (space_id,)).fetchone()
                after = self._to_public(updated_row)
                conn.execute(
                    "INSERT INTO space_audit (at, actor, resource, revision, before_json, after_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        now,
                        clean_actor,
                        space_id,
                        new_revision,
                        json.dumps(before, sort_keys=True),
                        json.dumps(after, sort_keys=True),
                    ),
                )
                conn.execute("COMMIT")
                return after
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def history(self, limit: int = 50) -> list[dict[str, Any]]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer in [1, 100]")
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT at, actor, resource, revision, before_json, after_json "
                "FROM space_audit ORDER BY seq DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                {
                    "at": row["at"],
                    "actor": row["actor"],
                    "resource": row["resource"],
                    "revision": int(row["revision"]),
                    "before": json.loads(row["before_json"]) if row["before_json"] is not None else None,
                    "after": json.loads(row["after_json"]),
                }
                for row in rows
            ]
