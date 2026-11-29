"""Optional process-only UTC calibration for an operator clock that trails AWS."""
from datetime import datetime, timezone
from functools import lru_cache
import socket
import statistics
import struct
import time


def sample(address):
    packet = bytearray(48)
    packet[0] = 0x23
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(3)
        started = time.time()
        struct.pack_into('!II', packet, 40, int(started) + 2208988800,
                         int((started % 1) * 2 ** 32))
        client.sendto(packet, address)
        data, peer = client.recvfrom(512)
        ended = time.time()
    if (len(data) != 48 or peer != address or data[0] >> 6 == 3
            or data[0] & 7 != 4 or not 1 <= data[1] <= 15
            or data[24:32] != packet[40:48]):
        raise ValueError('invalid Amazon Time Sync response')
    fields = struct.unpack('!12I', data)
    received = fields[8] - 2208988800 + fields[9] / 2 ** 32
    sent = fields[10] - 2208988800 + fields[11] / 2 ** 32
    delay = (ended - started) - (sent - received)
    offset = ((received - started) + (sent - ended)) / 2
    if not 0 <= delay <= .5 or abs(offset) > 30:
        raise ValueError('Amazon Time Sync uncertainty or clock offset exceeds bound')
    return offset


@lru_cache(maxsize=1)
def amazon_clock():
    """Calibrate once per short-lived trigger process; never change the host clock."""
    address = socket.getaddrinfo('time.aws.com', 123, socket.AF_INET, socket.SOCK_DGRAM)[0][4]
    samples = [sample(address) for _ in range(3)]
    if max(samples) - min(samples) > .05:
        raise ValueError('Amazon Time Sync samples disagree')
    offset = statistics.median(samples)
    anchor_utc, anchor_monotonic = time.time() + offset, time.monotonic()
    print(f'Amazon Time Sync calibrated for this process: offset={offset:.3f}s; '
          'source freshness and CAS guards unchanged', flush=True)
    return lambda: datetime.fromtimestamp(anchor_utc + time.monotonic() - anchor_monotonic,
                                         timezone.utc)
