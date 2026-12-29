"""Tests for standalone SQLite WorkspaceDirectory."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from unicodedata import normalize

import pytest

from sentinelops.workspace_directory import WorkspaceConflict, WorkspaceDirectory

EXPECTED_KEYS = {"id", "name", "kind", "port", "revision"}
PROFILES = [
    {"id": "shop-demo", "name": "Cửa hàng", "kind": "ecommerce", "port": 18001},
    {"id": "campus-demo", "name": "Đăng ký học phần", "kind": "education", "port": 18002},
]


def _read_audit(db_path: Path, workspace_id: str) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            "SELECT revision, previous_name, new_name, actor, at FROM workspace_audit "
            "WHERE workspace_id = ? ORDER BY revision ASC",
            (workspace_id,),
        ).fetchall()


def _table_names(db_path: Path) -> set[str]:
    with closing(sqlite3.connect(db_path)) as conn:
        return {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        }


def test_seed_list_get_and_metadata_boundary(tmp_path):
    db_path = tmp_path / "workspaces.db"
    directory = WorkspaceDirectory(db_path, PROFILES)

    items = directory.list()
    assert [item["id"] for item in items] == ["campus-demo", "shop-demo"]
    for item in items:
        assert set(item) == EXPECTED_KEYS
        assert item["revision"] == 1
    assert directory.get("shop-demo") == {
        "id": "shop-demo",
        "name": "Cửa hàng",
        "kind": "ecommerce",
        "port": 18001,
        "revision": 1,
    }
    assert _table_names(db_path) == {"workspaces", "workspace_audit"}
    with pytest.raises(KeyError):
        directory.get("missing-workspace")
    with pytest.raises(ValueError):
        directory.get("BAD_ID")


@pytest.mark.parametrize(
    "bad_profiles",
    [
        [],
        [{"id": "shop", "name": "Shop", "kind": "ecommerce", "port": 18001, "token": "secret"}],
        [{"id": "shop", "name": "Shop", "kind": "unknown", "port": 18001}],
        [{"id": "shop", "name": "Shop", "kind": "ecommerce", "port": True}],
        [{"id": "shop", "name": "Shop", "kind": "ecommerce", "port": 0}],
        [{"id": "shop", "name": "Shop", "kind": "ecommerce", "port": 70000}],
        [{"id": "BAD", "name": "Shop", "kind": "ecommerce", "port": 18001}],
        [
            {"id": "shop", "name": "One", "kind": "ecommerce", "port": 18001},
            {"id": "shop", "name": "Two", "kind": "education", "port": 18002},
        ],
        [
            {"id": "one", "name": "One", "kind": "ecommerce", "port": 18001},
            {"id": "two", "name": "Two", "kind": "education", "port": 18001},
        ],
        [
            {"id": "one", "name": "Shop", "kind": "ecommerce", "port": 18001},
            {"id": "two", "name": "  shop ", "kind": "education", "port": 18002},
        ],
    ],
)
def test_invalid_or_duplicate_profiles_rejected_without_creating_db(tmp_path, bad_profiles):
    db_path = tmp_path / "workspaces.db"
    with pytest.raises(ValueError):
        WorkspaceDirectory(db_path, bad_profiles)
    assert not db_path.exists()


def test_rejects_non_local_sqlite_paths():
    for bad_path in (Path(":memory:"), "file:///tmp/x.db", Path("   "), Path("bad\x00path.db")):
        with pytest.raises(ValueError):
            WorkspaceDirectory(bad_path, PROFILES)


def test_restart_preserves_renamed_workspace_allows_new_profile_and_rejects_mutation(tmp_path):
    db_path = tmp_path / "workspaces.db"
    d1 = WorkspaceDirectory(db_path, PROFILES)
    renamed = d1.rename("shop-demo", "  Cửa   hàng mới ", 1, actor="admin-1")
    assert renamed == {
        "id": "shop-demo",
        "name": "Cửa hàng mới",
        "kind": "ecommerce",
        "port": 18001,
        "revision": 2,
    }

    # Restart with original seed name plus a new trusted profile: old rename stays, new profile seeds at rev 1.
    d2 = WorkspaceDirectory(
        db_path,
        [
            *PROFILES,
            {"id": "ext-api", "name": "External API", "kind": "external", "port": 18003},
        ],
    )
    assert d2.get("shop-demo") == renamed
    assert d2.get("ext-api")["revision"] == 1

    # Omitting an existing workspace never deletes it from the DB.
    d3 = WorkspaceDirectory(db_path, [PROFILES[0]])
    assert [item["id"] for item in d3.list()] == ["campus-demo", "ext-api", "shop-demo"]

    # Mutating kind/port of an existing workspace or reusing an occupied port fails atomically without deleting DB.
    for bad_profiles in (
        [{"id": "shop-demo", "name": "Cửa hàng", "kind": "external", "port": 18001}],
        [{"id": "shop-demo", "name": "Cửa hàng", "kind": "ecommerce", "port": 18999}],
        [
            *PROFILES,
            {"id": "new-one", "name": "New One", "kind": "external", "port": 18003},
            {"id": "new-two", "name": "New Two", "kind": "external", "port": 18004},
        ],
    ):
        with pytest.raises(ValueError):
            WorkspaceDirectory(db_path, bad_profiles)
    assert [item["id"] for item in d3.list()] == ["campus-demo", "ext-api", "shop-demo"]
    assert d3.get("shop-demo") == renamed

    # New profile colliding with an existing renamed workspace name fails with WorkspaceConflict without partial insert.
    with pytest.raises(WorkspaceConflict):
        WorkspaceDirectory(
            db_path,
            [
                *PROFILES,
                {"id": "new-good", "name": "Good One", "kind": "external", "port": 18004},
                {"id": "new-dup", "name": "cửa hàng mới", "kind": "external", "port": 18005},
            ],
        )
    assert [item["id"] for item in d3.list()] == ["campus-demo", "ext-api", "shop-demo"]


def test_rename_validation_normalization_conflict_and_audit(tmp_path):
    db_path = tmp_path / "workspaces.db"
    directory = WorkspaceDirectory(db_path, PROFILES)

    # NFD input normalizes to NFC and collapses whitespace.
    nfd_name = normalize("NFD", "  Khoa   Công nghệ  ")
    updated = directory.rename("campus-demo", nfd_name, 1, actor=" operator-a ")
    assert updated["name"] == normalize("NFC", "Khoa Công nghệ")
    assert updated["revision"] == 2

    # Case-only rename on the same workspace is allowed and bumps revision.
    recased = directory.rename("campus-demo", "khoa công nghệ", 2, actor="operator-b")
    assert recased["name"] == "khoa công nghệ" and recased["revision"] == 3

    # Duplicate name against another workspace (case/whitespace/Unicode-insensitive) raises WorkspaceConflict.
    with pytest.raises(WorkspaceConflict):
        directory.rename("shop-demo", normalize("NFD", "  KHOA  CÔNG NGHỆ "), 1, actor="operator-c")

    # Stale revision raises WorkspaceConflict.
    with pytest.raises(WorkspaceConflict):
        directory.rename("campus-demo", "Valid Name", 2, actor="operator-c")

    # Unsafe/invalid names, revisions, and actors raise ValueError.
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

    audit = _read_audit(db_path, "campus-demo")
    assert [(r["revision"], r["previous_name"], r["new_name"], r["actor"]) for r in audit] == [
        (1, None, "Đăng ký học phần", "seed"),
        (2, "Đăng ký học phần", "Khoa Công nghệ", "operator-a"),
        (3, "Khoa Công nghệ", "khoa công nghệ", "operator-b"),
    ]
    assert all(r["at"].endswith("Z") for r in audit)


def test_concurrent_rename_allows_single_winner_for_revision_and_name(tmp_path):
    db_path = tmp_path / "workspaces.db"
    WorkspaceDirectory(db_path, PROFILES)

    def race_same_workspace(new_name: str) -> str:
        store = WorkspaceDirectory(db_path, PROFILES)
        try:
            saved = store.rename("shop-demo", new_name, 1, actor=new_name)
            return f"ok:{saved['revision']}"
        except WorkspaceConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(race_same_workspace, ["Alpha", "Beta", "Gamma", "Delta"]))
    assert sorted(outcomes) == ["conflict", "conflict", "conflict", "ok:2"]
    assert len(_read_audit(db_path, "shop-demo")) == 2

    # Concurrent rename of two distinct workspaces to the same name allows exactly one winner.
    store = WorkspaceDirectory(db_path, PROFILES)
    rev_shop = store.get("shop-demo")["revision"]
    rev_campus = store.get("campus-demo")["revision"]

    def race_same_name(args: tuple[str, int]) -> str:
        ws_id, rev = args
        client = WorkspaceDirectory(db_path, PROFILES)
        try:
            client.rename(ws_id, "Shared Target", rev, actor=ws_id)
            return f"ok:{ws_id}"
        except WorkspaceConflict:
            return f"conflict:{ws_id}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        name_outcomes = list(pool.map(race_same_name, [("shop-demo", rev_shop), ("campus-demo", rev_campus)]))
    assert sum(item.startswith("ok:") for item in name_outcomes) == 1
    assert sum(item.startswith("conflict:") for item in name_outcomes) == 1
