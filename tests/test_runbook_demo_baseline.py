"""A dirty baseline blocks the rehearsal before any database or Kubernetes action."""
import asyncio
from types import SimpleNamespace

import pytest

from scripts import check_risk_quiet as quiet, run_runbook_demo as demo


class Source:
    def __init__(self, *, dirty=False):
        self.dirty, self.closed, self.queries = dirty, False, []
        self.client = self

    def close(self):
        self.closed = True

    def query(self, expression):
        self.queries.append(expression)
        if 'episode_active' in expression:
            return 1. if self.dirty and 'payment-service' in expression else 0.
        if 'changes(' in expression:
            return 60.
        return 1.


def test_dirty_history_blocks_before_database_or_deployment(monkeypatch, capsys):
    source = Source(dirty=True)
    monkeypatch.setattr(quiet, 'Prometheus', lambda endpoint: source)
    monkeypatch.setattr(demo.asyncpg, 'create_pool', lambda **kw: pytest.fail('must not initialize a database'))
    args = SimpleNamespace(require_quiet_baseline=True, prometheus='http://127.0.0.1:9090',
                           reject_run=False, kill_switch_run=False, failed_verify_run=False)
    with pytest.raises(ValueError, match='sixty-minute quiet baseline'):
        asyncio.run(demo.run(args))
    assert source.closed
    assert 'payment-service: warning episode during the healthy window' in capsys.readouterr().out
    assert any('[60m]' in query for query in source.queries)


def test_healthy_gate_passes_with_unchanged_checker_and_closes_client(monkeypatch, capsys):
    source = Source()
    monkeypatch.setattr(quiet, 'Prometheus', lambda endpoint: source)
    demo.require_quiet_baseline('http://127.0.0.1:9090')
    assert source.closed
    assert len(source.queries) == 9
    assert 'no regression deployed yet' in capsys.readouterr().out


@pytest.mark.parametrize('mode', ['reject_run', 'kill_switch_run', 'failed_verify_run'])
def test_negative_modes_cannot_accidentally_require_a_positive_baseline(mode):
    args = SimpleNamespace(require_quiet_baseline=True, prometheus='http://127.0.0.1:9090',
                           reject_run=False, kill_switch_run=False, failed_verify_run=False)
    setattr(args, mode, True)
    with pytest.raises(ValueError, match='positive rehearsals only'):
        asyncio.run(demo.run(args))


def test_baseline_gate_requires_its_endpoint():
    with pytest.raises(ValueError, match='explicit Prometheus endpoint'):
        asyncio.run(demo.run(SimpleNamespace(require_quiet_baseline=True)))
