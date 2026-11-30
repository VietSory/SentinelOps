"""Synthetic shared-capture coverage for the frozen detector report path."""

import csv
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from scripts.model_benchmark import main
from sentinelops.ml import model_benchmark_detector_sealed as sealed
from sentinelops.ml.model_benchmark_detector import DetectorConfig, DetectorRow, fit_detectors
from sentinelops.ml.model_benchmark_detector_combo import COMBO_MODEL
from sentinelops.ml.model_benchmark_detector_evaluation import MODELS
from sentinelops.ml import model_benchmark_detector_fit as detector_fit
from sentinelops.ml.model_benchmark_detector_stage import _sha
from sentinelops.ml.model_benchmark_forecast import project_latency_truth, run_score_schedule
from sentinelops.ml.model_benchmark_forecast_inputs import index_recorded_captures
from sentinelops.telemetry.core import BUSINESS_ROUTES, stable_id, timestamp
from sentinelops.telemetry.pipeline import process_captures
from sentinelops.telemetry.prometheus import SOURCE_PROFILE_V2
from sentinelops.telemetry.store import ArtifactStore
from test_health_source import POLICY, capture
from test_local_labels import START, derive, fixture_oracle
from test_model_benchmark_detector_evaluation import (
    _at as evaluation_at, _evaluate, _event, _prediction, _scores, _window,
)


def _at(minutes, seconds=0):
    return timestamp(START + timedelta(minutes=minutes, seconds=seconds))


@pytest.fixture
def sealed_case(tmp_path):
    artifacts = ArtifactStore(tmp_path / 'capture-input')
    run_path = artifacts.root / 'run.json'
    serving = ArtifactStore(run_path.parent / 'serving')
    raw = []
    for minute in range(1, 15):
        for service in BUSINESS_ROUTES:
            if minute == 9 and service == 'inventory-service':
                continue
            item = capture(service, START + timedelta(minutes=minute), errors=0, profile=SOURCE_PROFILE_V2)
            delay = {'checkout-service': 12, 'inventory-service': 20, 'payment-service': 45}[service]
            item['collected_at'] = _at(minute, delay)
            raw.append(item)
    manifest = process_captures(raw, serving)
    source = {**manifest, 'normalization_manifest_ref': manifest['manifest_ref']}
    run = {'run_id': 'run-fixture', 'session_id': 'bench-final-01', 'status': 'completed',
           'environment': 'local', 'declared_split': 'test', 'source_profile': SOURCE_PROFILE_V2,
           'started_at': _at(0), 'warmup_end_at': _at(5), 'ended_at': _at(14),
           'source_manifest_ref': serving.write('manifests', source)}
    run_path.write_text(json.dumps(run))
    result_ref = artifacts.write('manifests', {'status': 'completed', 'run_sha256': stable_id(run)})
    oracle = derive(fixture_oracle())
    payment = oracle['services']['payment-service']['buckets']
    for minute in (6, 7):
        payment[str(int(START.timestamp()) + minute * 60)]['p95_latency_ms'] = 800
    oracle_ref = artifacts.write('manifests', {'certificate_version': 'local-http-oracle/v1',
                                               'source_result_ref': result_ref, 'oracle': oracle})
    case = {'group_id': run['session_id'], 'run_id': run['run_id'], 'kind': 'healthy',
            'run_path': str(run_path), 'raw_refs': manifest['raw_refs'],
            'oracle_ref': oracle_ref, 'source_result_ref': result_ref}
    return artifacts, serving, run, case


def test_detector_uses_shared_schedule_and_latency_oracle(sealed_case):
    artifacts, serving, run, case = sealed_case
    protocol = {'scoring': {'latency_ms': 750}}
    replay, replay_events = sealed._project_case(artifacts, case, protocol=protocol, policy=POLICY, clock='replay')
    arrival, arrival_events = sealed._project_case(artifacts, case, protocol=protocol, policy=POLICY,
                                                   clock='arrival-aware')
    index = index_recorded_captures(serving, run)
    schedule = run_score_schedule(run, case, ((row['bucket_end'], row['cutoff']) for row in index))
    _, forecast_events = project_latency_truth(artifacts, case, 'payment-service', schedule)
    assert replay_events == arrival_events
    event, = replay_events
    assert event['kind'] == 'latency' and event['event_id'] == forecast_events[0]['event_id']
    assert event['onset_at'] == _at(6) and event['confirmed_at'] == _at(8)
    by_minute = [{row['bucket_end']: row for row in rows if row['service'] == 'payment-service'}
                 for rows in (replay, arrival)]
    assert not by_minute[0][_at(4)]['eligible'] and _at(13) not in by_minute[0]
    assert by_minute[0][_at(7)]['value'] == 60 and by_minute[0][_at(7)]['y'] == 1
    assert by_minute[0][_at(9)]['available_at'] == _at(9, 45)
    assert by_minute[1][_at(9)]['available_at'] == _at(9, 45)
    assert by_minute[1][_at(9)]['source_missing_reason'] == 'incomplete-source-bucket'
    assert by_minute[1][_at(8)]['decision_at'] == _at(8, 45)


