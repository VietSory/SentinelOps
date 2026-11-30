"""Evaluate frozen Lane B detectors on the shared sealed local capture."""

from datetime import timedelta
import json
from pathlib import Path

import sentinelops
from sentinelops.contracts import utc_time
from sentinelops.experiments.local_corpus import clean_source
from sentinelops.ml.alibaba_local_evaluation import metric_event_cases
from sentinelops.ml.model_benchmark_detector import FrozenDetectors
from sentinelops.ml.model_benchmark_detector_combo import COMBO_MODEL, append_combo_predictions
from sentinelops.ml.model_benchmark_detector_evaluation import CLOCKS, MODELS, score_detector_windows
from sentinelops.ml.model_benchmark_detector_fit import ALIBABA_SCOPE, FIT_PATH, VerifiedDetectorFit, _VERSION
from sentinelops.ml.model_benchmark_detector_stage import (
    _SEALED_INFERENCE_TIMING, _blocked, _evaluate_frozen, _verify_inference, _verify_report, _within, _write_report,
)
from sentinelops.ml.model_benchmark_forecast import project_latency_truth, run_score_schedule
from sentinelops.ml.model_benchmark_forecast_inputs import (
    index_recorded_captures, load_sealed_capture, source_health_policy,
)
from sentinelops.ml.model_benchmark_holdout import verify_candidate_freeze
from sentinelops.ml.model_benchmark_protocol import _ref
from sentinelops.telemetry.core import BUSINESS_ROUTES, stable_id
from sentinelops.telemetry.prometheus import mean_latency_ms
from sentinelops.telemetry.store import ArtifactStore


DATASET = 'sealed-local-latency-holdout'
_MTTD_SCOPE = 'matched-within-300s-conditional'
_MTTD_LIMITATION = (
    'The 300-second match window caps p90, which is calculated only over matched events. '
    'Misses are counted separately. This measures the offline detector only. '
    'The combined operational pipeline and its trigger sources were not measured.'
)


def _frozen_protocol(root, expected_sha256):
    protocol = json.loads((root / 'freeze/protocol.json').read_bytes())['protocol']
    if stable_id(protocol) != expected_sha256:
        raise ValueError('protocol changed after freeze verification')
    return protocol


def _load_fit(root, candidates_sha256):
    verified = verify_candidate_freeze(root, candidates_sha256)
    if 'b' not in verified['frozen_lanes']:
        raise ValueError('sealed detector scoring requires a frozen Lane B candidate')
    protocol = _frozen_protocol(root, verified['protocol_sha256'])
    candidates = json.loads(_ref(root, {'path': 'freeze/candidates.json', 'sha256': candidates_sha256}))
    lane = candidates['lanes']['b']
    # The freeze command runs verify_protocol_detector_fit before pinning this checkpoint.
    # Scoring loads the pinned model and points without replaying its calibration timeline.
    fit_sha256 = lane['fit_sha256']
    checkpoint = json.loads(_ref(root, {'path': FIT_PATH.as_posix(), 'sha256': fit_sha256}))
    identity = checkpoint['identity']
    source = identity['source']
    model = FrozenDetectors.from_dict(checkpoint['model'])
    points = lane['operating_points']
    rules = protocol['reporting']['lane_b']
    if (checkpoint['schema_version'] != _VERSION or checkpoint['status'] != 'ready'
            or checkpoint['activation_allowed'] is not False or source['scope'] != ALIBABA_SCOPE
            or source['provenance_sha256'] != protocol['data']['manifest']['sha256']
            or source['protocol_splits_sha256'] != protocol['data']['splits']['sha256']
            or model.digest != checkpoint['model_sha256'] or model.digest != lane['model_sha256']
            or identity['persistence'] != lane['persistence'] or checkpoint['calibration'] != points
            or set(points) != {*MODELS, COMBO_MODEL}
            or points[COMBO_MODEL]['selection_rule'] != rules['combo_selection_rule_id']
            or any(point['budget'] != rules['calibration_budget'] for point in points.values())):
        raise ValueError('detector checkpoint or operating points differ from the frozen candidate')
    fit = VerifiedDetectorFit(
        model=model, calibration=points, persistence=lane['persistence'], fit_sha256=fit_sha256,
        scope=source['scope'], status=checkpoint['status'], provenance_sha256=source['provenance_sha256'],
        protocol_splits_sha256=source['protocol_splits_sha256'], fit_code_sha256=source['fit_code_sha256'],
    )
    return protocol, verified['protocol_sha256'], fit


