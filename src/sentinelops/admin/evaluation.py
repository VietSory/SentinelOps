"""Standalone Dynamic SLO runtime evaluator with durable SQLite state.

Evaluates completed 60-second endpoint buckets against Admin ``Service``
thresholds without touching core services, API routes, telemetry stores, or
PostgreSQL incident tables.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import sqlite3
from typing import Any, Callable

from sentinelops.admin.registry import BUSY_TIMEOUT_MS, _ensure_wal, endpoint_id
from sentinelops.contracts import utc_time
from sentinelops.telemetry.core import stable_id, timestamp

DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[3] / "configs" / "slo_health_policy.json"
DEFAULT_BUCKET_SECONDS = 60
DEFAULT_ENTRY_BUCKETS = 2
DEFAULT_RECOVERY_BUCKETS = 2
DEFAULT_MINIMUM_REQUESTS = 30
DEFAULT_MAX_LAG_SECONDS = 60

BucketsProvider = Callable[[str, str, str], list[dict[str, Any]]]


@dataclass(frozen=True)
class DynamicSloPolicy:
    policy_version: str = "dynamic-slo/v1"
    source_policy_version: str = "slo-health/local-v1"
    bucket_seconds: int = DEFAULT_BUCKET_SECONDS
    entry_buckets: int = DEFAULT_ENTRY_BUCKETS
    recovery_buckets: int = DEFAULT_RECOVERY_BUCKETS
    minimum_requests: int = DEFAULT_MINIMUM_REQUESTS
    maximum_lag_seconds: int = DEFAULT_MAX_LAG_SECONDS

    def __post_init__(self) -> None:
        if self.bucket_seconds != 60:
            raise ValueError("dynamic SLO evaluation requires 60-second buckets")
        for name in ("entry_buckets", "recovery_buckets", "minimum_requests", "maximum_lag_seconds"):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= 3600:
                raise ValueError(f"{name} must be a positive integer <= 3600")


def load_default_policy(path: Path | None = None) -> DynamicSloPolicy:
    """Load baseline policy values from configs/slo_health_policy.json.

    Dynamic SLO P1 overrides ``recovery_buckets`` to 2 per contract while
    reusing minimum request and lag defaults from the existing policy.
    """
    policy_path = path or DEFAULT_POLICY_PATH
    if not policy_path.is_file():
        return DynamicSloPolicy()
    raw = json.loads(policy_path.read_text(encoding="utf-8"))
    return DynamicSloPolicy(
        source_policy_version=str(raw.get("policy_version", "slo-health/local-v1")),
        bucket_seconds=60,
        entry_buckets=int(raw.get("entry_buckets", DEFAULT_ENTRY_BUCKETS)),
        recovery_buckets=DEFAULT_RECOVERY_BUCKETS,
        minimum_requests=int(raw.get("minimum_requests", DEFAULT_MINIMUM_REQUESTS)),
        maximum_lag_seconds=int(raw.get("maximum_lag_seconds", DEFAULT_MAX_LAG_SECONDS)),
    )


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _parse_utc(value: datetime | str, field: str) -> datetime:
    if isinstance(value, datetime):
        timestamp(value)
        return value
    if isinstance(value, str):
        return utc_time(value)
    raise ValueError(f"{field} must be an ISO UTC timestamp string or UTC datetime")


def validate_service_config(service: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize the Admin ``Service`` contract dict."""
    if not isinstance(service, dict):
        raise ValueError("service must be a dict")
    required = {"name", "method", "route", "p95_ms", "error_rate_pct", "enabled", "revision"}
    missing = required - set(service)
    if missing:
        raise ValueError(f"service missing required fields: {sorted(missing)}")

    name = service["name"]
    method = service["method"]
    route = service["route"]
    if not isinstance(name, str) or not name.strip():
        raise ValueError("service.name must be a non-empty string")
    if not isinstance(method, str) or not method.strip():
        raise ValueError("service.method must be a non-empty string")
    if not isinstance(route, str) or not route.strip() or not route.startswith("/"):
        raise ValueError("service.route must be a non-empty path starting with '/'")

    p95_ms = service["p95_ms"]
    error_rate_pct = service["error_rate_pct"]
    if not _is_number(p95_ms) or float(p95_ms) <= 0:
        raise ValueError("service.p95_ms must be a finite number > 0")
    if not _is_number(error_rate_pct) or not 0.0 <= float(error_rate_pct) <= 100.0:
        raise ValueError("service.error_rate_pct must be a finite number in [0, 100]")

    enabled = service["enabled"]
    if type(enabled) is not bool:
        raise ValueError("service.enabled must be a boolean")

    revision = service["revision"]
    if type(revision) is not int or revision < 1:
        raise ValueError("service.revision must be an integer >= 1")

    return {
        "name": name.strip(),
        "method": method.strip().upper(),
        "route": route.strip(),
        "p95_ms": float(p95_ms),
        "error_rate_pct": float(error_rate_pct),
        "enabled": enabled,
        "revision": revision,
    }


