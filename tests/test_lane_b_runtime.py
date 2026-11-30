import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

from scripts import run_risk_worker
from sentinelops.ml import model_benchmark_detector_fit as fitting
from sentinelops.ml.lane_b_runtime import LANE_B_DETECTORS, LaneBDetector
from sentinelops.ml.model_benchmark_detector import DetectorConfig
from sentinelops.ml.model_benchmark_detector_combo import COMBO_MODEL, append_combo_predictions
from sentinelops.ml.model_benchmark_detector_evaluation import _episodes, score_detector_windows
from sentinelops.ml.registry import ModelRegistry, ModelUnavailable
from sentinelops.public_data.alibaba import SOURCE
from sentinelops.telemetry.core import BUSINESS_ROUTES, timestamp
from sentinelops.telemetry.prometheus import SOURCE_PROFILE_V2
from sentinelops.telemetry.store import ArtifactStore
from sentinelops.workers.health import HealthWorker
from sentinelops.workers.risk import RiskScorer
from test_health_source import POLICY, START, capture
from test_model_benchmark_detector_fit import _series, _service_names


@pytest.fixture(scope='module')
def fit_pin(tmp_path_factory):
    root = tmp_path_factory.mktemp('lane-b-model-store')
    reference, = _service_names({0, 1, 2}, 1)
    discovery, = _service_names({3, 4, 5}, 1)
    calibration = _service_names({6, 7}, 102)
    minutes = _series(reference, [10 + (index % 7) / 10 for index in range(45)])
    minutes += _series(discovery, [10.0] * 22 + [95.0, 125.0, 105.0, 130.0, 90.0] + [10.0] * 12)
    for service in calibration[:-1]:
        minutes += _series(service, [10.0] * 10)
    minutes += _series(calibration[-1], [10.0] * 5 + [95.0] * 5)
    source = {'scope': fitting.ALIBABA_SCOPE, 'source': SOURCE, 'provenance_sha256': 'a' * 64,
              'archive_count': 1, 'archives_sha256': 'b' * 64}
    # Exercise the production verifier with the checkpoint shape used for Alibaba.
    # All training and calibration minutes here are generated in this fixture.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(fitting, '_verified_aggregates', lambda *args: (source, iter(minutes)))
        result = fitting.fit_detector_benchmark(root, aggregate_dir=root, provenance=root,
                                               provenance_sha256='a' * 64, config=DetectorConfig(60, 5))
    return root, result['fit_sha256']


@pytest.mark.parametrize('model_id', LANE_B_DETECTORS)
def test_load_respects_fit_pin(fit_pin, model_id):
    root, digest = fit_pin
    detector = LaneBDetector.load(root, model_id=model_id, fit_sha256=digest)
    assert detector.fit.fit_sha256 == digest
    assert detector.operating_point == detector.fit.calibration[model_id]
    assert detector.fit.persistence == 2
    with pytest.raises(ModelUnavailable, match='model_unavailable: detector fit byte SHA256 mismatch'):
        LaneBDetector.load(root, model_id=model_id, fit_sha256='0' * 64)


@pytest.mark.parametrize('case', ['missing', 'digest-only', 'model-only', 'wrong-digest'])
def test_risk_worker_invalid_selection_exits_before_loading_baseline(tmp_path, fit_pin, monkeypatch, case):
    root, digest = fit_pin
    monkeypatch.setattr(run_risk_worker.SourcePolicy, 'from_args',
                        lambda args: SimpleNamespace(database_options=lambda *args, **kwargs: {}))

    def unexpected_baseline(*args):
        pytest.fail('invalid Lane B selection must fail before baseline loading')

    monkeypatch.setattr(ModelRegistry, 'load', unexpected_baseline)
    args = SimpleNamespace(health_stream='a' * 64, source_store=tmp_path / 'health',
                           scratch_store=tmp_path / 'scratch', model_store=tmp_path if case == 'missing' else root,
                           lane_b_detector=None if case == 'digest-only' else 'adsketch',
                           lane_b_fit_sha256=None if case == 'model-only' else '0' * 64 if case == 'wrong-digest' else digest)
    with pytest.raises(SystemExit, match='risk worker failed: model_unavailable'):
        asyncio.run(run_risk_worker.run(args))


