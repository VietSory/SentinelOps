"""Replay immutable observations without the answer key, then compare against drill targets."""
from __future__ import annotations

import argparse
from datetime import timedelta
import hashlib
import json
from pathlib import Path

from sentinelops.admin.trace_rca import Span, rank
from sentinelops.contracts import utc_time
from sentinelops.telemetry.core import BUSINESS_ROUTES

ENDPOINTS = {
    'payment': ('ecommerce', 'payment-service', *BUSINESS_ROUTES['payment-service']),
    'inventory': ('ecommerce', 'inventory-service', *BUSINESS_ROUTES['inventory-service']),
    'grades': ('education', 'grade-service', 'GET', '/v1/grades'),
    'courses': ('education', 'course-service', 'GET', '/v1/courses'),
}


def attribute(name, sample):
    """Replay only sanitized spans for one endpoint and one workspace."""
    workspace, service, method, route = ENDPOINTS[name]
    if sample['workspace'] != workspace or sample['service'] != service:
        raise ValueError('Unexpected observation scope')
    traces = {}
    for item in sample.get('spans', []):
        span = Span(**item)
        traces.setdefault(span.trace, {})[span.id] = span
    if not traces:
        return None
    end = int(utc_time(sample['end_at']).timestamp()) * 10**9
    incident = dict(service=service, method=method, route=route, thresholds=sample['limits'])
    try:
        return rank(traces, incident, end - 60 * 10**9, end)['qualified_root']
    except ValueError:
        return None


def breach(sample):
    limits = sample['limits']
    return (sample['p95_ms'] > limits['p95_ms'] or
            sample['errors'] * 100 / sample['requests'] > limits['error_rate_pct'])


def replay(samples):
    # No action IDs, incident answers or inter-workspace timestamps enter the ranker.
    predictions = {n: [] for n in ENDPOINTS}
    for minute in samples:
        for name in ENDPOINTS:
            sample = minute['endpoints'].get(name)
            if not sample:
                predictions[name].append(dict(end=minute['end'], missing=True))
                continue
            if utc_time(sample['end_at']) != utc_time(minute['end']):
                raise ValueError('Mismatched bucket time')
            violated = breach(sample)
            predictions[name].append(dict(end=sample['end_at'], root=attribute(name, sample) if violated else None,
                                           breach=violated, warning=sample.get('warning_at'), limits=sample['limits']))
    return predictions