@pytest.fixture
def frozen_model():
    config = DetectorConfig(60, 3, normal_patterns=2, anomalous_patterns=2, max_fit_windows=24,
                            forest_trees=3, forest_sample_size=8, discovery_quantile=.8)
    reference = [DetectorRow('train-ref', 'ref', 'train', index * 60, float(index % 4), 0) for index in range(20)]
    discovery = [DetectorRow('train-disc', 'disc', 'train', index * 60, float(value), int(value > 5))
                 for index, value in enumerate([0, 1, 2, 3] * 5 + [10, 16, 20, 14, 12, 9])]
    return fit_detectors(reference, config, discovery_rows=discovery)


def test_sealed_loads_pinned_fit_without_rebuilding_operating_points(tmp_path, frozen_model, monkeypatch):
    manifest_pin, split_pin, rule = 'a' * 64, 'b' * 64, 'c' * 64
    protocol = {'data': {'manifest': {'sha256': manifest_pin}, 'splits': {'sha256': split_pin}},
                'reporting': {'lane_b': {'calibration_budget': .01, 'combo_selection_rule_id': rule}}}
    points = {name: {'threshold': .25, 'budget': .01} for name in MODELS}
    points[COMBO_MODEL] = {'threshold': 1., 'budget': .01, 'selection_rule': rule,
                          'thresholds': {'median_mad': .5, 'adsketch': None}, 'status': 'ready'}
    checkpoint = {'identity': {'source': {'scope': detector_fit.ALIBABA_SCOPE, 'provenance_sha256': manifest_pin,
                                          'protocol_splits_sha256': split_pin, 'fit_code_sha256': {}},
                               'persistence': 2},
                  'schema_version': detector_fit._VERSION, 'status': 'ready', 'activation_allowed': False,
                  'model': frozen_model.to_dict(), 'model_sha256': frozen_model.digest, 'calibration': points}
    fit_path = tmp_path / detector_fit.FIT_PATH
    fit_path.parent.mkdir(parents=True)
    fit_path.write_text(json.dumps(checkpoint))
    fit_pin = _sha(fit_path)
    candidates_path = tmp_path / 'freeze/candidates.json'
    candidates_path.parent.mkdir()
    lane = {'fit_sha256': fit_pin, 'model_sha256': frozen_model.digest, 'persistence': 2,
            'operating_points': points}
    candidates_path.write_text(json.dumps({'lanes': {'b': lane}}))
    (candidates_path.parent / 'protocol.json').write_text(json.dumps({'protocol': protocol}))
    monkeypatch.setattr(sealed, 'verify_candidate_freeze',
                        lambda *_: {'frozen_lanes': ['b'], 'protocol_sha256': stable_id(protocol)})

    def unexpected_calibration(*args, **kwargs):
        pytest.fail('sealed loading must not recalibrate')

    monkeypatch.setattr(detector_fit, '_operating_points', unexpected_calibration)
    _, _, fit = sealed._load_fit(tmp_path, _sha(candidates_path))
    assert (fit.fit_sha256, fit.calibration, fit.model.digest) == (fit_pin, points, frozen_model.digest)
    lane['operating_points'] = {**points, 'median_mad': {'threshold': .75, 'budget': .01}}
    candidates_path.write_text(json.dumps({'lanes': {'b': lane}}))
    with pytest.raises(ValueError, match='operating points differ'):
        sealed._load_fit(tmp_path, _sha(candidates_path))
    fit_path.write_text('{}')
    with pytest.raises(ValueError, match='changed reference'):
        sealed._load_fit(tmp_path, _sha(candidates_path))