def _project_case(capture_store, case, *, protocol, policy, clock):
    run_path = Path(case['run_path'])
    if not run_path.resolve().is_relative_to(capture_store.root):
        raise ValueError('verified detector run escapes capture root')
    run = json.loads(run_path.read_bytes())
    source_result = capture_store.read(case['source_result_ref'])
    if source_result['status'] != 'completed' or source_result['run_sha256'] != stable_id(run):
        raise ValueError('detector run changed after sealed source verification')
    serving = ArtifactStore(run_path.parent / 'serving')
    source = serving.read(run['source_manifest_ref'])
    if sorted(source['raw_refs']) != sorted(case['raw_refs']):
        raise ValueError('detector raw inventory changed after sealed source verification')
    index = index_recorded_captures(serving, run)
    schedule = run_score_schedule(run, case, ((row['bucket_end'], row['cutoff']) for row in index))
    source_arrivals = {(raw['service'], minute['bucket_end']): raw['collected_at']
                       for minute in index for _, raw in minute['captures']}
    normalized = serving.read(source['normalization_manifest_ref'])
    observations = {}
    for ref in normalized['observation_refs']:
        observation = serving.read(ref)
        if observation['quality']['eligible_for_inference']:
            key = observation['service'], observation['bucket_end']
            if key in observations:
                raise ValueError('sealed source duplicates an eligible detector bucket')
            raw_ref, = observation['provenance']['source_refs']
            observations[key] = raw_ref, observation['available_at']

    oracle = capture_store.read(case['oracle_ref'])['oracle']
    windows, events = [], []
    for service in sorted(BUSINESS_ROUTES):
        _, latency_events = project_latency_truth(capture_store, case, service, schedule)
        identity = {'dataset': DATASET, 'group_id': case['group_id'],
                    'run_id': case['run_id'], 'service': service, 'oracle_ref': case['oracle_ref']}
        events.extend({**event, 'dataset': DATASET, 'kind': 'latency'} for event in latency_events)
        error_case, = metric_event_cases([{'oracle': oracle}], service, 'error_rate',
                                         policy['error_rate'], policy['entry_buckets'])
        error = error_case['oracle']['services'][service]
        onset = error['first_violation_at']
        if onset is not None:
            eligible = utc_time(schedule['start']) <= utc_time(onset) < utc_time(schedule['stop'])
            events.append({**identity, 'event_id': stable_id([identity, '5xx', onset]), 'kind': '5xx',
                           'onset_at': onset, 'confirmed_at': error['confirmed_at'], 'eligible': eligible,
                           'reason': None if eligible else 'onset-outside-score-schedule'})

        buckets = oracle['services'][service]['buckets']
        for minute in index:
            end, cutoff = minute['bucket_end'], minute['cutoff']
            if utc_time(end) >= utc_time(schedule['stop']):
                break
            eligible = end in schedule['cutoffs']
            raw_ref, observed = observations.get((service, end), (None, None))
            value = None if raw_ref is None else mean_latency_ms(serving.read(raw_ref))
            # Request-oracle buckets are keyed by opening minute. Detector anchors
            # are the close of that same minute.
            bucket = buckets.get(str(int((utc_time(end) - timedelta(minutes=1)).timestamp())))
            label = (int(bucket['p95_latency_ms'] > protocol['scoring']['latency_ms'])
                     if bucket and bucket['availability'] == 'VERIFIED' else None)
            windows.append({**identity, 'bucket_end': end, 'value': value, 'raw_ref': raw_ref,
                            'decision_at': (cutoff or end) if clock == 'arrival-aware' else end,
                            'available_at': source_arrivals.get((service, end)) if clock == 'arrival-aware' else observed,
                            'source_missing_reason': minute['missing_reason'] if clock == 'arrival-aware' else None,
                            'eligible': eligible, 'reason': None if eligible else 'capture-warmup',
                            'y': label, 'label_reason': None if label is not None else 'latency-oracle-unavailable',
                            'healthy': eligible and case['kind'] == 'healthy' and label == 0
                            and bucket['breach'] is False})
    return windows, events


def _gate_status(checks):
    if False in checks:
        return 'FAIL'
    return 'INCONCLUSIVE' if None in checks else 'PASS'


def _local_gates(result, clock, calibration_budget):
    for metrics in result['models'].values():
        recall, precision, rate, p90 = (metrics[name] for name in (
            'recall', 'precision', 'false_incidents_per_healthy_service_hour', 'mttd_p90_seconds'))
        metrics['q04_status'] = _gate_status([recall >= .85 if recall is not None else None,
                                            precision >= .80 if precision is not None else None,
                                            rate <= 1 if rate is not None else None])
        metrics.update(mttd_scope=_MTTD_SCOPE, limitation=_MTTD_LIMITATION, matched_events=metrics['tp'])
        metrics['q06_status'] = (_gate_status([p90 <= 300 if metrics['matched_events'] else None])
                                 if clock == 'arrival-aware' else 'NOT_RUN')
    baseline = result['models']['isolation_forest']
    mad = result['models']['median_mad']
    delta = baseline['f1'] - mad['f1'] if baseline['f1'] is not None and mad['f1'] is not None else None
    pair = 'median_mad_minus_isolation_forest'
    coverage = result['coverage']['pairs'][pair]
    interval = result['bootstrap']['intervals'][pair]['f1']
    reason = None
    if coverage['events'] == 0:
        reason = 'no-eligible-events'
    elif coverage['events_both_scored'] == 0:
        reason = 'no-common-event-coverage'
    elif coverage['healthy_both_scored'] == 0:
        reason = 'no-common-healthy-minute-coverage'
    elif delta is None:
        reason = 'undefined-event-f1'
    return {
        'Q-04': {'status': baseline['q04_status'], 'model': 'isolation_forest',
                 'minimum_recall': .85, 'minimum_precision': .80, 'maximum_false_incidents_per_service_hour': 1},
        'Q-05': {'status': 'INCONCLUSIVE' if reason else _gate_status([delta >= 0]), 'reason': reason,
                 'calibration_budget': calibration_budget, 'if_minus_mad_f1': delta, 'pair_coverage': coverage,
                 'if_minus_mad_f1_interval': {**interval,
                                              'lower': -interval['upper'] if interval['upper'] is not None else None,
                                              'upper': -interval['lower'] if interval['lower'] is not None else None}},
        'Q-06': {'status': baseline['q06_status'], 'model': 'isolation_forest', 'maximum_p90_seconds': 300,
                 'clock': clock, 'mttd_scope': _MTTD_SCOPE, 'limitation': _MTTD_LIMITATION,
                 'mttd_p90_seconds': baseline['mttd_p90_seconds'], 'matched_events': baseline['matched_events'],
                 'missed_events': baseline['miss'], 'eligible_events': baseline['eligible_events']},
    }


