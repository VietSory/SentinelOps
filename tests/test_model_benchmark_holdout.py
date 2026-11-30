from copy import deepcopy
from datetime import timedelta
import hashlib
import json

import pytest

from scripts.draft_benchmark_holdout import draft_matrix
from sentinelops.experiments import verification
from sentinelops.ml.model_benchmark_holdout import (
    verify_capture_inventory, verify_capture_source, verify_frozen_capture_sources,
)
from sentinelops.telemetry.core import BUSINESS_ROUTES, stable_id, timestamp
from sentinelops.telemetry.pipeline import process_captures
from sentinelops.telemetry.store import ArtifactStore
from test_health_source import capture
from test_local_labels import START, derive, fixture_oracle


def test_inventory_preserves_matrix_order_and_rejects_cross_group_run_reuse():
    draft = draft_matrix()
    matrix, pin = draft['matrix'], draft['matrix_sha256']
    candidates = 'a' * 64
    receipts = {}
    ordinal = 0
    for group in matrix['groups']:
        slots = []
        for slot in group['slots']:
            ordinal += 1
            slots.append(dict(slot_id=slot['slot_id'], run_id=f'run-{ordinal:032x}', status='completed',
                              source_manifest_sha256='b' * 64, oracle_certificate_sha256='c' * 64,
                              raw_refs=[f'artifact://raw/{ordinal:064x}.json']))
        receipts[group['group_id']] = dict(schema_version='benchmark-holdout-group/v1', role='sealed-final',
            group_id=group['group_id'], matrix_sha256=pin, candidates_sha256=candidates,
            source_profile=matrix['source_profile'], clock='arrival-aware', slots=slots[::-1])

    def verify(items):
        return verify_capture_inventory(matrix, items, matrix_sha256=pin, candidates_sha256=candidates)

    inventory = verify(dict(reversed(list(receipts.items()))))
    assert list(inventory) == [group['group_id'] for group in matrix['groups']]
    assert [item['slot_id'] for item in inventory['bench-final-01']] == [
        slot['slot_id'] for slot in matrix['groups'][0]['slots']]

    groups = deepcopy(receipts)
    groups['bench-final-02']['slots'][0]['run_id'] = groups['bench-final-01']['slots'][0]['run_id']
    with pytest.raises(ValueError, match='reuses a group or run'):
        verify(groups)
    groups = deepcopy(receipts)
    groups['bench-final-02']['group_id'] = 'ald-02'
    with pytest.raises(ValueError, match='source, frozen identity'):
        verify(groups)
    groups = deepcopy(receipts)
    groups['bench-final-02']['slots'].pop()
    with pytest.raises(ValueError, match='registered slots'):
        verify(groups)
    groups = deepcopy(receipts)
    groups['bench-final-02']['slots'][0]['status'] = 'interrupted'
    with pytest.raises(ValueError, match='incomplete holdout'):
        verify(groups)
    groups = deepcopy(receipts)
    groups['bench-final-02']['candidates_sha256'] = 'b' * 64
    with pytest.raises(ValueError, match='source, frozen identity'):
        verify(groups)


