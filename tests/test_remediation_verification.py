"""Raw-codec software fixtures; no Kubernetes action or RCA acceptance claim."""
import asyncio
from copy import deepcopy
from datetime import timedelta

import pytest

from sentinelops.contracts import utc_time
from sentinelops.incidents.health import advance_health
from sentinelops.remediation.verification import verify_post_action_health
from sentinelops.telemetry.core import BUSINESS_ROUTES, timestamp
from sentinelops.telemetry.pipeline import process_captures
from sentinelops.telemetry.prometheus import SOURCE_PROFILE
from sentinelops.telemetry.store import ArtifactStore
from sentinelops.workers.health import HealthWorker
from sentinelops.workers.health_source import verify_health_batch
from test_health_source import POLICY, START, capture


class RawLedgerFixture:
    """Exercise the actual source verifier, not a boolean 'verified' test stub."""
    def __init__(self, root, errors, *, missing=(), no_traffic=(), late=()):
        self.store = ArtifactStore(root)
        self.policy = deepcopy(POLICY)
        worker = HealthWorker(None, self.store, self.policy, endpoint='http://localhost:9090',
                              environment='fixture', configuration_hash='a' * 64)
        self.stream_id = worker.stream_id
        self.rows, self.signals = [], []
        previous, captures, previous_ref = {}, [], None
        for index, error_count in enumerate(errors):
            end = START + timedelta(minutes=index)
            evaluated = end + timedelta(seconds=37)
            current = [capture(service, end, errors=error_count if service == 'payment-service' else 0)
                       for service in sorted(BUSINESS_ROUTES)]
            payment = next(raw for raw in current if raw['service'] == 'payment-service')
            if index in missing: payment['queries'].pop('buckets')
            if index in no_traffic:
                for key in ('requests', 'errors'):
                    for item in payment['queries'][key]['response']['data']['result']:
                        item['value'][1] = '0'
                for item in payment['queries']['buckets']['response']['data']['result']:
                    item['value'][1] = '0'
            refs = sorted(self.store.write('raw', raw) for raw in current)
            captures.extend(current)
            # Match the worker's five-bucket normalization history.
            norm = process_captures([raw for raw in captures
                if end - timedelta(minutes=4) <= utc_time(raw['bucket_end']) <= end],
                self.store, environment='fixture')
            observations = {o['service']: o for ref in norm['observation_refs']
                            if (o := self.store.read(ref))['bucket_end'] == timestamp(end)}
            states, signal_refs, records = {}, [], []
            for service in sorted(BUSINESS_ROUTES):
                signal = advance_health(previous.get(service), observations.get(service), service=service,
                    environment='fixture', source_profile=SOURCE_PROFILE, bucket_end=end,
                    evaluated_at=evaluated, policy=self.policy)
                states[service] = signal
                ref = self.store.write('signals', signal)
                signal_refs.append(ref)
                records.append({'stream_id':self.stream_id, 'bucket_end':end, 'service':service,
                                'signal_id':signal['signal_id'], 'signal_ref':ref, 'payload':signal})
            batch = {'worker_version':'continuous-health/v1', 'stream_id':self.stream_id,
                'identity':worker.identity, 'bucket_end':timestamp(end), 'evaluated_at':timestamp(evaluated),
                'previous_batch_ref':previous_ref, 'current_raw_refs':refs,
                'normalization_manifest_ref':norm['manifest_ref'], 'signal_refs':sorted(signal_refs),
                'source_status':'queried', 'model_outputs_available':False, 'actions_allowed':False}
            previous_ref = self.store.write('manifests', batch)
            self.rows.append({'stream_id':self.stream_id, 'bucket_end':end, 'manifest_ref':previous_ref,
                'evaluated_at':evaluated, 'recorded_at':evaluated + timedelta(seconds=1 if index not in late else 600)})
            self.signals.append(records)
            previous = states
        self.stream = {'stream_id':self.stream_id, 'identity':worker.identity, 'initial_bucket_end':START,
                      'last_bucket_end':self.rows[-1]['bucket_end'], 'last_batch_ref':previous_ref}

    async def next(self, checkpoint=None):
        index = 0 if checkpoint is None else next(i + 1 for i, row in enumerate(self.rows)
            if row['manifest_ref'] == checkpoint['last_batch_ref'])
        if index == len(self.rows): return None
        row = self.rows[index]
        verified = verify_health_batch(self.store, self.stream, row, self.signals[index],
            self.rows[max(0, index-4):index], checkpoint['service_states'] if checkpoint else None,
            policy=self.policy)
        return {**verified, 'accepted_row':row, 'source_stream':self.stream}


