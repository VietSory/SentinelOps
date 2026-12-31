"""Async Dynamic SLO runtime worker and operator read routes.

Bridges ``AdminServiceRegistry``, an async ``BucketProvider`` (for example
``PrometheusAdminTelemetry``), and the standalone ``DynamicSloEvaluator``.
Designed to be wired into ``api.py`` lifespan without changing admin config routes
or core incident tables.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import sqlite3
import threading
from typing import Any, Protocol

from fastapi import Depends, Query
from starlette.concurrency import run_in_threadpool

from sentinelops.admin.evaluation import (
    DynamicSloEvaluator,
    DynamicSloPolicy,
    load_default_policy,
    validate_bucket,
    validate_service_config,
)
from sentinelops.admin.registry import AdminServiceRegistry, CORE_SERVICES, endpoint_id
from sentinelops.api_http import ApiError
from sentinelops.contracts import utc_time
from sentinelops.telemetry.core import timestamp

LOGGER = logging.getLogger(__name__)
DEFAULT_POLL_INTERVAL_SECONDS = 30.0
BUCKET_WINDOW = timedelta(seconds=60)
STORE_ERRORS = (sqlite3.Error, OSError)


class BucketProvider(Protocol):
    async def buckets(self, name: str, method: str, route: str) -> list[dict[str, Any]]: ...


def _default_policy_for_provider(provider: BucketProvider) -> DynamicSloPolicy:
    base = load_default_policy()
    watermark = getattr(provider, "watermark_seconds", 0)
    if type(watermark) is int and watermark > 0:
        return replace(
            base,
            maximum_lag_seconds=min(3600, base.maximum_lag_seconds + watermark),
        )
    return base


class DynamicSloRuntime:
    """Lifecycle-managed background evaluator backed by its own SQLite file."""

    def __init__(
        self,
        *,
        db_path: str | Path,
        registry: AdminServiceRegistry,
        provider: BucketProvider,
        poll_interval_seconds: float | None = DEFAULT_POLL_INTERVAL_SECONDS,
        policy: DynamicSloPolicy | None = None,
        clock: Callable[[], datetime] | None = None,
        close_provider: bool = False,
        skip_core: bool | None = None,
    ) -> None:
        if poll_interval_seconds is not None and (isinstance(poll_interval_seconds, bool) or poll_interval_seconds <= 0):
            raise ValueError("poll_interval_seconds must be a positive number or None")
        self.db_path = db_path
        self.registry = registry
        self.provider = provider
        self.poll_interval_seconds = None if poll_interval_seconds is None else float(poll_interval_seconds)
        self.policy = policy if policy is not None else _default_policy_for_provider(provider)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._close_provider = close_provider
        self._evaluator: DynamicSloEvaluator | None = None
        self._db_lock = threading.Lock()
        self._endpoints = getattr(registry, "endpoints_enabled", False)
        self._skip_core = bool(getattr(registry, "allow_core", False)) if skip_core is None else bool(skip_core)
        self._task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._cycle_lock: asyncio.Lock | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def _require_evaluator(self) -> DynamicSloEvaluator:
        if self._evaluator is None:
            raise RuntimeError("dynamic SLO runtime is not started")
        return self._evaluator

    def _now(self) -> datetime:
        current = self._clock()
        timestamp(current)
        return current

    async def start(self) -> None:
        """Open the SQLite evaluator on the active event loop thread and start polling."""
        if self._evaluator is not None:
            return
        self._evaluator = await run_in_threadpool(
            DynamicSloEvaluator, self.db_path, policy=self.policy, pair_id=getattr(self.registry, "pair_id", None)
        )
        self._stop_event = asyncio.Event()
        self._cycle_lock = asyncio.Lock()
        if self.poll_interval_seconds is not None:
            self._task = asyncio.create_task(self._loop(), name="dynamic-slo-runtime")

    async def stop(self) -> None:
        """Cancel the polling loop and cleanly close owned resources."""
        if self._stop_event is not None:
            self._stop_event.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        evaluator, self._evaluator = self._evaluator, None
        if evaluator is not None:
            await run_in_threadpool(self._locked, evaluator.close)
        self._stop_event = None
        self._cycle_lock = None
        if self._close_provider and hasattr(self.provider, "aclose"):
            await self.provider.aclose()

    async def aclose(self) -> None:
        await self.stop()

    async def __aenter__(self) -> DynamicSloRuntime:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()

    async def _loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            await self.run_once()
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval_seconds)
            except TimeoutError:
                pass

    def _locked(self, operation, *args, **kwargs):
        # Serialize reads, evaluation and close while keeping SQLite off the event loop.
        with self._db_lock:
            return operation(*args, **kwargs)

    async def _effective_at(self, service: dict[str, Any]) -> datetime | None:
        """Return UTC timestamp when ``service['revision']`` took effect.

        Returns ``None`` if the registry changed concurrently so the caller
        skips this service for the cycle instead of evaluating retroactively.
        """
        at = await run_in_threadpool(
            self.registry.current_revision_at,
            endpoint_id(service["name"], service["method"], service["route"]) if self._endpoints else service["name"],
            service["revision"],
        )
        return utc_time(at) if at is not None else None

    async def _evaluate_one(
        self,
        evaluator: DynamicSloEvaluator,
        raw_service: dict[str, Any],
    ) -> dict[str, Any]:
        cfg = validate_service_config(raw_service)
        effective_dt = await self._effective_at(cfg)
        skipped = {
            "service": cfg["name"],
            "revision": cfg["revision"],
            "status": "skipped_revision_race",
            "filtered_retroactive": 0,
        }

        if effective_dt is None:
            return skipped
        if not cfg["enabled"]:
            result = await run_in_threadpool(self._locked, evaluator.evaluate_buckets, cfg, [], evaluated_at=self._now())
            return {
                "service": cfg["name"],
                "revision": cfg["revision"],
                "status": "disabled",
                "filtered_retroactive": 0,
                "result": result,
            }

        raw_buckets = await self.provider.buckets(cfg["name"], cfg["method"], cfg["route"])
        if not isinstance(raw_buckets, list):
            raise ValueError("provider.buckets() must return a list of bucket dicts")

        eligible: list[dict[str, Any]] = []
        filtered_retroactive = 0
        for item in raw_buckets:
            normalized = validate_bucket(item)
            bucket_start = normalized["end_dt"] - BUCKET_WINDOW
            if bucket_start < effective_dt:
                filtered_retroactive += 1
                continue
            eligible.append({
                "end_at": normalized["end_at"],
                "requests": normalized["requests"],
                "errors": normalized["errors"],
                "p95_ms": normalized["p95_ms"],
            })

        # Fetching telemetry can outlive a disable, restore or threshold edit.
        if await self._effective_at(cfg) != effective_dt:
            return skipped
        # The fetch can cross a window boundary or outlive the freshness limit.
        result = await run_in_threadpool(
            self._locked, evaluator.evaluate_buckets, cfg, eligible, evaluated_at=self._now()
        )
        return {
            "service": cfg["name"],
            "revision": cfg["revision"],
            "status": "ok",
            "filtered_retroactive": filtered_retroactive,
            "result": result,
        }

    async def run_once(self) -> dict[str, Any]:
        """Run one isolated evaluation cycle across all registered services."""
        evaluator = self._require_evaluator()
        lock = self._cycle_lock
        if lock is None:
            raise RuntimeError("dynamic SLO runtime is not started")

        async with lock:
            now = self._now()
            summary: dict[str, Any] = {
                "evaluated_at": timestamp(now),
                "services": {},
                "errors": {},
                "registry_error": None,
            }
            async def evaluate(raw_service):
                key = "endpoint_id" if self._endpoints else "name"
                name = raw_service.get(key, "<invalid>") if isinstance(raw_service, dict) else "<invalid>"
                try:
                    summary["services"][name] = await self._evaluate_one(evaluator, raw_service)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    LOGGER.warning("dynamic_slo_service_failed service=%s error=%s", name, type(exc).__name__)
                    summary["errors"][name] = f"{type(exc).__name__}: {exc}"
            try:
                if self._endpoints:
                    slots = asyncio.Semaphore(4)

                    async def poll(config):
                        async with slots:
                            await evaluate(config)

                    offset = 0
                    while True:
                        page = await run_in_threadpool(self.registry.list_endpoints, 100, offset)
                        if offset == 0:
                            total = page["total"]
                        # Inserts may move an item to the next page. Poll a key only once per cycle.
                        seen = summary["services"].keys() | summary["errors"].keys()
                        await asyncio.gather(*(
                            poll(x) for x in page["items"]
                            if x["endpoint_id"] not in seen
                            and not (self._skip_core and x["name"] in CORE_SERVICES)
                        ))
                        offset += len(page["items"])
                        if not page["items"] or offset >= total:
                            break
                else:
                    for service in await run_in_threadpool(self.registry.list_services):
                        await evaluate(service)
            except Exception as exc:
                LOGGER.warning("dynamic_slo_registry_read_failed error=%s", type(exc).__name__)
                summary["registry_error"] = type(exc).__name__
            return summary

    def list_incidents(
        self,
        *,
        service: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Read-only Operations view backed by ``DynamicSloEvaluator.list_incidents``."""
        return self._locked(self._require_evaluator().list_incidents,
            service=service,
            status=status,
            limit=limit,
            offset=offset,
        )

    def get_incident(self, incident_id: str, *, after_seq: int = 0, limit: int = 100) -> dict[str, Any] | None:
        """Read-only Operations detail backed by ``DynamicSloEvaluator.get_incident``."""
        return self._locked(self._require_evaluator().get_incident, incident_id, after_seq=after_seq, limit=limit)