def grade(predictions, truth, events):
    confirmed = {}
    cleared = {}
    for row in events:
        if row['phase'] == 'effect':
            for name, at in row['observed'].items():
                confirmed.setdefault(name, at)
        if row['phase'] == 'cleared':
            for name, at in row['observed'].items():
                if (name == {'deploy-bad-image': 'payment', 'deploy-gradual-image': 'payment',
                             'deploy-grade-image': 'grades'}.get(truth['action'])
                        and not row.get('image_verified')):
                    continue
                if name in confirmed and utc_time(at) > utc_time(confirmed[name]):
                    cleared.setdefault(name, at)
    rows = {}
    for name, samples in predictions.items():
        workspace, service, *_ = ENDPOINTS[name]
        target = name in truth['targets']
        start = confirmed.get(name) if target else truth['started']
        clear = cleared.get(name)
        first = warning = root = recovered = previous = None
        healthy = 0
        breached = 0
        reasons = set()
        if not start:
            reasons.add('effect-unconfirmed')
        eligible = [s for s in samples if start and utc_time(s['end']) > utc_time(start)]
        if not eligible:
            reasons.add('no-samples')
        limits = None
        if eligible and utc_time(eligible[0]['end']) - utc_time(start) > timedelta(minutes=1):
            reasons.add('missing-minute')
        for s in eligible:
            end = utc_time(s['end'])
            if previous and end - previous != timedelta(minutes=1):
                healthy = 0
                reasons.add('missing-minute')
            previous = end
            if s.get('missing'):
                healthy = 0
                reasons.add('missing-minute')
                continue
            limits = limits or s['limits']
            if s['limits'] != limits:
                reasons.add('thresholds-changed')
            if s['warning'] and utc_time(start) <= utc_time(s['warning']) <= end + timedelta(seconds=30):
                warning = warning or s['warning']
            if s['breach']:
                breached += 1
                healthy = 0
                first = first or s['end']
                if not s['root']:
                    reasons.add('rca-abstained')
                if s['root'] and not root:
                    root = s['root']
                if s['root'] and (not target or s['root'] != service):
                    reasons.add('wrong-attribution')
            elif clear and end - timedelta(minutes=1) >= utc_time(clear):
                healthy += 1
                if healthy == 2:
                    recovered = s['end']
                    break
        if first and clear and utc_time(first) - timedelta(minutes=1) >= utc_time(clear):
            reasons.add('breach-after-clear')
        if target and not first:
            reasons.add('no-observed-breach')
        if target and not recovered:
            reasons.add('recovery-unverified')
        if not target and first:
            reasons.add('unexpected-breach')
        rows[name] = dict(workspace=workspace, expected=target, confirmed_at=confirmed.get(name),
                          cleared_at=clear, first_breach_at=first, warning_at=warning,
                          recovered_at=recovered if target else None,
                          lead_seconds=(utc_time(first) - utc_time(warning)).total_seconds() if first and warning else None,
                          root=root, reasons=sorted(reasons), minutes=len(eligible), breach_minutes=breached)
    reasons = {r for row in rows.values() for r in row['reasons']}
    if any(e['phase'] in ('unconfirmed', 'superseded', 'expired') for e in events):
        reasons.add('incomplete-drill')
    verdict = 'FAIL' if 'wrong-attribution' in reasons else 'HOLD' if reasons else 'PASS'
    targets = [row for row in rows.values() if row['expected']]
    return dict(id=truth['id'], verdict=verdict, rows=rows, reasons=sorted(reasons),
                targets=len(targets), top1_correct=sum(rows[n]['root'] == ENDPOINTS[n][1] for n in truth['targets']),
                abstained=sum('rca-abstained' in row['reasons'] for row in targets),
                false_positives=sum(not row['expected'] and bool(row['root']) for row in rows.values()))


def score(folder):
    raw = (folder / 'samples.jsonl').read_bytes() if (folder / 'samples.jsonl').exists() else b''
    samples = [json.loads(line) for line in raw.splitlines()]
    predicted = replay(samples)
    truth = (folder / 'truth.json').read_bytes()
    timeline = (folder / 'events.jsonl').read_bytes()
    result = grade(predicted, json.loads(truth), [json.loads(line) for line in timeline.splitlines()])
    result['through'] = samples[-1]['end'] if samples else None
    result['input_sha256'] = hashlib.sha256(raw + truth + timeline).hexdigest()
    return result


def compare(control, candidate):
    if (control['id'], control['input_sha256']) != (candidate['id'], candidate['input_sha256']):
        raise ValueError('Both reports must use the same frozen drill')
    if control['rows'].keys() != candidate['rows'].keys():
        raise ValueError('Both reports must cover the same endpoints')
    for name, old in control['rows'].items():
        new = candidate['rows'][name]
        if old['expected'] and old['root'] == ENDPOINTS[name][1] and new['root'] != old['root']:
            return 'FAIL'
    if candidate['verdict'] == 'FAIL':
        return 'FAIL'
    if 'HOLD' in (control['verdict'], candidate['verdict']):
        return 'HOLD'
    return 'PASS'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--control', type=Path)
    args = parser.parse_args()
    if not (args.directory / 'closed').exists():
        parser.error('Wait for the drill to close before comparing versions')
    report = dict(score(args.directory), version=args.version)
    if args.control:
        control = json.loads(args.control.read_text())
        report['comparison'] = compare(control, report)
        report['control_version'] = control['version']
        report['delta'] = {key: report[key] - control[key]
                           for key in ('top1_correct', 'abstained', 'false_positives')}
    with args.output.open('x') as stream:
        json.dump(report, stream, indent=2)
    print(report.get('comparison', report['verdict']))
    if report.get('comparison', report['verdict']) != 'PASS':
        raise SystemExit(1)


if __name__ == '__main__':
    main()
