"""Offline boundaries retained from the deployed operator adapter checks."""
from unittest.mock import patch

import pytest

from scripts.aws_demo.operator_tools import console_runner as adapter

DEMO = {key: {'pinned': 'registry.invalid/' + key + '@sha256:' + 'a' * 64}
        for key in ('payment-regression', 'payment-gradual-regression')}


@pytest.fixture(autouse=True)
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('SENTINELOPS_AWS_RUNTIME', str(tmp_path))
    monkeypatch.setenv('SENTINELOPS_AWS_CONTEXT', 'reviewed-context')


def test_commands_require_human_approval_and_both_positive_baseline_gates():
    for mode in ('abrupt', 'gradual'):
        command = adapter.driver_command(mode, DEMO)
        assert '--approve-as' not in command
        assert '--require-quiet-baseline' in command
        assert command[command.index('--rounds') + 1] == '1'
        assert command[command.index('--timeout') + 1] == '1200'
        assert command[command.index('--scenario') + 1] == mode + '-regression'
    gradual = adapter.driver_command('gradual', DEMO)
    assert adapter.json.loads(gradual[gradual.index('--image-params') + 1]) == {
        'max_ms': 1200, 'ramp_s': 600, 'start_delay_s': 60}


def test_check_never_mutates():
    for mode in ('abrupt', 'gradual', 'reset'):
        with patch.object(adapter.sys, 'argv', ['adapter', mode, '--check']), \
             patch.object(adapter, 'preflight', return_value=(None, None, None, None, {'pod': 'test-runner'})), \
             patch.object(adapter, 'reset') as reset, \
             patch.object(adapter.subprocess, 'run') as run:
            adapter.main()
            reset.assert_not_called()
            if mode == 'reset':
                run.assert_not_called()
            else:
                run.assert_called_once_with(adapter.runner_command('test-runner'), check=True, timeout=90)
                assert 'run_runbook_demo.py' not in run.call_args.args[0][-1]


def test_reset_uses_cas_and_never_touches_oom():
    deployment = {'metadata': {'uid': 'u', 'name': 'payment-service', 'resourceVersion': 'r', 'generation': 2},
                  'spec': {'template': {'spec': {'containers': [{'image': 'bad'}]}}}}
    with patch.object(adapter, 'call') as call, \
         patch.object(adapter.subprocess, 'run', side_effect=RuntimeError('stop after image patch')):
        with pytest.raises(RuntimeError):
            adapter.reset(deployment, 0, {'application': 'good'})
        call.assert_called_once()
        args, payload = call.call_args.args
        assert 'payment-service' in args and 'sentinelops-oom-demo' not in args
        operations = adapter.json.loads(payload)
        assert [o['path'] for o in operations[:-1]] == [
            '/metadata/uid', '/metadata/resourceVersion', '/metadata/generation', '/spec']
        assert all(o['op'] == 'test' for o in operations[:-1])
        assert operations[-1]['value'] == 'good'


def test_kubectl_never_uses_an_ambient_context_or_reflects_provider_stderr(tmp_path):
    with patch.object(adapter.subprocess, 'check_output', return_value='{}') as run:
        adapter.call(['get', 'namespace', 'kube-system'])
    command = run.call_args.args[0]
    assert command[:5] == ['kubectl', '--kubeconfig', str(tmp_path / 'kubeconfig'),
                           '--context', 'reviewed-context']
    assert run.call_args.kwargs['stderr'] == adapter.subprocess.PIPE


def test_stale_cluster_uid_blocks_before_any_mutation(tmp_path):
    for name, value in {
        'runtime-model.json': {'cluster_uid': 'expected-cluster'},
        'runtime-images.json': {}, 'demo-images.json': {'images': {}}, 'console-runner.json': {},
    }.items():
        (tmp_path / name).write_text(adapter.json.dumps(value))
    with patch.object(adapter, 'get', return_value={'metadata': {'uid': 'another-cluster'}}), \
         patch.object(adapter.subprocess, 'run') as run:
        with pytest.raises(AssertionError):
            adapter.preflight()
        run.assert_not_called()


def test_driver_reads_private_token_copies_not_the_projected_symlinks():
    # LocalKubernetes rejects the kubelet's projected symlinks; the launcher copies them per run.
    command = adapter.driver_command('abrupt', DEMO)
    for flag in ('--token-file', '--ca-file', '--observer-token-file', '--observer-ca-file'):
        assert command[command.index(flag) + 1].startswith('/tmp/console-credentials/')


