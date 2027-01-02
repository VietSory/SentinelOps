"""Mirror a confirmed dev Payment rollout on Education grade reads."""
import asyncio
import subprocess
import time

import httpx

from scripts.demo_console import drills, paired
from scripts.demo_console.app import Settings
from scripts.payment_regression import GRADUAL_DEFAULTS, gradual_delay_ms, gradual_error_pct


def delay_ms(mode, elapsed):
    if mode == 'abrupt':
        return 950 if elapsed >= 130 else 0
    if mode != 'gradual':
        raise ValueError('unsupported scenario')
    return gradual_delay_ms(elapsed, **GRADUAL_DEFAULTS)


async def preflight(client, settings, mode):
    if not settings.enabled or not settings.pair_education:
        raise ValueError('paired console must be enabled')
    if mode == 'reset':
        for name in paired.EDUCATION:
            await paired.read_education(client, name)
    else:
        await paired.require_healthy(client, settings, paired.targets(('payment',)))


async def prepare(mode):
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        await preflight(client, Settings.from_env(), mode)


async def clear_education():
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        await paired.set_delay(client, Settings.from_env(), tuple(paired.EDUCATION), 0)


async def follow(mode, current, process, client, settings, *, clock=time.monotonic, interval=10):
    """Observe only the bound Deployment. Never approve or roll back an image.

    Grades keeps its fault for as long as the faulty Payment image may be live,
    even after the driver exits. Only an observed rollback or Reset clears it.
    """
    started, last, touched, active = None, 0, False, False

    async def observe():
        try:
            return await asyncio.to_thread(current)
        except subprocess.CalledProcessError:
            return active  # An unreadable cluster is not evidence of a rollback.

    try:
        while process.returncode is None:
            active = await observe()
            if not active and started is not None:
                break
            if active and process.returncode is None:
                if started is None:
                    started = clock()
                    drills.script_event('effect', observed={'payment': drills.now()})
                desired = delay_ms(mode, clock() - started)
                if desired != last:
                    touched = True
                    errors = gradual_error_pct(desired, GRADUAL_DEFAULTS['max_ms']) if mode == 'gradual' else 0
                    await paired.set_delay(client, settings, ('grades',), desired, error_pct=errors)
                    last = desired
            try:
                await asyncio.wait_for(process.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
        else:
            # The driver may exit just after a rollback that no poll has seen yet.
            active = await observe()
    finally:
        if touched and active:
            print('Payment still runs the faulty image, so Grades keeps its fault. Use Reset demo to restore both.',
                  flush=True)
        elif touched:
            await paired.set_delay(client, settings, ('grades',), 0)


async def run(mode, command, current):
    settings = Settings.from_env()
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        await preflight(client, settings, mode)
        process = await asyncio.create_subprocess_exec(*command)
        try:
            await follow(mode, current, process, client, settings)
        finally:
            # Always hold the console lock until the live driver exits.
            code = await process.wait()
        return code
