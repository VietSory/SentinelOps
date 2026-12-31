"""SQLite-backed admin service configuration registry with atomic revision history."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

from sentinelops.telemetry.core import BUSINESS_ROUTES, stable_id, timestamp

CORE_SERVICES = frozenset(BUSINESS_ROUTES)
CORE_DEFAULT_P95_MS = 750.0
CORE_DEFAULT_ERROR_RATE_PCT = 5.0
HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
EXCLUDED_ROUTES = frozenset({"__unmatched__", "/health", "/healthz", "/ready", "/readyz", "/livez", "/metrics", "/internal"})
EXCLUDED_ROUTE_PREFIXES = ("/internal/",)
SERVICE_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
ROUTE_RE = re.compile(r"/[A-Za-z0-9._~/{}:-]*")
SERVICE_KEYS = frozenset({"name", "method", "route", "p95_ms", "error_rate_pct", "enabled", "revision"})
MAX_REVISION = 2**63 - 2
BUSY_TIMEOUT_MS = 5000


class ServiceValidationError(ValueError):
    """Service configuration payload violates contract rules."""


class ServiceConflict(Exception):
    """Service expected revision does not match stored state."""


class AmbiguousService(ServiceConflict):
    """A legacy write cannot select an endpoint safely."""


class ServiceNotFound(Exception):
    """Service does not exist in the registry."""


class RegistryIntegrityError(RuntimeError):
    """Stored SQLite record failed integrity checks."""


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_endpoint(name: Any, method: Any, route: Any, *, allow_core: bool = False) -> tuple[str, str, str]:
    if not isinstance(name, str) or not 1 <= len(name) <= 63 or not SERVICE_NAME_RE.fullmatch(name):
        raise ServiceValidationError("name must be a lowercase slug (1-63 chars)")
    if name in CORE_SERVICES:
        if not allow_core:
            raise ServiceValidationError("core services cannot be managed via admin")
        if (method, route) != BUSINESS_ROUTES[name]:
            raise ServiceValidationError("core service identity must match BUSINESS_ROUTES")
    if not isinstance(method, str) or method not in HTTP_METHODS:
        raise ServiceValidationError("method must be an uppercase HTTP method")
    if (not isinstance(route, str) or not 1 <= len(route) <= 256
            or not ROUTE_RE.fullmatch(route) or "//" in route or ".." in route.split("/")):
        raise ServiceValidationError("route must be a valid path starting with '/'")
    if route in EXCLUDED_ROUTES or any(route.startswith(prefix) for prefix in EXCLUDED_ROUTE_PREFIXES):
        raise ServiceValidationError("probe and internal routes cannot be managed via admin")
    return name, method, route


def validate_service_payload(
    payload: Any, *, expected_name: str | None = None, allow_core: bool = False
) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != SERVICE_KEYS:
        raise ServiceValidationError("Service payload must contain exactly name, method, route, p95_ms, error_rate_pct, enabled, revision")
    name, method, route = validate_endpoint(payload["name"], payload["method"], payload["route"], allow_core=allow_core)
    if expected_name is not None and name != expected_name:
        raise ServiceValidationError("path and payload service names differ")
    p95_ms = payload["p95_ms"]
    if not _is_finite_number(p95_ms) or p95_ms <= 0:
        raise ServiceValidationError("p95_ms must be a finite number greater than 0")
    error_rate_pct = payload["error_rate_pct"]
    if not _is_finite_number(error_rate_pct) or not 0 <= error_rate_pct <= 100:
        raise ServiceValidationError("error_rate_pct must be a finite number in [0, 100]")
    enabled = payload["enabled"]
    if not isinstance(enabled, bool):
        raise ServiceValidationError("enabled must be a boolean")
    revision = payload["revision"]
    if not isinstance(revision, int) or isinstance(revision, bool) or not 0 <= revision <= MAX_REVISION:
        raise ServiceValidationError("revision must be a nonnegative integer within bounds")
    return {
        "name": name,
        "method": method,
        "route": route,
        "p95_ms": float(p95_ms),
        "error_rate_pct": float(error_rate_pct),
        "enabled": enabled,
        "revision": revision,
    }


def _row_to_service(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "name": row["name"],
        "method": row["method"],
        "route": row["route"],
        "p95_ms": float(row["p95_ms"]),
        "error_rate_pct": float(row["error_rate_pct"]),
        "enabled": bool(row["enabled"]),
        "revision": int(row["revision"]),
    }


def _ensure_wal(conn: sqlite3.Connection) -> None:
    """Enable WAL mode with bounded retry for SQLite's init-time lock race."""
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