def check(source, *, effective=START, minutes=6, **kwargs):
    return asyncio.run(verify_post_action_health(source, effective_at=effective,
        as_of=START + timedelta(minutes=minutes), expected_environment='fixture', **kwargs))


def test_three_whole_post_action_buckets_required_and_restart_reproduces(tmp_path):
    source = RawLedgerFixture(tmp_path, [0] * 5)
    pending = check(source, minutes=3)
    assert pending['status'] == 'pending' and len(pending['support']) == 2
    actual = check(source)
    assert actual == check(source)
    assert actual['status'] == 'telemetry_verified'
    assert [item['bucket_end'] for item in actual['support']] == [timestamp(START + timedelta(minutes=i)) for i in (1,2,3)]
    assert actual['recovery_accepted'] is actual['action_dispatch_authorized'] is False
    assert actual['deployment_identity_verified'] is False


def test_partial_bucket_and_pre_action_health_streak_are_excluded(tmp_path):
    source = RawLedgerFixture(tmp_path, [0] * 6)
    result = check(source, effective=START + timedelta(minutes=1, seconds=20), minutes=5)
    assert result['status'] == 'pending'
    assert [item['bucket_end'] for item in result['support']] == [timestamp(START + timedelta(minutes=i)) for i in (3,4)]


@pytest.mark.parametrize('problem', ['unknown', 'traffic', 'breach'])
def test_missing_traffic_unknown_and_breaches_reset_own_post_action_streak(tmp_path, problem):
    errors = [0,0,0,12 if problem == 'breach' else 0,0,0]
    source = RawLedgerFixture(tmp_path, errors, missing=(3,) if problem == 'unknown' else (),
                              no_traffic=(3,) if problem == 'traffic' else ())
    result = check(source, minutes=10)
    assert result['status'] == 'inconclusive' and len(result['support']) == 2
    assert result['reason'] == 'post-action-telemetry-unknown-or-breaching'


def test_late_receipt_cannot_retroactively_complete_timed_out_verification(tmp_path):
    source = RawLedgerFixture(tmp_path, [0] * 5, late=(3,))
    result = check(source, minutes=20)
    assert result['status'] == 'inconclusive' and len(result['support']) == 2


def test_no_history_and_scan_budget_never_claim_recovery(tmp_path):
    source = RawLedgerFixture(tmp_path, [0] * 5)
    result = check(source, max_batches=2)
    assert result['status'] == 'inconclusive' and result['reason'] == 'verified-history-budget-exhausted'
    with pytest.raises(ValueError, match='budget'): check(source, max_batches=True)
    result = check(source, effective=START + timedelta(minutes=8), minutes=20)
    assert result['status'] == 'inconclusive' and result['support'] == []


def test_foreign_environment_and_corrupt_raw_fail_closed(tmp_path):
    source = RawLedgerFixture(tmp_path, [0] * 5)
    with pytest.raises(ValueError, match='environment'):
        asyncio.run(verify_post_action_health(source, effective_at=START,
            as_of=START + timedelta(minutes=6), expected_environment='production'))
    ref = source.store.read(source.rows[1]['manifest_ref'])['current_raw_refs'][0]
    (source.store.root / ref.removeprefix('artifact://')).write_text('{}')
    with pytest.raises(ValueError, match='checksum'): check(source)


