from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from scripts import run_notifier
from sentinelops.notifications import Dispatcher, Notification, RecordingNotifier
from test_notifier_cli import completed_proposals, prometheus, proposal
from sentinelops.telemetry.store import ArtifactStore


UI = 'https://ui.example/ui/'


@pytest.fixture
def incident():
    return {
        'incident_id': 'INC-payment+inventory',
        'opened_at': datetime(2026, 11, 30, 4, tzinfo=timezone.utc),
        'severity': 'low',
        'services': ['payment-service', 'inventory-service'],
        'evidence_types': ['metric', 'metric', 'trace', 'SECRET-EVIDENCE-TEXT'],
    }


@pytest.fixture
def empty_proposals(tmp_path):
    root = tmp_path / 'controller'
    root.mkdir()
    return run_notifier.ProposalStore(root)


@pytest.mark.parametrize('severity', ['low', 'medium', 'high', 'critical'])
def test_new_incident_without_proposal_sends_once_across_restarts(tmp_path, incident, empty_proposals, severity):
    notifier = RecordingNotifier()
    receipt_store = tmp_path / 'sent'
    rows = []
    with prometheus({}) as client:
        def poll():
            run_notifier.cycle(empty_proposals, Dispatcher(receipt_store, notifier), client, UI,
                               incident_source=lambda: rows)

        poll()
        assert notifier.sent == []
        rows.append({**incident, 'severity': severity})
        poll()
        poll()

    opening, = notifier.sent
    assert opening.kind == 'incident_opened'
    assert opening.key == 'incident-opened:INC-payment+inventory:1'
    assert opening.subject == f'[SentinelOps] New incident ({severity}): payment-service, inventory-service'
    for text in ('Service(s): payment-service, inventory-service', f'Severity: {severity}',
                 'Incident: INC-payment+inventory',
                 'Opened at: 2026-11-30 04:00:00 UTC (11:00:00 +07:00)', 'Evidence: 2 metric, 1 trace'):
        assert text in opening.message
    assert 'SECRET-EVIDENCE-TEXT' not in opening.message
    assert 'approve' not in opening.message
    link_line = next(line for line in opening.message.splitlines() if line.startswith('View incident: '))
    link = urlsplit(link_line.removeprefix('View incident: '))
    assert (link.scheme, link.netloc, link.path, link.query) == ('https', 'ui.example', '/ui/', '')
    assert parse_qs(link.fragment) == {'incident': [incident['incident_id']]}


def test_upgrade_seeds_incident_history_even_when_existing_dispatcher_has_receipts(tmp_path, incident, empty_proposals):
    notifier = RecordingNotifier()
    dispatcher = Dispatcher(tmp_path / 'sent', notifier)
    dispatcher.record(Notification('proposal_pending', 'proposal:previous', '', ''), 'existing-message')
    rows = [incident]
    with prometheus({}) as client:
        run_notifier.cycle(empty_proposals, dispatcher, client, UI, incident_source=lambda: rows)
        assert notifier.sent == []
        assert dispatcher.sent('incident-opened:INC-payment+inventory:1')
        rows.append({**incident, 'incident_id': 'INC-new'})
        run_notifier.cycle(empty_proposals, dispatcher, client, UI, incident_source=lambda: rows)

    assert [notification.key for notification in notifier.sent] == ['incident-opened:INC-new:1']


def test_incident_poll_is_independent_of_unavailable_proposal_store(tmp_path, incident):
    proposals = run_notifier.ProposalStore(tmp_path / 'missing')
    notifier = RecordingNotifier()
    dispatcher = Dispatcher(tmp_path / 'sent', notifier)
    with prometheus({}) as client:
        for rows in ([], [incident]):
            with pytest.raises(OSError, match='controller volume is unavailable'):
                run_notifier.cycle(proposals, dispatcher, client, UI, incident_source=lambda: rows)

    assert [notification.key for notification in notifier.sent] == ['incident-opened:INC-payment+inventory:1']