@pytest.mark.parametrize(('events', 'event_scores', 'healthy_scores', 'expected', 'reason', 'delta'), [
    (False, (0, 0), (1, 1), 'INCONCLUSIVE', 'no-eligible-events', 0),
    (True, (1, None), (0, 0), 'INCONCLUSIVE', 'no-common-event-coverage', 1),
    (True, (1, 0), (0, None), 'INCONCLUSIVE', 'no-common-healthy-minute-coverage', 1),
    (True, (1, 1), (0, 0), 'PASS', None, 0),
    (True, (0, 1), (0, 0), 'FAIL', None, -1),
])
def test_q05_requires_paired_support_but_uses_point_estimate(events, event_scores, healthy_scores,
                                                          expected, reason, delta):
    event_window = _window(60)
    healthy = [_window(0, run=f'healthy-{i}', group=f'healthy-{i}', label=0, healthy=True) for i in range(4)]
    models = ('isolation_forest', 'median_mad')
    predictions = [_prediction(window, model, score)
                   for window, scores in ((event_window, event_scores), (healthy[0], healthy_scores))
                   for model, score in zip(models, scores) if score is not None]
    result = _evaluate([event_window, *healthy], [_event(event_window, 60)] if events else [], predictions)
    gate = sealed._local_gates(result, 'replay', .01)['Q-05']
    assert (gate['status'], gate['reason'], gate['if_minus_mad_f1']) == (expected, reason, delta)
    coverage = gate['pair_coverage']
    assert coverage['events'] == int(events)
    assert coverage['events_both_scored'] == int(events and None not in event_scores)
    assert coverage['healthy_minutes'] == 4
    assert coverage['healthy_both_scored'] == int(None not in healthy_scores)
    interval = gate['if_minus_mad_f1_interval']
    assert interval['valid_replicates'] + interval['undefined_replicates'] == 1000
    assert interval['denominators'] == {model: result['models'][model]['denominators']['f1'] for model in models}
    assert interval['lower'] == interval['upper'] == delta


@pytest.mark.parametrize('first_score', [0, 1])
def test_q06_reports_conditional_p90_and_keeps_late_events_as_misses(first_score):
    first = _window(60, run='first', decision_at=evaluation_at(90))
    late = _window(300, run='late', decision_at=evaluation_at(301))
    windows = [first, late]
    result = _evaluate(windows, [_event(first, 0), _event(late, 0)], _scores(windows, [first_score, 1]),
                       clock='arrival-aware')
    gate = sealed._local_gates(result, 'arrival-aware', .01)['Q-06']
    assert gate['status'] == ('PASS' if first_score else 'INCONCLUSIVE')
    assert gate['mttd_p90_seconds'] == (90 if first_score else None)
    assert gate['mttd_scope'] == 'matched-within-300s-conditional'
    assert (gate['matched_events'], gate['missed_events'], gate['eligible_events']) == (first_score, 2 - first_score, 2)
    assert 'trigger sources were not measured' in gate['limitation']