def test_source_outage_propagates_and_retry_restarts_without_streak_increment(tmp_path, monkeypatch):
    source = RawLedgerFixture(tmp_path, [0] * 5)
    original = source.next
    async def fail(checkpoint=None):
        if checkpoint and checkpoint['last_bucket_end'] == timestamp(START + timedelta(minutes=2)):
            raise ConnectionError('fixture database unavailable after two clear buckets')
        return await original(checkpoint)
    monkeypatch.setattr(source, 'next', fail)
    with pytest.raises(ConnectionError): check(source)
    monkeypatch.setattr(source, 'next', original)
    assert check(source)['status'] == 'telemetry_verified'


def test_duplicate_or_skipped_source_bucket_cannot_increment_persistence(tmp_path, monkeypatch):
    source = RawLedgerFixture(tmp_path, [0] * 5)
    original = source.next
    async def duplicate(checkpoint=None):
        return await original(None)
    monkeypatch.setattr(source, 'next', duplicate)
    with pytest.raises(ValueError, match='skipped, duplicated or reordered'): check(source)


def test_invalid_effectiveness_and_decision_clocks_are_rejected(tmp_path):
    source = RawLedgerFixture(tmp_path, [0])
    with pytest.raises(ValueError): check(source, effective=START + timedelta(minutes=7))
    with pytest.raises(ValueError): check(source, effective=START.replace(tzinfo=None))


def test_current_recovery_rejects_an_early_healthy_prefix_followed_by_a_new_breach(tmp_path):
    source = RawLedgerFixture(tmp_path, [0,0,0,0,12,12])
    assert check(source, minutes=6)['status'] == 'telemetry_verified'  # Historical prefix only.
    current = check(source, minutes=6, require_current=True)
    assert current['status'] == 'pending' and current['support'] == []
    assert current['verification_version'] == 'post-action-current-slo/v1'


def test_current_recovery_requires_latest_due_bucket_not_a_stopped_source(tmp_path):
    source = RawLedgerFixture(tmp_path, [0] * 5)
    verdict = asyncio.run(verify_post_action_health(source,effective_at=START,
        as_of=START+timedelta(minutes=4,seconds=45),expected_environment='fixture',require_current=True))
    assert verdict['status'] == 'telemetry_verified'
    assert [item['bucket_end'] for item in verdict['support']] == [timestamp(START+timedelta(minutes=i)) for i in (2,3,4)]
    stopped = check(source, minutes=6, require_current=True)
    assert stopped['status'] == 'pending' and stopped['reason'] == 'awaiting-current-accepted-health-bucket'


def test_recovery_reuses_only_its_verified_pre_action_prefix(tmp_path):
    from sentinelops.remediation.executor import LedgerRecovery

    async def run():
        source = RawLedgerFixture(tmp_path, [0] * 9)
        target = object()
        recovery = LedgerRecovery(source, target, environment='fixture')
        effective = START + timedelta(minutes=3, seconds=8)
        latest = START + timedelta(minutes=8, seconds=40)
        next_batch = source.next
        cursors = []

        async def observed(checkpoint=None):
            cursors.append(checkpoint['last_bucket_end'] if checkpoint else None)
            return await next_batch(checkpoint)

        source.next = observed
        pending = await recovery.verify(effective_at=effective, now=effective + timedelta(minutes=2), target=target)
        assert pending['status'] == 'pending' and cursors[0] is None
        cursors.clear()
        verified = await recovery.verify(effective_at=effective, now=latest, target=target)
        assert cursors[0] == timestamp(START + timedelta(minutes=3))
        assert verified == await verify_post_action_health(source, effective_at=effective,
            as_of=latest, expected_environment='fixture', require_current=True)
        assert verified['status'] == 'telemetry_verified'

        batch = source.store.read(source.rows[-1]['manifest_ref'])
        raw = source.store.root / batch['current_raw_refs'][0].removeprefix('artifact://')
        raw.write_text('{}')
        with pytest.raises(ValueError, match='checksum'):
            await recovery.verify(effective_at=effective, now=latest, target=target)

    asyncio.run(run())