def endpoint_id(name: str, method: str, route: str) -> str:
    return "ep-" + stable_id({"name": name, "method": method, "route": route})[:32]


def _endpoint_config(row: sqlite3.Row, *, allow_core: bool = False) -> dict[str, Any]:
    try:
        raw = json.loads(row["config_json"])
        if not isinstance(raw, dict):
            raise ValueError("config_json must be an object")
        archived = raw.pop("archived", None)
        if archived is not None and not isinstance(archived, bool):
            raise ValueError("archived must be a boolean")
        config = validate_service_payload(raw, allow_core=allow_core)
        if (endpoint_id(config["name"], config["method"], config["route"]) != row["endpoint_id"]
                or config["revision"] != row["revision"]):
            raise ValueError("inconsistent endpoint history")
    except (ValueError, TypeError) as exc:
        raise RegistryIntegrityError("invalid endpoint configuration") from exc
    result = {**config, "endpoint_id": row["endpoint_id"]}
    if archived is True:
        result["archived"] = True
    return result


class AdminServiceRegistry:
    """Thread-safe and process-safe local SQLite store for admin service configs."""

    def __init__(self, path: str | Path, *, endpoints_enabled: bool = False, allow_core: bool = False):
        raw = str(path)
        if not raw.strip() or raw == ":memory:" or "://" in raw or "\x00" in raw:
            raise ValueError("admin registry requires a local SQLite file path")
        self.path = Path(raw)
        self._lock = threading.Lock()
        self._initialized = False
        self.endpoints_enabled = endpoints_enabled
        self.allow_core = bool(allow_core)
        if endpoints_enabled:
            from sentinelops.admin.migration import verify_pair

            self.pair_id = verify_pair(self.path)
            if self.allow_core:
                self._seed_core_endpoints()

    def _has_archived_column(self, conn: sqlite3.Connection) -> bool:
        return any(row[1] == "archived" for row in conn.execute("PRAGMA table_info(admin_endpoints)"))

    def _ensure_archived_column(self, conn: sqlite3.Connection) -> None:
        if not self._has_archived_column(conn):
            conn.execute(
                "ALTER TABLE admin_endpoints ADD COLUMN archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))"
            )

    def _seed_core_endpoints(self, *, actor: str = "ecommerce-bootstrap", at: str | None = None) -> None:
        recorded_at = at if at is not None else timestamp(datetime.now(timezone.utc))
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            try:
                for name in sorted(BUSINESS_ROUTES):
                    method, route = BUSINESS_ROUTES[name]
                    key = endpoint_id(name, method, route)
                    if conn.execute("SELECT 1 FROM admin_endpoints WHERE endpoint_id=?", (key,)).fetchone():
                        continue
                    saved = {
                        "name": name,
                        "method": method,
                        "route": route,
                        "p95_ms": CORE_DEFAULT_P95_MS,
                        "error_rate_pct": CORE_DEFAULT_ERROR_RATE_PCT,
                        "enabled": True,
                        "revision": 1,
                    }
                    conn.execute(
                        "INSERT INTO admin_endpoints (endpoint_id,name,method,route,revision) VALUES (?,?,?,?,1)",
                        (key, name, method, route),
                    )
                    conn.execute(
                        "INSERT INTO admin_endpoint_history VALUES (?,?,?,?,?)",
                        (key, 1, json.dumps(saved, sort_keys=True), actor, recorded_at),
                    )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            self.path.resolve().as_uri() + "?mode=rw" if self.endpoints_enabled else str(self.path),
            uri=self.endpoints_enabled,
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
        if self.endpoints_enabled:
            row = conn.execute("SELECT pair_id FROM admin_pair").fetchone()
            if not row or row[0] != self.pair_id:
                raise RegistryIntegrityError("mismatched endpoint database")
            return
        if self._initialized:
            return
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='admin_pair'").fetchone():
            raise RegistryIntegrityError("endpoint database requires endpoints_enabled")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS admin_services (
                    name TEXT PRIMARY KEY,
                    method TEXT NOT NULL,
                    route TEXT NOT NULL,
                    p95_ms REAL NOT NULL,
                    error_rate_pct REAL NOT NULL,
                    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
                    revision INTEGER NOT NULL CHECK (revision >= 1)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS admin_service_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service_name TEXT NOT NULL,
                    revision INTEGER NOT NULL CHECK (revision >= 1),
                    config_json TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    at TEXT NOT NULL,
                    UNIQUE (service_name, revision),
                    FOREIGN KEY (service_name) REFERENCES admin_services(name)
                )
                """
            )
            conn.execute("COMMIT")
            self._initialized = True
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def check_ready(self) -> None:
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            if self.endpoints_enabled:
                conn.execute("SELECT 1 FROM admin_endpoints LIMIT 1")
            else:
                conn.execute("SELECT 1 FROM admin_services LIMIT 1")

    def list_endpoints(self, limit: int = 100, offset: int = 0, *, archived: bool = False) -> dict[str, Any]:
        if not 1 <= limit <= 100 or offset < 0:
            raise ServiceValidationError("invalid page")
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            conn.execute("BEGIN")
            has_archived = self._has_archived_column(conn)
            if not has_archived:
                if archived:
                    return {"items": [], "total": 0}
                total = conn.execute("SELECT COUNT(*) FROM admin_endpoints").fetchone()[0]
                rows = conn.execute(
                    "SELECT h.* FROM admin_endpoints e JOIN admin_endpoint_history h USING(endpoint_id,revision) "
                    "ORDER BY e.name,e.method,e.route LIMIT ? OFFSET ?", (limit, offset)
                )
            else:
                flag = 1 if archived else 0
                total = conn.execute("SELECT COUNT(*) FROM admin_endpoints WHERE archived=?", (flag,)).fetchone()[0]
                rows = conn.execute(
                    "SELECT h.* FROM admin_endpoints e JOIN admin_endpoint_history h USING(endpoint_id,revision) "
                    "WHERE e.archived=? ORDER BY e.name,e.method,e.route LIMIT ? OFFSET ?", (flag, limit, offset)
                )
            return {"items": [_endpoint_config(row, allow_core=self.allow_core) for row in rows], "total": total}

    def list_services(self) -> list[dict[str, Any]]:
        if self.endpoints_enabled:
            page = self.list_endpoints()
            if page["total"] > len(page["items"]) or len({x["name"] for x in page["items"]}) != page["total"]:
                raise AmbiguousService("Use /v1/admin/endpoints")
            return [{k: v for k, v in item.items() if k != "endpoint_id"} for item in page["items"]]
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            rows = conn.execute(
                "SELECT name, method, route, p95_ms, error_rate_pct, enabled, revision "
                "FROM admin_services ORDER BY name ASC"
            ).fetchall()
            return [_row_to_service(row) for row in rows]

    def put_service(self, name: str, payload: Any, *, actor: str, at: str | None = None) -> dict[str, Any]:
        if not isinstance(actor, str) or not 1 <= len(actor.strip()) <= 256:
            raise ValueError("actor must be a bounded non-empty string")
        normalized = validate_service_payload(payload, expected_name=name)
        if self.endpoints_enabled:
            result = self.save_endpoint(normalized, actor=actor, at=at, legacy=True)
            result.pop("endpoint_id")
            return result
        expected_revision = normalized["revision"]
        new_revision = expected_revision + 1
        saved = {**normalized, "revision": new_revision}
        recorded_at = at if at is not None else timestamp(datetime.now(timezone.utc))
        config_json = json.dumps(saved, sort_keys=True, separators=(",", ":"), allow_nan=False)

        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            try:
                if expected_revision == 0:
                    try:
                        conn.execute(
                            "INSERT INTO admin_services (name, method, route, p95_ms, error_rate_pct, enabled, revision) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (
                                saved["name"], saved["method"], saved["route"],
                                saved["p95_ms"], saved["error_rate_pct"], int(saved["enabled"]), new_revision,
                            ),
                        )
                    except sqlite3.IntegrityError:
                        raise ServiceConflict("service already exists") from None
                else:
                    cursor = conn.execute(
                        "UPDATE admin_services "
                        "SET method = ?, route = ?, p95_ms = ?, error_rate_pct = ?, enabled = ?, revision = ? "
                        "WHERE name = ? AND revision = ?",
                        (
                            saved["method"], saved["route"], saved["p95_ms"],
                            saved["error_rate_pct"], int(saved["enabled"]), new_revision,
                            saved["name"], expected_revision,
                        ),
                    )
                    if cursor.rowcount != 1:
                        raise ServiceConflict("service revision is stale or service does not exist")
                conn.execute(
                    "INSERT INTO admin_service_history (service_name, revision, config_json, actor, at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (saved["name"], new_revision, config_json, actor.strip(), recorded_at),
                )
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        return saved

    def save_endpoint(self, payload: Any, *, actor: str, at: str | None = None,
                      legacy: bool = False) -> dict[str, Any]:
        config = validate_service_payload(payload, allow_core=self.allow_core and not legacy)
        name, method, route = config["name"], config["method"], config["route"]
        if name in CORE_SERVICES and not config["enabled"]:
            raise ServiceValidationError("core services cannot be disabled")
        key = endpoint_id(name, method, route)
        expected = config["revision"]
        if not actor.strip() or len(actor) > 256:
            raise ServiceValidationError("invalid actor")
        saved = {**config, "revision": expected + 1}
        recorded_at = at if at is not None else timestamp(datetime.now(timezone.utc))
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            if legacy:
                matches = conn.execute(
                    "SELECT endpoint_id FROM admin_endpoints WHERE name=? LIMIT 2", (name,)
                ).fetchall()
                if len(matches) > 1 or (matches and matches[0][0] != key):
                    raise AmbiguousService("Use /v1/admin/endpoints")
            if expected == 0:
                try:
                    conn.execute(
                        "INSERT INTO admin_endpoints (endpoint_id,name,method,route,revision) VALUES (?,?,?,?,1)",
                        (key, name, method, route),
                    )
                except sqlite3.IntegrityError:
                    raise ServiceConflict("endpoint already exists") from None
            else:
                if self._has_archived_column(conn):
                    cursor = conn.execute(
                        "UPDATE admin_endpoints SET revision=revision+1, archived=0 "
                        "WHERE endpoint_id=? AND revision=? AND name=? AND method=? AND route=?",
                        (key, expected, name, method, route),
                    )
                else:
                    cursor = conn.execute(
                        "UPDATE admin_endpoints SET revision=revision+1 WHERE endpoint_id=? AND revision=? "
                        "AND name=? AND method=? AND route=?", (key, expected, name, method, route)
                    )
                if cursor.rowcount != 1:
                    raise ServiceConflict("stale endpoint revision")
            conn.execute(
                "INSERT INTO admin_endpoint_history VALUES (?,?,?,?,?)",
                (key, expected + 1, json.dumps(saved, sort_keys=True), actor.strip(), recorded_at),
            )
            conn.commit()
        return {**saved, "endpoint_id": key}

    def archive_endpoint(self, key: str, expected_revision: int, *, actor: str,
                         at: str | None = None) -> dict[str, Any]:
        if not isinstance(expected_revision, int) or isinstance(expected_revision, bool) or not 1 <= expected_revision <= MAX_REVISION:
            raise ServiceValidationError("expected_revision must be a positive integer within bounds")
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 256:
            raise ServiceValidationError("invalid actor")
        recorded_at = at if at is not None else timestamp(datetime.now(timezone.utc))
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._ensure_archived_column(conn)
                row = conn.execute(
                    "SELECT e.archived, e.name AS endpoint_name, h.* "
                    "FROM admin_endpoints e JOIN admin_endpoint_history h USING(endpoint_id,revision) "
                    "WHERE e.endpoint_id=?",
                    (key,),
                ).fetchone()
                if row is None:
                    raise ServiceNotFound(key)
                if row["endpoint_name"] in CORE_SERVICES:
                    raise ServiceValidationError("core services cannot be archived")
                if int(row["revision"]) != expected_revision:
                    raise ServiceConflict("stale endpoint revision")
                if int(row["archived"]) == 1:
                    raise ServiceConflict("endpoint is already archived")
                current = _endpoint_config(row, allow_core=self.allow_core)
                saved = {k: v for k, v in current.items() if k != "endpoint_id"}
                saved.update(enabled=False, archived=True, revision=expected_revision + 1)
                cursor = conn.execute(
                    "UPDATE admin_endpoints SET revision=revision+1, archived=1 "
                    "WHERE endpoint_id=? AND revision=? AND archived=0",
                    (key, expected_revision),
                )
                if cursor.rowcount != 1:
                    raise ServiceConflict("stale endpoint revision")
                conn.execute(
                    "INSERT INTO admin_endpoint_history VALUES (?,?,?,?,?)",
                    (key, expected_revision + 1, json.dumps(saved, sort_keys=True), actor.strip(), recorded_at),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        return {**saved, "endpoint_id": key}

    def endpoint_history(self, key: str, *, limit: int = 50, after_revision: int = 0,
                         legacy: bool = False) -> dict[str, Any]:
        if not 1 <= limit <= 100 or after_revision < 0:
            raise ServiceValidationError("invalid page")
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            conn.execute("BEGIN")
            if legacy:
                rows = conn.execute("SELECT endpoint_id FROM admin_endpoints WHERE name=? LIMIT 2", (key,)).fetchall()
                if len(rows) > 1:
                    raise AmbiguousService("Use /v1/admin/endpoints")
                if not rows:
                    raise ServiceNotFound(key)
                key = rows[0][0]
            if not conn.execute("SELECT 1 FROM admin_endpoints WHERE endpoint_id=?", (key,)).fetchone():
                raise ServiceNotFound(key)
            rows = conn.execute(
                "SELECT * FROM admin_endpoint_history WHERE endpoint_id=? AND revision<=? "
                "ORDER BY revision DESC LIMIT ?",
                (key, after_revision - 1 if after_revision else MAX_REVISION + 1, limit + 1),
            ).fetchall()
            items = [{"revision": r["revision"], "actor": r["actor"], "at": r["at"],
                      "config": _endpoint_config(r, allow_core=self.allow_core)}
                     for r in rows[:limit]]
            return {"items": items, "next_after_revision": items[-1]["revision"] if len(rows) > limit else None}

    def current_revision_at(self, name: str, revision: int) -> str | None:
        """Return the activation time only while this revision is still current."""
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            if self.endpoints_enabled:
                row = conn.execute(
                    "SELECT h.at FROM admin_endpoints JOIN admin_endpoint_history h USING(endpoint_id,revision) "
                    "WHERE endpoint_id=? AND revision=?", (name, revision)
                ).fetchone()
                return row["at"] if row else None
            row = conn.execute(
                "SELECT h.at FROM admin_services s JOIN admin_service_history h "
                "ON h.service_name = s.name AND h.revision = s.revision "
                "WHERE s.name = ? AND s.revision = ?", (name, revision),
            ).fetchone()
            return row["at"] if row else None

    def history(self, name: str) -> list[dict[str, Any]]:
        if self.endpoints_enabled:
            items = self.endpoint_history(name, limit=100, legacy=True)["items"]
            for item in items:
                item.pop("revision")
                item["config"].pop("endpoint_id")
            return items
        if not isinstance(name, str) or not 1 <= len(name) <= 63 or not SERVICE_NAME_RE.fullmatch(name):
            raise ServiceValidationError("name must be a lowercase slug (1-63 chars)")
        with self._lock, closing(self._connect()) as conn:
            self._ensure_schema(conn)
            exists = conn.execute("SELECT 1 FROM admin_services WHERE name = ?", (name,)).fetchone()
            if exists is None:
                raise ServiceNotFound(name)
            rows = conn.execute(
                "SELECT config_json, actor, at FROM admin_service_history "
                "WHERE service_name = ? ORDER BY revision DESC",
                (name,),
            ).fetchall()
            items = []
            for row in rows:
                try:
                    config = json.loads(row["config_json"])
                    validated = validate_service_payload(config, expected_name=name)
                    if validated["revision"] < 1:
                        raise ValueError("stored history revision must be >= 1")
                except (ValueError, TypeError) as exc:
                    raise RegistryIntegrityError("stored service history failed integrity checks") from exc
                items.append({"config": validated, "actor": row["actor"], "at": row["at"]})
            return items