@pytest.fixture
def capture_source(tmp_path, monkeypatch):
    group = draft_matrix()['matrix']['groups'][0]
    slot = group['slots'][0]
    run_id = 'run-' + '1' * 32
    run_dir = tmp_path / run_id
    serving = ArtifactStore(run_dir / 'serving')
    truth = ArtifactStore(run_dir / 'truth')
    certificates = ArtifactStore(tmp_path / 'certificates')
    opened, completed, outcomes = fixture_oracle()
    logs_ref = serving.write('raw', {'kind': 'serving-logs', 'records': completed})
    full_ref = truth.write('raw', {'kind': 'full-experiment-logs', 'records': opened})
    outcomes_ref = truth.write('raw', {'outcomes': outcomes})
    profile = 'prometheus-increase-60s-5s/v2'
    normalization = process_captures([capture('checkout-service', START, profile=profile)], serving)
    raw_ref, = normalization['raw_refs']
    trace_id = completed[0]['trace_id']
    trace_ref = serving.write('raw', {'kind': 'trace', 'trace_id': trace_id, 'body': 'fixture'})
    manifest_ref = serving.write('manifests', {
        **normalization, 'normalization_manifest_ref': normalization['manifest_ref'],
        'evidence_refs': {'logs': logs_ref, 'infrastructure': [], 'traces': [trace_ref]},
    })
    servers = {row['service']: {'spanID': row['span_id']} for row in completed if row['trace_id'] == trace_id}
    spans = [{'processID': service, 'tags': [{'key': key, 'value': value} for key, value in (
        ('span.kind', 'server'), ('http.request.method', method), ('http.route', route))]}
        for service, (method, route) in BUSINESS_ROUTES.items()]
    decoded = {'data': [{'spans': spans, 'processes': {
        service: {'serviceName': service} for service in BUSINESS_ROUTES}}]}
    monkeypatch.setattr(verification, 'decode_v3_trace', lambda *_: decoded)
    monkeypatch.setattr(verification, 'validate_trace', lambda *args, **kwargs: servers)
    run = dict(run_id=run_id, session_id=group['group_id'], status='completed',
               declared_split='test', dirty_worktree=False, environment='local',
               source_profile=profile, source_commit='a' * 40,
               scenario_id=slot['recipe']['scenario'],
               parameters={**slot['recipe'], 'full_logs_ref': full_ref},
               source_manifest_ref=manifest_ref, logs_ref=logs_ref, infrastructure_refs=[],
               request_outcomes_ref=outcomes_ref, started_at=timestamp(START),
               ended_at=timestamp(START + timedelta(minutes=14)))
    run_dir.mkdir(parents=True, exist_ok=True)
    run_path = run_dir / 'run.json'
    run_path.write_text(json.dumps(run))
    result_ref = certificates.write('manifests', {'status': 'completed', 'run_sha256': stable_id(run)})
    certificate = dict(certificate_version='local-http-oracle/v1', source_result_ref=result_ref,
                       source_logs_ref=logs_ref, source_full_logs_ref=full_ref,
                       source_client_ledger_ref=outcomes_ref, oracle=derive((opened, completed, outcomes)))
    oracle_ref = certificates.write('manifests', certificate)
    receipt = dict(slot_id=slot['slot_id'], run_id=run_id, source_manifest_sha256=manifest_ref[21:-5],
                   oracle_certificate_sha256=oracle_ref[21:-5], raw_refs=[raw_ref])
    kwargs = dict(group_id=group['group_id'], source_profile=profile,
                  source_commit='a' * 40, certificate_store=certificates)
    return run_path, receipt, slot, kwargs, serving, normalization


def test_read_only_holdout_replays_missing_feature_without_writing(capture_source):
    run_path, receipt, slot, kwargs, serving, normalization = capture_source
    feature_path = serving.root / normalization['feature_refs'][0].removeprefix('artifact://')
    feature_bytes = feature_path.read_bytes()
    feature_path.unlink()
    before = {path: path.read_bytes() for path in serving.root.rglob('*') if path.is_file()}

    verified = verify_capture_source(run_path, receipt, slot, read_only=True, **kwargs)
    assert verified['regenerated_derived_objects'] == {'features': 1}
    assert {path: path.read_bytes() for path in serving.root.rglob('*') if path.is_file()} == before

    run = json.loads(run_path.read_bytes())
    manifest = serving.read(run['source_manifest_ref'])
    features = verification.verify_source_replay(serving, manifest, run, read_only=True)
    assert features[0] == json.loads(feature_bytes)
    assert not feature_path.exists()

    restored = verify_capture_source(run_path, receipt, slot, read_only=False, **kwargs)
    assert restored == {key: value for key, value in verified.items() if key != 'regenerated_derived_objects'}
    assert feature_path.read_bytes() == feature_bytes
    intact = verify_capture_source(run_path, receipt, slot, read_only=True, **kwargs)
    assert intact['regenerated_derived_objects'] == {}


def test_read_only_holdout_rejects_corrupt_feature(capture_source):
    run_path, receipt, slot, kwargs, serving, normalization = capture_source
    feature_path = serving.root / normalization['feature_refs'][0].removeprefix('artifact://')
    feature_path.write_bytes(b'{}')

    with pytest.raises(ValueError, match='artifact checksum mismatch'):
        verify_capture_source(run_path, receipt, slot, read_only=True, **kwargs)
    assert feature_path.read_bytes() == b'{}'


@pytest.mark.parametrize('missing', ['manifest_ref', 'raw_refs'])
def test_read_only_replay_requires_original_normalization_manifest_and_raw(capture_source, missing):
    run_path, _, _, _, serving, normalization = capture_source
    run = json.loads(run_path.read_bytes())
    manifest = serving.read(run['source_manifest_ref'])
    ref = normalization['manifest_ref'] if missing == 'manifest_ref' else normalization['raw_refs'][0]
    path = serving.root / ref.removeprefix('artifact://')
    path.unlink()

    with pytest.raises(ValueError, match='source lineage is incomplete or malformed'):
        verification.verify_source_replay(serving, manifest, run, read_only=True)
    assert not path.exists()