def test_slow_cold_replay_times_out_but_warm_prefix_recovers(tmp_path):
    from sentinelops.remediation.domain import Policy
    from sentinelops.remediation.executor import LedgerRecovery
    from sentinelops.telemetry.core import stable_id
    from test_remediation_executor import setup as executor_setup

    async def exercise(source, prewarm):
        dispatch_at = START + timedelta(minutes=21)
        effective_at = dispatch_at + timedelta(seconds=1)
        f = executor_setup()
        f.time[0] = effective_at + timedelta(minutes=6, seconds=31)
        original_next = source.next
        reads = []

        async def slow_next(checkpoint=None):
            cursor = checkpoint['last_bucket_end'] if checkpoint else None
            reads.append(cursor)
            # Model 1440-batch history cost on pre-action reads (~25s/batch here)
            # and realistic ~0.5s/batch cost on post-action reads.
            cost = 25 if cursor is None or utc_time(cursor) < START + timedelta(minutes=20) else 0.5
            f.time[0] += timedelta(seconds=cost)
            return await original_next(checkpoint)

        source.next = slow_next
        recovery = LedgerRecovery(source, f.executor.policy.target, environment='fixture')
        f.executor.recovery = recovery
        f.executor.authority.health_stream_id = source.stream_id
        f.executor.policy = Policy(f.executor.policy.target, enabled=True, verification_seconds=1200)
        if prewarm:
            while await recovery.warm(as_of=effective_at, max_batches=5):
                pass
            # Batch 21 is recorded at +21m38s, so warming at +21m01s stops at batch 20 (21 batches).
            assert recovery._warm_prefix.verified_batches == 21
            reads.clear()
            f.time[0] = effective_at + timedelta(minutes=6, seconds=31)

        before = (await f.kube.observe()).projection()
        f.kube.after = True
        state = await f.journal.propose(f.request, f.executor.policy, evidence={
            'before': before,
            'known_good': {'image': (await f.kube.observe()).image},
            'health_stream_id': source.stream_id,
            'health_policy_sha256': stable_id(source.policy),
            'health_environment': 'fixture',
        })
        state = await f.journal.arm(state['action_id'], state['revision'])
        state = await f.journal.transition(state['action_id'], state['revision'], 'verifying', {
            'dispatch_started_at': timestamp(dispatch_at), 'effective_at': timestamp(effective_at),
        })
        try:
            first = await f.executor.reconcile(state['action_id'])
            if not prewarm:
                # Cold replay crosses effective_at + 600s, so support[-1] stays capped while clock moves on.
                assert first['phase'] == 'verifying'
                assert f.time[0] < dispatch_at + timedelta(seconds=1200)
                second = await f.executor.reconcile(state['action_id'])
                assert second['phase'] == 'verifying'
                f.time[0] = dispatch_at + timedelta(seconds=1200)
                final = await f.executor.reconcile(state['action_id'])
                assert final['phase'] == 'escalated'
                assert final['facts']['reason'] == 'verification-timeout-target-quarantined'
            else:
                assert reads[0] == timestamp(START + timedelta(minutes=20))
                # Batch 27 is recorded at +27m38s; the next poll at +27m46s completes recovery.
                assert first['phase'] == 'verifying'
                f.time[0] = effective_at + timedelta(minutes=6, seconds=45)
                second = await f.executor.reconcile(state['action_id'])
                assert second['phase'] == 'recovered'
        finally:
            source.next = original_next

    # 22 pre-action batches (0..21) + 14 post-action batches (22..35).
    shared = RawLedgerFixture(tmp_path, [0] * 36)
    asyncio.run(exercise(shared, False))
    asyncio.run(exercise(shared, True))


