"""run_notifier: history is seeded without email; later events are sent once; outages skip warnings."""
from types import SimpleNamespace

import httpx
import pytest

from scripts import run_notifier
from sentinelops.notifications import Dispatcher, RecordingNotifier
from sentinelops.notifications.events import proposal_notifications, warning_notifications
from sentinelops.remediation import approvals
from sentinelops.remediation.proposal_api import ProposalStore
from sentinelops.telemetry.store import ArtifactStore


def proposal(identifier):
    return {'proposal_version': approvals.PROPOSAL_VERSION_V2, 'approval_policy': approvals.APPROVAL_POLICY,
            'proposal_id': identifier * 64, 'incident_id': 'INC-' + identifier, 'incident_revision': 1,
            'runbook_id': 'payment-bad-deploy-rollback', 'executor_runbook': 'payment-rollback-known-good/v1',
            'created_at': '2026-12-01T10:00:00Z',
            'current_image': 'registry.invalid/app@sha256:' + '1' * 64,
            'rollback_image': 'registry.invalid/app@sha256:' + '2' * 64}


def prometheus(active):
    def handler(request):
        query = request.url.params['query']
        rows = [{'metric': {'service': s}, 'value': [0, '1' if started else '0']} for s, started in active.items()]
        if query == 'sentinelops_risk_episode_started_unixtime':
            rows = [{'metric': {'service': s}, 'value': [0, str(started)]} for s, started in active.items() if started]
        return httpx.Response(200, json={'status': 'success', 'data': {'resultType': 'vector', 'result': rows}})
    return httpx.Client(base_url='http://prom.invalid', transport=httpx.MockTransport(handler))


def test_first_cycle_seeds_history_then_sends_only_new_events(tmp_path):
    store = ArtifactStore(tmp_path / 'controller')
    store.write('manifests', proposal('a'))
    proposals, notifier = ProposalStore(tmp_path / 'controller'), RecordingNotifier()
    dispatcher = Dispatcher(tmp_path / 'notified', notifier)
    run_notifier.cycle(proposals, dispatcher, prometheus({'payment-service': 1764583260}), 'https://ui/', seed=True)
    assert notifier.sent == []
    store.write('manifests', proposal('b'))
    run_notifier.cycle(proposals, dispatcher, prometheus({'payment-service': 1764583260}), 'https://ui/')
    assert [n.key for n in notifier.sent] == ['proposal:' + 'b' * 64]
    run_notifier.cycle(proposals, dispatcher, prometheus({'payment-service': None}), 'https://ui/')
    assert [n.kind for n in notifier.sent] == ['proposal_pending', 'warning_cleared']