def test_read_retries_transport_failure_without_leaking_stderr(capsys):
    failure = adapter.subprocess.CalledProcessError(
        1, ['kubectl'], stderr='sensitive host: context deadline exceeded')
    with patch.object(adapter, 'call', side_effect=[failure, '{"items":[]}']) as call:
        assert adapter.read_resource('pods', '-l', 'app=runner') == {'items': []}
    first, second = call.call_args_list
    assert first == second
    assert first.args[0] == ['-n', adapter.NS, 'get', 'pods', '-l', 'app=runner',
                             '-o', 'json', '--request-timeout=4s']
    output = capsys.readouterr().out
    assert 'Retrying read' in output and 'sensitive host' not in output


@pytest.mark.parametrize('error, attempts, expected', [
    ('secret-host dial tcp: i/o timeout', 8,
     'Kubernetes GET namespace blocked (connection interrupted). Check cluster access.'),
    ('secret-host Client.Timeout exceeded while awaiting headers', 8,
     'Kubernetes GET namespace blocked (connection interrupted). Check cluster access.'),
    ("secret-token aws: [ERROR]: Your session has expired. Please reauthenticate using 'aws login'.", 1,
     'Kubernetes GET namespace blocked (AWS CLI session expired). Run aws login --profile sentinelops in WSL and retry.'),
    ('secret-token ExpiredTokenException: token expired', 1,
     'Kubernetes GET namespace blocked (AWS token expired or unauthorized). Refresh AWS credentials and retry.'),
    ('secret-token error: You must be logged in to the server (Unauthorized)', 1,
     'Kubernetes GET namespace blocked (AWS token expired or unauthorized). Refresh AWS credentials and retry.'),
    ('secret-token Error when retrieving token from sso: Token has expired', 1,
     'Kubernetes GET namespace blocked (AWS token expired or unauthorized). Refresh AWS credentials and retry.'),
    ('secret-user Error from server (Forbidden): namespaces is forbidden', 1,
     'Kubernetes GET namespace blocked (forbidden). Check IAM and RBAC access.'),
    ('secret-detail unexpected exit', 1,
     'Kubernetes GET namespace blocked (kubectl failed). Check cluster access.'),
])
def test_failed_read_stops_before_dispatch(error, attempts, expected, capsys, monkeypatch):
    monkeypatch.setenv('AWS_PROFILE', 'sentinelops')
    failure = adapter.subprocess.CalledProcessError(1, ['kubectl'], stderr=error)
    with patch.object(adapter, 'call', side_effect=failure) as call, pytest.raises(type(failure)):
        adapter.get('namespace', 'kube-system', None)
    assert call.call_count == attempts
    output = capsys.readouterr().out
    assert expected in output
    assert 'secret-' not in output


@pytest.mark.parametrize('profile', [None, 'other'])
def test_login_hint_names_only_the_demo_profile(profile, monkeypatch):
    monkeypatch.delenv('AWS_PROFILE', raising=False)
    if profile:
        monkeypatch.setenv('AWS_PROFILE', profile)
    cause, action, transient = adapter.read_error_message("Your session has expired. Use 'aws login'.")
    assert (cause, action, transient) == ('AWS CLI session expired', 'Run aws login in WSL and retry.', False)


@pytest.mark.parametrize('error', ['run aws sso login', 'the security token included in the request is expired',
                                   'Your session has expired', 'You must be logged in to the server'])
def test_each_auth_error_stops_without_retry(error):
    cause, _, transient = adapter.read_error_message(error)
    assert cause == 'AWS token expired or unauthorized' and not transient


def test_patch_is_never_retried_after_network_timeout():
    failure = adapter.subprocess.CalledProcessError(1, ['kubectl'], stderr='context deadline exceeded')
    with patch.object(adapter.subprocess, 'check_output', side_effect=failure) as run, pytest.raises(type(failure)):
        adapter.call(['patch', 'deployment', 'payment-service'], '{}')
    run.assert_called_once()


