"""Email the on-call about early warnings, incident openings, proposals and outcomes.

Reads the control database, controller store and risk worker metrics in Prometheus.
Keeps its own record of sent keys. On its very first start it records the events
that already exist as sent, so history is never mailed. Failures only log; this
process never blocks the controller.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
from pathlib import Path
import signal
import threading
from datetime import datetime, timezone

import asyncpg
import httpx

from sentinelops.notifications import Dispatcher, NotificationMetrics, NullNotifier, SnsNotifier
from sentinelops.notifications.events import incident_opened_notification, proposal_notifications, warning_notifications
from sentinelops.remediation.pod_memory_metrics import metrics_endpoint
from sentinelops.remediation.proposal_api import ProposalStore

logger = logging.getLogger('sentinelops-notifier')
SERVICES = ('checkout-service', 'payment-service', 'inventory-service')
PROMETHEUS = 'http://prometheus.sentinelops-b-actions.svc.cluster.local:9090'
INCIDENT_DSN_ENV = 'SENTINELOPS_ACTION_READ_DATABASE_URL'
NOTIFICATION_POLICY_ENV = 'SENTINELOPS_NOTIFICATION_POLICY_FILE'
INCIDENT_BASELINE = '.incident-opened-seeded'
WARNINGS_PROPOSALS_BASELINE = '.warnings-proposals-seeded'


def should_seed_warning_and_proposals(root):
    root = Path(root)
    return not (root / WARNINGS_PROPOSALS_BASELINE).exists() and not any(root.glob('*.json'))


async def read_incident_openings(dsn):
    connection = await asyncpg.connect(dsn, timeout=5, command_timeout=5, ssl='verify-full')
    try:
        async with connection.transaction(readonly=True):
            return await connection.fetch("""
                SELECT incident_id, recorded_at AS opened_at, payload->>'severity' AS severity,
                    ARRAY(SELECT jsonb_array_elements_text(payload->'affected_services')) AS services,
                    ARRAY(SELECT entry->>'type' FROM jsonb_array_elements(payload->'evidence') AS entry)
                        AS evidence_types
                FROM sentinel_control.incident_versions
                WHERE revision = 1
                ORDER BY recorded_at, incident_id
            """)
    finally:
        await connection.close(timeout=5)


def poll_incident_openings(dispatcher, source, ui_url):
    baseline = dispatcher.root / INCIDENT_BASELINE
    seed = not baseline.exists()
    try:
        rows = source()
    except Exception as exc:
        logger.warning('incident source unavailable: %s', type(exc).__name__)
        return
    for row in rows:
        notification = incident_opened_notification(row, ui_url)
        if seed:
            if not dispatcher.sent(notification.key):
                dispatcher.record(notification, 'seeded-existing-event')
        else:
            dispatcher.deliver(notification)
    if seed:
        dispatcher.root.mkdir(parents=True, exist_ok=True)
        baseline.touch()
        logger.info('incident notification baseline initialized with %s openings', len(rows))


def active_episodes(client):
    """service -> ISO start of the open episode, or None; services without data are omitted."""
    def vector(query):
        body = client.get('/api/v1/query', params={'query': query}).json()
        if body.get('status') != 'success':
            raise ValueError('prometheus query failed')
        return {item['metric'].get('service'): float(item['value'][1]) for item in body['data']['result']}
    active = vector('sentinelops_risk_episode_active')
    started = vector('sentinelops_risk_episode_started_unixtime')
    result = {}
    for service in SERVICES:
        if service not in active:
            continue
        moment = started.get(service)
        result[service] = (datetime.fromtimestamp(moment, timezone.utc).isoformat().replace('+00:00', 'Z')
                           if active[service] == 1 and moment else None)
    return result


def cycle(proposals, dispatcher, client, ui_url, *, seed=False, incident_source=None):
    try:
        poll_warning_and_proposals(proposals, dispatcher, client, ui_url, seed=seed)
    finally:
        if incident_source is not None:
            poll_incident_openings(dispatcher, incident_source, ui_url)


def poll_warning_and_proposals(proposals, dispatcher, client, ui_url, *, seed):
    views = [proposals.view(p) for p in proposals.proposals()]
    # Order publish attempts; SNS and mailbox delivery can still arrive out of order.
    notifications = []
    metrics_available = True
    try:
        notifications = warning_notifications(active_episodes(client), dispatcher, ui_url)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        metrics_available = False
        logger.warning('risk metrics unavailable: %s', type(exc).__name__)
    notifications += proposal_notifications(views, ui_url)
    for notification in notifications:
        if seed:
            if not dispatcher.sent(notification.key):
                dispatcher.record(notification, 'seeded-existing-event')
        else:
            if notification.kind == 'outcome':
                proposal_id = notification.key.split(':', 2)[1]
                # A failed proposal publish must not be overtaken by its outcome.
                if not dispatcher.sent('proposal:' + proposal_id):
                    continue
            dispatcher.deliver(notification)
    if seed and metrics_available:
        dispatcher.root.mkdir(parents=True, exist_ok=True)
        (dispatcher.root / WARNINGS_PROPOSALS_BASELINE).touch()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', type=Path, required=True, help='Controller decision store (read-only)')
    parser.add_argument('--notifier-store', type=Path, required=True, help='Writable record of sent notifications')
    parser.add_argument('--topic-arn', help='SNS topic; without it notifications are disabled')
    parser.add_argument('--incident-opened', action=argparse.BooleanOptionalAction, default=True,
                        help=f'Email new incidents when SNS is configured (reads {INCIDENT_DSN_ENV})')
    parser.add_argument('--ui-url', required=True)
    parser.add_argument('--prometheus', default=PROMETHEUS)
    parser.add_argument('--policy-file', type=Path, default=os.getenv(NOTIFICATION_POLICY_ENV),
                        help=f'Optional JSON notification policy file (env: {NOTIFICATION_POLICY_ENV})')
    parser.add_argument('--metrics-otlp-endpoint')
    parser.add_argument('--poll-seconds', type=float, default=10.)
    args = parser.parse_args()
    if not 2 <= args.poll_seconds <= 120:
        parser.error('poll interval must be between 2 and 120 seconds')
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    incident_source = None
    if args.topic_arn and args.incident_opened:
        dsn = os.getenv(INCIDENT_DSN_ENV)
        if dsn:
            def incident_source():
                return asyncio.run(read_incident_openings(dsn))
        else:
            logger.warning('incident source unavailable: %s is unset', INCIDENT_DSN_ENV)
    notifier = SnsNotifier(args.topic_arn) if args.topic_arn else NullNotifier()
    if args.topic_arn:
        try:
            import boto3
            arn = boto3.client('sts').get_caller_identity()['Arn']
            logger.info('notifier identity %s', arn)
        except Exception as exc:
            logger.warning('notifications-unavailable: no AWS identity (%s)', type(exc).__name__)
    metrics = NotificationMetrics.otlp(metrics_endpoint(args.metrics_otlp_endpoint)) if args.metrics_otlp_endpoint else None
    seed = should_seed_warning_and_proposals(args.notifier_store)
    dispatcher = Dispatcher(args.notifier_store, notifier, metrics=metrics, policy_file=args.policy_file)
    proposals = ProposalStore(args.store)
    stop = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    with httpx.Client(base_url=args.prometheus, timeout=8, trust_env=False) as client:
        while not stop.is_set():
            try:
                cycle(proposals, dispatcher, client, args.ui_url, seed=seed, incident_source=incident_source)
                seed = seed and not (dispatcher.root / WARNINGS_PROPOSALS_BASELINE).exists()
            except Exception as exc:
                logger.warning('notifier cycle failed: %s', type(exc).__name__)
            stop.wait(args.poll_seconds)


if __name__ == '__main__':
    main()
