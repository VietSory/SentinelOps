"""Clock calibration is explicit, bounded and cannot authorize an OOM PATCH."""
from datetime import datetime, timezone
import socket
import struct

import pytest

from scripts.demo_console import time_source as source, trigger_oom as oom


class Reply:
    def __init__(self, *, mismatch=False, leap=False, stratum=4):
        self.mismatch, self.leap, self.stratum = mismatch, leap, stratum

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def settimeout(self, value):
        assert value == 3

    def sendto(self, packet, address):
        self.packet, self.address = packet, address

    def recvfrom(self, size):
        data = bytearray(48)
        data[0], data[1] = (0xe4 if self.leap else 0x24), self.stratum
        data[24:32] = self.packet[40:48] if not self.mismatch else b'badreply'
        for position in (32, 40):
            struct.pack_into('!II', data, position, 1004 + 2208988800, 0)
        return data, self.address


@pytest.fixture(autouse=True)
def clear_calibration():
    source.amazon_clock.cache_clear()
    yield
    source.amazon_clock.cache_clear()


def test_ntp_response_offset_accounts_for_network_delay(monkeypatch):
    monkeypatch.setattr(source.socket, 'socket', lambda *a: Reply())
    times = iter([1000., 1000.2])
    monkeypatch.setattr(source.time, 'time', lambda: next(times))
    assert source.sample(('192.0.2.1', 123)) == pytest.approx(3.9)


@pytest.mark.parametrize(('reply', 'started', 'ended'), [
    (Reply(mismatch=True), 1000., 1000.2), (Reply(leap=True), 1000., 1000.2),
    (Reply(stratum=0), 1000., 1000.2), (Reply(), 1000., 1001.),
    (Reply(), 900., 900.2),
])
def test_untrusted_or_uncertain_time_is_rejected(monkeypatch, reply, started, ended):
    monkeypatch.setattr(source.socket, 'socket', lambda *a: reply)
    times = iter([started, ended])
    monkeypatch.setattr(source.time, 'time', lambda: next(times))
    with pytest.raises(ValueError):
        source.sample(('192.0.2.1', 123))


def test_calibration_is_consistent_cached_and_uses_monotonic_elapsed(monkeypatch):
    monkeypatch.setattr(source.socket, 'getaddrinfo', lambda *a: [(None, None, None, None, ('192.0.2.1', 123))])
    offsets = iter([3.56, 3.57, 3.55])
    monkeypatch.setattr(source, 'sample', lambda address: next(offsets))
    monkeypatch.setattr(source.time, 'time', lambda: 1000.)
    monotonic = iter([10., 12., 14.])
    monkeypatch.setattr(source.time, 'monotonic', lambda: next(monotonic))
    clock = source.amazon_clock()
    assert source.amazon_clock() is clock
    assert clock().timestamp() == pytest.approx(1005.56)
    # A later wall-clock correction cannot change this process's UTC progression.
    monkeypatch.setattr(source.time, 'time', lambda: 900.)
    assert clock().timestamp() == pytest.approx(1007.56)


def test_inconsistent_samples_fail_without_a_cached_clock(monkeypatch):
    monkeypatch.setattr(source.socket, 'getaddrinfo', lambda *a: [(None, None, None, None, ('192.0.2.1', 123))])
    offsets = iter([3.5, 3.6, 3.5])
    monkeypatch.setattr(source, 'sample', lambda address: next(offsets))
    with pytest.raises(ValueError, match='samples disagree'):
        source.amazon_clock()
    assert source.amazon_clock.cache_info().currsize == 0


def test_system_clock_is_default_and_does_not_contact_ntp(monkeypatch):
    monkeypatch.delenv('DEMO_CONSOLE_OOM_CLOCK_SOURCE', raising=False)
    monkeypatch.setattr(source, 'amazon_clock', lambda: pytest.fail('unexpected NTP query'))
    assert abs((oom.clock() - datetime.now(timezone.utc)).total_seconds()) < 1


def test_explicit_clock_and_failure_never_fall_back(monkeypatch):
    expected = datetime(2026, 11, 29, tzinfo=timezone.utc)
    monkeypatch.setenv('DEMO_CONSOLE_OOM_CLOCK_SOURCE', 'amazon-time-sync')
    monkeypatch.setattr(source, 'amazon_clock', lambda: lambda: expected)
    assert oom.clock() == expected
    def failed():
        raise socket.timeout('private provider diagnostic')
    monkeypatch.setattr(source, 'amazon_clock', failed)
    with pytest.raises(oom.Blocked, match='calibration failed') as error:
        oom.clock()
    assert 'private provider diagnostic' not in str(error.value)
    monkeypatch.setenv('DEMO_CONSOLE_OOM_CLOCK_SOURCE', 'unknown')
    with pytest.raises(oom.Blocked, match='must be system or amazon-time-sync'):
        oom.clock()