@pytest.mark.parametrize('denied', [False, True])
def test_runner_checks_both_identities_before_launch(tmp_path, monkeypatch, denied):
    from unittest.mock import AsyncMock, Mock

    from sentinelops.remediation import domain, kubernetes

    target = tmp_path / 'target.json'
    target.write_text('{}')
    for role in ('payment', 'observer'):
        (tmp_path / role).mkdir()
        (tmp_path / role / 'token').write_text(role)
    clients = {role: AsyncMock() for role in ('payment', 'observer')}
    if denied:
        clients['observer'].require_observer.side_effect = domain.Blocked('kubernetes-rbac-denied')

    def connect(server, target, *, token_file, ca_file):
        assert token_file.stat().st_mode & 0o077 == 0
        return clients[token_file.read_text()]

    monkeypatch.setattr(domain, 'Target', Mock())
    monkeypatch.setattr(kubernetes, 'LocalKubernetes', connect)
    script = adapter.runner_command('runner', 'launched.append(True)')[-1]
    script = script.replace('/etc/sentinelops/remediation/target.json', str(target))
    script = script.replace('/credentials', str(tmp_path))
    launched = []
    if denied:
        with pytest.raises(SystemExit, match='incident-observer-credentials'):
            exec(script, {'launched': launched})
        assert not launched
        clients['observer'].observe.assert_not_awaited()
    else:
        exec(script, {'launched': launched})
        assert launched == [True]
        clients['observer'].observe.assert_awaited_once()
    clients['payment'].observe.assert_awaited_once()
    clients['observer'].require_observer.assert_awaited_once()
    for client in clients.values():
        client.close.assert_awaited_once()


@pytest.mark.parametrize('restore_error', [None, RuntimeError('grades failed')])
def test_reset_recovers_education_after_payment_preflight_failure(monkeypatch, restore_error):
    from scripts.aws_demo.operator_tools import grade_image, paired_image
    from scripts.demo_console import drills

    calls = []
    monkeypatch.setenv('DEMO_CONSOLE_PAIR_EDUCATION', 'true')
    monkeypatch.setattr(adapter.sys, 'argv', ['adapter', 'reset'])
    monkeypatch.setattr(grade_image, 'configured', lambda: True)

    def restore():
        calls.append('restore')
        if restore_error:
            raise restore_error

    async def clear():
        calls.append('clear')

    original = RuntimeError('payment preflight failed')
    with patch.object(adapter, 'preflight', side_effect=original), \
         patch.object(adapter, 'reset') as reset, \
         patch.object(grade_image, 'restore', side_effect=restore), \
         patch.object(paired_image, 'clear_education', side_effect=clear), \
         patch.object(drills, 'script_event') as event:
        with pytest.raises(RuntimeError, match='payment preflight failed') as exc_info:
            adapter.main()
    assert exc_info.value is original
    assert calls == ['restore', 'clear']
    reset.assert_not_called()
    event.assert_not_called()


def test_reset_skips_education_when_lock_is_held(tmp_path, monkeypatch):
    import fcntl
    from scripts.aws_demo.operator_tools import grade_image, paired_image

    monkeypatch.setenv('DEMO_CONSOLE_PAIR_EDUCATION', 'true')
    monkeypatch.setattr(adapter.sys, 'argv', ['adapter', 'reset'])
    monkeypatch.setattr(grade_image, 'configured', lambda: True)
    with (tmp_path / 'console-regression.lock').open('a') as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with patch.object(adapter, 'preflight') as preflight, \
             patch.object(grade_image, 'restore') as restore, \
             patch.object(paired_image, 'clear_education') as clear:
            with pytest.raises(BlockingIOError):
                adapter.main()
    preflight.assert_not_called()
    restore.assert_not_called()
    clear.assert_not_called()


@pytest.mark.parametrize('mode', ['abrupt', 'gradual'])
def test_non_reset_preflight_failure_never_touches_education(mode, monkeypatch):
    from scripts.aws_demo.operator_tools import grade_image, paired_image

    monkeypatch.setenv('DEMO_CONSOLE_PAIR_EDUCATION', 'true')
    monkeypatch.setattr(adapter.sys, 'argv', ['adapter', mode])
    with patch.object(adapter, 'preflight', side_effect=RuntimeError('preflight failed')), \
         patch.object(grade_image, 'restore') as restore, \
         patch.object(paired_image, 'clear_education') as clear:
        with pytest.raises(RuntimeError, match='preflight failed'):
            adapter.main()
    restore.assert_not_called()
    clear.assert_not_called()
