"""The operator wrapper delegates clock and fault guards to the tracked trigger."""
import os
from unittest.mock import patch

import pytest

from scripts.aws_demo.operator_tools import console_oom as adapter


@pytest.fixture(autouse=True)
def isolated_environment():
    with patch.dict(os.environ):
        yield


def test_defaults_bind_the_explicit_runtime_without_enabling_execution(tmp_path, monkeypatch):
    monkeypatch.setenv('SENTINELOPS_AWS_RUNTIME', str(tmp_path))
    monkeypatch.setenv('SENTINELOPS_AWS_CONTEXT', 'reviewed-context')
    for key in ('DEMO_CONSOLE_OOM_CONFIG', 'DEMO_CONSOLE_KUBECONFIG', 'DEMO_CONSOLE_KUBE_CONTEXT',
                'DEMO_CONSOLE_OOM_CLOCK_SOURCE', 'DEMO_CONSOLE_OOM_EXECUTE'):
        monkeypatch.delenv(key, raising=False)
    with patch.object(adapter.trigger_oom, 'main') as main:
        adapter.main()
    main.assert_called_once_with()
    assert os.environ['DEMO_CONSOLE_OOM_CONFIG'] == str(tmp_path / 'oom-console-config.json')
    assert os.environ['DEMO_CONSOLE_KUBECONFIG'] == str(tmp_path / 'kubeconfig')
    assert os.environ['DEMO_CONSOLE_KUBE_CONTEXT'] == 'reviewed-context'
    assert os.environ['DEMO_CONSOLE_OOM_CLOCK_SOURCE'] == 'amazon-time-sync'
    assert 'DEMO_CONSOLE_OOM_EXECUTE' not in os.environ


def test_explicit_clock_selection_is_preserved_and_missing_runtime_blocks(tmp_path, monkeypatch):
    monkeypatch.setenv('SENTINELOPS_AWS_RUNTIME', str(tmp_path))
    monkeypatch.setenv('SENTINELOPS_AWS_CONTEXT', 'reviewed-context')
    monkeypatch.setenv('DEMO_CONSOLE_OOM_CLOCK_SOURCE', 'system')
    with patch.object(adapter.trigger_oom, 'main') as main:
        adapter.main()
    assert os.environ['DEMO_CONSOLE_OOM_CLOCK_SOURCE'] == 'system'
    monkeypatch.delenv('SENTINELOPS_AWS_RUNTIME')
    with patch.object(adapter.trigger_oom, 'main') as main:
        with pytest.raises(ValueError):
            adapter.main()
        main.assert_not_called()
