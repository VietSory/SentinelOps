"""Offline checks for the dev console's short-lived observer renewal."""
import base64
import json
import subprocess
import time
from unittest.mock import Mock

import pytest

from scripts.aws_demo.operator_tools import refresh_observer as job


def token(hours, account='incident-worker', uid='secret-uid', *, now=None):
    claims = {'sub': f'system:serviceaccount:sentinelops-b-actions:{account}',
              'exp': int(time.time() if now is None else now) + hours * 3600, 'kubernetes.io': {'secret': {'uid': uid}}}
    return 'test.' + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode() + '.test'


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(job, 'NS', 'sentinelops-b-actions')
    monkeypatch.setenv('SENTINELOPS_AWS_RUNTIME', str(tmp_path))
    (tmp_path / 'runtime-model.json').write_text(json.dumps({
        'observer_secret': job.SECRET, 'cluster_uid': 'cluster', 'namespace_uid': 'ns'}))
    secret = {'type': 'Opaque', 'metadata': {'name': job.SECRET, 'namespace': job.NS,
              'uid': 'secret-uid', 'resourceVersion': '7'},
              'data': {'token': base64.b64encode(token(-1).encode()).decode(), 'ca.crt': 'ca'}}
    monkeypatch.setattr(job, 'get', Mock(side_effect=[
        {'metadata': {'uid': 'cluster'}}, {'metadata': {'uid': 'ns'}}, secret]))
    monkeypatch.setattr(job, 'call', Mock(return_value=token(24)))
    return secret


def test_rotates_only_expiring_token_with_identity_and_version_guards(runtime, capsys):
    job.main()
    issue, update = job.call.call_args_list
    assert issue.args[0][2:5] == ['create', 'token', 'incident-worker']
    assert '--duration=23h' in issue.args[0]
    assert '--bound-object-uid=secret-uid' in issue.args[0]
    argv, payload = update.args
    assert argv[2:5] == ['patch', 'secret', job.SECRET] and '--patch-file=/dev/stdin' in argv
    assert json.loads(payload) == [
        {'op': 'test', 'path': '/metadata/uid', 'value': 'secret-uid'},
        {'op': 'test', 'path': '/metadata/resourceVersion', 'value': '7'},
        {'op': 'replace', 'path': '/data/token', 'value': base64.b64encode(job.call.return_value.encode()).decode()}]
    assert 'test.' not in str(argv) + str(capsys.readouterr())


def test_fresh_credential_is_untouched(runtime):
    runtime['data']['token'] = base64.b64encode(token(12).encode()).decode()
    assert job.refresh()[0] == 'current'
    job.call.assert_not_called()


@pytest.mark.parametrize('issued', [token(1), token(24, uid='other'), token(24, account='payment-rollback')])
def test_wrong_identity_binding_or_lifetime_never_written(runtime, issued):
    job.call.return_value = issued
    with pytest.raises(ValueError):
        job.refresh()
    job.call.assert_called_once()


def test_conflict_does_not_retry_or_expose_provider_errors(runtime, capsys):
    job.call.side_effect = [token(24), subprocess.CalledProcessError(1, ['patch'], stderr='private')]
    with pytest.raises(SystemExit):
        job.main()
    assert job.call.call_count == 2
    assert 'private' not in str(capsys.readouterr())


@pytest.mark.parametrize('seconds_left, expected', [(7201, 'current'), (7200, 'current'), (7199, 'renewed')])
def test_strict_two_hour_threshold(runtime, monkeypatch, seconds_left, expected):
    now = int(time.time())
    clock = Mock()
    clock.now.return_value.timestamp.return_value = now
    monkeypatch.setattr(job, 'datetime', clock)
    runtime['data']['token'] = base64.b64encode(token(0, now=now + seconds_left).encode()).decode()
    assert job.refresh()[0] == expected
    assert job.call.call_count == (2 if expected == 'renewed' else 0)
