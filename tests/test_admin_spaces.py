"""Unit tests for SpaceCatalog logical child workspace store."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3

import pytest

from sentinelops.admin.spaces import MAX_SPACES, SpaceCatalog, SpaceConflict


def test_create_list_get_update_and_history_with_origin(tmp_path):
    db = tmp_path / "spaces.db"
    catalog = SpaceCatalog(db, "ecommerce", 8011, "https://d123.cloudfront.net")
    assert catalog.list() == []
    assert catalog.list(archived=True) == []

    created = catalog.create("shop-eu", "  Shop   EU  ", actor="admin@example.com")
    assert created == {
        "id": "ecommerce--shop-eu",
        "parent_id": "ecommerce",
        "name": "Shop EU",
        "kind": "external",
        "revision": 1,
        "port": 8011,
        "origin": "https://d123.cloudfront.net",
        "archived": False,
    }
    assert catalog.list() == [created]
    assert catalog.get(created["id"]) == created

    archived = catalog.update(
        created["id"], revision=1, name="Shop Europe", archived=True, actor="admin@example.com"
    )
    assert archived["revision"] == 2
    assert archived["name"] == "Shop Europe"
    assert archived["archived"] is True
    assert catalog.list() == []
    assert catalog.list(archived=True) == [archived]
    assert catalog.get(created["id"]) == archived

    # Name stays reserved while archived.
    with pytest.raises(SpaceConflict):
        catalog.create("shop-eu-2", "shop europe", actor="admin@example.com")

    # Restore via update with matching revision.
    restored = catalog.update(
        created["id"], revision=2, name="Shop Europe", archived=False, actor="admin@example.com"
    )
    assert restored["revision"] == 3 and restored["archived"] is False
    assert catalog.list() == [restored]
    assert catalog.list(archived=True) == []

    hist = catalog.history()
    assert [entry["revision"] for entry in hist] == [3, 2, 1]
    assert hist[0]["before"] == archived and hist[0]["after"] == restored
    assert hist[2]["before"] is None and hist[2]["after"] == created
    assert hist[0]["resource"] == created["id"]


def test_omits_origin_when_none_and_validation(tmp_path):
    db = tmp_path / "spaces.db"
    catalog = SpaceCatalog(db, "education", 8012)
    item = catalog.create("lab1", "Lab One", actor="ops")
    assert "origin" not in item

    with pytest.raises(KeyError):
        catalog.get("education--missing")
    with pytest.raises(KeyError):
        catalog.update("education--missing", revision=1, name="X", archived=False, actor="ops")

    for bad_slug in ("", "Bad", "a--b", "-abc", "abc-", "a_b", "a" * 33):
        with pytest.raises(ValueError):
            catalog.create(bad_slug, "Valid Name", actor="ops")
    for bad_name in ("", "   ", "bad<name>", "x" * 81):
        with pytest.raises(ValueError):
            catalog.create("valid-slug", bad_name, actor="ops")
    with pytest.raises(ValueError):
        catalog.update(item["id"], revision=0, name="Lab One", archived=False, actor="ops")
    with pytest.raises(ValueError):
        catalog.update(item["id"], revision=1, name="Lab One", archived="no", actor="ops")  # type: ignore[arg-type]


def test_max_spaces_and_optimistic_concurrency(tmp_path):
    db = tmp_path / "spaces.db"
    catalog = SpaceCatalog(db, "ecommerce", 8011)
    for i in range(MAX_SPACES):
        catalog.create(f"team-{i}", f"Team {i}", actor="admin")
    with pytest.raises(SpaceConflict):
        catalog.create("team-extra", "Team Extra", actor="admin")

    target = "ecommerce--team-0"
    with pytest.raises(SpaceConflict):
        catalog.create("team-0", "Unique Name", actor="admin")

    def race(name: str) -> int:
        other = SpaceCatalog(db, "ecommerce", 8011)
        try:
            return other.update(target, revision=1, name=name, archived=False, actor="racer")["revision"]
        except SpaceConflict:
            return -1

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(race, ["Race A", "Race B"])) == [-1, 2]

    # DB triggers prevent hard deletion of spaces and audit rows.
    with closing(sqlite3.connect(db)) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM spaces WHERE id = ?", (target,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM space_audit")
