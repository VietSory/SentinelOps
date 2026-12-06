"""The reusable idle runner preserves driver hashes, mounts and no-fault startup."""
import hashlib
import json
from unittest.mock import patch

import pytest

from scripts.aws_demo.operator_tools import prepare_console_runner as prepare

IMAGE = 'registry.invalid/control-plane@sha256:' + 'a' * 64
RUNTIME = {'health_store_claim': 'health-current', 'known_good_store_claim': 'review-current',
           'deployment_change_store_claim': 'changes-current', 'remediation_store_claim': 'actions-current'}


def test_render_binds_current_source_and_claims_without_starting_driver(monkeypatch):
    monkeypatch.setenv('SENTINELOPS_AWS_NAMESPACE', 'reviewed-namespace')
    documents, digest = prepare.render('reviewed-idle-runner', {'control-plane': IMAGE}, RUNTIME)
    config, runner = documents
    assert config['metadata'] == {'name': 'reviewed-idle-runner-script', 'namespace': 'reviewed-namespace'}
    assert runner['kind'] == 'Deployment' and runner['spec']['replicas'] == 1
    assert runner['metadata']['namespace'] == 'reviewed-namespace'
    assert runner['spec']['selector']['matchLabels'] == {'app': 'reviewed-idle-runner'}
    assert runner['spec']['template']['metadata']['labels']['app'] == 'reviewed-idle-runner'
    assert set(config['data']) == {'run_runbook_demo.py', 'check_risk_quiet.py'}
    assert digest == hashlib.sha256(config['data']['run_runbook_demo.py'].encode()).hexdigest()
    pod = runner['spec']['template']['spec']
    # No 4h deadline and no one-time token copy: the runner outlives a demo day.
    assert pod['containers'][0]['command'] == ['sleep', 'infinity']
    assert 'activeDeadlineSeconds' not in pod and 'activeDeadlineSeconds' not in runner['spec']
    assert 'initContainers' not in pod and pod['restartPolicy'] == 'Always'
    assert pod['automountServiceAccountToken'] is False
    assert all(container['image'] == IMAGE for container in pod['containers'])
    mounts = {m['mountPath']: m['name'] for m in pod['containers'][0]['volumeMounts']}
    assert mounts['/credentials/payment'] == 'payment-token'
    assert mounts['/credentials/observer'] == 'observer-token'
    assert 'credentials' not in {v['name'] for v in pod['volumes']}
    assert {v['persistentVolumeClaim']['claimName'] for v in pod['volumes']
            if 'persistentVolumeClaim' in v} == set(RUNTIME.values())
    driver = next(v for v in pod['volumes'] if v['name'] == 'driver')['configMap']
    assert driver['name'] == config['metadata']['name']
    assert {'key': 'check_risk_quiet.py', 'path': 'scripts/check_risk_quiet.py'} in driver['items']


@pytest.mark.parametrize('name', ['', 'UPPERCASE', 'name/with/path', 'a' * 57])
def test_runner_name_is_explicit_and_cannot_overflow_the_configmap_label(name):
    with pytest.raises(ValueError, match='explicit DNS label'):
        prepare.render(name, {'control-plane': IMAGE}, RUNTIME)


def test_mutable_runner_image_is_rejected():
    with pytest.raises(ValueError):
        prepare.render('reviewed-idle-runner', {'control-plane': 'registry.invalid/control:latest'}, RUNTIME)


def test_prepare_refuses_another_cluster_before_creating_any_resource(tmp_path, monkeypatch):
    monkeypatch.setenv('SENTINELOPS_AWS_RUNTIME', str(tmp_path))
    monkeypatch.setenv('SENTINELOPS_AWS_CONTEXT', 'reviewed-context')
    monkeypatch.setattr('sys.argv', ['prepare-runner', '--name', 'reviewed-idle-runner'])
    (tmp_path / 'runtime-images.json').write_text(json.dumps({'control-plane': IMAGE}))
    (tmp_path / 'runtime-model.json').write_text(json.dumps({**RUNTIME,
        'cluster_uid': 'expected-cluster', 'namespace_uid': 'expected-namespace'}))
    with patch.object(prepare.subprocess, 'check_output', return_value=json.dumps(
        {'metadata': {'uid': 'another-cluster'}})), patch.object(prepare.subprocess, 'run') as run:
        with pytest.raises(AssertionError, match='target cluster/namespace UID differs'):
            prepare.main()
        run.assert_not_called()
