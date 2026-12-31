"""Read-only unified audit feed merging preferences, spaces, workspace, and endpoint history."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from typing import Any

from sentinelops.admin.registry import BUSY_TIMEOUT_MS
from sentinelops.contracts import utc_time

AUDIT_LIMIT = 50


def _read_only(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(
        Path(path).resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=BUSY_TIMEOUT_MS / 1000.0,
    )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return conn


def _endpoint_audit(registry: Any, limit: int) -> list[dict[str, Any]]:
    path = getattr(registry, "path", None)
    if path is None or not Path(path).is_file():
        return []
    endpoints = bool(getattr(registry, "endpoints_enabled", False))
    with closing(_read_only(Path(path))) as conn:
        if endpoints:
            rows = conn.execute(
                """
                SELECT h.at, h.actor, h.revision, h.endpoint_id AS resource_id,
                       h.config_json AS after_json, p.config_json AS before_json
                FROM admin_endpoint_history h
                LEFT JOIN admin_endpoint_history p
                  ON p.endpoint_id = h.endpoint_id AND p.revision = h.revision - 1
                ORDER BY h.at DESC, h.revision DESC, h.endpoint_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            prefix = "endpoint:"
        else:
            rows = conn.execute(
                """
                SELECT h.at, h.actor, h.revision, h.service_name AS resource_id,
                       h.config_json AS after_json, p.config_json AS before_json
                FROM admin_service_history h
                LEFT JOIN admin_service_history p
                  ON p.service_name = h.service_name AND p.revision = h.revision - 1
                ORDER BY h.at DESC, h.revision DESC, h.service_name DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            prefix = "service:"
    return [
        {
            "at": row["at"],
            "actor": row["actor"],
            "revision": int(row["revision"]),
            "resource": f"{prefix}{row['resource_id']}",
            "before": json.loads(row["before_json"]) if row["before_json"] is not None else None,
            "after": json.loads(row["after_json"]),
        }
        for row in rows
    ]


def _workspace_audit(workspace: Any, limit: int) -> list[dict[str, Any]]:
    directory = getattr(workspace, "directory", None)
    workspace_id = getattr(workspace, "id", None)
    if directory is None or not workspace_id:
        return []
    path = getattr(directory, "path", None)
    if path is None or not Path(path).is_file():
        return []
    with closing(_read_only(Path(path))) as conn:
        rows = conn.execute(
            """
            SELECT at, actor, revision, previous_name, new_name
            FROM workspace_audit
            WHERE workspace_id = ?
            ORDER BY revision DESC
            LIMIT ?
            """,
            (workspace_id, limit),
        ).fetchall()
    return [
        {
            "at": row["at"],
            "actor": row["actor"],
            "revision": int(row["revision"]),
            "resource": f"workspace:{workspace_id}",
            "before": {"name": row["previous_name"]} if row["previous_name"] is not None else None,
            "after": {"name": row["new_name"]},
        }
        for row in rows
    ]


def audit_items(
    registry: Any,
    preferences: Any,
    catalog: Any | None,
    workspace: Any | None,
) -> list[dict[str, Any]]:
    """Merge latest 50 audit entries across preferences, spaces, workspace, and endpoints."""
    items: list[dict[str, Any]] = []
    if preferences is not None:
        for row in preferences.history(AUDIT_LIMIT):
            items.append(
                {
                    "at": row["at"],
                    "actor": row["actor"],
                    "revision": int(row["revision"]),
                    "resource": "preferences",
                    "before": row["before"],
                    "after": row["after"],
                }
            )
    if catalog is not None:
        for row in catalog.history(AUDIT_LIMIT):
            items.append(
                {
                    "at": row["at"],
                    "actor": row["actor"],
                    "revision": int(row["revision"]),
                    "resource": row["resource"],
                    "before": row["before"],
                    "after": row["after"],
                }
            )
    if workspace is not None:
        items.extend(_workspace_audit(workspace, AUDIT_LIMIT))
    if registry is not None:
        items.extend(_endpoint_audit(registry, AUDIT_LIMIT))
    items.sort(
        key=lambda row: (utc_time(row["at"]), row["revision"], row["resource"]),
        reverse=True,
    )
    return items[:AUDIT_LIMIT]
