"""Read an external incident's opening window without storing raw Jaeger data."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
import time

from fastapi import Depends
import httpx

from sentinelops.admin.telemetry import bounded_body
from sentinelops.admin.trace_rca import MAX_SPANS, MAX_TRACES, decode_search, rank
from sentinelops.api_http import ApiError
from sentinelops.contracts import utc_time
from sentinelops.telemetry.core import timestamp


def _ns(value):
    return int(value.timestamp()) * 10**9 + value.microsecond * 1000


async def investigate(incident, url, slots, *, transport=None, allow_core: bool = False):
    start = utc_time(incident["started_at"])
    opening = [utc_time(e["bucket_end"]) for e in incident["evidence"]
               if e["kind"] == "bucket" and e["outcome"] == "breach"
               and e["config_revision"] == incident["opened_revision"]]
    end = max(opening[:2], default=start)
    result = {key: incident[key] for key in ("incident_id", "endpoint_id", "service", "method", "route")}
    result.update(revision=incident["opened_revision"], window_start=timestamp(start), window_end=timestamp(end),
                  source="jaeger", received_at=None, policy="external-trace-rca/v1", actions_allowed=False,
                  status="unavailable", qualified_root=None, votes=0, trace_count=0, violating_count=0,
                  edges=[], evidence=[], evidence_truncated=False, abstention_reasons=["source-unavailable"])
    if not url:
        return result
    if end - start != timedelta(minutes=2) or end > datetime.now(timezone.utc):
        return dict(result, status="abstained", abstention_reasons=["invalid-trace"])
    if slots.locked():
        return dict(result, abstention_reasons=["source-busy"])
    traces = {}
    try:
        async with slots, asyncio.timeout(6):
            async with httpx.AsyncClient(timeout=5, transport=transport, trust_env=False,
                                         headers={"Accept-Encoding": "identity"}) as client:
                # Keep independent endpoints from crowding one another out of
                # a single depth-limited search. Bound both responses together.
                remaining = 4 * 1024**2
                for left in (start, start + timedelta(minutes=1)):
                    params = {"query.service_name": incident["service"], "query.search_depth": MAX_TRACES,
                              "query.attributes": json.dumps({"http.route": incident["route"],
                                                             "http.request.method": incident["method"]}),
                              "query.start_time_min": timestamp(left),
                              "query.start_time_max": timestamp(left + timedelta(minutes=1))}
                    for attempt in range(2):
                        async with client.stream("GET", url.rstrip("/") + "/api/v3/traces", params=params) as response:
                            body = b"" if response.status_code == 404 else await bounded_body(response, remaining)
                        remaining -= len(body)
                        received = time.time_ns()
                        result["received_at"] = timestamp(datetime.fromtimestamp(received / 1e9, timezone.utc))
                        batch = await asyncio.to_thread(decode_search, body, received, allow_core=allow_core)
                        if batch or attempt:
                            break
                        await asyncio.sleep(0.75)
                    for trace_id, spans in batch.items():
                        known = traces.setdefault(trace_id, {})
                        for sid, span in spans.items():
                            if known.setdefault(sid, span) != span:
                                raise ValueError("conflicting-spans")
                    if sum(map(len, traces.values())) > MAX_SPANS:
                        raise ValueError("truncated")
            result.update(await asyncio.to_thread(rank, traces, incident, _ns(start), _ns(end)))
    except (TimeoutError, httpx.TimeoutException):
        result["abstention_reasons"] = ["source-timeout"]
    except httpx.HTTPError:
        pass
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
        # Never return upstream bodies, labels or exception text.
        reason = str(exc)
        if reason == "telemetry response too large":
            reason = "truncated"
            if traces:
                partial = await asyncio.to_thread(rank, traces, incident, _ns(start), _ns(end))
                result.update(partial, qualified_root=None)
        if reason != "source-unavailable":
            result["status"] = "abstained"
            result["abstention_reasons"] = [reason if reason in ("truncated", "conflicting-spans") else "invalid-trace"]
    return result


def install_investigation_route(app, runtime, authorize_operator, url, *, source_policy=None):
    slots = asyncio.Semaphore(3)
    # A child may share the parent Jaeger instance but has its own registry.
    allow_core = getattr(getattr(runtime, "registry", None), "allow_core", False) is True

    @app.get("/v1/operations/external-incidents/{incident_id}/investigation")
    async def investigation(incident_id: str, actor=Depends(authorize_operator)):
        if not re.fullmatch(r"dslo-[0-9a-f]{16}", incident_id):
            raise ApiError(404, "incident_not_found", "External incident not found")
        try:
            incident = await asyncio.to_thread(runtime.get_incident, incident_id)
        except (sqlite3.Error, OSError, RuntimeError):
            raise ApiError(503, "external_incidents_unavailable", "External storage unavailable") from None
        if not incident:
            raise ApiError(404, "incident_not_found", "External incident not found")
        effective_url = url
        if source_policy is not None:
            try:
                policy = source_policy()
                jaeger_enabled = isinstance(policy, Mapping) and policy.get("jaeger") is True
            except Exception:
                jaeger_enabled = False
            if not jaeger_enabled:
                effective_url = None
        return await investigate(incident, effective_url, slots, allow_core=allow_core)
