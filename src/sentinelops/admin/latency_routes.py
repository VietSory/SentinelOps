"""Operator-only, read-only endpoint scores. No model or URL is accepted from a client."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from fastapi import Depends
from starlette.concurrency import run_in_threadpool

from sentinelops.admin.registry import RegistryIntegrityError, ServiceNotFound
from sentinelops.admin.telemetry import TelemetrySourceError, _latest_completed_bucket
from sentinelops.api_http import ApiError
from sentinelops.contracts import utc_time


async def read_signal(registry, provider, endpoint_id, bundle, lane_b):
    from sentinelops.admin.latency_model import latest_prediction

    current = (await run_in_threadpool(registry.endpoint_history, endpoint_id, limit=1))["items"][0]
    target = current["config"]
    if not target["enabled"]:
        raise ServiceNotFound(endpoint_id)
    end = _latest_completed_bucket(datetime.now(timezone.utc), provider.watermark_seconds)
    observations = await provider.latency_history(
        target["name"], target["method"], target["route"], effective_at=utc_time(current["at"]), end=end)
    config = bundle[0]["provenance"]["config"]
    minimum = config["baseline"]["min_minutes"] + config["window_minutes"]
    prediction = None
    if len(observations) >= minimum:
        prediction = await run_in_threadpool(latest_prediction, bundle, lane_b, endpoint_id, observations)
    latest = (await run_in_threadpool(registry.endpoint_history, endpoint_id, limit=1))["items"][0]
    if latest["revision"] != current["revision"]:
        raise ApiError(409, "revision_changed", "Endpoint changed during collection")
    now = datetime.now(timezone.utc)
    if end != _latest_completed_bucket(now, provider.watermark_seconds):
        raise ApiError(409, "anchor_changed", "A newer observation is available")
    expires = end + timedelta(minutes=1)
    # A historical value is display-only during the watermark gap. Never extend
    # the live risk window or carry a forecast across buckets or revisions.
    last_forecast = None
    if prediction and prediction.get("risk_state") is not None:
        last_forecast = {"at": end.isoformat(), "state": prediction["risk_state"],
                         "score": prediction["xgboost_score"]}
    if prediction and now >= expires:
        prediction.update(risk_state=None, xgboost_score=None)
    return {"source": "prometheus", "mode": "live-shadow", "endpoint_id": endpoint_id,
            "revision": current["revision"], "service": target["name"], "method": target["method"],
            "route": target["route"], "end_utc": end.isoformat(), "minutes": len(observations),
            "required_minutes": minimum, "risk_expires_at": expires.isoformat(),
            "last_forecast": last_forecast,
            "next_bucket_at": (expires + timedelta(seconds=provider.watermark_seconds)).isoformat(),
            "observed_at": now.isoformat(), "status": "ready" if prediction else "insufficient",
            "mean_ms": observations[int(end.timestamp()) // 60][0] if observations else None,
            "prediction": prediction}


def _load_models(settings):
    from sentinelops.admin.latency_model import load_external_bundle, load_lane_b

    return load_external_bundle(Path(settings.external_ml_bundle)), load_lane_b(settings.external_lane_b_root)


class SharedLatencyModels:
    """Lazy, single-load holder for immutable latency ML bundles shared by parent and child spaces."""

    def __init__(self, settings) -> None:
        self._settings = settings
        self._models = None
        self._lock = asyncio.Lock()

    async def get(self):
        if self._models is not None:
            return self._models
        async with self._lock:
            if self._models is not None:
                return self._models
            try:
                self._models = await run_in_threadpool(_load_models, self._settings)
            except (ImportError, OSError, ValueError, RuntimeError) as exc:
                raise ApiError(503, "model_unavailable", "Verified model unavailable") from exc
            return self._models


def install_latency_routes(
    app,
    settings,
    registry,
    provider,
    authorize_operator,
    *,
    model_store: SharedLatencyModels | None = None,
    cache_namespace: str | None = None,
):
    store = model_store if model_store is not None else SharedLatencyModels(settings)
    lock = asyncio.Lock()

    cache = {}

    def _cache_key(endpoint_id: str) -> tuple[str | None, str]:
        return (cache_namespace, endpoint_id)

    def fresh(key):
        result = cache.get(_cache_key(key))
        now = datetime.now(timezone.utc)
        if result and utc_time(result["end_utc"]) == _latest_completed_bucket(now, provider.watermark_seconds):
            if result["prediction"] and now >= utc_time(result["risk_expires_at"]):
                return {**result, "prediction": {**result["prediction"], "risk_state": None, "xgboost_score": None}}
            return result
        return None

    async def enabled():
        offset = 0
        items = []
        while True:
            page = await run_in_threadpool(registry.list_endpoints, 100, offset)
            items.extend(item for item in page["items"] if item["enabled"])
            offset += len(page["items"])
            if not page["items"] or offset >= page["total"]:
                return items

    async def cached(endpoint_id):
        result = fresh(endpoint_id)
        if not result or not await run_in_threadpool(registry.current_revision_at, endpoint_id, result["revision"]):
            return None
        latest = fresh(endpoint_id)
        return latest if latest and latest["revision"] == result["revision"] else None

    async def collect(endpoint_id):
        async with asyncio.timeout(9):
            if result := await cached(endpoint_id):
                return result
            async with lock:
                if result := await cached(endpoint_id):
                    return result
                models = await store.get()
                from sentinelops.admin.latency_model import describe
                result = await read_signal(registry, provider, endpoint_id, *models)
                cache[_cache_key(endpoint_id)] = describe(result, *models)
                return result

    async def poll():
        # One reader shared by all operator sessions. Failure must not stop SLO evaluation.
        logger = logging.getLogger(__name__)
        while True:
            try:
                items = await enabled()
                active_keys = {_cache_key(item["endpoint_id"]) for item in items}
                for key in cache.keys() - active_keys:
                    cache.pop(key, None)
                for item in items:
                    try:
                        await collect(item["endpoint_id"])
                    except Exception as exc:
                        logger.warning("latency_signal_failed type=%s", type(exc).__name__)
                        if isinstance(exc, ApiError) and exc.code == "model_unavailable":
                            break
            except Exception as exc:
                logger.warning("latency_poll_failed type=%s", type(exc).__name__)
            now = datetime.now(timezone.utc).timestamp()
            await asyncio.sleep(60 - (now - provider.watermark_seconds) % 60)

    @app.get("/v1/operations/latency-signals")
    async def endpoints(actor=Depends(authorize_operator)):
        try:
            items = await enabled()
        except (OSError, sqlite3.Error, RegistryIntegrityError) as exc:
            raise ApiError(503, "registry_unavailable", "Endpoint registry unavailable") from exc
        public = []
        for item in items:
            entry = {key: item[key] for key in ("endpoint_id", "name", "method", "route", "revision")}
            result = fresh(item["endpoint_id"])
            if result and result["revision"] == item["revision"] and result["prediction"]:
                entry["adsketch_flag"] = result["prediction"]["lane_b"]["adsketch_flag"]
            public.append(entry)
        return {"items": public}

    @app.get("/v1/operations/latency-signals/{endpoint_id}")
    async def signal(endpoint_id: str, actor=Depends(authorize_operator)):
        try:
            return await collect(endpoint_id)
        except ServiceNotFound as exc:
            raise ApiError(404, "endpoint_not_found", "No enabled endpoint") from exc
        except (TimeoutError, TelemetrySourceError, OSError, sqlite3.Error, RegistryIntegrityError) as exc:
            raise ApiError(503, "signal_unavailable", "Endpoint signal unavailable") from exc

    return poll