def _health_history(store, values):
    worker = HealthWorker(None, store, POLICY, endpoint='http://127.0.0.1:9090', environment='fixture',
                          configuration_hash='a' * 64, source_profile=SOURCE_PROFILE_V2)
    normalization = store.write('manifests', {'feature_refs': []})
    refs, windows, previous = [], [], None
    for index, value in enumerate(values):
        end = START + timedelta(minutes=index)
        now = end + timedelta(seconds=40)
        raw_refs = []
        for service in BUSINESS_ROUTES:
            if value is not None:
                raw = capture(service, end, profile=SOURCE_PROFILE_V2)
                raw['queries']['duration_sum']['response']['data']['result'][0]['value'][1] = str(value * 120)
                raw_refs.append(store.write('raw', raw))
            windows.append({'dataset': 'synthetic-worker', 'group_id': worker.stream_id, 'run_id': worker.stream_id,
                            'service': service, 'bucket_end': timestamp(end), 'value': value,
                            'available_at': timestamp(now) if value is not None else None,
                            'eligible': True, 'y': None, 'healthy': False})
        previous = store.write('manifests', {'stream_id': worker.stream_id, 'identity': worker.identity,
                                            'bucket_end': timestamp(end), 'evaluated_at': timestamp(now),
                                            'previous_batch_ref': previous, 'current_raw_refs': raw_refs,
                                            'normalization_manifest_ref': normalization})
        refs.append((previous, end, now))
    return refs, windows


@pytest.mark.parametrize('model_id', LANE_B_DETECTORS)
def test_risk_worker_score_and_persistence_match_replay(tmp_path, fit_pin, model_id):
    root, digest = fit_pin
    detector = LaneBDetector.load(root, model_id=model_id, fit_sha256=digest)
    health, scratch = ArtifactStore(tmp_path / 'health'), ArtifactStore(tmp_path / 'scratch')
    values = [0.0] * 12 + [60.0 + index % 5 for index in range(56)] + [600.0] * 5 + [None] + [60.0] * 12
    timeline, windows = _health_history(health, values)
    fit = fitting.verify_detector_fit(root, expected_fit_sha256=digest)
    base = score_detector_windows(fit.model, windows, clock='replay')
    replay = [row for row in append_combo_predictions(base, fit.calibration[COMBO_MODEL]) if row['model_id'] == model_id]
    threshold = fit.calibration[model_id]['threshold']
    protocol = {'step_seconds': 60, 'entry_windows': fit.persistence, 'exit_windows': fit.persistence}
    alerts = _episodes(replay, threshold, protocol)
    assert alerts and any(row['score'] is None for row in replay)
    expected = {(row['service'], row['bucket_end']): row for row in replay}
    registry = ModelRegistry()
    baseline = RiskScorer(health, scratch, registry)
    last_ref, _, last_now = timeline[-1]
    assert all('detector_ref' not in item and item['anomaly_score'] is None
               for item in baseline.score(last_ref, now=last_now).values())
    scorer = RiskScorer(health, scratch, registry, lane_b_detector=detector)
    for batch_ref, end, now in timeline:
        results = scorer.score(batch_ref, now=now)
        retry = scorer.score(batch_ref, now=now + timedelta(seconds=1))
        assert retry == results
        for service, result in results.items():
            actual = scratch.read(result['detector_ref'])
            assert actual['fit_sha256'] == digest and actual['source_batch_ref'] == batch_ref
            assert actual['decision_at'] == timestamp(now) and actual['threshold'] == threshold
            got, row = actual['detections'][service], expected[service, timestamp(end)]
            if model_id == COMBO_MODEL:
                assert actual['component_thresholds'] == fit.calibration[COMBO_MODEL]['thresholds']
            if row['score'] is None:
                assert got['score'] is None and got['is_anomalous'] is None and got['flag'] is None
            else:
                assert got['score'] == pytest.approx(row['score'], rel=0, abs=1e-6)
                assert got['flag'] == (row['score'] >= threshold)
                assert got['is_anomalous'] == (row['state'] == 'incident')
            assert result['anomaly_score'] == got['score']
            assert got['component_availability'] == row['component_availability']
            assert (got['pattern_kind'], got['pattern_id']) == (row['pattern_kind'], row['pattern_id'])
            assert got['emitted'] == (row['emitted_at'] is not None)