def test_read_only_replay_rejects_non_reproducible_normalization_manifest(capture_source):
    run_path, _, _, _, serving, normalization = capture_source
    run = json.loads(run_path.read_bytes())
    manifest = serving.read(run['source_manifest_ref'])
    altered = serving.read(normalization['manifest_ref'])
    altered['feature_refs'] = altered['feature_refs'][1:]
    altered_ref = serving.write('manifests', altered)

    with pytest.raises(ValueError, match='raw replay does not reproduce'):
        verification.verify_source_replay(serving, {**manifest, **altered, 'normalization_manifest_ref': altered_ref},
                                          run, read_only=True)


def test_holdout_source_rebuilds_request_oracle_and_detects_tampering(capture_source):
    run_path, receipt, slot, kwargs, serving, normalization = capture_source
    certificates = kwargs['certificate_store']
    oracle_ref = f"artifact://manifests/{receipt['oracle_certificate_sha256']}.json"
    certificate = certificates.read(oracle_ref)
    raw_ref, = normalization['raw_refs']
    assert verify_capture_source(run_path, receipt, slot, **kwargs)['oracle_ref'] == oracle_ref
    with pytest.raises(ValueError, match='predates its registered design'):
        verify_capture_source(run_path, receipt, slot, registered_at=timestamp(START + timedelta(seconds=1)), **kwargs)
    altered = deepcopy(certificate)
    altered['oracle']['ended_at'] = timestamp(START + timedelta(minutes=13))
    forged_ref = certificates.write('manifests', altered)
    with pytest.raises(ValueError, match='does not reproduce'):
        verify_capture_source(run_path, {**receipt, 'oracle_certificate_sha256': forged_ref[21:-5]}, slot, **kwargs)
    with pytest.raises(ValueError, match='registered slot'):
        verify_capture_source(run_path, {**receipt, 'slot_id': 'foreign'}, slot, **kwargs)
    wrong_raw = serving.write('raw', {'source_profile': 'prometheus-increase-60s-5s/v1'})
    with pytest.raises(ValueError, match='raw references differ'):
        verify_capture_source(run_path, {**receipt, 'raw_refs': [wrong_raw]}, slot, **kwargs)
    original_raw = serving.root / raw_ref.removeprefix('artifact://')
    original_raw.write_text('{}')
    with pytest.raises(ValueError, match='checksum'):
        verify_capture_source(run_path, receipt, slot, **kwargs)