def test_restart_after_incident_marker_still_seeds_old_proposals(tmp_path):
    receipt_store = tmp_path / 'sent'
    notifier = RecordingNotifier()
    with prometheus({}) as client:
        with pytest.raises(OSError, match='controller volume is unavailable'):
            run_notifier.cycle(run_notifier.ProposalStore(tmp_path / 'missing'),
                               Dispatcher(receipt_store, notifier), client, UI,
                               seed=run_notifier.should_seed_warning_and_proposals(receipt_store),
                               incident_source=lambda: [])
        assert (receipt_store / run_notifier.INCIDENT_BASELINE).exists()
        assert not (receipt_store / run_notifier.WARNINGS_PROPOSALS_BASELINE).exists()

        controller = ArtifactStore(tmp_path / 'controller')
        controller.write('manifests', proposal('a'))
        proposals = run_notifier.ProposalStore(controller.root)
        run_notifier.cycle(proposals, Dispatcher(receipt_store, notifier), client, UI,
                           seed=run_notifier.should_seed_warning_and_proposals(receipt_store),
                           incident_source=lambda: [])
        assert notifier.sent == []
        assert (receipt_store / run_notifier.WARNINGS_PROPOSALS_BASELINE).exists()
        controller.write('manifests', proposal('b'))
        run_notifier.cycle(proposals, Dispatcher(receipt_store, notifier), client, UI,
                           seed=run_notifier.should_seed_warning_and_proposals(receipt_store))
    assert [item.key for item in notifier.sent] == ['proposal:' + 'b' * 64]


def test_existing_receipt_without_marker_does_not_seed_again(tmp_path):
    receipt_store = tmp_path / 'sent'
    notifier = RecordingNotifier()
    dispatcher = Dispatcher(receipt_store, notifier)
    dispatcher.record(Notification('proposal_pending', 'proposal:' + 'a' * 64, '', ''), 'sent-earlier')
    controller = ArtifactStore(tmp_path / 'controller')
    controller.write('manifests', proposal('a'))
    controller.write('manifests', proposal('b'))
    assert not run_notifier.should_seed_warning_and_proposals(receipt_store)
    with prometheus({}) as client:
        run_notifier.cycle(run_notifier.ProposalStore(controller.root),
                           Dispatcher(receipt_store, notifier), client, UI,
                           seed=run_notifier.should_seed_warning_and_proposals(receipt_store))
    assert [item.key for item in notifier.sent] == ['proposal:' + 'b' * 64]
    assert not (receipt_store / run_notifier.WARNINGS_PROPOSALS_BASELINE).exists()


def test_prometheus_outage_does_not_finish_warning_baseline(tmp_path, empty_proposals):
    receipt_store = tmp_path / 'sent'
    down = httpx.Client(
        base_url='http://prom.invalid',
        transport=httpx.MockTransport(lambda _: httpx.Response(503)),
    )
    with down:
        run_notifier.cycle(empty_proposals, Dispatcher(receipt_store, RecordingNotifier()),
                           down, UI, seed=True)
    assert not (receipt_store / run_notifier.WARNINGS_PROPOSALS_BASELINE).exists()


def test_source_outage_keeps_other_notifications_and_retries_the_first_baseline(tmp_path, incident, caplog):
    def unavailable():
        raise OSError('SECRET-DSN')

    proposals, notifier = completed_proposals(tmp_path), RecordingNotifier()
    dispatcher = Dispatcher(tmp_path / 'sent', notifier)
    with prometheus({}) as client:
        run_notifier.cycle(proposals, dispatcher, client, UI, incident_source=unavailable)
        assert not (dispatcher.root / run_notifier.INCIDENT_BASELINE).exists()
        run_notifier.cycle(proposals, dispatcher, client, UI, incident_source=lambda: [incident])
        assert (dispatcher.root / run_notifier.INCIDENT_BASELINE).exists()
        run_notifier.cycle(proposals, dispatcher, client, UI, incident_source=unavailable)
        run_notifier.cycle(proposals, dispatcher, client, UI,
                           incident_source=lambda: [incident, {**incident, 'incident_id': 'INC-during-outage'}])

    assert [notification.kind for notification in notifier.sent] == ['proposal_pending', 'outcome', 'incident_opened']
    assert notifier.sent[-1].key == 'incident-opened:INC-during-outage:1'
    assert 'incident source unavailable: OSError' in caplog.text
    assert 'SECRET-DSN' not in caplog.text