def test_sealed_cli_reruns_frozen_inference_to_verify_report(tmp_path, sealed_case, frozen_model, monkeypatch, capsys):
    import pyarrow as arrow
    import pyarrow.parquet as parquet

    artifacts, _, _, case = sealed_case
    fit = SimpleNamespace(model=frozen_model, fit_sha256='f' * 64, persistence=2,
                          calibration={name: {'threshold': .5} for name in MODELS})
    fit.calibration[COMBO_MODEL] = {'status': 'ready', 'threshold': 1.0, 'selection_rule': 'e' * 64,
                                    'thresholds': {'median_mad': .5, 'adsketch': None}}
    protocol = {'scoring': {'latency_ms': 750}, 'reporting': {'lane_b': {'calibration_budget': .01}}}
    monkeypatch.setattr(sealed, 'clean_source', lambda _: 'a' * 40)
    monkeypatch.setattr(sealed, '_load_fit', lambda root, pin: (protocol, 'b' * 64, fit))
    monkeypatch.setattr(sealed, 'verify_candidate_freeze', lambda root, pin: {'protocol_sha256': 'c' * 64})
    monkeypatch.setattr(sealed, '_frozen_protocol', lambda root, pin: protocol)
    monkeypatch.setattr(sealed, 'source_health_policy', lambda **kw: {'policy': POLICY, 'sha256': 'd' * 64})

    def verify_capture(root, **pins):
        assert root == artifacts.root and pins == {
            'candidates_sha256': '1' * 64, 'registration_sha256': '2' * 64, 'seal_sha256': '3' * 64,
            'read_only': True}
        return {'capture_commit': 'e' * 40, 'matrix_sha256': '4' * 64, 'cases': [case]}

    monkeypatch.setattr(sealed, 'load_sealed_capture', verify_capture)
    output = tmp_path / 'output'
    freeze_root = tmp_path / 'fit'
    frozen_protocol = freeze_root / 'freeze/protocol.json'
    frozen_protocol.parent.mkdir(parents=True)
    frozen_protocol.write_text(json.dumps({'protocol': protocol}))
    stale_protocol = freeze_root / 'protocol.json'
    stale_protocol.write_text('{}')
    common = ['--root', str(output), '--protocol', str(frozen_protocol)]
    flags = ['--lane', 'b', '--capture-root', str(artifacts.root), '--lane-b-freeze-root', str(freeze_root),
             '--candidates-sha256', '5' * 64, '--capture-candidates-sha256', '1' * 64,
             '--registration-sha256', '2' * 64, '--seal-sha256', '3' * 64]

    assert main([*common, 'score', *flags]) == 1
    assert 'all four pins and a clock' in capsys.readouterr().out
    assert main([*common[:3], str(stale_protocol), 'score', *flags, '--clock', 'replay']) == 1
    assert '--protocol must match' in capsys.readouterr().out
    for clock in ('replay', 'arrival-aware'):
        for command in ('score', 'report', 'verify-report'):
            assert main([*common, command, *flags, '--clock', clock]) == 0
            assert json.loads(capsys.readouterr().out)['verified'] is (command == 'verify-report')
        report = output / 'report/b' / sealed.DATASET / clock
        summary = json.loads((report / 'summary.json').read_bytes())
        manifest = json.loads((report / 'manifest.json').read_bytes())
        assert summary['inference_timing'] == manifest['inference_timing'] == {
            'source': 'original-score-run', 'verified_by_verify_report': False,
        }
        assert set(summary['models']) == {*MODELS, COMBO_MODEL}
        baseline = summary['models']['isolation_forest']
        assert summary['local_gates']['Q-04']['model'] == 'isolation_forest'
        assert summary['local_gates']['Q-04']['status'] == baseline['q04_status']
        assert summary['local_gates']['Q-06']['status'] == (
            'NOT_RUN' if clock == 'replay' else baseline['q06_status'])
        assert summary['release'] == 'KEEP' and summary['activation_allowed'] is False
        assert summary['novel_pattern'] == {'status': 'NA', 'reason': 'insufficient-support'}
        with (report / 'detector.csv').open(encoding='utf-8', newline='') as table:
            rows = list(csv.DictReader(table))
        assert len(rows) == 4
        assert {row['model_id'] for row in rows} == set(summary['models'])
        for row in rows:
            metrics = summary['models'][row['model_id']]
            for name in ('recall', 'precision', 'false_incidents_per_healthy_service_hour',
                         'mttd_p90_seconds', 'mttd_scope', 'limitation', 'matched_events', 'miss',
                         'eligible_events', 'q04_status', 'q06_status'):
                assert row[name] == ('' if metrics[name] is None else str(metrics[name]))
            if clock == 'replay':
                assert row['q06_status'] == 'NOT_RUN'

    table_path = report / 'predictions.parquet'
    table = parquet.read_table(table_path)
    predictions = table.to_pylist()
    arrivals = {'checkout-service': 12, 'inventory-service': 20, 'payment-service': 45}
    scored = [row for row in predictions if row['bucket_end'] == _at(8)]
    assert len(scored) == 12
    assert all(row['available_at'] == _at(8, arrivals[row['service']])
               and row['decision_at'] == _at(8, 45) and row['score'] is not None for row in scored)
    blocked = [row for row in predictions if row['bucket_end'] == _at(9)]
    assert len(blocked) == 12
    assert all(row['score'] is None and row['reason'] == 'incomplete-source-bucket' for row in blocked)
    assert {row['service']: row['available_at'] for row in blocked} == {
        'checkout-service': _at(9, 12), 'inventory-service': None, 'payment-service': _at(9, 45)}
    assert all(row['score'] is None for row in predictions if row['bucket_end'] == _at(12))
    scores = table['score'].to_pylist()
    index = next(index for index, score in enumerate(scores) if score is not None)
    scores[index] += 1
    parquet.write_table(table.set_column(table.schema.get_field_index('score'), 'score',
                                         arrow.array(scores, type=arrow.float64())), table_path)
    manifest_path = report / 'manifest.json'
    manifest = json.loads(manifest_path.read_bytes())
    manifest['files'][table_path.name] = _sha(table_path)
    manifest_path.write_text(json.dumps(manifest))
    assert main([*common, 'verify-report', *flags, '--clock', 'arrival-aware']) == 1
    assert 'predictions differ from the pinned model' in capsys.readouterr().out
