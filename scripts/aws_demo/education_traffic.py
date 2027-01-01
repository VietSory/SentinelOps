"""Continuous read-only demo traffic inside the Education API pod."""
import asyncio
from collections import Counter
from contextlib import closing
from http.client import HTTPConnection, HTTPException
import json
import signal
import time

# Student requests reach the course and grade services. Tuition also reads courses.
ROUTES = (
    (8101, '/v1/student/courses'),
    (8101, '/v1/student/grades'),
    (8104, '/v1/tuition/estimate'),
)


def read(port, path):
    # No proxy, redirects, credentials or retries. Never log student data.
    with closing(HTTPConnection('127.0.0.1', port, timeout=4)) as conn:
        conn.request('GET', path, headers={'User-Agent': 'SentinelOps-education-demo/1', 'X-SentinelOps-Demo': '1'})
        with conn.getresponse() as response:
            response.read(65536)
            return str(response.status)


async def entry(port, path):
    counts = Counter()
    report = time.monotonic() + 30
    while True:
        started = time.monotonic()
        try:
            status = await asyncio.to_thread(read, port, path)
        except (OSError, HTTPException) as exc:
            status = type(exc).__name__
        counts[status] += 1
        now = time.monotonic()
        if now >= report:
            print(json.dumps({'route': path, 'counts': counts}), flush=True)
            counts.clear()
            report = now + 30
        # One outstanding GET per route. Never catch up after a slow response.
        await asyncio.sleep(max(0, started + 1 - now))


async def main():
    task = asyncio.current_task()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    await asyncio.gather(*(entry(port, path) for port, path in ROUTES))


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except asyncio.CancelledError:
        pass
