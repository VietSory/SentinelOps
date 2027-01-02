"""The published operator path must not repeat the private collector failure."""
import pytest
import subprocess
import sys

from scripts.aws_demo.operator_tools import collect_round, common, start_console
from scripts import check_demo_round


def test_gradual_status_never_reuses_an_older_successful_abrupt_run():
    status = {'deployment': {'state': 'exited', 'returncode': 0},
              'scripts': {'gradual_image': {'state': 'running', 'returncode': None}}}
    assert collect_round.completed(status) is False
    status['scripts']['gradual_image'] = {'state': 'exited', 'returncode': 1}
    with pytest.raises(ValueError, match='gradual driver failed'):
        collect_round.completed(status)
    status['scripts']['gradual_image']['returncode'] = 0
    assert collect_round.completed(status) is True


def test_missing_or_changed_originals_cannot_pass_a_round(monkeypatch):
    monkeypatch.setattr(check_demo_round, 'problems', lambda value: ['first_breach_at'])
    with pytest.raises(ValueError, match='differ'):
        collect_round.validate({'phase': 'recovered', 'round_v2': {}}, {'changed': True})
    with pytest.raises(ValueError, match='first_breach_at'):
        collect_round.validate({'phase': 'recovered', 'round_v2': {}}, {})


def test_round_claim_cannot_override_native_dispatch_evidence(monkeypatch):
    monkeypatch.setattr(check_demo_round, 'problems', lambda value: [])
    value = {'round': 1, 'runner_invocation_id': 'one-run', 'dispatch_count': 1}
    original = {'phase': 'recovered', 'round_v2': value,
                'dispatches_before': 2, 'dispatches_after': 2,
                'telemetry': {'status': 'telemetry_verified'}}
    with pytest.raises(ValueError, match='native dispatch count'):
        collect_round.validate(original, value)
    original['dispatches_after'] = 3
    collect_round.validate(original, value)


def test_context_is_explicit_and_kubeconfig_is_bound_to_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('SENTINELOPS_AWS_RUNTIME', str(tmp_path))
    monkeypatch.delenv('SENTINELOPS_AWS_CONTEXT', raising=False)
    with pytest.raises(ValueError, match='current context is never assumed'):
        common.kube_args()
    monkeypatch.setenv('SENTINELOPS_AWS_CONTEXT', 'demo-context')
    monkeypatch.setenv('SENTINELOPS_AWS_NAMESPACE', 'demo-namespace')
    assert common.kube_args() == ['kubectl', '--kubeconfig', str(tmp_path / 'kubeconfig'),
        '--context', 'demo-context', '-n', 'demo-namespace']
    monkeypatch.setenv('SENTINELOPS_AWS_NAMESPACE', '')
    with pytest.raises(ValueError, match='nonempty Kubernetes namespace'):
        common.kube_args()


def test_wrappers_quote_paths_and_only_bind_an_explicit_command(tmp_path):
    paths = start_console.wrappers(tmp_path, '/a path/python')
    assert set(paths) == {'abrupt', 'gradual', 'reset', 'oom', 'grade'}
    assert "'/a path/python'" in (tmp_path / 'console-gradual.sh').read_text()
    assert 'console_runner gradual' in (tmp_path / 'console-gradual.sh').read_text()
    assert (tmp_path / 'console-grade.sh').read_text().count('operator_tools.grade_image "$@"') == 1
    assert 'approve_runbook' not in ''.join(path.read_text() for path in tmp_path.glob('*.sh'))


def test_optimized_python_cannot_disable_operator_preflight_assertions():
    result = subprocess.run([sys.executable, '-O', '-c',
        'import scripts.aws_demo.operator_tools.common'], cwd=common.repo_root(), capture_output=True, text=True)
    assert result.returncode != 0
    assert 'safety checks require Python without -O' in result.stderr


def test_wrapper_preserves_read_only_checks_and_rejects_unknown_args(tmp_path):
    for path in start_console.wrappers(tmp_path, '/bin/echo').values():
        command = subprocess.check_output(['bash', path], text=True).strip()
        assert subprocess.check_output(['bash', path, '--check'], text=True).strip() == command + ' --check'
        for args in (['--other'], ['--check', '--other']):
            result = subprocess.run(['bash', path, *args], capture_output=True)
            assert result.returncode == 2 and not result.stdout
