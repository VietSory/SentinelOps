"""Workspace-local endpoint observations for read-only Operations dashboards."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import time
import sqlite3

from fastapi import Depends, Query
import httpx

from sentinelops.admin.investigation import _ns
from sentinelops.admin.telemetry import bounded_body
from sentinelops.admin.trace_rca import decode_search
from sentinelops.admin.registry import ServiceNotFound
from sentinelops.contracts import utc_time
from sentinelops.api_http import ApiError
from sentinelops.telemetry.core import timestamp


async def recent_traces(url, target, since, until, *, transport=None):
    """Return only the registered server spans, never sibling traces, raw tags or payloads."""
    params = {
        "query.service_name": target["name"], "query.search_depth": 12,
        "query.attributes": json.dumps({"http.route": target["route"], "http.request.method": target["method"]}),
        "query.start_time_min": timestamp(since), "query.start_time_max": timestamp(until),
    }
    async with httpx.AsyncClient(timeout=5, transport=transport, trust_env=False,
                                 headers={"Accept-Encoding": "identity"}) as client:
        async with client.stream("GET", url.rstrip("/") + "/api/v3/traces", params=params) as response:
            if response.status_code == 404:
                return []
            body = await bounded_body(response, 2 * 1024**2)
    traces = await asyncio.to_thread(decode_search, body, time.time_ns())
    spans = [span for group in traces.values() for span in group.values()
             if span.kind == "server" and span.service == target["name"]
             and span.method == target["method"] and span.route == target["route"]
             and _ns(since) <= span.start <= _ns(until)]
    return [dict(span.evidence(), at=timestamp(datetime.fromtimestamp(span.start / 1e9, timezone.utc)))
            for span in sorted(spans, key=lambda s: s.start, reverse=True)[:12]]


def _observations(runtime, items, now):
    db = runtime._require_evaluator()._conn
    # Buckets are whole UTC minutes. Use the same precision for the SQL text
    # comparison, since '00.000001Z' sorts before '00Z' within the same second.
    end = now.replace(second=0, microsecond=0)
    cutoff = timestamp(end - timedelta(hours=1))
    through = timestamp(end)
    for item in items:
        # Never combine observations across routes or configuration revisions.
        item["minutes"] = [dict(row) for row in db.execute(
            """SELECT end_at, requests, errors, p95_ms, error_rate_pct, outcome
               FROM processed_buckets WHERE service_name=? AND method=? AND route=?
               AND config_revision=? AND end_at>? AND end_at<=? ORDER BY end_at DESC LIMIT 60""",
            (item["name"], item["method"], item["route"], item["revision"], cutoff, through),
        )] if item["enabled"] else []
    return items


def install_workspace_operations(app, runtime, operator, sources, jaeger_url):
    """Use the runtime and credentials bound to this mount, never a client-selected DB."""
    slots = asyncio.Semaphore(3)

    @app.get("/v1/operations/endpoint-health/{key}/traces")
    async def traces(key: str, revision: int = Query(ge=1, le=2**63 - 1), actor=Depends(operator)):
        def enabled():
            policy = sources()
            return jaeger_url and policy["jaeger"] and policy["otel"]

        if not enabled():
            raise ApiError(503, "source_disabled", "Trace source disabled")
        try:
            page = await asyncio.to_thread(runtime.registry.endpoint_history, key, limit=1)
            current = page["items"][0]
            item = current["config"]
            if not item["enabled"] or item.get("archived") or item["revision"] != revision:
                raise ServiceNotFound(key)
            until = runtime._now()
            since = max(until - timedelta(hours=1), utc_time(current["at"]))
            if since >= until:
                return {"endpoint_id": key, "revision": revision, "items": []}
            async with asyncio.timeout(7), slots:
                rows = await recent_traces(jaeger_url, item, since, until)
            if not enabled() or not await asyncio.to_thread(runtime.registry.current_revision_at, key, revision):
                raise ApiError(409, "revision_changed", "Endpoint changed during collection")
            return {"endpoint_id": key, "revision": revision, "items": rows}
        except (IndexError, ServiceNotFound):
            raise ApiError(404, "endpoint_not_found", "Unknown enabled endpoint") from None
        except (ValueError, KeyError, TypeError, TimeoutError, httpx.HTTPError, OSError, sqlite3.Error, RuntimeError):
            raise ApiError(503, "traces_unavailable", "Trace source unavailable") from None

    @app.get("/v1/operations/endpoint-health")
    def health(offset: int = Query(0, ge=0, le=2**31 - 1), actor=Depends(operator)):
        try:
            now = runtime._now()
            page = runtime.registry.list_endpoints(100, offset)
            policy = sources()
            metrics = policy["prometheus"] and policy["otel"]
            if metrics:
                runtime._locked(_observations, runtime, page["items"], now)
            else:
                for item in page["items"]:
                    item["minutes"] = []
            return {**page, "observed_at": timestamp(now), "metrics_enabled": metrics,
                    "minimum_requests": runtime.policy.minimum_requests,
                    "maximum_lag_seconds": runtime.policy.maximum_lag_seconds}
        except (OSError, sqlite3.Error, RuntimeError):
            raise ApiError(503, "health_unavailable", "Workspace observations unavailable") from None
