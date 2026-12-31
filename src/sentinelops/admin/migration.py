"""Offline, copy-only endpoint upgrade. Stop both writers before running any command."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory

from sentinelops.admin.evaluation import DynamicSloEvaluator, _config_hash, create_states
from sentinelops.admin.registry import (
    AdminServiceRegistry, RegistryIntegrityError, _row_to_service, endpoint_id, validate_service_payload,
)
from sentinelops.contracts import utc_time
from sentinelops.telemetry.core import timestamp


def slo_path(admin: Path) -> Path:
    return admin.with_name(admin.stem + ".slo.db")


def _manifest(admin: Path) -> Path:
    return admin.with_name(admin.name + ".pair.json")


def _read(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _snapshot(path: Path, target: Path | None = None) -> str:
    # A file hash alone misses committed WAL pages. Backup also works for large DBs.
    with TemporaryDirectory() as tmp:
        copy = target or Path(tmp) / "snapshot.db"
        with closing(_read(path)) as src, closing(sqlite3.connect(copy)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or dst.execute(
                "PRAGMA foreign_key_check"
            ).fetchone():
                raise RegistryIntegrityError("invalid SQLite database")
        with copy.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()


def _metadata(admin: Path) -> dict:
    try:
        data = json.loads(_manifest(admin).read_text(encoding="utf-8"))
        if (data["version"] != 2 or not data["pair_id"] or data["target"] != str(admin.resolve())
                or len(data["snapshots"]) != 4):
            raise ValueError
        return data
    except (KeyError, TypeError, OSError, ValueError) as exc:
        raise RegistryIntegrityError("missing or invalid endpoint manifest") from exc


def verify_pair(admin: Path) -> str:
    pair = _metadata(admin)["pair_id"]
    for path, table in ((admin, "admin_pair"), (slo_path(admin), "slo_pair")):
        with closing(_read(path)) as conn:
            if conn.execute(f"SELECT pair_id FROM {table}").fetchall() != [(pair,)]:
                raise RegistryIntegrityError("mismatched endpoint database pair")
    return pair


def can_rollback(admin: Path) -> bool:
    """Only authorize switching paths. Never overwrite either DB pair."""
    try:
        verify_pair(admin)
        meta = _metadata(admin)
        if not meta["source"]:
            return False
        source = Path(meta["source"])
        paths = [source, slo_path(source), admin, slo_path(admin)]
        return all(
            (_snapshot(path) == expected if expected else i == 1 and not path.exists())
            for i, (path, expected) in enumerate(zip(paths, meta["snapshots"]))
        )
    except (OSError, sqlite3.Error, RegistryIntegrityError, ValueError, TypeError, KeyError):
        return False


def _convert_admin(db: sqlite3.Connection, pair: str, now: str) -> tuple[dict, dict]:
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE admin_pair (pair_id TEXT PRIMARY KEY);
        CREATE TABLE admin_endpoints (
            endpoint_id TEXT PRIMARY KEY, name TEXT NOT NULL, method TEXT NOT NULL,
            route TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
            archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
            UNIQUE(name,method,route)
        );
        CREATE TABLE admin_endpoint_history (
            endpoint_id TEXT NOT NULL REFERENCES admin_endpoints(endpoint_id),
            revision INTEGER NOT NULL, config_json TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL,
            PRIMARY KEY(endpoint_id,revision)
        );
    """)
    db.execute("INSERT INTO admin_pair VALUES (?)", (pair,))
    # The source is retained as a read-only audit copy, even for old binaries.
    for table in ("admin_services", "admin_service_history"):
        for verb in ("INSERT", "UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER freeze_{table}_{verb} BEFORE {verb} ON {table}
                        BEGIN SELECT RAISE(ABORT,'legacy writes disabled'); END""")
    latest, revisions = {}, {}
    for row in db.execute("SELECT * FROM admin_services"):
        name = row["name"]
        head = _row_to_service(row)
        history = db.execute(
            "SELECT * FROM admin_service_history WHERE service_name=? ORDER BY revision", (name,)
        )
        configs = {}
        last = None
        for index, event in enumerate(history, 1):
            config = validate_service_payload(json.loads(event["config_json"]), expected_name=name)
            if event["revision"] != index or config["revision"] != index:
                raise RegistryIntegrityError("noncontiguous legacy history")
            utc_time(event["at"])
            identity = (name, config["method"], config["route"])
            key = endpoint_id(*identity)
            if identity not in configs:
                db.execute("INSERT INTO admin_endpoints (endpoint_id,name,method,route,revision) VALUES (?,?,?,?,?)",
                           (key, *identity, index))
            db.execute("INSERT INTO admin_endpoint_history VALUES (?,?,?,?,?)",
                       (key, index, event["config_json"], event["actor"], event["at"]))
            revisions[name, index] = config
            configs[identity] = last = config
        if last != head:
            raise RegistryIntegrityError("service does not match its history")
        for identity, config in configs.items():
            key = endpoint_id(*identity)
            if config != head and config["enabled"]:
                config = {**config, "enabled": False, "revision": head["revision"] + 1}
                db.execute("INSERT INTO admin_endpoint_history VALUES (?,?,?,?,?)",
                           (key, config["revision"], json.dumps(config), "migration_pause", now))
            db.execute("UPDATE admin_endpoints SET revision=? WHERE endpoint_id=?", (config["revision"], key))
            latest[identity] = config
    db.commit()
    return latest, revisions


def _convert_slo(path: Path, pair: str, latest: dict, revisions: dict, now: str) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE slo_pair (pair_id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO slo_pair VALUES (?)", (pair,))
        db.execute("ALTER TABLE service_states RENAME TO legacy_states")
        create_states(db, endpoints=True)
        db.execute("CREATE INDEX idx_episodes_page ON episodes(confirmed_at DESC,incident_id DESC)")
        db.execute("""CREATE UNIQUE INDEX idx_open_endpoint ON episodes(service_name,method,route)
                      WHERE status='open'""")
        for table, column in (("legacy_states", "config_revision"), ("processed_buckets", "config_revision"),
                              ("episodes", "opened_revision"), ("episodes", "recovered_revision")):
            where = f" WHERE {column} IS NOT NULL" if column == "recovered_revision" else ""
            for name, method, route, rev in db.execute(
                f"SELECT DISTINCT service_name,method,route,{column} FROM {table}{where}"
            ):
                config = revisions.get((name, rev))
                if not config or (config["method"], config["route"]) != (method, route):
                    raise RegistryIntegrityError("SLO data does not match registry history")
        for name, rev in db.execute("SELECT DISTINCT service_name,last_revision FROM episodes"):
            if (name, rev) not in revisions:
                raise RegistryIntegrityError("SLO data is newer than registry")
        for name, rev in db.execute(
            "SELECT DISTINCT e.service_name, ev.config_revision "
            "FROM episode_evidence ev JOIN episodes e ON e.incident_id = ev.incident_id"
        ):
            if (name, rev) not in revisions:
                raise RegistryIntegrityError("SLO evidence does not match registry history")
        for row in db.execute("SELECT * FROM legacy_states"):
            if row["config_hash"] != _config_hash(revisions[row["service_name"], row["config_revision"]]):
                raise RegistryIntegrityError("legacy SLO state has mismatched configuration")
        db.execute("INSERT INTO service_states SELECT * FROM legacy_states")
        db.commit()

    with DynamicSloEvaluator(path, pair_id=pair) as evaluator:
        db = evaluator._conn
        for identity, config in latest.items():
            state = evaluator._load_or_init_state(config, _config_hash(config), now)
            active = db.execute(
                "SELECT * FROM episodes WHERE service_name=? AND method=? AND route=? AND status='open'", identity
            ).fetchone()
            if state["active_incident_id"] and (not active or state["active_incident_id"] != active["incident_id"]):
                raise RegistryIntegrityError("missing open incident for service state")
            if active and not state["active_incident_id"]:
                state.update(active_incident_id=active["incident_id"], last_bucket_end=active["last_bucket_end"],
                             health_status="incident" if config["enabled"] else "disabled")
                evaluator._persist_state(state)
            latest_bucket = db.execute(
                "SELECT MAX(end_at) FROM processed_buckets WHERE service_name=? AND method=? AND route=?",
                identity,
            ).fetchone()[0]
            if latest_bucket and (
                not state["last_bucket_end"] or utc_time(latest_bucket) > utc_time(state["last_bucket_end"])
            ):
                state["last_bucket_end"] = latest_bucket
                evaluator._persist_state(state)
            evaluator.evaluate_buckets(config, [], evaluated_at=now)
            if active and not config["enabled"]:
                reason = "migration_pause" if (config["name"], config["revision"]) not in revisions else "service_disabled"
                db.execute(
                    "UPDATE episodes SET last_revision=MAX(last_revision, ?), recovery_buckets=0, state='incident' WHERE incident_id=?",
                    (config["revision"], active["incident_id"]),
                )
                existing = db.execute(
                    "SELECT seq, payload_json FROM episode_evidence WHERE incident_id=? AND kind='service_disabled' AND config_revision=?",
                    (active["incident_id"], config["revision"]),
                ).fetchone()
                if not existing:
                    evaluator._append_evidence(
                        active["incident_id"], kind="service_disabled", event_at=now,
                        bucket_end=active["last_bucket_end"], config_revision=config["revision"],
                        outcome="disabled", payload={"reason": reason, "incident_remains_open": True},
                    )
                elif reason == "migration_pause":
                    existing_payload = json.loads(existing["payload_json"])
                    if existing_payload.get("reason") != reason:
                        db.execute(
                            "UPDATE episode_evidence SET payload_json=? WHERE incident_id=? AND seq=?",
                            (json.dumps({**existing_payload, "reason": reason}, sort_keys=True),
                             active["incident_id"], existing["seq"]),
                        )
                db.commit()


def prepare_pair(target: Path, source: Path | None = None) -> str:
    """Publish copies without replacing existing files. Manifest is the activation barrier."""
    target = target.resolve()
    source = source.resolve() if source else None
    if source and ({source, slo_path(source), _manifest(source)} & {target, slo_path(target), _manifest(target)}):
        raise RegistryIntegrityError("migration source and target paths overlap")
    if _manifest(target).exists():
        if _metadata(target)["source"] != (str(source) if source else None):
            raise RegistryIntegrityError("different migration source")
        return verify_pair(target)
    if target.exists() or slo_path(target).exists():
        raise RegistryIntegrityError("destination exists or incomplete, select a new target")
    target.parent.mkdir(parents=True, exist_ok=True)
    pair = secrets.token_hex(16)
    now = timestamp(datetime.now(timezone.utc))
    with TemporaryDirectory(dir=target.parent) as tmp:
        admin, slo = Path(tmp) / "admin.db", Path(tmp) / "admin.slo.db"
        inputs = [None, None]
        if source:
            inputs[0] = _snapshot(source, admin)
            if slo_path(source).exists():
                inputs[1] = _snapshot(slo_path(source), slo)
        else:
            AdminServiceRegistry(admin).check_ready()
        if not slo.exists():
            DynamicSloEvaluator(slo).close()
        with closing(sqlite3.connect(admin)) as db:
            latest, revisions = _convert_admin(db, pair, now)
        _convert_slo(slo, pair, latest, revisions, now)
        snapshots = inputs + [_snapshot(admin), _snapshot(slo)]
        if source and inputs != [_snapshot(source), _snapshot(slo_path(source)) if slo_path(source).exists() else None]:
            raise RegistryIntegrityError("source changed during migration")
        manifest = _manifest(admin)
        with manifest.open("x", encoding="utf-8") as out:
            json.dump({"version": 2, "target": str(target), "source": str(source) if source else None,
                       "pair_id": pair, "snapshots": snapshots}, out)
            out.flush()
            os.fsync(out.fileno())
        linked: list[Path] = []
        try:
            for staged, final in ((admin, target), (slo, slo_path(target)), (manifest, _manifest(target))):
                staged.chmod(0o600)
                os.link(staged, final)
                linked.append(final)
            dir_fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except Exception:
            for final in reversed(linked):
                final.unlink(missing_ok=True)
            raise
    return verify_pair(target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "migrate", "check-rollback"))
    parser.add_argument("target", type=Path)
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    if (args.command == "migrate") != bool(args.source):
        parser.error("--source is required only for migrate")
    if args.command == "check-rollback":
        if not can_rollback(args.target):
            parser.exit(1, "Rollback blocked. Preserve both pairs and reconcile changes.\n")
        print("Both pairs unchanged. Stop all writers before switching paths.")
    else:
        prepare_pair(args.target, args.source)
        print("Endpoint database pair ready")


if __name__ == "__main__":
    main()
