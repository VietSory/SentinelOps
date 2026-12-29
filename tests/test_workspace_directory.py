"""Tests for standalone SQLite WorkspaceDirectory."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from unicodedata import normalize
from unittest.mock import patch

import pytest

from sentinelops.workspace_directory import WorkspaceConflict, WorkspaceDirectory

PROFILES = [
    {"id": "shop-demo", "name": "Cửa hàng", "kind": "ecommerce", "port": 18001},
    {"id": "campus-demo", "name": "Đăng ký học phần", "kind": "education", "port": 18002},
]


def _query(db_path: Path, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchall()


def _audit(db_path: Path, workspace_id: str) -> list[sqlite3.Row]:
    return _query(
        db_path,
        "SELECT revision, previous_name, new_name, actor, at FROM workspace_audit "
        "WHERE workspace_id = ? ORDER BY revision ASC",
        (workspace_id,),
    )


def test_seed_list_get_and_metadata_boundary(tmp_path):
    db_path = tmp_path / "workspaces.db"
    directory = WorkspaceDirectory(db_path, PROFILES)

    items = directory.list()
    assert [item["id"] for item in items] == ["campus-demo", "shop-demo"]
    assert all(set(item) == {"id", "name", "kind", "port", "revision"} and item["revision"] == 1 for item in items)
    assert directory.get("shop-demo") == {**PROFILES[0], "revision": 1}
    tables = {r[0] for r in _query(db_path, "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    assert tables == {"workspaces", "workspace_audit"}
    with pytest.raises(KeyError):
        directory.get("missing-workspace")
    with pytest.raises(ValueError):
        directory.get("BAD_ID")


@pytest.mark.parametrize(
    "bad_profiles",
    [
        [],
        [{**PROFILES[0], "token": "secret"}],
        [{**PROFILES[0], "kind": "unknown"}],
        [{**PROFILES[0], "port": True}],
        [{**PROFILES[0], "port": 0}],
        [{**PROFILES[0], "port": 70000}],
        [{**PROFILES[0], "id": "BAD"}],
        [PROFILES[0], {**PROFILES[1], "id": "shop-demo"}],
        [PROFILES[0], {**PROFILES[1], "port": 18001}],
        [PROFILES[0], {**PROFILES[1], "name": "  CỬA   HÀNG "}],
    ],
)
def test_invalid_or_duplicate_profiles_rejected_without_creating_db(tmp_path, bad_profiles):
    db_path = tmp_path / "workspaces.db"
    with pytest.raises(ValueError):
        WorkspaceDirectory(db_path, bad_profiles)
    assert not db_path.exists()


def test_rejects_non_local_paths_and_closes_connection_on_init_error(tmp_path):
    for bad_path in (Path(":memory:"), "file:///tmp/x.db", Path("   "), Path("bad\x00path.db")):
        with pytest.raises(ValueError):
            WorkspaceDirectory(bad_path, PROFILES)

    db_path = tmp_path / "init-fail.db"
    closed = []
    real_connect = sqlite3.connect

    class TrackedConn:
        def __init__(self, conn):
            self._conn = conn

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def close(self):
            closed.append(True)
            self._conn.close()

    with patch("sentinelops.workspace_directory.sqlite3.connect", side_effect=lambda *a, **kw: TrackedConn(real_connect(*a, **kw))):
        with patch("sentinelops.workspace_directory._ensure_wal", side_effect=sqlite3.OperationalError("wal failed")):
            with pytest.raises(sqlite3.OperationalError, match="wal failed"):
                WorkspaceDirectory(db_path, PROFILES)
    assert closed == [True]


def test_restart_preserves_renamed_workspace_allows_new_profile_and_rejects_mutation(tmp_path):
    db_path = tmp_path / "workspaces.db"
    d1 = WorkspaceDirectory(db_path, PROFILES)
    renamed = d1.rename("shop-demo", "  Cửa   hàng mới ", 1, actor="admin-1")
    assert renamed == {**PROFILES[0], "name": "Cửa hàng mới", "revision": 2}

    d2 = WorkspaceDirectory(db_path, [*PROFILES, {"id": "ext-api", "name": "External API", "kind": "external", "port": 18003}])
    assert d2.get("shop-demo") == renamed and d2.get("ext-api")["revision"] == 1

    # Omitting an existing workspace never deletes it.
    d3 = WorkspaceDirectory(db_path, [PROFILES[0]])
    expected_ids = ["campus-demo", "ext-api", "shop-demo"]
    assert [item["id"] for item in d3.list()] == expected_ids

    # Mutating kind/port or colliding on port rolls back atomically without deleting DB.
    for bad_profiles in (
        [{**PROFILES[0], "kind": "external"}],
        [{**PROFILES[0], "port": 18999}],
        [*PROFILES, {"id": "new-one", "name": "New One", "kind": "external", "port": 18004},
         {"id": "new-two", "name": "New Two", "kind": "external", "port": 18003}],
    ):
        with pytest.raises(ValueError):
            WorkspaceDirectory(db_path, bad_profiles)
    assert [item["id"] for item in d3.list()] == expected_ids and d3.get("shop-demo") == renamed

    # New profile colliding with an existing renamed workspace name fails without partial insert.
    with pytest.raises(WorkspaceConflict):
        WorkspaceDirectory(
            db_path,
            [*PROFILES, {"id": "new-good", "name": "Good One", "kind": "external", "port": 18004},
             {"id": "new-dup", "name": "cửa hàng mới", "kind": "external", "port": 18005}],
        )
    assert [item["id"] for item in d3.list()] == expected_ids


def test_rename_validation_normalization_conflict_and_audit(tmp_path):
    db_path = tmp_path / "workspaces.db"
    directory = WorkspaceDirectory(db_path, PROFILES)

    updated = directory.rename("campus-demo", normalize("NFD", "  Khoa   Công nghệ  "), 1, actor=" operator-a ")
    assert updated["name"] == normalize("NFC", "Khoa Công nghệ") and updated["revision"] == 2

    recased = directory.rename("campus-demo", "khoa công nghệ", 2, actor="operator-b")
    assert recased["name"] == "khoa công nghệ" and recased["revision"] == 3

    with pytest.raises(WorkspaceConflict):
        directory.rename("shop-demo", normalize("NFD", "  KHOA  CÔNG NGHỆ "), 1, actor="operator-c")
    with pytest.raises(WorkspaceConflict):
        directory.rename("campus-demo", "Valid Name", 2, actor="operator-c")

    for bad_name in ("", "   ", "a\nb", "a\x00b", "a\u202eb", "<script>alert(1)</script>", "x" * 81, 123):
        with pytest.raises(ValueError):
            directory.rename("shop-demo", bad_name, 1, actor="operator")
    for bad_rev in (0, -1, True, "1"):
        with pytest.raises(ValueError):
            directory.rename("shop-demo", "Safe Name", bad_rev, actor="operator")
    for bad_actor in ("", "   ", "op\n1", "x" * 257, None):
        with pytest.raises(ValueError):
            directory.rename("shop-demo", "Safe Name", 1, actor=bad_actor)
    with pytest.raises(KeyError):
        directory.rename("missing-ws", "Safe Name", 1, actor="operator")

    audit = _audit(db_path, "campus-demo")
    assert [(r["revision"], r["previous_name"], r["new_name"], r["actor"]) for r in audit] == [
        (1, None, "Đăng ký học phần", "seed"),
        (2, "Đăng ký học phần", "Khoa Công nghệ", "operator-a"),
        (3, "Khoa Công nghệ", "khoa công nghệ", "operator-b"),
    ]
    assert all(r["at"].endswith("Z") for r in audit)


def test_concurrent_rename_allows_single_winner_for_revision_and_name(tmp_path):
    db_path = tmp_path / "workspaces.db"
    WorkspaceDirectory(db_path, PROFILES)

    def attempt(ws_id: str, new_name: str, rev: int) -> str:
        try:
            saved = WorkspaceDirectory(db_path, PROFILES).rename(ws_id, new_name, rev, actor=new_name)
            return f"ok:{saved['revision']}"
        except WorkspaceConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(lambda name: attempt("shop-demo", name, 1), ["Alpha", "Beta", "Gamma", "Delta"]))
    assert sorted(outcomes) == ["conflict", "conflict", "conflict", "ok:2"]
    assert len(_audit(db_path, "shop-demo")) == 2

    store = WorkspaceDirectory(db_path, PROFILES)
    jobs = [("shop-demo", store.get("shop-demo")["revision"]), ("campus-demo", store.get("campus-demo")["revision"])]
    with ThreadPoolExecutor(max_workers=2) as pool:
        name_outcomes = list(pool.map(lambda job: attempt(job[0], "Shared Target", job[1]), jobs))
    assert sum(item.startswith("ok:") for item in name_outcomes) == 1
    assert name_outcomes.count("conflict") == 1