def install_operations_routes(
    app,
    *,
    runtime: DynamicSloRuntime | None,
    authorize_operator,
) -> None:
    """Mount operator-only read routes for Dynamic SLO external incidents.

    Routes:
    - ``GET /v1/operations/external-incidents``
    - ``GET /v1/operations/external-incidents/{incident_id}``
    """

    def require_runtime() -> DynamicSloRuntime:
        if runtime is None:
            raise ApiError(503, "external_incidents_unavailable", "External incident runtime is not configured")
        return runtime

    @app.get("/v1/operations/external-incidents")
    async def list_external_incidents(
        service: str | None = Query(None, max_length=256),
        status: str | None = Query(None),
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0, le=2**63 - 1),
        actor=Depends(authorize_operator),
    ):
        active = require_runtime()
        if status not in (None, "open", "recovered"):
            raise ApiError(422, "invalid_status", "status must be 'open' or 'recovered'")
        try:
            return await run_in_threadpool(active.list_incidents, service=service, status=status, limit=limit, offset=offset)
        except RuntimeError:
            raise ApiError(503, "external_incidents_unavailable", "External incident runtime is not started") from None
        except ValueError as exc:
            raise ApiError(422, "invalid_query", str(exc)[:300]) from None
        except STORE_ERRORS:
            raise ApiError(503, "external_incidents_unavailable", "External incident storage is unavailable") from None

    @app.get("/v1/operations/external-incidents/{incident_id}")
    async def get_external_incident(
        incident_id: str,
        after_seq: int = Query(0, ge=0, le=2**63 - 1),
        limit: int = Query(100, ge=1, le=100),
        actor=Depends(authorize_operator),
    ):
        active = require_runtime()
        try:
            detail = await run_in_threadpool(active.get_incident, incident_id, after_seq=after_seq, limit=limit)
        except RuntimeError:
            raise ApiError(503, "external_incidents_unavailable", "External incident runtime is not started") from None
        except STORE_ERRORS:
            raise ApiError(503, "external_incidents_unavailable", "External incident storage is unavailable") from None
        if detail is None:
            raise ApiError(404, "external_incident_not_found", "External incident was not found")
        return detail