def validate_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize one completed 60-second bucket dict."""
    if not isinstance(bucket, dict):
        raise ValueError("bucket must be a dict")
    required = {"end_at", "requests", "errors", "p95_ms"}
    missing = required - set(bucket)
    if missing:
        raise ValueError(f"bucket missing required fields: {sorted(missing)}")

    end_dt = _parse_utc(bucket["end_at"], "bucket.end_at")
    if end_dt.microsecond != 0 or end_dt.timestamp() % 60 != 0:
        raise ValueError("bucket.end_at must be aligned to a whole 60-second UTC boundary")

    requests = bucket["requests"]
    errors = bucket["errors"]
    p95_ms = bucket["p95_ms"]
    if type(requests) is not int or requests < 0:
        raise ValueError("bucket.requests must be a non-negative integer")
    if type(errors) is not int or errors < 0 or errors > requests:
        raise ValueError("bucket.errors must be an integer in [0, requests]")
    if not _is_number(p95_ms) or float(p95_ms) < 0:
        raise ValueError("bucket.p95_ms must be a finite number >= 0")

    end_at = timestamp(end_dt)
    error_rate_pct = (errors * 100.0) / requests if requests > 0 else None
    return {
        "end_at": end_at,
        "end_dt": end_dt,
        "requests": requests,
        "errors": errors,
        "p95_ms": float(p95_ms),
        "error_rate_pct": error_rate_pct,
    }


def _config_hash(service: dict[str, Any]) -> str:
    return stable_id({k: service[k] for k in ("name", "method", "route", "p95_ms", "error_rate_pct", "enabled")})


def _bucket_hash(bucket: dict[str, Any]) -> str:
    return stable_id({
        "end_at": bucket["end_at"],
        "requests": bucket["requests"],
        "errors": bucket["errors"],
        "p95_ms": bucket["p95_ms"],
    })


def _episode_id(service: dict[str, Any], started_at: str) -> str:
    digest = stable_id({
        "source": "dynamic-slo",
        "service": service["name"],
        "method": service["method"],
        "route": service["route"],
        "started_at": started_at,
        "opened_revision": service["revision"],
    })
    return f"dslo-{digest[:16]}"


def create_states(conn: sqlite3.Connection, *, endpoints: bool) -> None:
    primary_key = "service_name, method, route" if endpoints else "service_name"
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS service_states (
            service_name TEXT NOT NULL,
            method TEXT NOT NULL,
            route TEXT NOT NULL,
            p95_ms REAL NOT NULL,
            error_rate_pct REAL NOT NULL,
            enabled INTEGER NOT NULL,
            config_revision INTEGER NOT NULL,
            config_hash TEXT NOT NULL,
            health_status TEXT NOT NULL,
            last_bucket_end TEXT,
            breach_streak INTEGER NOT NULL DEFAULT 0,
            clear_streak INTEGER NOT NULL DEFAULT 0,
            active_incident_id TEXT,
            pending_evidence_json TEXT NOT NULL DEFAULT '[]',
            last_reason TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY ({primary_key})
        );

    """)


