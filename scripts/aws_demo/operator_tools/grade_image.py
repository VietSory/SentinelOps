"""Deploy or restore the Grades regression image on the dev Education workload.

The binding file grade-image.json in the runtime directory names the exact
Deployment UID and both digests. All Education services share one Pod, so each
image change restarts the whole workload briefly.
"""
import argparse
import asyncio
import fcntl
import json
import subprocess
import sys

import httpx

from scripts.aws_demo.operator_tools import console_runner as kube
from scripts.aws_demo.operator_tools.common import runtime_dir
from scripts.demo_console import drills, paired
from scripts.demo_console.app import Settings
from sentinelops.remediation.domain import image_digest

NAMESPACE = 'sentinelops-education'
DEPLOYMENT, CONTAINER = 'student-api', 'grade-service'


def configured():
    return (runtime_dir() / 'grade-image.json').is_file()


def load():
    binding = json.loads((runtime_dir() / 'grade-image.json').read_text())
    runtime = json.loads((runtime_dir() / 'runtime-model.json').read_text())
    assert set(binding) == {'deployment_uid', 'good', 'faulty'} and binding['good'] != binding['faulty']
    image_digest(binding['good'])
    image_digest(binding['faulty'])
    assert kube.get('namespace', 'kube-system', None)['metadata']['uid'] == runtime['cluster_uid']
    deployment = kube.get('deployment', DEPLOYMENT, NAMESPACE)
    assert deployment['metadata']['uid'] == binding['deployment_uid']
    containers = deployment['spec']['template']['spec']['containers']
    index, = [i for i, c in enumerate(containers) if c['name'] == CONTAINER]
    assert containers[index]['image'] in (binding['good'], binding['faulty'])
    return binding, deployment, index


def switch(deployment, index, image):
    if deployment['spec']['template']['spec']['containers'][index]['image'] != image:
        kube.replace_image(deployment, index, image, namespace=NAMESPACE)
    live = kube.get('deployment', DEPLOYMENT, NAMESPACE)
    status = live['status']
    assert live['metadata']['uid'] == deployment['metadata']['uid']
    assert live['spec']['template']['spec']['containers'][index]['image'] == image
    assert status.get('observedGeneration') == live['metadata']['generation']
    assert status.get('replicas') == status.get('availableReplicas') == 1
    assert status.get('updatedReplicas') == status.get('readyReplicas') == 1


async def wait_reachable(names=tuple(paired.EDUCATION), *, attempts=30, pause=2):
    """The loopback connection ends with the old Pod and reconnects to the new one."""
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        for attempt in range(attempts):
            try:
                for name in names:
                    await paired.read_education(client, name)
                return
            except (httpx.HTTPError, ValueError):
                if attempt == attempts - 1:
                    raise
                await asyncio.sleep(pause)


def restore():
    """Called only by an explicit Reset demo."""
    binding, deployment, index = load()
    switch(deployment, index, binding['good'])
    asyncio.run(wait_reachable())
    drills.script_event('cleared', image_verified=True, observed={'grades': drills.now()})
    print('Grades image restored', flush=True)


async def require_healthy():
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        await paired.require_healthy(client, Settings.from_env(), ('grades',))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    print('Checking the Education deployment. No changes requested yet.', flush=True)
    with (runtime_dir() / 'console-regression.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        binding, deployment, index = load()
        container = deployment['spec']['template']['spec']['containers'][index]
        assert container['image'] == binding['good'], 'Reset demo before starting another Grades regression'
        assert deployment['status'].get('readyReplicas') == deployment['spec']['replicas'] == 1
        asyncio.run(require_healthy())
        if args.check:
            print('READ_ONLY_PREFLIGHT_PASS; no image change requested')
            return
        print('Deploying Grades v2. Education restarts briefly.', flush=True)
        switch(deployment, index, binding['faulty'])
        drills.script_event('effect', observed={'grades': drills.now()})
        asyncio.run(wait_reachable())
    print('Grades v2 is live. Delay starts after 1 minute, HTTP 503 after 7 min 40 s. '
          'Education stays faulty until Reset demo.', flush=True)


if __name__ == '__main__':
    try:
        main()
    except (AssertionError, OSError, ValueError, subprocess.SubprocessError, httpx.HTTPError) as exc:
        print('Grades adapter blocked: ' + type(exc).__name__ + '. Check the deployed image before retrying.', flush=True)
        sys.exit(1)
