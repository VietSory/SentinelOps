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
from sentinelops.ml.model_benchmark_detector_stage import _sha
from sentinelops.ml.model_benchmark_forecast import project_latency_truth, run_score_schedule
from sentinelops.ml.model_benchmark_forecast_inputs import index_recorded_captures
from sentinelops.telemetry.core import BUSINESS_ROUTES, stable_id, timestamp
from sentinelops.telemetry.pipeline import process_captures
from sentinelops.telemetry.prometheus import SOURCE_PROFILE_V2
from sentinelops.telemetry.store import ArtifactStore
from test_health_source import POLICY, capture
from test_local_labels import START, derive, fixture_oracle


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
            if service == 'payment-service':
                item['collected_at'] = _at(minute, 45)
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
    assert by_minute[1][_at(9)]['available_at'] is None
    assert by_minute[1][_at(8)]['decision_at'] == _at(8, 45)


def test_sealed_cli_reruns_frozen_inference_to_verify_report(tmp_path, sealed_case, monkeypatch, capsys):
    import pyarrow as arrow
    import pyarrow.parquet as parquet

    artifacts, _, _, case = sealed_case
    config = DetectorConfig(60, 3, normal_patterns=2, anomalous_patterns=2, max_fit_windows=24,
                            forest_trees=3, forest_sample_size=8, discovery_quantile=.8)
    reference = [DetectorRow('train-ref', 'ref', 'train', index * 60, float(index % 4), 0) for index in range(20)]
    discovery = [DetectorRow('train-disc', 'disc', 'train', index * 60, float(value), int(value > 5))
                 for index, value in enumerate([0, 1, 2, 3] * 5 + [10, 16, 20, 14, 12, 9])]
    model = fit_detectors(reference, config, discovery_rows=discovery)
    fit = SimpleNamespace(model=model, fit_sha256='f' * 64, persistence=2,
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
            'candidates_sha256': '1' * 64, 'registration_sha256': '2' * 64, 'seal_sha256': '3' * 64}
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
                         'mttd_p90_seconds', 'miss', 'q04_status', 'q06_status'):
                assert row[name] == ('' if metrics[name] is None else str(metrics[name]))
            if clock == 'replay':
                assert row['q06_status'] == 'NOT_RUN'

    table_path = report / 'predictions.parquet'
    table = parquet.read_table(table_path)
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
