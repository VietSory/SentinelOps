"""Rehearse two independent 503s without a live cluster, clock or credentials."""
import asyncio
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import sys

import httpx
import pytest

from scripts.demo_console import drill_observer as observer, drill_score as scoring, drills
from sentinelops.admin.trace_rca import Span
from sentinelops.telemetry.core import timestamp

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
TARGETS = ('payment', 'grades')


def at(seconds):
    return timestamp(START + timedelta(seconds=seconds))


def sample(name, minute=1):
    workspace, service, method, route = scoring.ENDPOINTS[name]
    failed = name in TARGETS and minute == 1
    row = dict(end_at=at(60*minute), requests=60, errors=60 if failed else 0, p95_ms=5,
               workspace=workspace, service=service, limits=dict(p95_ms=300, error_rate_pct=1))
    if failed:
        # Even identical trace IDs and times must never join the two workspaces.
        ns = int(START.timestamp() + 25) * 10**9
        row['spans'] = [asdict(Span(i*32, '1'*16, None, service, 'server', ns, ns+10**6,
                                    method, route, 503, None, True, 0)) for i in ('a', 'b')]
    if name == 'payment' and failed:
        row['warning_at'] = at(18)
    return row


def scenario():
    truth = dict(id='run', started=at(0), targets=TARGETS, action='payment-error')
    events = [dict(phase='effect', observed={n: at(5) for n in TARGETS}),
              dict(phase='cleared', observed={'payment': at(60), 'grades': at(61)})]
    minutes = [dict(end=at(i*60), endpoints={n: sample(n, i) for n in scoring.ENDPOINTS}) for i in range(1, 5)]
    return truth, events, minutes


def test_independent_roots_lead_and_two_full_recovery_minutes():
    truth, events, minutes = scenario()
    report = scoring.grade(scoring.replay(minutes), truth, events)
    assert report['verdict'] == 'PASS'
    payment, grades = (report['rows'][n] for n in TARGETS)
    assert (payment['root'], payment['lead_seconds'], payment['recovered_at']) == ('payment-service', 42, at(180))
    assert (grades['root'], grades['lead_seconds'], grades['recovered_at']) == ('grade-service', None, at(240))
    assert grades['first_breach_at'] == at(60)
    truth['action'] = 'deploy-gradual-image'
    assert scoring.grade(scoring.replay(minutes), truth, events)['verdict'] == 'HOLD'
    events[-1]['image_verified'] = True
    assert scoring.grade(scoring.replay(minutes), truth, events)['verdict'] == 'PASS'


def test_absent_trace_gaps_threshold_drift_and_false_positive():
    truth, events, minutes = scenario()
    minutes[0]['endpoints']['grades']['spans'] = []
    minutes[1]['endpoints']['courses'] = None
    minutes[1]['endpoints']['payment']['limits']['p95_ms'] = 100
    predictions = scoring.replay(minutes)
    result = scoring.grade(predictions, truth, events)
    assert result['verdict'] == 'HOLD'
    assert set(result['reasons']) == {'rca-abstained', 'missing-minute', 'thresholds-changed'}
    assert result['rows']['grades']['root'] is None
    predictions['grades'][0]['root'] = 'payment-service'
    assert scoring.grade(predictions, truth, events)['verdict'] == 'FAIL'
    predictions['grades'][0]['root'] = None
    predictions['courses'][0].update(root='course-service', breach=True)
    assert scoring.grade(predictions, truth, events)['verdict'] == 'FAIL'