def test_warm_prefix_matches_origin_and_enforces_cutoff_and_bindings(tmp_path):
    from sentinelops.remediation.executor import LedgerRecovery

    async def run():
        source = RawLedgerFixture(tmp_path, [0] * 9)
        target = object()
        recovery = LedgerRecovery(source, target, environment='fixture')
        next_batch = source.next
        cursors = []

        async def observed(checkpoint=None):
            cursors.append(checkpoint['last_bucket_end'] if checkpoint else None)
            return await next_batch(checkpoint)

        source.next = observed
        # Bounded reads: 2 batches per tick.
        assert await recovery.warm(as_of=START + timedelta(minutes=8), max_batches=2) == 2
        assert len(cursors) == 2 and cursors[0] is None
        cursors.clear()
        assert await recovery.warm(as_of=START + timedelta(minutes=8), max_batches=2) == 2
        assert len(cursors) == 2 and cursors[0] == timestamp(START + timedelta(minutes=1))

        # Prefix is at minute 3; effective_at at minute 3 + 8s may reuse it.
        effective = START + timedelta(minutes=3, seconds=8)
        latest = START + timedelta(minutes=8, seconds=40)
        cursors.clear()
        warmed = await recovery.verify(effective_at=effective, now=latest, target=target)
        assert cursors[0] == timestamp(START + timedelta(minutes=3))
        cold = await verify_post_action_health(source, effective_at=effective, as_of=latest,
                                               expected_environment='fixture', require_current=True)
        assert warmed == cold

        # Advance prefix past effective_at; a new action must NOT reuse it.
        assert await recovery.warm(as_of=START + timedelta(minutes=8), max_batches=2) == 2
        cursors.clear()
        older = START + timedelta(minutes=3, seconds=15)
        await recovery.verify(effective_at=older, now=latest, target=target)
        assert cursors[0] is None

        # Changed environment/stream/policy must NOT reuse prefix.
        other_env = LedgerRecovery(source, target, environment='other')
        other_env._warm_prefix = recovery._warm_prefix
        cursors.clear()
        with pytest.raises(ValueError, match='environment'):
            await other_env.verify(effective_at=START + timedelta(minutes=6, seconds=1), now=latest, target=target)
        assert cursors[0] is None

        changed_stream = LedgerRecovery(source, target, environment='fixture')
        changed_stream._warm_prefix = recovery._warm_prefix
        original_stream = source.stream_id
        source.stream_id = 'f' * 64
        cursors.clear()
        with pytest.raises(ValueError, match='environment, policy or raw lineage'):
            await changed_stream.verify(effective_at=START + timedelta(minutes=6, seconds=1), now=latest, target=target)
        assert cursors[0] is None
        source.stream_id = original_stream

        changed_policy = LedgerRecovery(source, target, environment='fixture')
        changed_policy._warm_prefix = recovery._warm_prefix
        original_policy = deepcopy(source.policy)
        source.policy['changed'] = True
        cursors.clear()
        with pytest.raises(ValueError, match='policy'):
            await changed_policy.verify(effective_at=START + timedelta(minutes=6, seconds=1), now=latest, target=target)
        assert cursors[0] is None
        source.policy = original_policy

    asyncio.run(run())


