"""Read-only demo snapshot; never run a fault, dispatch or approval.

Credentials are read only inside the bound runner. Output is operational evidence,
not a public export; inspect it before sharing outside the environment.
"""
import argparse
import json
from pathlib import Path
import subprocess

from scripts.aws_demo.operator_tools.common import kube_args, namespace, runtime_dir

REMOTE = r'''

import asyncio, json, os, sys
from pathlib import Path
import asyncpg, httpx
from sentinelops.remediation.approvals import is_proposal, read_slot
from sentinelops.remediation.domain import Target
from sentinelops.remediation.journal import ActionJournal
from sentinelops.remediation.pod_memory import read_state
from sentinelops.incidents.health import validate_signal
from sentinelops.telemetry.store import ArtifactStore

async def main():
    result = {'metrics': {}, 'proposals': [], 'decisions': [], 'notifications': []}
    base = 'http://prometheus.' + sys.argv[1] + '.svc.cluster.local:9090'
    queries = {
        'prometheus_clock': 'time()',
        'risk_score': 'sentinelops_risk_score',
        'risk_state': 'sentinelops_risk_state == 1',
        'risk_episode_active': 'sentinelops_risk_episode_active',
        'risk_episode_started': 'sentinelops_risk_episode_started_unixtime',
        'risk_scoring_age': 'time() - sentinelops_risk_last_scored_unixtime',
        'notifications_sent': 'sum by(kind)(sentinelops_notifications_sent_total)',
        'notifications_failed': 'sum by(kind)(sentinelops_notifications_failed_total)',
    }
    with httpx.Client(base_url=base, timeout=10, trust_env=False) as client:
        for name, expression in queries.items():
            response = client.get('/api/v1/query', params={'query': expression})
            response.raise_for_status()
            body = response.json()
            assert body['status'] == 'success'
            result['metrics'][name] = body['data']['result']
    target = Target(**json.loads(Path('/etc/sentinelops/remediation/target.json').read_text()))
    connection = await asyncpg.connect(os.environ['SENTINELOPS_ACTION_READ_DATABASE_URL'],
                                      timeout=5, command_timeout=5)
    try:
        async with connection.transaction(readonly=True):
            result['payment_dispatch_count'] = await connection.fetchval(
                'SELECT count(*) FROM sentinel_remediation.dispatches WHERE target_key=$1', target.key)
            result['payment_intents'] = [dict(row) for row in await connection.fetch(
                'SELECT action_id,incident_id,incident_revision FROM sentinel_remediation.intents '
                'WHERE target_key=$1 ORDER BY recorded_at', target.key)]
            result['payment_dispatches'] = [dict(row) for row in await connection.fetch(
                'SELECT action_id,recorded_at FROM sentinel_remediation.dispatches '
                'WHERE target_key=$1 ORDER BY recorded_at', target.key)]
            result['payment_actions'] = []
            journal = ActionJournal(None)
            for intent in result['payment_intents']:
                action = await journal._read(connection, intent['action_id'])
                if action is not None:
                    item = {key: action.get(key) for key in ('action_id', 'phase', 'revision',
                        'last_event_hash', 'recorded_at', 'updated_at', 'history')}
                    item['facts'] = {key: action['facts'].get(key) for key in (
                        'reason', 'dispatch_started_at', 'patch_receipt', 'telemetry')}
                    result['payment_actions'].append(item)
            result['payment_health'] = []
            health_store = ArtifactStore(os.environ['HEALTH_ROOT'])
            for row in await connection.fetch(
                'SELECT payload,signal_ref FROM sentinel_control.health_signals '
                "WHERE stream_id=$1 AND service='payment-service' ORDER BY bucket_end DESC LIMIT 15",
                os.environ['HEALTH_STREAM']):
                signal = json.loads(row['payload']) if isinstance(row['payload'], str) else row['payload']
                assert health_store.read(row['signal_ref']) == signal
                validate_signal(signal)
                item = {key: signal.get(key) for key in (
                    'bucket_end', 'evaluated_at', 'availability', 'health', 'event', 'incident_active',
                    'episode_start_at', 'episode_confirmed_at', 'breach_streak', 'clear_streak', 'reasons')}
                if signal.get('observation_ref'):
                    observation = health_store.read(signal['observation_ref'])
                    item.update(observation_quality=observation.get('quality'),
                                measurements=observation.get('measurements'),
                                red_payload=observation.get('payload'))
                result['payment_health'].append(item)
            result['payment_incidents'] = []
            for row in await connection.fetch(
                'SELECT i.incident_id,i.current_revision,i.lifecycle_stage,i.created_at,v.payload '
                'FROM sentinel_control.incidents i JOIN sentinel_control.incident_versions v '
                'ON v.incident_id=i.incident_id AND v.revision=i.current_revision '
                "WHERE v.payload->'affected_services' ? 'payment-service' ORDER BY i.created_at DESC LIMIT 10"):
                payload = json.loads(row['payload']) if isinstance(row['payload'], str) else row['payload']
                result['payment_incidents'].append({
                    'incident_id': row['incident_id'], 'current_revision': row['current_revision'],
                    'lifecycle_stage': row['lifecycle_stage'], 'created_at': row['created_at'],
                    'state': payload.get('state'), 'service_signals': payload.get('service_signals'),
                    'root_cause_ranking': payload.get('root_cause_ranking')})
    finally:
        await connection.close()
    store = ArtifactStore('/artifacts/remediation')
    for path in sorted((store.root / 'manifests').glob('*.json')):
        value = store.read('artifact://manifests/' + path.name)
        if value.get('decision_version') == 'runbook-decision/v1':
            result['decisions'].append({key: value.get(key) for key in ('decision_version',
                'decision', 'incident_id', 'incident_revision', 'proposal_id', 'runbook_id',
                'executor_runbook', 'score', 'margin', 'reasons', 'created_at')})
        if not is_proposal(value):
            continue
        pid = value['proposal_id']
        approval = read_slot(store, 'approval', pid)
        outcome = read_slot(store, 'outcome', pid)
        final = read_slot(store, 'final', pid)
        item = {key: value.get(key) for key in ('proposal_id', 'incident_id', 'created_at',
            'runbook_id', 'executor_runbook', 'proposal_version', 'decision', 'score', 'margin', 'reasons')}
        item['proposal_ref'] = 'artifact://manifests/' + path.name
        item['proposal_sha256'] = path.stem
        item['approval'] = ({key: approval.get(key) for key in ('decision', 'approved_at', 'approval_mode')}
                            if approval else None)
        item['approval_matches_proposal'] = approval.get('proposal_sha256') == path.stem if approval else None
        item['used'] = read_slot(store, 'used', pid) is not None
        item['outcome'] = ({key: outcome.get(key) for key in ('phase', 'reason', 'updated_at')}
                           if outcome else None)
        item['final'] = ({key: final.get(key) for key in ('phase', 'reason', 'updated_at')}
                         if final else None)
        if value.get('executor_runbook') == 'pod-memory-limit-demo/v1':
            memory = read_state(store, pid)
            item['memory'] = ({key: memory.get(key) for key in ('phase', 'reason', 'dispatches',
                'verified_pod_uid', 'successful_probes', 'healthy_since', 'updated_at', 'finalized')}
                              if memory else None)
        result['proposals'].append(item)
    for path in sorted((store.root / 'notifier').glob('*.json')):
        value = json.loads(path.read_text())
        result['notifications'].append({key: value.get(key) for key in ('key', 'kind', 'sent_at')})
        result['notifications'][-1]['publish_receipt_present'] = value.get('message_id') not in (
            None, '', 'seeded-existing-event', 'disabled')
    print(json.dumps(result, sort_keys=True, default=str))

try:
    asyncio.run(main())
except Exception as exc:
    print('READ_ONLY_EVIDENCE_FAILED:' + type(exc).__name__)
    raise SystemExit(1)
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('output already exists; choose a new snapshot path')
    runner = json.loads((runtime_dir() / 'console-runner.json').read_text())
    pod = json.loads(subprocess.check_output(kube_args() + ['get', 'pod', runner['pod'], '-o', 'json'], text=True))
    if pod['metadata']['uid'] != runner['pod_uid']:
        raise ValueError('Runner Pod UID changed; prepare a new binding')
    command = kube_args() + ['exec', runner['pod'], '-c', 'runner', '--', 'python', '-c', REMOTE, namespace()]
    result = subprocess.run(command, capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise RuntimeError('Read-only snapshot failed; exit=' + str(result.returncode))
    value = json.loads(result.stdout)
    with args.output.open('x') as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write('\n')
    print('SNAPSHOT_SAVED', args.output.name, 'dispatches=' + str(value['payment_dispatch_count']))


if __name__ == '__main__':
    main()
