"""Offline bootstrap cleanup and exact node-read scope; never contact AWS."""
import json
from unittest.mock import patch

import pytest

from scripts.aws_demo.operator_tools import bind_console_nodes as bind

NODES = ['node-a', 'node-b']
ENDPOINT = 'https://reviewed-cluster.example.invalid'
OPTIONS = {'cluster_name': 'reviewed-cluster', 'principal_arn': 'arn:aws:iam::000000000000:user/operator',
           'region': 'reviewed-region'}


@pytest.fixture(autouse=True)
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('SENTINELOPS_AWS_RUNTIME', str(tmp_path))
    monkeypatch.setenv('SENTINELOPS_AWS_CONTEXT', 'reviewed-context')
    (tmp_path / 'runtime-model.json').write_text(json.dumps({'cluster_uid': 'reviewed-cluster-uid'}))


def role():
    return {'metadata': {'name': bind.POLICY}, 'rules': [{'apiGroups': [''], 'resources': ['nodes'],
        'resourceNames': list(NODES), 'verbs': ['get']}]}


def test_default_renders_offline_without_bootstrap_or_kubectl(tmp_path, monkeypatch):
    monkeypatch.setattr('sys.argv', ['bind-nodes', '--operator-username', 'reviewed-operator',
                                   '--node-name', 'node-a', '--node-name', 'node-b'])
    with patch.object(bind.subprocess, 'run') as run, patch.object(bind.subprocess, 'check_output') as read:
        bind.main()
        run.assert_not_called()
        read.assert_not_called()
    value = json.loads((tmp_path / 'console-node-read.json').read_text())
    assert value['subjects'] == [{'kind': 'User', 'apiGroup': 'rbac.authorization.k8s.io',
                                 'name': 'reviewed-operator'}]
    assert value['roleRef'] == {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'ClusterRole', 'name': bind.POLICY}


def test_apply_requires_explicit_cloud_scope(monkeypatch):
    monkeypatch.setattr('sys.argv', ['bind-nodes', '--operator-username', 'reviewed-operator',
                                   '--node-name', 'node-a', '--apply'])
    with patch.object(bind.subprocess, 'run') as run, pytest.raises(SystemExit) as error:
        bind.main()
    assert error.value.code == 2
    run.assert_not_called()


def test_existing_admin_is_not_touched_or_revoked():
    existing = {'associatedAccessPolicies': [{'policyArn': bind.ADMIN_POLICY}]}
    def read(command, **kwargs):
        return ENDPOINT if 'describe-cluster' in command or 'config' in command else json.dumps(existing)
    with patch.object(bind.subprocess, 'check_output', side_effect=read), \
         patch.object(bind.subprocess, 'run') as run:
        with pytest.raises(ValueError, match='pre-existing access'):
            bind.apply_binding(bind.render_binding(NODES, 'operator'), NODES, **OPTIONS)
        run.assert_not_called()


@pytest.mark.parametrize('failure', ['create', 'role-scope', None])
def test_temporary_admin_is_revoked_on_success_or_failure(failure):
    observed = role()
    if failure == 'role-scope':
        observed['rules'][0]['verbs'].append('patch')
    def read(command, **kwargs):
        if 'describe-cluster' in command or 'config' in command:
            return ENDPOINT
        if command[0] == 'aws':
            return json.dumps({'associatedAccessPolicies': []})
        if 'namespace' in command:
            return json.dumps({'metadata': {'uid': 'reviewed-cluster-uid'}})
        return json.dumps(observed)
    def run(command, **kwargs):
        if command[0] == 'kubectl' and 'create' in command and 'auth' not in command and failure == 'create':
            raise bind.subprocess.CalledProcessError(1, command)
        return bind.subprocess.CompletedProcess(command, 0, stdout='yes')
    with patch.object(bind.subprocess, 'check_output', side_effect=read), \
         patch.object(bind.subprocess, 'run', side_effect=run) as execute:
        if failure:
            with pytest.raises((ValueError, bind.subprocess.CalledProcessError)):
                bind.apply_binding(bind.render_binding(NODES, 'operator'), NODES, **OPTIONS)
        else:
            bind.apply_binding(bind.render_binding(NODES, 'operator'), NODES, **OPTIONS)
    commands = [call.args[0] for call in execute.call_args_list]
    assert 'associate-access-policy' in commands[0]
    assert 'disassociate-access-policy' in commands[-1]
    creations = [command for command in commands if command[0] == 'kubectl' and 'create' in command and 'auth' not in command]
    assert len(creations) == (0 if failure == 'role-scope' else 1)


def test_context_pointing_at_another_cluster_cannot_grant_bootstrap_admin():
    def read(command, **kwargs):
        if 'describe-cluster' in command or 'config' in command:
            return ENDPOINT
        return json.dumps({'associatedAccessPolicies': []} if command[0] == 'aws' else
                          {'metadata': {'uid': 'another-cluster'}})
    with patch.object(bind.subprocess, 'check_output', side_effect=read), \
         patch.object(bind.subprocess, 'run') as run:
        with pytest.raises(ValueError, match='cluster UID differs'):
            bind.apply_binding(bind.render_binding(NODES, 'operator'), NODES, **OPTIONS)
        run.assert_not_called()


@pytest.mark.parametrize('configured', ['https://another-cluster.example.invalid', ''])
def test_aws_cluster_scope_must_match_the_configured_endpoint_before_any_grant(configured):
    def read(command, **kwargs):
        if 'describe-cluster' in command:
            assert '--region' in command and OPTIONS['cluster_name'] in command
            return ENDPOINT
        assert 'config' in command and '--minify' in command and '--raw' not in command
        assert command[-1] == 'jsonpath={.clusters[0].cluster.server}'
        return configured
    with patch.object(bind.subprocess, 'check_output', side_effect=read), \
         patch.object(bind.subprocess, 'run') as run:
        with pytest.raises(ValueError, match='AWS cluster endpoint differs'):
            bind.apply_binding(bind.render_binding(NODES, 'operator'), NODES, **OPTIONS)
        run.assert_not_called()
