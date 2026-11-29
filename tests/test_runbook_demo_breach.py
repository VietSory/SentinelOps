"""Round clocks come from accepted SLO openings, not optional model timestamps."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import check_demo_round, run_runbook_demo as demo
from sentinelops.incidents.health import advance_health
from sentinelops.telemetry.core import BucketMetrics, normalize_bucket, stable_id, timestamp
from sentinelops.telemetry.prometheus import SOURCE_PROFILE_V2
from sentinelops.telemetry.store import ArtifactStore
from sentinelops.workers.model_signals import project_model_signals


POLICY = json.loads(Path('configs/slo_health_policy.json').read_text())
SERVICE = 'payment-service'
DEPLOY = '2026-11-29T10:20:00Z'
WARNING = '2026-11-29T10:25:00Z'
ONSET = '2026-11-29T10:28:00Z'
CREATED = datetime(2026, 11, 29, 10, 32, tzinfo=timezone.utc)


class Acquire:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, *args):
        pass


def scene(tmp_path):
    store = ArtifactStore(tmp_path / 'health')
    previous = None
    for minute in (29, 30):
        end = datetime(2026, 11, 29, 10, minute, tzinfo=timezone.utc)
        observation = normalize_bucket(BucketMetrics(SERVICE, end, 120, 0,
            ((0., 0.), (1000., 120.), (math.inf, 120.)), 1., end + timedelta(seconds=30),
            ('fixture://accepted-http-bucket',), SOURCE_PROFILE_V2), environment='dev')
        store.write('observations', observation)
        previous = advance_health(previous, observation, service=SERVICE, environment='dev',
            source_profile=SOURCE_PROFILE_V2, bucket_end=end,
            evaluated_at=end + timedelta(seconds=30), policy=POLICY)
        reference = store.write('signals', previous)
    assert previous['event'] == 'incident_opened' and previous['episode_start_at'] == ONSET
    identity = {'worker_version': 'continuous-health/v1', 'source_profile': SOURCE_PROFILE_V2,
        'environment': 'dev', 'policy_sha256': stable_id(POLICY),
        'prometheus_configuration_hash': 'a' * 64, 'endpoint_hash': 'b' * 64,
        'artifact_root_hash': stable_id({'root': str(store.root)}),
        'source_watermark_seconds': 30, 'query_timeout_seconds': 1.}
    stream_id = stable_id(identity)
    stream = {'stream_id': stream_id, 'identity': json.dumps(identity),
              'initial_bucket_end': end - timedelta(minutes=1)}
    context = {'source_refs': [reference], 'trigger_sources': [{
        'source': 'slo', 'signal_id': previous['signal_id'], 'source_ref': reference,
        'emitted_at': timestamp(CREATED)}]}
    signals = project_model_signals({'group_id': 'group',
        'rca': {'correlation': {'groups': [{'group_id': 'group', 'affected_services': [SERVICE]}]}},
        'model_signals': [('fixture://model-signal', {'service': SERVICE, 'status': 'AVAILABLE',
            'inference': {'detection': {'anomaly_score': .99}, 'risk': {'risk_score': .97}}})]})
    assert 'first_anomaly_at' not in signals[0]
    payload = {'service_signals': signals, 'root_cause_ranking': [{'service': SERVICE, 'score': .9}],
        'evidence': [{'type': 'timeline', 'service': SERVICE, 'observed_at': ONSET,
                      'source_ref': reference, 'fact': 'Verified SLO onset ' + ONSET}]}
    record = {'stream_id': stream_id, 'service': SERVICE, 'bucket_end': end,
        'signal_id': previous['signal_id'], 'signal_ref': reference, 'payload': json.dumps(previous)}

    class Connection:
        def __init__(self):
            self.records = [record]

        async def fetchrow(self, query, *args):
            if 'health_streams' in query:
                assert args == (stream_id,)
                return stream
            assert 'incident_versions' in query
            return {'created_at': CREATED, 'payload': json.dumps(payload), 'context': json.dumps(context)}

        async def fetch(self, query, *args):
            assert 'health_signals' in query and args == (stream_id, SERVICE, [reference])
            return self.records

        def transaction(self, **options):
            assert options.get('readonly') is True
            return Acquire(self)

    connection = Connection()
    pool = SimpleNamespace(acquire=lambda: Acquire(connection))
    source = SimpleNamespace(pool=pool, store=store, stream_id=stream_id, policy=POLICY)
    return store, source, payload, context, record


def test_production_model_projection_without_optional_onset_still_records_the_slo_breach(tmp_path, monkeypatch):
    store, source, payload, context, record = scene(tmp_path)
    args = SimpleNamespace(store=tmp_path / 'remediation', regression_image='registry.invalid/app@sha256:' + 'b' * 64,
        prometheus='http://127.0.0.1:9090', scenario='gradual-regression', image_params='{}', environment='dev')
    backend = demo.Backend(args, source.pool, None, None, source=source)
    monkeypatch.setattr(backend, '_prometheus', lambda *a: [
        {'values': [[0, str(datetime(2026, 11, 29, 10, 25, tzinfo=timezone.utc).timestamp())]]}])
    monkeypatch.setattr(demo, 'round_notifications', lambda *a, **kw: dict.fromkeys(
        ('early_warning', 'proposal_pending', 'outcome'), 1))
    proposal = {'proposal_id': 'c' * 64, 'proposal_version': 'runbook-proposal/v2',
        'incident_id': 'INC-fixture', 'incident_revision': 2, 'created_at': timestamp(CREATED)}
    facts = asyncio.run(backend.round_facts(proposal, DEPLOY, {'verdict_observed_at': timestamp(CREATED)}))
    assert facts['clocks']['first_breach_at'] == ONSET
    receipt = demo.round_receipt(invocation='one-real-shape', round_number=1, scenario='gradual-regression',
        clocks={'deploy_started_at': DEPLOY, **facts['clocks']}, episodes=facts['episodes'],
        rca_top1=facts['rca_top1'], proposal=proposal,
        action={'phase': 'recovered', 'telemetry_verified': True}, dispatch_count=1,
        notifications=facts['notifications'], image_params={})
    assert receipt['lead_seconds'] == 180 and receipt['deploy_to_breach_seconds'] == 480
    assert check_demo_round.problems(receipt) == []
    payload['service_signals'][0]['first_anomaly_at'] = DEPLOY
    assert asyncio.run(backend.round_facts(proposal, DEPLOY, {}))['clocks']['first_breach_at'] == ONSET


@pytest.mark.parametrize('change', ['stream', 'service', 'payload', 'trigger'])
def test_opening_cannot_be_substituted_from_another_source_or_episode(tmp_path, change):
    store, source, payload, context, record = scene(tmp_path)
    if change == 'stream':
        record['stream_id'] = 'b' * 64
    elif change == 'service':
        record['service'] = 'checkout-service'
    elif change == 'payload':
        value = json.loads(record['payload'])
        value['episode_start_at'] = DEPLOY
        record['payload'] = json.dumps(value)
    else:
        context['trigger_sources'][0]['signal_id'] = 'd' * 64
    with pytest.raises(ValueError, match='selected health ledger binding'):
        asyncio.run(demo.verified_breach_onset(source, context, SERVICE, environment='dev'))


def test_unaccepted_or_corrupt_artifact_cannot_establish_a_breach(tmp_path):
    store, source, payload, context, record = scene(tmp_path)
    connection = source.pool.acquire().connection
    connection.records = []
    with pytest.raises(ValueError, match='one accepted SLO onset'):
        asyncio.run(demo.verified_breach_onset(source, context, SERVICE, environment='dev'))
    connection.records = [record]
    artifact = store.root / record['signal_ref'].removeprefix('artifact://')
    artifact.write_bytes(artifact.read_bytes() + b' ')
    with pytest.raises(ValueError, match='artifact checksum mismatch'):
        asyncio.run(demo.verified_breach_onset(source, context, SERVICE, environment='dev'))