def test_tick_restart_replay_and_version_gate(tmp_path, monkeypatch):
    truth, events, minutes = scenario()
    store = drills.Recorder(tmp_path)
    folder = store.begin('payment-error', TARGETS)
    drills.write(folder / 'truth.json', dict(truth, id=folder.name, expires=START.timestamp()+3600))
    for row in events:
        drills.event(folder, **row)

    async def capture(name, end):
        return minutes[end.minute-1]['endpoints'][name]

    monkeypatch.setattr(observer, 'capture', capture)
    for second in (89, 90, 95, 150, 210, 270, 330):
        asyncio.run(observer.tick(drills.Recorder(tmp_path), START+timedelta(seconds=second)))
    assert len((folder / 'samples.jsonl').read_text().splitlines()) == 4
    assert (folder / 'closed').exists()
    assert store.summary()['verdict'] == 'PASS'
    baseline = tmp_path / 'baseline.json'
    args = ['score', str(folder), '--output', str(baseline), '--version', 'v1']
    monkeypatch.setattr(sys, 'argv', args)
    scoring.main()
    control = json.loads(baseline.read_text())
    assert scoring.compare(control, scoring.score(folder)) == 'PASS'
    changed = deepcopy(control)
    changed['rows']['grades']['root'] = None
    assert scoring.compare(control, changed) == 'FAIL'
    with pytest.raises(ValueError, match='same frozen drill'):
        scoring.compare(control, dict(control, input_sha256='changed'))
    candidate = tmp_path / 'new.json'
    monkeypatch.setattr(sys, 'argv', args[:3]+[str(candidate), '--version', 'v2', '--control', str(baseline)])
    monkeypatch.setattr(scoring, 'rank', lambda *_: dict(qualified_root='payment-service'))
    with pytest.raises(SystemExit):
        scoring.main()
    assert json.loads(candidate.read_text())['comparison'] == 'FAIL'


def test_capture_read_only_bounded_sanitized_trace(monkeypatch):
    service = 'grade-service'
    end = START + timedelta(seconds=60)
    requested = []

    async def buckets(self, name, method, route):
        assert (name, method, route) == (service, 'GET', '/v1/grades')
        return [dict(end_at=at(60), requests=60, errors=60, p95_ms=5)]

    def attr(key, value):
        return dict(key=key, value=dict(stringValue=value))

    def handler(request):
        assert request.method == 'GET' and request.url.host == '127.0.0.1'
        requested.append(request.url.port)
        if request.url.port == 19091:
            query = request.url.params['query']
            metric = dict(service=service, method='GET', route='/v1/grades', p95_ms='300', error_rate_pct='1')
            rows = [] if 'risk_episode' in query else [dict(metric=metric, value=[START.timestamp(), '1'])]
            return httpx.Response(200, json=dict(status='success', data=dict(resultType='vector', result=rows)))
        assert request.url.port == 19687 and request.url.path == '/api/v3/traces'
        raw = [dict(traceId=s['trace'], spanId=s['id'], kind=2, startTimeUnixNano=str(s['start']),
                    endTimeUnixNano=str(s['end']), attributes=[attr('http.request.method', 'GET'),
                    attr('http.route', '/v1/grades'), attr('http.response.status_code', '503'),
                    attr('extra', 'PRIVATE_TEST_VALUE')]) for s in sample('grades')['spans']]
        frame = dict(resource=dict(attributes=[attr('service.name', service)]), scopeSpans=[dict(spans=raw)])
        parents = []
        for item in raw:
            item['parentSpanId'] = '2'*16
            parents.append(dict(item, spanId='2'*16, parentSpanId='3'*16, kind=3,
                                attributes=item['attributes'] + [attr('peer.service', service)]))
            parents.append(dict(item, spanId='3'*16, parentSpanId=None,
                                attributes=[attr('http.request.method', 'GET'),
                                            attr('http.route', '/v1/student/grades'),
                                            attr('http.response.status_code', '503')]))
        student = dict(resource=dict(attributes=[attr('service.name', 'student-api')]),
                       scopeSpans=[dict(spans=parents)])
        return httpx.Response(200, json=dict(result=dict(resourceSpans=[frame, student])))

    monkeypatch.setattr(observer.PrometheusAdminTelemetry, 'buckets', buckets)
    observed = asyncio.run(observer.capture('grades', end, transport=httpx.MockTransport(handler)))
    assert requested == [19091, 19091, 19687, 19687]
    assert 'PRIVATE_TEST_VALUE' not in json.dumps(observed)
    assert len(observed['spans']) == 6
    assert scoring.attribute('grades', observed) == service
