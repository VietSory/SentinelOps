"""Notification policy filtering, fail-closed validation, and EKS manifest wiring."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scripts import run_notifier
from scripts.aws_demo import education
from sentinelops.notifications import Dispatcher, Notification, RecordingNotifier
from test_notifier_cli import completed_proposals, prometheus


def _note(kind: str, key: str) -> Notification:
    return Notification(kind=kind, key=key, subject=f'subj {key}', message=f'msg {key}')


def _write_policy(path: Path, data: object) -> None:
    path.write_text(json.dumps(data), encoding='utf-8')


def test_absent_policy_file_keeps_legacy_behavior(tmp_path):
    notifier = RecordingNotifier()
    dispatcher = Dispatcher(tmp_path / 'sent', notifier, policy_file=tmp_path / 'missing.json')
    assert dispatcher.deliver(_note('incident_opened', 'inc:1')) == 'sent'
    assert dispatcher.deliver(_note('early_warning', 'warn:1')) == 'sent'
    assert [n.key for n in notifier.sent] == ['inc:1', 'warn:1']


def test_per_event_filter_and_no_replay_after_reenable(tmp_path):
    policy = tmp_path / 'policy.json'
    _write_policy(policy, {'enabled': True, 'events': ['incident_opened']})
    notifier = RecordingNotifier()
    dispatcher = Dispatcher(tmp_path / 'sent', notifier, policy_file=policy)

    assert dispatcher.deliver(_note('incident_opened', 'inc:1')) == 'sent'
    assert dispatcher.deliver(_note('early_warning', 'warn:1')) == 'suppressed'
    assert dispatcher.sent('warn:1') is True
    assert [n.key for n in notifier.sent] == ['inc:1']

    # Re-enabling early_warning must not replay suppressed event.
    _write_policy(policy, {'enabled': True, 'events': ['incident_opened', 'early_warning']})
    assert dispatcher.deliver(_note('early_warning', 'warn:1')) == 'duplicate'
    assert dispatcher.deliver(_note('early_warning', 'warn:2')) == 'sent'
    assert [n.key for n in notifier.sent] == ['inc:1', 'warn:2']

    # enabled=False suppresses everything and records receipt.
    _write_policy(policy, {'enabled': False, 'events': ['incident_opened', 'early_warning']})
    assert dispatcher.deliver(_note('incident_opened', 'inc:2')) == 'suppressed'
    assert dispatcher.sent('inc:2') is True
    _write_policy(policy, {'enabled': True, 'events': ['incident_opened']})
    assert dispatcher.deliver(_note('incident_opened', 'inc:2')) == 'duplicate'


def test_suppressed_proposal_does_not_block_enabled_outcome(tmp_path):
    policy = tmp_path / 'policy.json'
    _write_policy(policy, {'enabled': True, 'events': ['outcome']})
    proposals = completed_proposals(tmp_path)

    notifier = RecordingNotifier()
    dispatcher = Dispatcher(tmp_path / 'sent', notifier, policy_file=policy)
    with prometheus({}) as client:
        run_notifier.poll_warning_and_proposals(proposals, dispatcher, client, 'https://ui.example/ui/', seed=False)

    assert dispatcher.sent('proposal:' + 'c' * 64) is True
    assert [n.kind for n in notifier.sent] == ['outcome']


def test_failed_proposal_still_blocks_outcome_when_both_enabled(tmp_path):
    policy = tmp_path / 'policy.json'
    _write_policy(policy, {'enabled': True, 'events': ['proposal_pending', 'outcome']})
    proposals = completed_proposals(tmp_path)

    class FailingNotifier:
        def __init__(self):
            self.sent = []

        def send(self, notification):
            if notification.kind == 'proposal_pending':
                raise RuntimeError('sns down')
            self.sent.append(notification)
            return 'ok'

    notifier = FailingNotifier()
    dispatcher = Dispatcher(tmp_path / 'sent', notifier, policy_file=policy)
    with prometheus({}) as client:
        run_notifier.poll_warning_and_proposals(proposals, dispatcher, client, 'https://ui.example/ui/', seed=False)

    assert notifier.sent == []
    assert dispatcher.sent('proposal:' + 'c' * 64) is False


@pytest.mark.parametrize(
    'content',
    [
        '{not json',
        '[]',
        json.dumps({'enabled': True}),
        json.dumps({'enabled': True, 'events': [], 'extra': 1}),
        json.dumps({'enabled': 'yes', 'events': []}),
        json.dumps({'enabled': True, 'events': 'incident_opened'}),
        json.dumps({'enabled': True, 'events': ['unknown_event']}),
    ],
)
def test_invalid_policy_fails_closed_without_recording(tmp_path, content):
    policy = tmp_path / 'policy.json'
    policy.write_text(content, encoding='utf-8')
    notifier = RecordingNotifier()
    dispatcher = Dispatcher(tmp_path / 'sent', notifier, policy_file=policy)
    assert dispatcher.deliver(_note('incident_opened', 'inc:1')) == 'policy-invalid'
    assert notifier.sent == []
    assert dispatcher.sent('inc:1') is False


def test_symlink_and_directory_policy_fail_closed(tmp_path):
    target = tmp_path / 'real.json'
    _write_policy(target, {'enabled': True, 'events': ['incident_opened']})
    link = tmp_path / 'link.json'
    os.symlink(target, link)
    notifier = RecordingNotifier()
    assert Dispatcher(tmp_path / 's1', notifier, policy_file=link).deliver(_note('incident_opened', 'k1')) == 'policy-invalid'
    assert notifier.sent == []

    folder = tmp_path / 'dir.json'
    folder.mkdir()
    assert Dispatcher(tmp_path / 's2', notifier, policy_file=folder).deliver(_note('incident_opened', 'k2')) == 'policy-invalid'
    assert notifier.sent == []


@pytest.mark.parametrize('with_topic', [True, False])
def test_attach_workspaces_mounts_readonly_policy_and_sns_flag(with_topic):
    topic = 'arn:aws:sns:ap-southeast-1:123456789012:sentinelops-alerts'
    args = ['--store', '/data'] + (['--topic-arn', topic] if with_topic else [])
    worker_docs = [{
        'kind': 'Deployment',
        'metadata': {'name': 'remediation-controller', 'namespace': 'sentinelops-b-actions'},
        'spec': {'template': {
            'metadata': {'annotations': {}},
            'spec': {
                'containers': [
                    {'name': 'operator-ui', 'env': [], 'volumeMounts': []},
                    {'name': 'notifier', 'args': args, 'env': [], 'volumeMounts': []},
                    {'name': 'remediation-controller', 'env': [], 'volumeMounts': []},
                ],
                'volumes': [],
            },
        }},
    }]
    api_docs = [{'data': {
        'SENTINELOPS_ENV': 'dev',
        'SENTINELOPS_OIDC_ISSUER': 'https://cognito-idp.ap-southeast-1.amazonaws.com/pool',
        'SENTINELOPS_OIDC_JWKS_URL': 'https://cognito-idp.ap-southeast-1.amazonaws.com/pool/.well-known/jwks.json',
        'SENTINELOPS_OIDC_LOGIN_DOMAIN': 'https://demo.auth.ap-southeast-1.amazoncognito.com',
        'SENTINELOPS_OIDC_AUDIENCE_CLAIM': 'client_id',
        'SENTINELOPS_OIDC_AUDIENCE': 'shop-client',
    }}]
    tf = {
        'edge_domain': 'd111.cloudfront.net',
        'edge_api_node_port': 30080,
        'workspace_binding': {
            'education_domain': 'd222.cloudfront.net',
            'education_node_port': 30081,
            'education_audience': 'edu-client',
        },
    }
    digest = 'registry.example/app@sha256:' + 'a' * 64
    images = {k: digest for k in education.IMAGE_KEYS}
    education.attach_workspaces(tf, images, api_docs, worker_docs)

    pod = worker_docs[0]['spec']['template']['spec']
    shop_ui = next(c for c in pod['containers'] if c['name'] == 'operator-ui')
    notifier = next(c for c in pod['containers'] if c['name'] == 'notifier')
    controller = next(c for c in pod['containers'] if c['name'] == 'remediation-controller')

    assert {'name': 'SENTINELOPS_NOTIFICATION_POLICY_FILE', 'value': '/workspace/notification-policy.json'} in notifier['env']
    assert {'name': 'workspace', 'mountPath': '/workspace', 'readOnly': True} in notifier['volumeMounts']
    assert controller['env'] == [] and controller['volumeMounts'] == []

    sns_env = [e for e in shop_ui['env'] if e['name'] == 'SENTINELOPS_SNS_CONFIGURED']
    if with_topic:
        assert sns_env == [{'name': 'SENTINELOPS_SNS_CONFIGURED', 'value': '1'}]
    else:
        assert sns_env == []
