"""Read-only Grafana Jaeger v1 API facade over the fixed Jaeger v3 service.

Grafana 12's built-in Jaeger plugin still reads v1 JSON. No ingestion, archive,
arbitrary upstream URL or credential forwarding is provided by this facade.
"""
from contextlib import asynccontextmanager
import asyncio
from datetime import datetime, timezone
import json
import re

from fastapi import FastAPI, HTTPException, Request
import httpx

# Each bridge resolves only its own namespace's Jaeger service.
UPSTREAM = 'http://jaeger:16686'
MAX_BODY = 4 * 1024 * 1024
HEX_TRACE = re.compile(r'[0-9a-fA-F]{16}(?:[0-9a-fA-F]{16})?')


def tags(attributes):
    result = []
    for item in attributes:
        value = item.get('value', {})
        for key, kind, cast in (('stringValue', 'string', str), ('intValue', 'int64', int),
                                ('doubleValue', 'float64', float), ('boolValue', 'bool', bool)):
            if key in value:
                result.append({'key': item['key'], 'type': kind, 'value': cast(value[key])})
                break
        else:
            result.append({'key': item['key'], 'type': 'string', 'value': json.dumps(value, sort_keys=True)})
    return result


def traces(body):
    """Convert OTLP NDJSON frames to Jaeger JSON, retaining parent/span identity."""
    found = {}
    for line in body.splitlines():
        if not line.strip():
            continue
        frame = json.loads(line)
        if 'error' in frame:
            raise ValueError('upstream stream failed')
        for resource in frame['result'].get('resourceSpans', []):
            resource_tags = tags(resource.get('resource', {}).get('attributes', []))
            service = next((t['value'] for t in resource_tags if t['key'] == 'service.name'), 'unknown_service')
            process = {'serviceName': service, 'tags': resource_tags}
            for scope in resource.get('scopeSpans', []):
                for raw in scope.get('spans', []):
                    trace_id, span_id = raw['traceId'].lower(), raw['spanId'].lower()
                    if (not HEX_TRACE.fullmatch(trace_id) or not int(trace_id, 16)
                        or not re.fullmatch(r'[0-9a-f]{16}', span_id) or not int(span_id, 16)):
                        raise ValueError('invalid upstream trace identity')
                    trace = found.setdefault(trace_id, {'traceID': trace_id, 'spans': {}, 'processes': {}, 'warnings': None})
                    process_id = next((key for key, val in trace['processes'].items() if val == process), None)
                    if process_id is None:
                        process_id = 'p' + str(len(trace['processes']) + 1)
                        trace['processes'][process_id] = process
                    span_tags = tags(raw.get('attributes', []))
                    kind = {1: 'internal', 2: 'server', 3: 'client', 4: 'producer', 5: 'consumer',
                            'SPAN_KIND_INTERNAL': 'internal', 'SPAN_KIND_SERVER': 'server',
                            'SPAN_KIND_CLIENT': 'client', 'SPAN_KIND_PRODUCER': 'producer',
                            'SPAN_KIND_CONSUMER': 'consumer'}.get(raw.get('kind'))
                    if kind:
                        span_tags.append({'key': 'span.kind', 'type': 'string', 'value': kind})
                    if raw.get('status', {}).get('code') in (2, 'STATUS_CODE_ERROR'):
                        span_tags.append({'key': 'error', 'type': 'bool', 'value': True})
                    start, end = int(raw['startTimeUnixNano']), int(raw['endTimeUnixNano'])
                    if end < start:
                        raise ValueError('invalid upstream span duration')
                    refs = []
                    if raw.get('parentSpanId') and not re.fullmatch(r'[0-9a-fA-F]{16}', raw['parentSpanId']):
                        raise ValueError('invalid upstream parent identity')
                    if raw.get('parentSpanId') and int(raw['parentSpanId'], 16):
                        refs.append({'refType': 'CHILD_OF', 'traceID': trace_id, 'spanID': raw['parentSpanId'].lower()})
                    for link in raw.get('links', []):
                        if (not HEX_TRACE.fullmatch(link['traceId']) or not int(link['traceId'], 16)
                            or not re.fullmatch(r'[0-9a-fA-F]{16}', link['spanId']) or not int(link['spanId'], 16)):
                            raise ValueError('invalid upstream linked span identity')
                        refs.append({'refType': 'FOLLOWS_FROM', 'traceID': link['traceId'].lower(),
                                     'spanID': link['spanId'].lower()})
                    logs = []
                    for event in raw.get('events', []):
                        fields = [{'key': 'event', 'type': 'string', 'value': event.get('name', '')}]
                        fields.extend(tags(event.get('attributes', [])))
                        logs.append({'timestamp': int(event['timeUnixNano']) // 1000, 'fields': fields})
                    span = {'traceID': trace_id, 'spanID': span_id,
                        'operationName': raw['name'], 'references': refs, 'startTime': start // 1000,
                        'duration': (end - start) // 1000, 'tags': span_tags, 'logs': logs,
                        'processID': process_id, 'warnings': None}
                    if span_id in trace['spans'] and trace['spans'][span_id] != span:
                        raise ValueError('conflicting upstream span identity')
                    trace['spans'][span_id] = span
    return [{**trace, 'spans': list(trace['spans'].values())} for trace in found.values()]


def envelope(data):
    return {'data': data, 'total': len(data), 'limit': 0, 'offset': 0, 'errors': None}


def timestamp(micros):
    return datetime.fromtimestamp(int(micros) / 1_000_000, timezone.utc).isoformat().replace('+00:00', 'Z')


def search_params(query):
    unknown = set(query) - {'service', 'operation', 'start', 'end', 'limit', 'minDuration', 'maxDuration', 'tags'}
    if unknown or any(len(query.getlist(key)) != 1 for key in query):
        raise ValueError('unsupported or duplicate query parameter')
    service = query.get('service', '')
    if not service or len(service) > 256:
        raise ValueError('service is required')
    now = datetime.now(timezone.utc)
    end = int(query.get('end') or int(now.timestamp() * 1_000_000))
    start = int(query.get('start') or end - 3_600_000_000)
    if not 0 <= start < end or end - start > 86_400_000_000:
        raise ValueError('time range must be within 24 hours')
    limit = int(query.get('limit') or 20)
    if not 1 <= limit <= 100:
        raise ValueError('limit must be between 1 and 100')
    params = {'query.service_name': service, 'query.start_time_min': timestamp(start),
              'query.start_time_max': timestamp(end),
              'query.search_depth': limit}
    if query.get('operation'):
        if len(query['operation']) > 1024:
            raise ValueError('operation too long')
        params['query.operation_name'] = query['operation']
    for source, target in (('minDuration', 'query.duration_min'), ('maxDuration', 'query.duration_max')):
        if query.get(source):
            match = re.fullmatch(r'(\d+(?:\.\d+)?)(ns|us|µs|ms|s|m|h)', query[source])
            if not match:
                raise ValueError('invalid duration')
            scale = {'ns': 1e-9, 'us': 1e-6, 'µs': 1e-6, 'ms': .001, 's': 1, 'm': 60, 'h': 3600}[match[2]]
            params[target] = f'{float(match[1]) * scale:.9f}s'
    if query.get('tags'):
        if len(query['tags']) > 4096:
            raise ValueError('too many tags')
        attributes = json.loads(query['tags'])
        if not isinstance(attributes, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in attributes.items()):
            raise ValueError('tags must be a string map')
        params['query.attributes'] = json.dumps(attributes)
    return params


def create_app(transport=None):
    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(base_url=UPSTREAM, timeout=20, trust_env=False,
                                     follow_redirects=False, transport=transport) as client:
            app.state.client = client
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    async def read(path, params=None, empty=False):
        try:
            async with asyncio.timeout(25), app.state.client.stream('GET', path, params=params) as response:
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_BODY:
                        raise HTTPException(502, 'Jaeger response exceeds 4 MiB; narrow the query')
                    chunks.append(chunk)
                body = b''.join(chunks).decode('utf-8')
                if response.status_code == 404 and empty:
                    try:
                        if json.loads(body).get('error', {}).get('message') == 'No traces found':
                            return ''
                    except (ValueError, TypeError, AttributeError):
                        pass
                if response.status_code != 200:
                    raise HTTPException(502, 'Jaeger query failed')
                return body
        except (httpx.HTTPError, UnicodeError, TimeoutError):
            raise HTTPException(502, 'Jaeger unavailable') from None

    @app.get('/health')
    async def health():
        return {'status': 'ok', 'mode': 'read-only-jaeger-v3-compat'}

    @app.get('/api/services')
    async def services():
        try:
            payload = json.loads(await read('/api/v3/services'))
            if not isinstance(payload, dict) or 'error' in payload:
                raise ValueError('invalid services')
            data = payload.get('services', [])
            if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
                raise ValueError('invalid services')
        except (ValueError, KeyError, TypeError, AttributeError):
            raise HTTPException(502, 'Jaeger returned invalid services') from None
        return envelope(data)

    @app.get('/api/services/{service}/operations')
    async def operations(service: str):
        try:
            if len(service) > 256:
                raise HTTPException(422, 'Service name too long')
            data = json.loads(await read('/api/v3/operations', {'service': service}))
            if not isinstance(data, dict) or 'error' in data or not isinstance(data.get('operations', []), list):
                raise ValueError('invalid operations')
            names = [item['name'] for item in data.get('operations', [])]
            if not all(isinstance(item, str) for item in names):
                raise ValueError('invalid operations')
        except (ValueError, KeyError, TypeError, AttributeError):
            raise HTTPException(502, 'Jaeger returned invalid operations') from None
        return envelope(sorted(set(names)))

    @app.get('/api/traces')
    async def search(request: Request):
        try:
            params = search_params(request.query_params)
        except (ValueError, OverflowError, OSError):
            raise HTTPException(422, 'Invalid search; select a service, up to 100 traces and at most 24 hours') from None
        body = await read('/api/v3/traces', params, empty=True)
        try:
            data = traces(body)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise HTTPException(502, 'Jaeger returned an invalid trace stream') from None
        return envelope(data[:int(params['query.search_depth'])])

    @app.get('/api/traces/{trace_id}')
    async def trace(trace_id: str):
        if not HEX_TRACE.fullmatch(trace_id) or not int(trace_id, 16):
            raise HTTPException(422, 'Trace ID must be 16 or 32 hex characters')
        try:
            data = traces(await read('/api/v3/traces/' + trace_id.lower(), empty=True))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise HTTPException(502, 'Jaeger returned an invalid trace stream') from None
        if not data:
            raise HTTPException(404, 'Trace not found')
        if len(data) != 1 or data[0]['traceID'].zfill(32) != trace_id.lower().zfill(32):
            raise HTTPException(502, 'Jaeger returned a different trace')
        return envelope(data)

    return app


app = create_app()
