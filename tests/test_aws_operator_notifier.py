"""Notifier publication gates stay offline under test and never mutate a cluster."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts.aws_demo.operator_tools import build_notifier as build, rollout_notifier as rollout

ACCOUNT = '123456789012'
SOURCE = 'a' * 40
REPOSITORY = ACCOUNT + '.dkr.ecr.eu-west-1.amazonaws.com/demo/control-plane'
BASE = REPOSITORY + '@sha256:' + '1' * 64
IMAGE = REPOSITORY + '@sha256:' + '2' * 64


@pytest.fixture(autouse=True)
def explicit_namespace(monkeypatch):
    monkeypatch.setenv('SENTINELOPS_AWS_NAMESPACE', 'demo-operator-tests')


def controller():
    containers = [
        {'name': 'operator-ui', 'image': BASE, 'args': []},
        {'name': 'notifier', 'image': BASE, 'args': [], 'env': [
            {'name': 'UI_DATABASE_PASSWORD', 'valueFrom': {'secretKeyRef': {'name': 'runtime', 'key': 'password'}}}]},
        {'name': 'remediation-controller', 'image': BASE, 'args': ['--policy-enabled']},
        {'name': 'oom-demo-controller', 'image': BASE, 'args': ['--policy-enabled']},
    ]
    return {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': {
        'name': 'remediation-controller', 'namespace': 'demo-operator-tests', 'uid': 'controller-id',
        'resourceVersion': '17', 'generation': 3},
        'spec': {'replicas': 1, 'template': {'spec': {'containers': containers,
                                                   'volumes': [{'name': 'models', 'persistentVolumeClaim': {'claimName': 'accepted-models'}}]}}},
        'status': {'readyReplicas': 1, 'observedGeneration': 3}}


def image_receipt():
    return {'source': SOURCE, 'account_id': ACCOUNT, 'controller_uid': 'controller-id',
            'namespace': 'demo-operator-tests', 'previous_notifier': BASE, 'notifier_image': IMAGE}


def ci():
    return {'databaseId': 42, 'headSha': SOURCE, 'status': 'completed', 'conclusion': 'success',
            'jobs': [{'conclusion': 'success'}]}


def quiet():
    return {'busy': False, 'scripts': {'deployment': {'state': 'idle'}, 'oom': {'state': 'exited'}},
            'services': {name: {'ok': True, 'mode': 'healthy', 'delay_ms': 0} for name in ('payment', 'inventory')}}


def source_files(root):
    for source_file in build.FILES:
        path = root / source_file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('source bytes for ' + source_file)


def test_build_derives_exact_repository_and_hashes_from_snapshot(tmp_path):
    source_files(tmp_path)
    plan = build.build_plan(controller(), ACCOUNT, SOURCE, tmp_path)
    assert plan['repository'] == REPOSITORY and plan['region'] == 'eu-west-1'
    assert plan['previous_notifier'] == BASE and plan['tag'].endswith(SOURCE[:12])
    assert plan['hashes'].keys() == set(build.FILES.values())
    assert all(len(digest) == 64 for digest in plan['hashes'].values())
    with pytest.raises(ValueError, match='expected account'):
        build.build_plan(controller(), '999999999999', SOURCE, tmp_path)
    with pytest.raises(ValueError):
        build.ecr_repository(REPOSITORY + ':latest', ACCOUNT)


@pytest.mark.parametrize('change', ['wrong-sha', 'wrong-id', 'unfinished', 'failed-job', 'no-jobs', 'zero-id'])
def test_exact_ci_gate_rejects_incomplete_or_foreign_evidence(change):
    value = ci()
    run = 42
    if change == 'wrong-sha': value['headSha'] = 'b' * 40
    if change == 'wrong-id': value['databaseId'] = 43
    if change == 'unfinished': value['status'] = 'in_progress'
    if change == 'failed-job': value['jobs'][0]['conclusion'] = 'failure'
    if change == 'no-jobs': value['jobs'] = []
    if change == 'zero-id': run = value['databaseId'] = 0
    with pytest.raises(ValueError, match='exact source CI'):
        rollout.validate_ci(value, SOURCE, run)
    rollout.validate_ci(ci(), SOURCE, 42)


@pytest.mark.parametrize('change', ['busy', 'running-script', 'fault', 'missing-service'])
def test_quiescent_gate_requires_both_healthy_services_and_idle_launchers(change):
    value = quiet()
    if change == 'busy': value['busy'] = True
    if change == 'running-script': value['scripts']['oom']['state'] = 'running'
    if change == 'fault': value['services']['payment']['delay_ms'] = 950
    if change == 'missing-service': del value['services']['inventory']
    with pytest.raises(ValueError, match='console must be idle'):
        rollout.validate_quiescent(value)
    rollout.validate_quiescent(quiet())


def test_leaf_cas_binds_identity_full_spec_and_preserves_all_other_settings():
    before = controller()
    original = deepcopy(before)
    index, patch = rollout.notifier_patch(before, image_receipt())
    assert before == original and index == 1
    assert [item['path'] for item in patch[:-1]] == [
        '/metadata/uid', '/metadata/resourceVersion', '/metadata/generation', '/spec']
    assert all(item['op'] == 'test' for item in patch[:-1])
    assert patch[-1] == {'op': 'replace', 'path': '/spec/template/spec/containers/1/image', 'value': IMAGE}
    after = deepcopy(before)
    after['spec']['template']['spec']['containers'][index]['image'] = IMAGE
    after['metadata']['generation'] = after['status']['observedGeneration'] = 4
    rollout.verify_rollout(before, after, index, IMAGE)
    after['spec']['template']['spec']['volumes'][0]['persistentVolumeClaim']['claimName'] = 'wrong-models'
    with pytest.raises(ValueError, match='other settings'):
        rollout.verify_rollout(before, after, index, IMAGE)


@pytest.mark.parametrize('change', ['uid', 'base', 'policy', 'missing-container', 'not-ready'])
def test_leaf_patch_refuses_target_base_policy_or_lifecycle_drift(change):
    before = controller()
    if change == 'uid': before['metadata']['uid'] = 'replacement'
    if change == 'base': before['spec']['template']['spec']['containers'][1]['image'] = IMAGE
    if change == 'policy': before['spec']['template']['spec']['containers'][3]['args'] = []
    if change == 'missing-container': before['spec']['template']['spec']['containers'].pop()
    if change == 'not-ready': before['status']['observedGeneration'] = 2
    with pytest.raises(ValueError):
        rollout.notifier_patch(before, image_receipt())


def test_secret_refs_are_allowed_but_inline_credentials_never_enter_artifacts():
    before = controller()
    rollout.validate_safe_spec(before['spec'])
    evidence = rollout.controller_evidence(before)
    assert 'env' not in json.dumps(evidence) and 'spec_sha256' in evidence
    before['spec']['template']['spec']['containers'][1]['env'] = [
        {'name': 'UI_DATABASE_PASSWORD', 'value': 'private-value'}]
    with pytest.raises(ValueError) as error:
        rollout.notifier_patch(before, image_receipt())
    assert 'private-value' not in str(error.value)
    before = controller()
    before['spec']['template']['spec']['containers'][1]['args'] = ['postgresql://user:private-value@db/control']
    with pytest.raises(ValueError, match='userinfo'):
        rollout.validate_safe_spec(before['spec'])


def test_desired_manifest_requires_one_controller_and_preserves_other_documents():
    before = controller()
    desired = deepcopy(before)
    desired['spec']['template']['spec']['containers'][1]['image'] = IMAGE
    other = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'other'}}
    assert rollout.replace_desired_controller([other, before], desired) == [other, desired]
    for docs in ([other], [before, deepcopy(before)], [before, {'kind': 'Secret', 'data': {'password': 'opaque'}}]):
        with pytest.raises(ValueError):
            rollout.replace_desired_controller(docs, desired)


def test_wrong_uid10001_hash_blocks_push_and_image_receipt(tmp_path, monkeypatch, capsys):
    source_files(tmp_path)
    capture = tmp_path / 'controller.json'
    capture.write_text(json.dumps(controller()))
    monkeypatch.setattr(build, 'repo_root', lambda: tmp_path)
    monkeypatch.setattr(build, 'runtime_dir', lambda: tmp_path)
    monkeypatch.setattr('sys.argv', ['build-notifier', '--controller-snapshot', str(capture), '--account-id', ACCOUNT])
    commands = []
    def read(command):
        if command[:3] == ['git', 'rev-parse', 'HEAD']: return SOURCE
        if command[:2] == ['git', 'status']: return ''
        if 'get-caller-identity' in command: return ACCOUNT
        if 'get-login-password' in command: return 'private-build-token'
        if 'run' in command:
            assert command[command.index('--user') + 1] == '10001:10001'
            return '{}'
        pytest.fail('unexpected external read')
    monkeypatch.setattr(build, 'read', read)
    monkeypatch.setattr(build.subprocess, 'run', lambda command, **kwargs: commands.append(command))
    with pytest.raises(ValueError, match='UID10001'):
        build.main()
    assert not any('push' in command for command in commands)
    assert not (tmp_path / 'notifier-image.json').exists()
    assert 'private-build-token' not in capsys.readouterr().out


@pytest.mark.parametrize('blocked', ['ci', 'busy-console'])
def test_rollout_entrypoint_cannot_reach_cluster_when_a_prerequisite_fails(tmp_path, monkeypatch, blocked):
    source_files(tmp_path)
    hashes = build.build_plan(controller(), ACCOUNT, SOURCE, tmp_path)['hashes']
    image = {**image_receipt(), 'hashes': hashes, 'uid10001_readability': 'PASS'}
    (tmp_path / 'notifier-image.json').write_text(json.dumps(image))
    evidence = ci()
    if blocked == 'ci': evidence['headSha'] = 'b' * 40
    (tmp_path / 'console-ci-42.json').write_text(json.dumps(evidence))
    (tmp_path / 'workers-desired-with-oom.yaml').write_text(rollout.yaml.safe_dump_all([controller()]))
    monkeypatch.setattr(rollout, 'repo_root', lambda: tmp_path)
    monkeypatch.setattr(rollout, 'runtime_dir', lambda: tmp_path)
    monkeypatch.setattr('sys.argv', ['rollout-notifier', '--account-id', ACCOUNT, '--ci-run', '42'])
    def read(command):
        if command[0] == 'git': return SOURCE
        if command[0] == 'aws': return ACCOUNT
        pytest.fail('a blocked rollout must not read or patch the cluster')
    class Console:
        def raise_for_status(self): pass
        def json(self): return {**quiet(), 'busy': True}
    monkeypatch.setattr(rollout, 'read', read)
    monkeypatch.setattr(rollout.httpx, 'get', lambda *a, **kw: Console())
    monkeypatch.setattr(rollout, 'kube_args', lambda: pytest.fail('a blocked rollout reached Kubernetes'))
    calls = []
    monkeypatch.setattr(rollout.subprocess, 'run', lambda *a, **kw: calls.append(a))
    with pytest.raises(ValueError, match='exact source CI|console must be idle'):
        rollout.main()
    assert calls == []
    assert not (tmp_path / 'notifier-rollout.json').exists()