def test_warm_prefix_error_handling_keeps_on_transient_and_resets_on_lineage(tmp_path, caplog):
    import json
    import logging
    from sentinelops.remediation.executor import LedgerRecovery

    async def run():
        source = RawLedgerFixture(tmp_path, [0] * 6)
        recovery = LedgerRecovery(source, object(), environment='fixture')
        original = source.next
        cursors = []
        mode = [None]

        async def flaky(checkpoint=None):
            cursors.append(checkpoint['last_bucket_end'] if checkpoint else None)
            if mode[0] is not None and checkpoint and checkpoint['last_bucket_end'] == timestamp(START + timedelta(minutes=2)):
                raise mode[0]
            return await original(checkpoint)

        source.next = flaky
        with caplog.at_level(logging.INFO, logger='sentinelops-remediation'):
            assert await recovery.warm(max_batches=2) == 2
            assert recovery._warm_prefix is not None and recovery._warm_prefix.verified_batches == 2
            # Transient DB/network/timeout errors preserve the previous verified prefix.
            for err in (ConnectionError('db down'), OSError('disk blip'), TimeoutError('timed out')):
                mode[0] = err
                assert await recovery.warm(max_batches=4) == 0
                assert recovery._warm_prefix is not None and recovery._warm_prefix.verified_batches == 2
            # Resume succeeds from minute 1 (does not restart from origin) and logs ready once.
            mode[0] = None
            cursors.clear()
            assert await recovery.warm() == 4
            assert cursors[0] == timestamp(START + timedelta(minutes=1))
            assert await recovery.warm() == 0
            ready = [json.loads(r.message) for r in caplog.records
                     if 'recovery_prefix_ready' in r.message]
            assert len(ready) == 1
            assert ready[0]['verified_batches'] == 6
            assert ready[0]['last_bucket_end'] == timestamp(START + timedelta(minutes=5))
            # ValueError/lineage error resets prefix and ready flag; next catch-up logs again.
            mode[0] = ValueError('lineage mismatch')
            original_fail_at = START + timedelta(minutes=5)

            async def flaky_lineage(checkpoint=None):
                cursors.append(checkpoint['last_bucket_end'] if checkpoint else None)
                if mode[0] is not None and checkpoint and checkpoint['last_bucket_end'] == timestamp(original_fail_at):
                    raise mode[0]
                return await original(checkpoint)

            source.next = flaky_lineage
            assert await recovery.warm(max_batches=4) == 0
            assert recovery._warm_prefix is None and not recovery._ready_logged
            mode[0] = None
            cursors.clear()
            assert await recovery.warm(max_batches=2) == 2
            assert cursors[0] is None
            assert await recovery.warm() == 4
            ready = [json.loads(r.message) for r in caplog.records
                     if 'recovery_prefix_ready' in r.message]
            assert len(ready) == 2

    asyncio.run(run())


def test_warm_prefix_budget_counts_only_new_reads(tmp_path):
    from sentinelops.remediation.executor import LedgerRecovery

    async def run():
        source = RawLedgerFixture(tmp_path, [0] * 9)
        target = object()
        recovery = LedgerRecovery(source, target, environment='fixture')
        next_batch = source.next
        cursors = []

        async def observed(checkpoint=None):
            cursors.append(checkpoint['last_bucket_end'] if checkpoint else None)
            return await next_batch(checkpoint)

        source.next = observed
        assert await recovery.warm(max_batches=2) == 2
        assert await recovery.warm(max_batches=2) == 2
        assert recovery._warm_prefix.verified_batches == 4
        # Continuing warm when prefix.verified_batches > max_batches must NOT restart from 0.
        cursors.clear()
        assert await recovery.warm(max_batches=1) == 1
        assert cursors == [timestamp(START + timedelta(minutes=3))]
        assert recovery._warm_prefix.verified_batches == 5

        # verify_post_action_health counts only unread batches against max_batches (4 < 5).
        effective = START + timedelta(minutes=4, seconds=5)
        cutoff = START + timedelta(minutes=9)
        cold = await verify_post_action_health(source, effective_at=effective, as_of=cutoff,
                                               expected_environment='fixture', max_batches=4)
        assert cold['status'] == 'inconclusive' and cold['reason'] == 'verified-history-budget-exhausted'
        warmed = await verify_post_action_health(source, effective_at=effective, as_of=cutoff,
                                                 expected_environment='fixture', max_batches=4,
                                                 _prefix=recovery._warm_prefix)
        expected = await verify_post_action_health(source, effective_at=effective, as_of=cutoff,
                                                   expected_environment='fixture', max_batches=20)
        assert warmed == expected and warmed['status'] == 'telemetry_verified'

    asyncio.run(run())
