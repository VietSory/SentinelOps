"""Record when a Payment regression image goes live and when it is rolled back.

Payment images affect Ecommerce only. Education has its own image scenario in
:mod:`scripts.aws_demo.operator_tools.grade_image`.
"""
import asyncio
import subprocess

import httpx

from scripts.demo_console import drills, paired
from scripts.demo_console.app import Settings


async def prepare(mode):
    settings = Settings.from_env()
    if not settings.enabled or not settings.pair_education:
        raise ValueError('paired console must be enabled')
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        if mode == 'reset':
            for name in paired.EDUCATION:
                await paired.read_education(client, name)
        else:
            await paired.require_healthy(client, settings, ('payment',))


async def clear_education():
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        await paired.set_delay(client, Settings.from_env(), tuple(paired.EDUCATION), 0)


async def follow(current, process, *, interval=10):
    """Observe only the bound Deployment. Never approve or roll back an image.

    *current* returns 'faulty', 'good' or None while a rollout is unsettled.
    """
    seen = None

    async def observe():
        nonlocal seen
        try:
            state = await asyncio.to_thread(current)
        except subprocess.CalledProcessError:
            return  # An unreadable cluster is not evidence of a rollback.
        if state == 'faulty' and seen is None:
            drills.script_event('effect', observed={'payment': drills.now()})
            seen = state
        elif state == 'good' and seen == 'faulty':
            drills.script_event('cleared', image_verified=True, observed={'payment': drills.now()})
            seen = state

    while process.returncode is None:
        await observe()
        try:
            await asyncio.wait_for(process.wait(), timeout=interval)
        except asyncio.TimeoutError:
            continue
    # The driver may exit just after a rollback that no poll has seen yet.
    await observe()
    if seen == 'faulty':
        print('Payment still runs the faulty image. Approve its rollback or use Reset demo.', flush=True)


async def run(mode, command, current):
    await prepare(mode)
    process = await asyncio.create_subprocess_exec(*command)
    try:
        await follow(current, process)
    finally:
        # Always hold the console lock until the live driver exits.
        code = await process.wait()
    return code