def run_sealed_detector_stage(command, root, *, freeze_root, capture_root, candidates_sha256,
                              capture_candidates_sha256, registration_sha256, seal_sha256, capture_project, clock):
    if command not in ('score', 'report', 'verify-report') or clock not in CLOCKS:
        raise ValueError('unsupported sealed Lane B stage or clock')
    root, freeze_root, capture_root = (Path(path).resolve() for path in (root, freeze_root, capture_root))
    output = _within(root, f'report/b/{DATASET}/{clock}')
    if any(output.is_relative_to(source) or source.is_relative_to(output) for source in (freeze_root, capture_root)):
        raise ValueError('sealed detector report directory must be separate from the input roots')
    scorer = Path(__file__).resolve().parents[3]
    if not Path(sentinelops.__file__).samefile(scorer / 'src/sentinelops/__init__.py'):
        raise ValueError('sealed detector scoring must import its checkout source')
    scorer_commit = clean_source(scorer)
    protocol, protocol_sha256, fit = _load_fit(freeze_root, candidates_sha256)
    capture_freeze = verify_candidate_freeze(capture_root, capture_candidates_sha256)
    capture_protocol = _frozen_protocol(capture_root, capture_freeze['protocol_sha256'])
    if protocol['scoring'] != capture_protocol['scoring']:
        raise ValueError('Lane B protocol and the capture freeze disagree on the shared scoring rules')
    if command != 'score' and not output.exists():
        return _blocked('sealed-detector-report-required')
    inputs = load_sealed_capture(capture_root, candidates_sha256=capture_candidates_sha256,
                                 registration_sha256=registration_sha256, seal_sha256=seal_sha256, read_only=True)
    identity = {'dataset': DATASET, 'clock': clock, 'scorer_commit': scorer_commit,
                'protocol_sha256': protocol_sha256, 'candidates_sha256': candidates_sha256,
                'fit_sha256': fit.fit_sha256, 'capture_protocol_sha256': capture_freeze['protocol_sha256'],
                'capture_candidates_sha256': capture_candidates_sha256, 'registration_sha256': registration_sha256,
                'seal_sha256': seal_sha256, 'capture_commit': inputs['capture_commit'],
                'matrix_sha256': inputs['matrix_sha256']}
    if command == 'report' or (command == 'score' and output.exists()):
        report = _verify_report(output, identity, scope='sealed')
    else:
        pinned_policy = source_health_policy(project=capture_project, capture_commit=inputs['capture_commit'],
                                             protocol=capture_protocol)
        store = ArtifactStore(capture_root)
        windows, events = [], []
        for case in inputs['cases']:
            case_windows, case_events = _project_case(store, case, protocol=protocol,
                                                      policy=pinned_policy['policy'], clock=clock)
            windows.extend(case_windows)
            events.extend(case_events)

        def evaluate(predictions):
            result = _evaluate_frozen(fit, windows, events, predictions, clock=clock, event_kind='latency')
            result.update(scope=DATASET, scenario_scope=['S1', 'S3'], release='KEEP',
                          activation_allowed=False, runtime_parity='NOT_RUN', uses_proxy_positive_labels=True,
                          health_policy_sha256=pinned_policy['sha256'],
                          inference_timing=_SEALED_INFERENCE_TIMING,
                          local_gates=_local_gates(result, clock, protocol['reporting']['lane_b']['calibration_budget']))
            return result

        predictions = score_detector_windows(fit.model, windows, clock=clock, measure_inference=command == 'score')
        if clean_source(scorer) != scorer_commit:
            raise ValueError('detector scorer source changed during replay')
        if command == 'verify-report':
            replayed = append_combo_predictions(predictions, fit.calibration[COMBO_MODEL])
            report = _verify_inference(output, identity, replayed, evaluate, scope='sealed')
        else:
            report = _write_report(output, identity, evaluate(predictions), scope='sealed')
    return {**report, 'scope': DATASET, 'clock': clock, 'release': 'KEEP', 'activation_allowed': False,
            'verified': command == 'verify-report'}
