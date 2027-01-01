"""Collect read-only evidence on completed UTC minutes only during a paired drill."""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import time

import httpx

from scripts.admin_demo.student_api import _ROUTES as EDUCATION_ROUTES
from sentinelops.admin.telemetry import (
    DEFAULT_WATERMARK_SECONDS, PrometheusAdminTelemetry, TelemetrySourceError, bounded_body,
)
from sentinelops.admin.trace_rca import MAX_SPANS, MAX_TRACES, decode_search
from sentinelops.contracts import utc_time
from sentinelops.telemetry.core import BUSINESS_ROUTES, timestamp
from .drill_score import ENDPOINTS, breach, score
from .drills import event, write

PORTS = {'ecommerce': (19090, 19686), 'education': (19091, 19687)}
SERVICES = {'ecommerce': set(BUSINESS_ROUTES), 'education': set(EDUCATION_ROUTES)}
ROUTES = {
    'ecommerce': {route for _, route in BUSINESS_ROUTES.values()},
    'education': {route for routes in EDUCATION_ROUTES.values() for _, route in routes},
}


async def spans(client, workspace, service, method, route, end):
    # Split busy routes to stay below Jaeger's depth limit. Discard partial replies.
    result = {}
    remaining = 4 * 1024**2
    for seconds in (60, 30):
        left = end - timedelta(seconds=seconds)
        params = {'query.service_name': service, 'query.search_depth': MAX_TRACES,
                  'query.attributes': json.dumps({'http.route': route, 'http.request.method': method}),
                  'query.start_time_min': timestamp(left),
                  'query.start_time_max': timestamp(left + timedelta(seconds=30))}
        url = f'http://127.0.0.1:{PORTS[workspace][1]}/api/v3/traces'
        async with client.stream('GET', url, params=params) as response:
            body = b'' if response.status_code == 404 else await bounded_body(response, remaining)
        remaining -= len(body)
        batch = decode_search(body, time.time_ns(), allow_core=workspace == 'ecommerce')
        for trace in batch.values():
            for span in trace.values():
                if (span.service not in SERVICES[workspace] or
                        (span.peer not in (None, *SERVICES[workspace]) and
                         not (span.kind == 'database' and span.peer == 'rds')) or
                        span.method not in (None, 'GET', 'POST') or span.route not in (None, *ROUTES[workspace])):
                    raise ValueError('unrecognized span')
                if result.setdefault((span.trace, span.id), span) != span or len(result) > MAX_SPANS:
                    raise ValueError('ambiguous trace')
    return [asdict(s) for s in result.values()]


async def capture(name, end, *, transport=None):
    workspace, service, method, route = ENDPOINTS[name]
    observed = end + timedelta(seconds=DEFAULT_WATERMARK_SECONDS)
    url = f'http://127.0.0.1:{PORTS[workspace][0]}'
    async with PrometheusAdminTelemetry(url, allow_core=workspace == 'ecommerce', bucket_count=1,
                                        transport=transport, clock=lambda: observed) as source:
        registry = (f'sentinelops_admin_endpoint_seconds{{workspace="{workspace}",enabled="true"}}'
                    ' == on() group_left() (max(sentinelops_admin_snapshot_seconds) > time() - 90)')
        rows = await source._query(registry, end)
        labels, = [l for l, _ in rows if (l['service'], l['method'], l['route']) == (service, method, route)]
        limits = {key: float(labels[key]) for key in ('p95_ms', 'error_rate_pct')}
        if not (0 < limits['p95_ms'] < math.inf and 0 <= limits['error_rate_pct'] <= 100):
            raise ValueError('invalid limits')
        bucket, = await source.buckets(service, method, route)
        if bucket['requests'] < source.minimum_requests or utc_time(bucket['end_at']) != end:
            raise ValueError('insufficient data')
        sample = dict(bucket, workspace=workspace, service=service, limits=limits)
        query = (f'sentinelops_risk_episode_started_unixtime{{service="{service}"}}'
                 ' and on(service) (sentinelops_risk_episode_active == 1)'
                 ' and on(service) (sentinelops_risk_last_scored_unixtime > time() - 90)')
        try:
            warnings = await source._query(query, observed)
            if len(warnings) == 1 and 0 < warnings[0][1] <= observed.timestamp():
                sample['warning_at'] = timestamp(datetime.fromtimestamp(warnings[0][1], timezone.utc))
        except TelemetrySourceError:
            pass
    if breach(sample):
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False, transport=transport,
                                         headers={'Accept-Encoding': 'identity'}) as client:
                sample['spans'] = await spans(client, workspace, service, method, route, end)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            sample['spans'] = []
    return sample


async def tick(recorder, at):
    folder = recorder.current()
    if not folder or (folder / 'closed').exists():
        return
    truth = json.loads((folder / 'truth.json').read_text())
    if at.timestamp() >= truth['expires']:
        event(folder, 'expired')
        write(folder / 'report.json', score(folder))
        (folder / 'closed').touch()
        return
    end = (at - timedelta(seconds=DEFAULT_WATERMARK_SECONDS)).replace(second=0, microsecond=0)
    if end <= utc_time(truth['started']):
        return
    path = folder / 'samples.jsonl'
    report = folder / 'report.json'
    if report.exists() and json.loads(report.read_text()).get('through') == timestamp(end):
        return

    async def read(name):
        try:
            async with asyncio.timeout(24):
                return await capture(name, end)
        except (TimeoutError, TelemetrySourceError, ValueError, TypeError, KeyError, httpx.HTTPError):
            return None

    results = await asyncio.gather(*(read(name) for name in ENDPOINTS))
    if (folder / 'closed').exists():
        return
    minute = dict(end=timestamp(end), endpoints=dict(zip(ENDPOINTS, results)))
    with path.open('a') as stream:
        stream.write(json.dumps(minute, allow_nan=False) + '\n')
    result = await asyncio.to_thread(score, folder)
    if not (folder / 'closed').exists():
        write(report, result)
        if all(result['rows'][name]['recovered_at'] for name in truth['targets']):
            (folder / 'closed').touch()


async def watch(recorder):
    while True:
        try:
            await tick(recorder, datetime.now(timezone.utc))
        except Exception as exc:
            logging.getLogger(__name__).warning('Drill observation unavailable (%s)', type(exc).__name__)
        await asyncio.sleep(5)