def test_prometheus_outage_never_sends_a_false_all_clear(tmp_path):
    (tmp_path / 'controller').mkdir()
    proposals, notifier = ProposalStore(tmp_path / 'controller'), RecordingNotifier()
    dispatcher = Dispatcher(tmp_path / 'notified', notifier)
    run_notifier.cycle(proposals, dispatcher, prometheus({'payment-service': 1764583260}), 'https://ui/')
    assert [n.kind for n in notifier.sent] == ['early_warning']
    down = httpx.Client(base_url='http://prom.invalid', transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    run_notifier.cycle(proposals, dispatcher, down, 'https://ui/')
    assert [n.kind for n in notifier.sent] == ['early_warning']


def completed_proposals(tmp_path):
    store = ArtifactStore(tmp_path / 'controller')
    value = proposal('c')
    value['target'] = {'deployment': 'payment-service'}
    store.write('manifests', value)
    approvals.create_slot(store, 'final', value['proposal_id'],
        {'phase': 'recovered', 'recorded_at': '2026-12-01T10:20:00Z'})
    return ProposalStore(store.root)


def test_one_cycle_publishes_warning_then_proposal_then_outcome(tmp_path):
    notifier = RecordingNotifier()
    run_notifier.cycle(completed_proposals(tmp_path), Dispatcher(tmp_path / 'notified', notifier),
                       prometheus({'payment-service': 1764583260}), 'https://ui/')
    assert [n.kind for n in notifier.sent] == ['early_warning', 'proposal_pending', 'outcome']


def test_outcome_waits_for_successful_proposal_publish_and_retry_deduplicates(tmp_path):
    class Flaky(RecordingNotifier):
        failures = 1

        def send(self, notification):
            if notification.kind == 'proposal_pending' and self.failures:
                self.failures -= 1
                raise RuntimeError('SNS unavailable')
            return super().send(notification)

    proposals, notifier = completed_proposals(tmp_path), Flaky()
    dispatcher = Dispatcher(tmp_path / 'notified', notifier)
    run_notifier.cycle(proposals, dispatcher, prometheus({}), 'https://ui/')
    assert notifier.sent == []
    assert not dispatcher.sent('outcome:' + 'c' * 64 + ':recovered')
    run_notifier.cycle(proposals, dispatcher, prometheus({}), 'https://ui/')
    assert [n.kind for n in notifier.sent] == ['proposal_pending', 'outcome']
    run_notifier.cycle(proposals, Dispatcher(tmp_path / 'notified', notifier), prometheus({}), 'https://ui/')
    assert [n.kind for n in notifier.sent] == ['proposal_pending', 'outcome']


@pytest.mark.parametrize('memory', [False, True])
def test_abrupt_or_oom_without_warning_still_publishes_proposal_and_outcome(tmp_path, memory):
    value = proposal('d')
    if memory:
        value.update(executor_runbook='pod-memory-limit-demo/v1', runbook_id='pod-oom-memory-limit')
    view = {'proposal': value, 'memory_action': {'phase': 'recovered', 'updated_at': '2026-12-01T10:20:00Z'}}
    proposals = SimpleNamespace(proposals=lambda: [value], view=lambda _: view)
    notifier = RecordingNotifier()
    run_notifier.cycle(proposals, Dispatcher(tmp_path / 'notified', notifier), prometheus({}), 'https://ui/')
    assert [n.kind for n in notifier.sent] == ['proposal_pending', 'outcome']


def test_failed_proposal_does_not_block_another_incident_outcome(tmp_path):
    class SelectivelyDown(RecordingNotifier):
        def send(self, notification):
            if notification.key == 'proposal:' + 'a' * 64:
                raise RuntimeError('one proposal publish failed')
            return super().send(notification)

    values = [proposal('a'), proposal('b')]
    proposals = SimpleNamespace(proposals=lambda: values,
        view=lambda p: {'proposal': p, 'final': {'phase': 'recovered'}})
    notifier = SelectivelyDown()
    run_notifier.cycle(proposals, Dispatcher(tmp_path / 'notified', notifier), prometheus({}), 'https://ui/')
    assert [n.key for n in notifier.sent] == ['proposal:' + 'b' * 64, 'outcome:' + 'b' * 64 + ':recovered']


def test_warning_subjects_identify_each_episode_and_cleared_is_a_separate_timeline(tmp_path):
    dispatcher = Dispatcher(tmp_path / 'notified', RecordingNotifier())
    first, = warning_notifications({'payment-service': '2026-12-01T10:03:00Z'}, dispatcher, 'https://ui/')
    second, = warning_notifications({'payment-service': '2026-12-02T10:03:00Z'}, dispatcher, 'https://ui/')
    assert first.subject != second.subject
    assert '2026-12-01 17:03' in first.subject and '2026-12-02 17:03' in second.subject
    dispatcher.deliver(first)
    cleared, = warning_notifications({'payment-service': None}, dispatcher, 'https://ui/')
    assert 'Forecast warning cleared' in cleared.subject and '2026-12-01 17:03' in cleared.subject
    assert 'Forecast warnings and SLO verification follow separate timelines.' in cleared.message
    assert '4/3' not in cleared.subject and '4/4' not in cleared.subject


def test_proposal_outcome_share_short_incident_and_recorded_event_clock(tmp_path):
    value = proposal('e')
    value.update(incident_id='INC-' + 'f' * 64, target={'deployment': 'payment-service'})
    view = {'proposal': value, 'final': {'phase': 'recovered', 'recorded_at': '2026-12-01T10:20:00Z'}}
    pending, outcome = proposal_notifications([view], 'https://ui/')
    short = value['incident_id'][:20]
    assert pending.subject == f'[SentinelOps] Approval needed: payment-service ({short})'
    assert outcome.subject == f'[SentinelOps] SLO recovered: payment-service ({short})'
    assert '2/3' not in pending.subject and '3/3' not in outcome.subject
    assert 'Recorded at: 2026-12-01 10:20:00 UTC (17:20:00 +07:00)' in outcome.message
    assert 'The forecast warning may clear later.' in outcome.message
    view['final'].pop('recorded_at')
    _, without_clock = proposal_notifications([view], 'https://ui/')
    assert 'Recorded at:' not in without_clock.message
    view['outcome'] = {'phase': 'escalated', 'recorded_at': '2026-12-01T10:21:00Z'}
    assert 'Recorded at:' not in proposal_notifications([view], 'https://ui/')[1].message
    view['memory_action'] = {'phase': 'recovered', 'updated_at': '2026-12-01T10:20:00Z'}
    assert 'Recorded at: 2026-12-01 10:20:00 UTC' in proposal_notifications([view], 'https://ui/')[1].message