def test_source_verification_waits_for_both_freezes_and_all_metadata(tmp_path, monkeypatch):
    import sentinelops.ml.model_benchmark_holdout as holdout
    import sentinelops.ml.model_benchmark_capture_context as capture_context

    draft = draft_matrix()
    matrix = draft['matrix']
    candidate = dict(schema_version='benchmark-candidates-freeze/development-v1',
                     protocol_sha256='a' * 64, holdout_opened=False, activation_allowed=False,
                     lanes={'a': {'status': 'ready'}, 'b': {'status': 'ready'}})
    candidate_bytes = json.dumps(candidate).encode()
    pin = hashlib.sha256(candidate_bytes).hexdigest()
    receipts, run_paths = {}, {}
    for group in matrix['groups']:
        rows = []
        for index, slot in enumerate(group['slots']):
            identifier = group['ordinal'] * 100 + index
            rows.append(dict(slot_id=slot['slot_id'], run_id=f'run-{identifier:032x}', status='completed',
                source_manifest_sha256='b' * 64, oracle_certificate_sha256='c' * 64,
                raw_refs=[f'artifact://raw/{identifier:064x}.json']))
            run_paths[slot['slot_id']] = tmp_path / f'run-{identifier:032x}' / 'run.json'
        receipts[group['group_id']] = dict(schema_version='benchmark-holdout-group/v1', role='sealed-final',
            group_id=group['group_id'], matrix_sha256=draft['matrix_sha256'], candidates_sha256=pin,
            source_profile=matrix['source_profile'], clock='arrival-aware', slots=rows)
    touched = []
    contexts = []
    monkeypatch.setattr(holdout, 'verify_protocol', lambda root: {'status': 'ready', 'protocol_sha256': 'a' * 64})
    monkeypatch.setattr(holdout, 'verify_capture_source', lambda *args, **kwargs: touched.append(args[1]['run_id']))
    monkeypatch.setattr(capture_context, 'verify_slot_context', lambda *args, **kwargs: contexts.append(args[3]))
    kwargs = dict(matrix_sha256=draft['matrix_sha256'], candidates_sha256=pin,
                  capture_commit='f' * 40, registration_sha256='d' * 64, certificate_store=None)
    with pytest.raises(ValueError, match='candidate freeze required'):
        verify_frozen_capture_sources(tmp_path, matrix, receipts, run_paths, **kwargs)
    assert not touched
    path = tmp_path / 'freeze/candidates.json'
    path.parent.mkdir()
    path.write_bytes(candidate_bytes)
    protocol_path = path.parent / 'protocol.json'
    protocol_path.write_bytes(b'protocol fixture')
    def pilot_case(number):
        return {'run_id': f'run-{number:032x}', 'control_steps': 3, 'ended_at': timestamp(START - timedelta(minutes=1)),
                'source_result_ref': f'artifact://manifests/{number:064x}.json',
                'oracle_ref': f'artifact://manifests/{number + 10:064x}.json',
                'services': {service: {'verified_minutes': 20, 'unknown_minutes': 0, 'latency_episodes': 0}
                             for service in BUSINESS_ROUTES}}
    pilot = {'schema_version': 'benchmark-low-ramp-pilot/development-v1', 'status': 'ready',
             'maximum_delay_ms': 400, 'checker_source_commit': 'f' * 40, 'holdout_opened': False,
             'activation_allowed': False, 'cases': {'payment-gradual': pilot_case(1), 'inventory-gradual': pilot_case(2)}}
    pilot_path = tmp_path / 'pilot.json'
    pilot_path.write_text(json.dumps(pilot))
    registration = {'schema_version': 'benchmark-holdout-registration/v1', 'protocol_sha256': 'a' * 64,
                    'protocol_file_sha256': hashlib.sha256(protocol_path.read_bytes()).hexdigest(),
                    'candidates_sha256': pin, 'matrix_sha256': draft['matrix_sha256'],
                    'capture_commit': 'f' * 40, 'registered_at': timestamp(START),
                    'pilot_receipt': {'path': 'pilot.json', 'sha256': hashlib.sha256(pilot_path.read_bytes()).hexdigest()}}
    registration_path = tmp_path / 'capture/registration.json'
    registration_path.parent.mkdir()
    registration_path.write_text(json.dumps(registration))
    kwargs['registration_sha256'] = hashlib.sha256(registration_path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match='changed reference'):
        verify_frozen_capture_sources(tmp_path, matrix, receipts, run_paths,
                                      **{**kwargs, 'registration_sha256': '0' * 64})
    assert not touched
    pilot['cases']['payment-gradual']['services']['payment-service']['unknown_minutes'] = 1
    pilot_path.write_text(json.dumps(pilot))
    registration['pilot_receipt']['sha256'] = hashlib.sha256(pilot_path.read_bytes()).hexdigest()
    registration_path.write_text(json.dumps(registration))
    kwargs['registration_sha256'] = hashlib.sha256(registration_path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match='no-breach coverage'):
        verify_frozen_capture_sources(tmp_path, matrix, receipts, run_paths, **kwargs)
    assert not touched
    pilot['cases']['payment-gradual']['services']['payment-service']['unknown_minutes'] = 0
    pilot['cases']['inventory-gradual']['source_result_ref'] = pilot['cases']['payment-gradual']['source_result_ref']
    pilot_path.write_text(json.dumps(pilot))
    registration['pilot_receipt']['sha256'] = hashlib.sha256(pilot_path.read_bytes()).hexdigest()
    registration_path.write_text(json.dumps(registration))
    kwargs['registration_sha256'] = hashlib.sha256(registration_path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match='incomplete low-ramp pilot'):
        verify_frozen_capture_sources(tmp_path, matrix, receipts, run_paths, **kwargs)
    assert not touched
    pilot['cases']['inventory-gradual'] = pilot_case(2)
    pilot['cases']['inventory-gradual']['ended_at'] = timestamp(START + timedelta(seconds=1))
    pilot_path.write_text(json.dumps(pilot))
    registration['pilot_receipt']['sha256'] = hashlib.sha256(pilot_path.read_bytes()).hexdigest()
    registration_path.write_text(json.dumps(registration))
    kwargs['registration_sha256'] = hashlib.sha256(registration_path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match='pilot completed after'):
        verify_frozen_capture_sources(tmp_path, matrix, receipts, run_paths, **kwargs)
    assert not touched
    pilot['cases']['inventory-gradual'] = pilot_case(2)
    pilot_path.write_text(json.dumps(pilot))
    registration['pilot_receipt']['sha256'] = hashlib.sha256(pilot_path.read_bytes()).hexdigest()
    registration_path.write_text(json.dumps(registration))
    kwargs['registration_sha256'] = hashlib.sha256(registration_path.read_bytes()).hexdigest()
    bad = deepcopy(receipts)
    bad['bench-final-05']['slots'][0]['status'] = 'interrupted'
    with pytest.raises(ValueError, match='incomplete holdout'):
        verify_frozen_capture_sources(tmp_path, matrix, bad, run_paths, **kwargs)
    assert not touched
    verify_frozen_capture_sources(tmp_path, matrix, receipts, run_paths, **kwargs)
    assert len(touched) == 35 and len(set(touched)) == 35 and contexts == touched