class DynamicSloEvaluator:
    """Durable, isolated Dynamic SLO evaluator backed by its own SQLite file."""

    def __init__(self, db_path: str | Path, *, policy: DynamicSloPolicy | None = None,
                 pair_id: str | None = None) -> None:
        self.db_path = str(db_path)
        self.policy = policy if policy is not None else load_default_policy()
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._pair_id = pair_id
        database = Path(db_path).resolve().as_uri() + "?mode=rw" if pair_id else self.db_path
        self._conn = sqlite3.connect(database, uri=bool(pair_id), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._init_db()
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> DynamicSloEvaluator:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _init_db(self) -> None:
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        marker = self._conn.execute("SELECT 1 FROM sqlite_master WHERE name='slo_pair'").fetchone()
        if marker:
            row = self._conn.execute("SELECT pair_id FROM slo_pair").fetchone()
            if not self._pair_id or not row or row[0] != self._pair_id:
                raise ValueError("mismatched endpoint SLO database")
        elif self._pair_id:
            raise ValueError("expected endpoint SLO database")
        if self.db_path != ":memory:":
            _ensure_wal(self._conn)
        if self._pair_id:
            return
        with self._conn:
            create_states(self._conn, endpoints=False)
            self._conn.executescript("""
                CREATE TABLE IF NOT EXISTS processed_buckets (
                    service_name TEXT NOT NULL,
                    method TEXT NOT NULL,
                    route TEXT NOT NULL,
                    end_at TEXT NOT NULL,
                    config_revision INTEGER NOT NULL,
                    payload_hash TEXT NOT NULL,
                    requests INTEGER NOT NULL,
                    errors INTEGER NOT NULL,
                    p95_ms REAL NOT NULL,
                    error_rate_pct REAL,
                    outcome TEXT NOT NULL,
                    reasons_json TEXT NOT NULL,
                    incident_id TEXT,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY (service_name, method, route, end_at)
                );

                CREATE TABLE IF NOT EXISTS episodes (
                    incident_id TEXT PRIMARY KEY,
                    service_name TEXT NOT NULL,
                    method TEXT NOT NULL,
                    route TEXT NOT NULL,
                    status TEXT NOT NULL,
                    state TEXT NOT NULL,
                    opened_revision INTEGER NOT NULL,
                    last_revision INTEGER NOT NULL,
                    recovered_revision INTEGER,
                    started_at TEXT NOT NULL,
                    confirmed_at TEXT NOT NULL,
                    recovered_at TEXT,
                    last_bucket_end TEXT NOT NULL,
                    threshold_p95_ms REAL NOT NULL,
                    threshold_error_rate_pct REAL NOT NULL,
                    breach_buckets INTEGER NOT NULL,
                    recovery_buckets INTEGER NOT NULL,
                    peak_p95_ms REAL NOT NULL,
                    peak_error_rate_pct REAL NOT NULL,
                    recovery_source TEXT,
                    config_snapshot_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_episodes_service_status_confirmed
                    ON episodes (service_name, status, confirmed_at DESC);

                CREATE TABLE IF NOT EXISTS episode_evidence (
                    evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    incident_id TEXT NOT NULL REFERENCES episodes(incident_id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    event_at TEXT NOT NULL,
                    bucket_end TEXT,
                    config_revision INTEGER NOT NULL,
                    outcome TEXT,
                    payload_json TEXT NOT NULL,
                    UNIQUE (incident_id, seq)
                );

                CREATE INDEX IF NOT EXISTS idx_episode_evidence_incident_seq
                    ON episode_evidence (incident_id, seq);
            """)

    def evaluate_service(
        self,
        service: dict[str, Any],
        buckets_fn: BucketsProvider,
        *,
        evaluated_at: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Evaluate one service using ``buckets_fn(name, method, route)``.

        When ``service['enabled']`` is False, ``buckets_fn`` is not called and
        any open incident remains open without emitting fake recovery.
        """
        cfg = validate_service_config(service)
        if not cfg["enabled"]:
            return self.evaluate_buckets(cfg, [], evaluated_at=evaluated_at)
        raw_buckets = buckets_fn(cfg["name"], cfg["method"], cfg["route"])
        if not isinstance(raw_buckets, list):
            raise ValueError("buckets provider must return a list of bucket dicts")
        return self.evaluate_buckets(cfg, raw_buckets, evaluated_at=evaluated_at)

    def evaluate_buckets(
        self,
        service: dict[str, Any],
        buckets: list[dict[str, Any]],
        *,
        evaluated_at: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Atomically evaluate a batch of ascending 60s buckets for one service."""
        cfg = validate_service_config(service)
        if not isinstance(buckets, list):
            raise ValueError("buckets must be a list of bucket dicts")
        eval_dt = _parse_utc(evaluated_at, "evaluated_at") if evaluated_at is not None else None
        eval_ts = timestamp(eval_dt) if eval_dt is not None else None

        validated_buckets = [validate_bucket(item) for item in buckets]
        cfg_hash = _config_hash(cfg)

        stats = {
            "service": cfg["name"],
            "revision": cfg["revision"],
            "enabled": cfg["enabled"],
            "processed": 0,
            "skipped_duplicates": 0,
            "skipped_stale": 0,
            "skipped_future": 0,
            "insufficient_traffic": 0,
            "stale_data": False,
            "gaps": 0,
            "revision_changed": False,
            "opened_incidents": [],
            "recovered_incidents": [],
        }

        with self._conn:
            state = self._load_or_init_state(cfg, cfg_hash, eval_ts)
            revision_changed = self._sync_config(state, cfg, cfg_hash, eval_ts)
            stats["revision_changed"] = revision_changed

            if not cfg["enabled"]:
                self._persist_state(state)
                return self._finalize_stats(stats, state)

            eligible_for_clock = [
                b for b in validated_buckets
                if eval_dt is None or b["end_dt"] <= eval_dt
            ]
            latest_batch_end = max((b["end_dt"] for b in eligible_for_clock), default=None)
            batch_is_stale = (
                eval_dt is not None
                and latest_batch_end is not None
                and (eval_dt - latest_batch_end).total_seconds() > self.policy.maximum_lag_seconds
            )
            if batch_is_stale:
                stats["stale_data"] = True

            for bucket in validated_buckets:
                decision_ts = eval_ts if eval_ts is not None else bucket["end_at"]
                end_dt = bucket["end_dt"]
                end_at = bucket["end_at"]

                if eval_dt is not None and end_dt > eval_dt:
                    stats["skipped_future"] += 1
                    continue

                payload_hash = _bucket_hash(bucket)
                existing = self._conn.execute(
                    """SELECT payload_hash FROM processed_buckets
                       WHERE service_name = ? AND method = ? AND route = ? AND end_at = ?""",
                    (cfg["name"], cfg["method"], cfg["route"], end_at),
                ).fetchone()
                if existing is not None:
                    if existing["payload_hash"] != payload_hash:
                        raise ValueError(
                            f"conflicting duplicate bucket for {cfg['name']} {cfg['method']} {cfg['route']} at {end_at}"
                        )
                    stats["skipped_duplicates"] += 1
                    continue

                last_end_dt = utc_time(state["last_bucket_end"]) if state["last_bucket_end"] else None
                if last_end_dt is not None and end_dt < last_end_dt:
                    stats["skipped_stale"] += 1
                    continue

                gap = last_end_dt is not None and (end_dt - last_end_dt) != timedelta(seconds=self.policy.bucket_seconds)
                if gap:
                    stats["gaps"] += 1
                    state["breach_streak"] = 0
                    state["clear_streak"] = 0
                    state["pending_evidence"] = []
                    if state["active_incident_id"] is not None:
                        self._append_evidence(
                            state["active_incident_id"],
                            kind="gap_detected",
                            event_at=decision_ts,
                            bucket_end=end_at,
                            config_revision=cfg["revision"],
                            outcome="gap",
                            payload={
                                "previous_bucket_end": state["last_bucket_end"],
                                "bucket_end": end_at,
                                "gap_seconds": int((end_dt - last_end_dt).total_seconds()),
                            },
                        )

                state["last_bucket_end"] = end_at
                state["updated_at"] = decision_ts
                stats["processed"] += 1

                if batch_is_stale:
                    outcome = "stale_observation"
                    reasons = ["stale_observation"]
                    self._reset_streaks(state, reason="stale_observation")
                    if state["active_incident_id"] is not None:
                        self._append_evidence(
                            state["active_incident_id"],
                            kind="stale_observation",
                            event_at=decision_ts,
                            bucket_end=end_at,
                            config_revision=cfg["revision"],
                            outcome=outcome,
                            payload=self._bucket_evidence_payload(bucket, outcome, reasons, cfg),
                        )
                    self._record_bucket(cfg, bucket, payload_hash, outcome, reasons, state["active_incident_id"], decision_ts)
                    continue

                if bucket["requests"] < self.policy.minimum_requests:
                    outcome = "insufficient_traffic"
                    reasons = ["insufficient_traffic"]
                    stats["insufficient_traffic"] += 1
                    self._reset_streaks(state, reason="insufficient_traffic")
                    if state["active_incident_id"] is not None:
                        self._append_evidence(
                            state["active_incident_id"],
                            kind="insufficient_traffic",
                            event_at=decision_ts,
                            bucket_end=end_at,
                            config_revision=cfg["revision"],
                            outcome=outcome,
                            payload=self._bucket_evidence_payload(bucket, outcome, reasons, cfg),
                        )
                    self._record_bucket(cfg, bucket, payload_hash, outcome, reasons, state["active_incident_id"], decision_ts)
                    continue

                reasons = []
                if bucket["p95_ms"] > cfg["p95_ms"]:
                    reasons.append("p95_ms")
                if bucket["error_rate_pct"] is not None and bucket["error_rate_pct"] > cfg["error_rate_pct"]:
                    reasons.append("error_rate_pct")
                violated = bool(reasons)
                outcome = "breach" if violated else "healthy"
                evidence_payload = self._bucket_evidence_payload(bucket, outcome, reasons, cfg)

                if violated:
                    state["breach_streak"] += 1
                    state["clear_streak"] = 0
                    state["last_reason"] = ",".join(reasons)
                    if state["active_incident_id"] is None:
                        state["pending_evidence"].append(evidence_payload)
                        state["pending_evidence"] = state["pending_evidence"][-self.policy.entry_buckets:]
                        if state["breach_streak"] >= self.policy.entry_buckets:
                            incident_id = self._open_incident(state, cfg, decision_ts, end_at)
                            stats["opened_incidents"].append(incident_id)
                        else:
                            state["health_status"] = "degrading"
                    else:
                        self._record_active_breach(state["active_incident_id"], cfg, bucket, evidence_payload, decision_ts, end_at)
                        state["health_status"] = "incident"
                else:
                    state["clear_streak"] += 1
                    state["breach_streak"] = 0
                    state["pending_evidence"] = []
                    state["last_reason"] = None
                    if state["active_incident_id"] is not None:
                        incident_id = state["active_incident_id"]
                        recovered = self._record_active_healthy(
                            incident_id, cfg, bucket, evidence_payload, decision_ts, end_at, state["clear_streak"]
                        )
                        if recovered:
                            state["active_incident_id"] = None
                            state["health_status"] = "healthy"
                            stats["recovered_incidents"].append(incident_id)
                        else:
                            state["health_status"] = "recovering"
                    else:
                        state["health_status"] = "healthy"

                self._record_bucket(cfg, bucket, payload_hash, outcome, reasons, state["active_incident_id"], decision_ts)

            self._persist_state(state)

        return self._finalize_stats(stats, state)

    def _load_or_init_state(self, cfg: dict[str, Any], cfg_hash: str, eval_ts: str | None) -> dict[str, Any]:
        if self._pair_id:
            row = self._conn.execute(
                "SELECT * FROM service_states WHERE service_name=? AND method=? AND route=?",
                (cfg["name"], cfg["method"], cfg["route"]),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT * FROM service_states WHERE service_name = ?", (cfg["name"],)
            ).fetchone()
        if row is None:
            now_ts = eval_ts or "1970-01-01T00:00:00Z"
            return {
                "service_name": cfg["name"],
                "method": cfg["method"],
                "route": cfg["route"],
                "p95_ms": cfg["p95_ms"],
                "error_rate_pct": cfg["error_rate_pct"],
                "enabled": cfg["enabled"],
                "config_revision": cfg["revision"],
                "config_hash": cfg_hash,
                "health_status": "unknown" if cfg["enabled"] else "disabled",
                "last_bucket_end": None,
                "breach_streak": 0,
                "clear_streak": 0,
                "active_incident_id": None,
                "pending_evidence": [],
                "last_reason": None if cfg["enabled"] else "service_disabled",
                "updated_at": now_ts,
            }
        return {
            "service_name": row["service_name"],
            "method": row["method"],
            "route": row["route"],
            "p95_ms": row["p95_ms"],
            "error_rate_pct": row["error_rate_pct"],
            "enabled": bool(row["enabled"]),
            "config_revision": row["config_revision"],
            "config_hash": row["config_hash"],
            "health_status": row["health_status"],
            "last_bucket_end": row["last_bucket_end"],
            "breach_streak": row["breach_streak"],
            "clear_streak": row["clear_streak"],
            "active_incident_id": row["active_incident_id"],
            "pending_evidence": json.loads(row["pending_evidence_json"]),
            "last_reason": row["last_reason"],
            "updated_at": row["updated_at"],
        }

    def _sync_config(
        self,
        state: dict[str, Any],
        cfg: dict[str, Any],
        cfg_hash: str,
        eval_ts: str | None,
    ) -> bool:
        stored_rev = state["config_revision"]
        if cfg["revision"] < stored_rev:
            raise ValueError(
                f"stale service revision for {cfg['name']}: got {cfg['revision']}, current is {stored_rev}"
            )
        if cfg["revision"] == stored_rev:
            if cfg_hash != state["config_hash"]:
                raise ValueError(
                    f"service config changed for {cfg['name']} without incrementing revision ({stored_rev})"
                )
            if not cfg["enabled"]:
                state["health_status"] = "disabled"
                state["breach_streak"] = 0
                state["clear_streak"] = 0
                state["pending_evidence"] = []
                state["last_reason"] = "service_disabled"
            return False

        was_enabled = state["enabled"]
        endpoint_changed = (state["method"], state["route"]) != (cfg["method"], cfg["route"])
        event_at = eval_ts or state["last_bucket_end"] or state["updated_at"]

        previous_snapshot = {
            "name": state["service_name"],
            "method": state["method"],
            "route": state["route"],
            "p95_ms": state["p95_ms"],
            "error_rate_pct": state["error_rate_pct"],
            "enabled": was_enabled,
            "revision": stored_rev,
        }

        state["method"] = cfg["method"]
        state["route"] = cfg["route"]
        state["p95_ms"] = cfg["p95_ms"]
        state["error_rate_pct"] = cfg["error_rate_pct"]
        state["enabled"] = cfg["enabled"]
        state["config_revision"] = cfg["revision"]
        state["config_hash"] = cfg_hash
        state["breach_streak"] = 0
        state["clear_streak"] = 0
        state["pending_evidence"] = []
        state["updated_at"] = event_at

        previous_bucket_end = state["last_bucket_end"]
        previous_incident_id = state["active_incident_id"]
        target_incidents: list[tuple[str, str | None]] = []
        if previous_incident_id is not None:
            target_incidents.append((previous_incident_id, previous_bucket_end))

        if endpoint_changed:
            state["last_bucket_end"] = None
            # Only telemetry from the same endpoint can prove recovery. Switching
            # back to a previous endpoint resumes its open incident, if any.
            active = self._conn.execute(
                """SELECT incident_id, last_bucket_end FROM episodes
                   WHERE service_name = ? AND status = 'open' AND method = ? AND route = ?
                   ORDER BY confirmed_at DESC LIMIT 1""",
                (cfg["name"], cfg["method"], cfg["route"]),
            ).fetchone()
            state["active_incident_id"] = active["incident_id"] if active else None
            if active is not None and active["incident_id"] != previous_incident_id:
                target_incidents.append((active["incident_id"], active["last_bucket_end"]))

        for incident_id, bucket_end in target_incidents:
            self._conn.execute(
                "UPDATE episodes SET last_revision = ?, state = 'incident', recovery_buckets = 0, updated_at = ? WHERE incident_id = ?",
                (cfg["revision"], event_at, incident_id),
            )
            self._append_evidence(
                incident_id,
                kind="revision_changed",
                event_at=event_at,
                bucket_end=bucket_end,
                config_revision=cfg["revision"],
                outcome="revision_changed",
                payload={"previous": previous_snapshot, "current": cfg, "endpoint_changed": endpoint_changed},
            )
            if was_enabled and not cfg["enabled"]:
                self._append_evidence(
                    incident_id,
                    kind="service_disabled",
                    event_at=event_at,
                    bucket_end=bucket_end,
                    config_revision=cfg["revision"],
                    outcome="disabled",
                    payload={"reason": "service_disabled", "incident_remains_open": True},
                )
            elif not was_enabled and cfg["enabled"]:
                self._append_evidence(
                    incident_id,
                    kind="service_enabled",
                    event_at=event_at,
                    bucket_end=bucket_end,
                    config_revision=cfg["revision"],
                    outcome="enabled",
                    payload={"reason": "service_enabled"},
                )

        if not cfg["enabled"]:
            state["health_status"] = "disabled"
            state["last_reason"] = "service_disabled"
        elif state["active_incident_id"] is not None:
            state["health_status"] = "incident"
            state["last_reason"] = "revision_changed"
        else:
            state["health_status"] = "unknown"
            state["last_reason"] = "revision_changed"
        return True

    def _reset_streaks(self, state: dict[str, Any], *, reason: str) -> None:
        state["breach_streak"] = 0
        state["clear_streak"] = 0
        state["pending_evidence"] = []
        state["last_reason"] = reason
        if state["active_incident_id"] is not None:
            state["health_status"] = "incident"
            self._conn.execute(
                "UPDATE episodes SET state = 'incident', recovery_buckets = 0, updated_at = ? WHERE incident_id = ?",
                (state["updated_at"], state["active_incident_id"]),
            )
        else:
            state["health_status"] = "unknown"

    def _bucket_evidence_payload(
        self,
        bucket: dict[str, Any],
        outcome: str,
        reasons: list[str],
        cfg: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "end_at": bucket["end_at"],
            "requests": bucket["requests"],
            "errors": bucket["errors"],
            "p95_ms": bucket["p95_ms"],
            "error_rate_pct": bucket["error_rate_pct"],
            "threshold_p95_ms": cfg["p95_ms"],
            "threshold_error_rate_pct": cfg["error_rate_pct"],
            "outcome": outcome,
            "reasons": reasons,
        }

    def _open_incident(
        self,
        state: dict[str, Any],
        cfg: dict[str, Any],
        decision_ts: str,
        confirm_bucket_end: str,
    ) -> str:
        pending = state["pending_evidence"]
        first_end_dt = utc_time(pending[0]["end_at"])
        started_at = timestamp(first_end_dt - timedelta(seconds=self.policy.bucket_seconds))
        incident_id = _episode_id(cfg, started_at)
        peak_p95 = max(item["p95_ms"] for item in pending)
        peak_err = max((item["error_rate_pct"] or 0.0) for item in pending)

        self._conn.execute(
            """INSERT INTO episodes (
                incident_id, service_name, method, route, status, state,
                opened_revision, last_revision, recovered_revision,
                started_at, confirmed_at, recovered_at, last_bucket_end,
                threshold_p95_ms, threshold_error_rate_pct,
                breach_buckets, recovery_buckets, peak_p95_ms, peak_error_rate_pct,
                recovery_source, config_snapshot_json, updated_at
            ) VALUES (?, ?, ?, ?, 'open', 'incident', ?, ?, NULL, ?, ?, NULL, ?, ?, ?, ?, 0, ?, ?, NULL, ?, ?)""",
            (
                incident_id,
                cfg["name"],
                cfg["method"],
                cfg["route"],
                cfg["revision"],
                cfg["revision"],
                started_at,
                decision_ts,
                confirm_bucket_end,
                cfg["p95_ms"],
                cfg["error_rate_pct"],
                len(pending),
                peak_p95,
                peak_err,
                json.dumps(cfg, sort_keys=True),
                decision_ts,
            ),
        )
        for item in pending:
            self._append_evidence(
                incident_id,
                kind="bucket",
                event_at=item["end_at"],
                bucket_end=item["end_at"],
                config_revision=cfg["revision"],
                outcome="breach",
                payload=item,
            )
        self._append_evidence(
            incident_id,
            kind="incident_opened",
            event_at=decision_ts,
            bucket_end=confirm_bucket_end,
            config_revision=cfg["revision"],
            outcome="breach",
            payload={
                "started_at": started_at,
                "confirmed_at": decision_ts,
                "entry_buckets": self.policy.entry_buckets,
                "config": cfg,
            },
        )
        state["active_incident_id"] = incident_id
        state["health_status"] = "incident"
        state["pending_evidence"] = []
        return incident_id

    def _record_active_breach(
        self,
        incident_id: str,
        cfg: dict[str, Any],
        bucket: dict[str, Any],
        evidence_payload: dict[str, Any],
        decision_ts: str,
        end_at: str,
    ) -> None:
        self._conn.execute(
            """UPDATE episodes
               SET state = 'incident',
                   last_revision = ?,
                   last_bucket_end = ?,
                   breach_buckets = breach_buckets + 1,
                   recovery_buckets = 0,
                   peak_p95_ms = MAX(peak_p95_ms, ?),
                   peak_error_rate_pct = MAX(peak_error_rate_pct, ?),
                   updated_at = ?
               WHERE incident_id = ?""",
            (
                cfg["revision"],
                end_at,
                bucket["p95_ms"],
                bucket["error_rate_pct"] or 0.0,
                decision_ts,
                incident_id,
            ),
        )
        self._append_evidence(
            incident_id,
            kind="bucket",
            event_at=end_at,
            bucket_end=end_at,
            config_revision=cfg["revision"],
            outcome="breach",
            payload=evidence_payload,
        )

    def _record_active_healthy(
        self,
        incident_id: str,
        cfg: dict[str, Any],
        bucket: dict[str, Any],
        evidence_payload: dict[str, Any],
        decision_ts: str,
        end_at: str,
        clear_streak: int,
    ) -> bool:
        self._append_evidence(
            incident_id,
            kind="bucket",
            event_at=end_at,
            bucket_end=end_at,
            config_revision=cfg["revision"],
            outcome="healthy",
            payload=evidence_payload,
        )
        recovered = clear_streak >= self.policy.recovery_buckets
        if recovered:
            self._conn.execute(
                """UPDATE episodes
                   SET status = 'recovered',
                       state = 'recovered',
                       last_revision = ?,
                       recovered_revision = ?,
                       recovered_at = ?,
                       last_bucket_end = ?,
                       recovery_buckets = ?,
                       recovery_source = 'natural',
                       updated_at = ?
                   WHERE incident_id = ?""",
                (cfg["revision"], cfg["revision"], decision_ts, end_at, clear_streak, decision_ts, incident_id),
            )
            self._append_evidence(
                incident_id,
                kind="incident_recovered",
                event_at=decision_ts,
                bucket_end=end_at,
                config_revision=cfg["revision"],
                outcome="healthy",
                payload={
                    "recovered_at": decision_ts,
                    "recovery_buckets": self.policy.recovery_buckets,
                    "recovery_source": "natural",
                    "config": cfg,
                },
            )
        else:
            self._conn.execute(
                """UPDATE episodes
                   SET state = 'recovering',
                       last_revision = ?,
                       last_bucket_end = ?,
                       recovery_buckets = ?,
                       updated_at = ?
                   WHERE incident_id = ?""",
                (cfg["revision"], end_at, clear_streak, decision_ts, incident_id),
            )
        return recovered

    def _record_bucket(
        self,
        cfg: dict[str, Any],
        bucket: dict[str, Any],
        payload_hash: str,
        outcome: str,
        reasons: list[str],
        incident_id: str | None,
        recorded_at: str,
    ) -> None:
        self._conn.execute(
            """INSERT INTO processed_buckets (
                service_name, method, route, end_at, config_revision,
                payload_hash, requests, errors, p95_ms, error_rate_pct,
                outcome, reasons_json, incident_id, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                cfg["name"],
                cfg["method"],
                cfg["route"],
                bucket["end_at"],
                cfg["revision"],
                payload_hash,
                bucket["requests"],
                bucket["errors"],
                bucket["p95_ms"],
                bucket["error_rate_pct"],
                outcome,
                json.dumps(reasons),
                incident_id,
                recorded_at,
            ),
        )

    def _append_evidence(
        self,
        incident_id: str,
        *,
        kind: str,
        event_at: str,
        bucket_end: str | None,
        config_revision: int,
        outcome: str | None,
        payload: dict[str, Any],
    ) -> None:
        seq = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM episode_evidence WHERE incident_id = ?",
            (incident_id,),
        ).fetchone()[0]
        self._conn.execute(
            """INSERT INTO episode_evidence (
                incident_id, seq, kind, event_at, bucket_end, config_revision, outcome, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (incident_id, seq, kind, event_at, bucket_end, config_revision, outcome, json.dumps(payload, sort_keys=True)),
        )

    def _persist_state(self, state: dict[str, Any]) -> None:
        self._conn.execute(
            """INSERT INTO service_states (
                service_name, method, route, p95_ms, error_rate_pct, enabled,
                config_revision, config_hash, health_status, last_bucket_end,
                breach_streak, clear_streak, active_incident_id,
                pending_evidence_json, last_reason, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT DO UPDATE SET
                method = excluded.method,
                route = excluded.route,
                p95_ms = excluded.p95_ms,
                error_rate_pct = excluded.error_rate_pct,
                enabled = excluded.enabled,
                config_revision = excluded.config_revision,
                config_hash = excluded.config_hash,
                health_status = excluded.health_status,
                last_bucket_end = excluded.last_bucket_end,
                breach_streak = excluded.breach_streak,
                clear_streak = excluded.clear_streak,
                active_incident_id = excluded.active_incident_id,
                pending_evidence_json = excluded.pending_evidence_json,
                last_reason = excluded.last_reason,
                updated_at = excluded.updated_at""",
            (
                state["service_name"],
                state["method"],
                state["route"],
                state["p95_ms"],
                state["error_rate_pct"],
                int(state["enabled"]),
                state["config_revision"],
                state["config_hash"],
                state["health_status"],
                state["last_bucket_end"],
                state["breach_streak"],
                state["clear_streak"],
                state["active_incident_id"],
                json.dumps(state["pending_evidence"], sort_keys=True),
                state["last_reason"],
                state["updated_at"],
            ),
        )

    def _finalize_stats(self, stats: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        stats["health_status"] = state["health_status"]
        stats["active_incident_id"] = state["active_incident_id"]
        stats["breach_streak"] = state["breach_streak"]
        stats["clear_streak"] = state["clear_streak"]
        stats["last_bucket_end"] = state["last_bucket_end"]
        return stats

    def get_service_state(self, service_name: str, *, method: str | None = None, route: str | None = None) -> dict[str, Any] | None:
        """Return persisted evaluator state for one service, or None."""
        if self._pair_id and (not method or not route):
            raise ValueError("method and route required for endpoint state")
        row = self._conn.execute(
            "SELECT * FROM service_states WHERE service_name=? AND (? IS NULL OR method=?) AND (? IS NULL OR route=?)",
            (service_name, method, method, route, route),
        ).fetchone()
        if row is None:
            return None
        return {
            "service": row["service_name"],
            "method": row["method"],
            "route": row["route"],
            "p95_ms": row["p95_ms"],
            "error_rate_pct": row["error_rate_pct"],
            "enabled": bool(row["enabled"]),
            "revision": row["config_revision"],
            "health_status": row["health_status"],
            "last_bucket_end": row["last_bucket_end"],
            "breach_streak": row["breach_streak"],
            "clear_streak": row["clear_streak"],
            "active_incident_id": row["active_incident_id"],
            "last_reason": row["last_reason"],
            "updated_at": row["updated_at"],
        }

    def list_incidents(
        self,
        *,
        service: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Operations read contract: list Dynamic SLO episodes newest first."""
        if status not in (None, "open", "recovered"):
            raise ValueError("status must be 'open', 'recovered', or None")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer in [1, 500]")
        if type(offset) is not int or offset < 0:
            raise ValueError("offset must be a non-negative integer")

        clauses, params = [], []
        if service is not None:
            clauses.append("e.service_name = ?")
            params.append(service)
        if status is not None:
            clauses.append("e.status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        total = self._conn.execute(
            f"SELECT COUNT(*) FROM episodes e {where}",
            params,
        ).fetchone()[0]
        rows = self._conn.execute(
            f"""SELECT e.*, (
                    SELECT COUNT(*) FROM episode_evidence ev WHERE ev.incident_id = e.incident_id
                ) AS evidence_count
                FROM episodes e {where}
                ORDER BY e.confirmed_at DESC, e.incident_id DESC
                LIMIT ? OFFSET ?""",
            [*params, limit, offset],
        ).fetchall()
        return {
            "items": [self._episode_summary(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    def get_incident(self, incident_id: str, *, after_seq: int = 0, limit: int = 100) -> dict[str, Any] | None:
        """Operations read contract: fetch one Dynamic SLO episode with evidence."""
        if not 1 <= limit <= 100 or not 0 <= after_seq < 2**63:
            raise ValueError("invalid evidence page")
        row = self._conn.execute(
            """SELECT e.*, (
                   SELECT COUNT(*) FROM episode_evidence ev WHERE ev.incident_id = e.incident_id
               ) AS evidence_count
               FROM episodes e WHERE e.incident_id = ?""",
            (incident_id,),
        ).fetchone()
        if row is None:
            return None
        evidence_rows = self._conn.execute(
            """SELECT seq, kind, event_at, bucket_end, config_revision, outcome, payload_json
               FROM episode_evidence
               WHERE incident_id = ? AND seq > ?
               ORDER BY seq ASC LIMIT ?""",
            (incident_id, after_seq, limit + 1),
        ).fetchall()
        detail = self._episode_summary(row)
        detail["config_snapshot"] = json.loads(row["config_snapshot_json"])
        detail["evidence"] = [
            {
                "seq": ev["seq"],
                "kind": ev["kind"],
                "event_at": ev["event_at"],
                "bucket_end": ev["bucket_end"],
                "config_revision": ev["config_revision"],
                "outcome": ev["outcome"],
                "payload": json.loads(ev["payload_json"]),
            }
            for ev in evidence_rows[:limit]
        ]
        detail["next_after_seq"] = evidence_rows[limit - 1]["seq"] if len(evidence_rows) > limit else None
        return detail

    def _episode_summary(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "incident_id": row["incident_id"],
            "source": "dynamic-slo",
            **({"endpoint_id": endpoint_id(row["service_name"], row["method"], row["route"])} if self._pair_id else {}),
            "service": row["service_name"],
            "method": row["method"],
            "route": row["route"],
            "status": row["status"],
            "state": row["state"],
            "started_at": row["started_at"],
            "confirmed_at": row["confirmed_at"],
            "recovered_at": row["recovered_at"],
            "last_bucket_end": row["last_bucket_end"],
            "opened_revision": row["opened_revision"],
            "last_revision": row["last_revision"],
            "recovered_revision": row["recovered_revision"],
            "thresholds": {
                "p95_ms": row["threshold_p95_ms"],
                "error_rate_pct": row["threshold_error_rate_pct"],
            },
            "peak_p95_ms": row["peak_p95_ms"],
            "peak_error_rate_pct": row["peak_error_rate_pct"],
            "breach_buckets": row["breach_buckets"],
            "recovery_buckets": row["recovery_buckets"],
            "evidence_count": row["evidence_count"],
            "recovery_source": row["recovery_source"],
            "updated_at": row["updated_at"],
        }
