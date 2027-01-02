"""AWS console adapters; only an explicit scenario invocation may mutate the demo."""
import argparse
import asyncio
import fcntl
import json
import os
import subprocess
import sys
import time
from uuid import uuid4

import httpx

from scripts.aws_demo.operator_tools.common import kube_args, namespace, runtime_dir
from scripts.payment_regression import GRADUAL_DEFAULTS

NS = namespace()


def call(args, data=None):
    return subprocess.check_output(kube_args(namespaced=False) + args, input=data, text=True,
                                   stderr=subprocess.PIPE, timeout=45)


# Limit retries to GET. A dropped exec or patch may already have changed the cluster.
READ_ATTEMPTS = 8
AUTH_ERRORS = ('expiredtoken', 'token has expired', 'token included in the request is expired',
               'session has expired', 'unauthorized', 'you must be logged in to the server',
               'aws sso login')
FORBIDDEN_ERRORS = ('forbidden',)
TRANSPORT_ERRORS = ('context deadline exceeded', 'i/o timeout', 'tls handshake timeout',
                    'client.timeout exceeded while awaiting headers',
                    'no route to host', 'connection reset by peer', 'connection timed out')


def read_error_message(stderr):
    text = (stderr or '').lower()
    if 'session has expired' in text and 'aws login' in text:
        profile = ' --profile sentinelops' if os.getenv('AWS_PROFILE') == 'sentinelops' else ''
        return 'AWS CLI session expired', f'Run aws login{profile} in WSL and retry.', False
    if any(pattern in text for pattern in AUTH_ERRORS):
        return 'AWS token expired or unauthorized', 'Refresh AWS credentials and retry.', False
    if any(pattern in text for pattern in FORBIDDEN_ERRORS):
        return 'forbidden', 'Check IAM and RBAC access.', False
    if any(pattern in text for pattern in TRANSPORT_ERRORS):
        return 'connection interrupted', 'Check cluster access.', True
    return 'kubectl failed', 'Check cluster access.', False


def read_resource(kind, *args, namespace=NS):
    scope = ['-n', namespace] if namespace else []
    command = scope + ['get', kind, *args, '-o', 'json', '--request-timeout=4s']
    for attempt in range(1, READ_ATTEMPTS + 1):
        try:
            return json.loads(call(command))
        except subprocess.CalledProcessError as exc:
            # Do not echo kubectl stderr, which can contain credentials or internal URLs.
            cause, action, transient = read_error_message(exc.stderr)
            if not transient or attempt == READ_ATTEMPTS:
                print(f'Kubernetes GET {kind} blocked ({cause}). {action}', flush=True)
                raise
            print(f'Kubernetes GET {kind}: connection interrupted. Retrying read {attempt+1}/{READ_ATTEMPTS}.',
                  flush=True)


def get(kind, name, namespace=NS):
    return read_resource(kind, name, namespace=namespace)


def preflight(require_good=True):
    runtime = json.loads((runtime_dir() / 'runtime-model.json').read_text())
    images = json.loads((runtime_dir() / 'runtime-images.json').read_text())
    demo = json.loads((runtime_dir() / 'demo-images.json').read_text())['images']
    runner = json.loads((runtime_dir() / 'console-runner.json').read_text())
    assert get('namespace', 'kube-system', None)['metadata']['uid'] == runtime['cluster_uid']
    assert get('namespace', NS, None)['metadata']['uid'] == runtime['namespace_uid']
    deployment = get('deployment', 'payment-service')
    assert deployment['metadata']['uid'] == runtime['deployment_uids']['payment-service']
    containers = deployment['spec']['template']['spec']['containers']
    index = next(i for i, c in enumerate(containers) if c['name'] == 'payment')
    image = containers[index]['image']
    allowed = {images['application'], demo['payment-regression']['pinned'],
               demo['payment-gradual-regression']['pinned']}
    assert image in allowed
    if require_good:
        assert image == images['application'], 'Reset Payment before starting another regression'
        assert deployment['status'].get('observedGeneration') == deployment['metadata']['generation']
        assert deployment['status'].get('readyReplicas') == deployment['spec']['replicas'] == 1
    controller = get('deployment', 'remediation-controller')
    assert controller['status'].get('readyReplicas') == 1
    assert controller['status'].get('observedGeneration') == controller['metadata']['generation']
    args = controller['spec']['template']['spec']['containers'][0]['args']
    assert args[args.index('--health-stream') + 1] == runtime['health_stream']
    assert args[args.index('--source-store') + 1] == '/artifacts/health'
    assert '--policy-enabled' in args
    # The runner Deployment may replace its Pod; resolve the single live Pod on every call.
    assert get('deployment', runner['deployment'])['metadata']['uid'] == runner['deployment_uid']
    pods = [pod for pod in read_resource('pods', '-l', 'app=' + runner['deployment'])['items']
            if pod['metadata'].get('deletionTimestamp') is None and pod['status'].get('phase') == 'Running']
    assert len(pods) == 1, 'expected exactly one running console runner Pod'
    pod = pods[0]
    runner['pod'] = pod['metadata']['name']
    assert any(c['type'] == 'Ready' and c['status'] == 'True' for c in pod['status']['conditions'])
    assert pod['spec']['containers'][0]['image'] == images['control-plane']
    env = {e['name']: e for e in pod['spec']['containers'][0]['env']}
    assert env['HEALTH_ROOT']['value'] == '/artifacts/health'
    stream = get('configmap', 'sentinelops-workers-runtime')['data']['SENTINELOPS_HEALTH_STREAM']
    assert stream == runtime['health_stream']
    target = json.loads(get('configmap', 'sentinelops-remediation-kubernetes')['data']['target.json'])
    assert target['deployment_uid'] == runtime['deployment_uids']['payment-service']
    assert target['cluster_uid'] == runtime['cluster_uid']
    return deployment, index, images, demo, runner


def replace_image(deployment, index, image, *, namespace=NS):
    """Compare-and-swap one container image, then wait for the rollout. Never retried."""
    patch = [{'op': 'test', 'path': '/metadata/' + field, 'value': deployment['metadata'][field]}
             for field in ('uid', 'resourceVersion', 'generation')]
    patch += [{'op': 'test', 'path': '/spec', 'value': deployment['spec']},
              {'op': 'replace', 'path': f'/spec/template/spec/containers/{index}/image', 'value': image}]
    name = deployment['metadata']['name']
    call(['-n', namespace, 'patch', 'deployment', name, '--type=json',
          '--patch-file=/dev/stdin'], json.dumps(patch))
    subprocess.run(kube_args(namespaced=False) + ['-n', namespace, 'rollout', 'status', 'deployment/' + name,
                          '--timeout=180s'], check=True, timeout=190)


def reset(deployment, index, images):
    """Only an explicit Reset click restores Payment and clears HTTP faults."""
    if deployment['spec']['template']['spec']['containers'][index]['image'] != images['application']:
        replace_image(deployment, index, images['application'])
    # Service forwards reconnect after rollout. A failed request remains visible; never retry a POST.
    for service, port in [('payment', 18081), ('inventory', 18082)]:
        runtime = json.loads((runtime_dir() / 'runtime-model.json').read_text())
        assert get('deployment', service + '-service')['metadata']['uid'] == runtime['deployment_uids'][service + '-service']
        with httpx.Client(timeout=10, trust_env=False) as client:
            url = f'http://127.0.0.1:{port}/internal/faults'
            for attempt in range(30):
                try:
                    state = client.get(url)
                    state.raise_for_status()
                    break
                except httpx.HTTPError:
                    if attempt == 29:
                        raise
                    time.sleep(1)
            assert state.json()['service'] == service + '-service'
            response = client.post(url, json={'mode': 'healthy', 'delay_ms': 0})
            response.raise_for_status()
            final = client.get(url)
            final.raise_for_status()
            assert final.json()['mode'] == 'healthy' and final.json()['delay_ms'] == 0
    print('RESET_VERIFIED; OOM recovery still requires owner Approve', flush=True)


def driver_command(mode, demo):
    scenario = 'abrupt-regression' if mode == 'abrupt' else 'gradual-regression'
    key = 'payment-regression' if mode == 'abrupt' else 'payment-gradual-regression'
    parameters = (['--image-params', json.dumps(GRADUAL_DEFAULTS)]
                  if mode == 'gradual' else [])
    return ['python', '-u', '/opt/demo/run_runbook_demo.py', '--rounds', '1', '--timeout', '1200',
            '--poll-seconds', '5', '--regression-image', demo[key]['pinned'], '--scenario', scenario,
            '--prometheus', f'http://prometheus.{NS}.svc.cluster.local:9090',
            '--server', 'https://kubernetes.default.svc', '--environment', 'dev',
            '--source-store', '/artifacts/health', '--review-store', '/artifacts/review',
            '--store', '/artifacts/remediation', '--deployment-change-store', '/artifacts/deployment-changes',
            '--target', '/etc/sentinelops/remediation/target.json', '--token-file', '/tmp/console-credentials/payment/token',
            '--ca-file', '/tmp/console-credentials/payment/ca.crt', '--observer-token-file', '/tmp/console-credentials/observer/token',
            '--observer-ca-file', '/tmp/console-credentials/observer/ca.crt', '--kill-switch', '/artifacts/remediation/KILL_SWITCH',
            '--output', '/tmp/console-' + uuid4().hex] + parameters + (
                ['--require-quiet-baseline'] if mode in ('abrupt', 'gradual') else [])


# Run with the pod's own identities. The host's successful GETs do not verify either mount.
RUNNER_CHECK = """import asyncio, json, shutil, tempfile
from pathlib import Path
from sentinelops.remediation.domain import Blocked, KubernetesUnavailable, Target
from sentinelops.remediation.kubernetes import LocalKubernetes

async def check():
    target = Target(**json.loads(Path('/etc/sentinelops/remediation/target.json').read_text()))
    for role in ('payment', 'observer'):
        source = Path('/credentials') / role
        with tempfile.NamedTemporaryFile() as token:
            try:
                with (source / 'token').open('rb') as mounted:
                    shutil.copyfileobj(mounted, token)
                token.flush()
                client = LocalKubernetes('https://kubernetes.default.svc', target,
                                         token_file=Path(token.name), ca_file=source / 'ca.crt')
                try:
                    if role == 'observer':
                        await client.require_observer()
                    await client.observe()
                finally:
                    await client.close()
            except (Blocked, KubernetesUnavailable, OSError, ValueError) as exc:
                hint = 'Check incident-observer-credentials and read-only access.' if role == 'observer' else 'Check the Payment service account.'
                raise SystemExit(f'Runner {role} access check failed ({type(exc).__name__}). {hint} No regression started.') from None

asyncio.run(check())
"""


def runner_command(pod, launcher='', *args):
    return kube_args(namespaced=False) + [
        '-n', NS, 'exec', pod, '-c', 'runner', '--', 'python', '-c', RUNNER_CHECK + launcher, *args]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['abrupt', 'gradual', 'reset'])
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    print('Checking Kubernetes access and deployment state. No changes requested yet.', flush=True)
    pair = os.environ.get('DEMO_CONSOLE_PAIR_EDUCATION', '').lower() == 'true'
    if pair:
        from scripts.aws_demo.operator_tools import paired_image
    if args.check or args.mode != 'reset':
        deployment, index, images, demo, runner = preflight(require_good=args.mode != 'reset')
        if pair and args.check:
            asyncio.run(paired_image.prepare(args.mode))
        if args.check:
            if args.mode != 'reset':
                subprocess.run(runner_command(runner['pod']), check=True, timeout=90)
            print('READ_ONLY_PREFLIGHT_PASS; no driver, fault, reset or approval invoked')
            return
    with (runtime_dir() / 'console-regression.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.mode == 'reset':
            payment_error = None
            try:
                deployment, index, images, demo, runner = preflight(require_good=False)
                reset(deployment, index, images)
                if pair:
                    from scripts.demo_console import drills
                    drills.script_event('cleared', image_verified=True,
                                        observed={'payment': drills.now(), 'inventory': drills.now()})
            except BaseException as exc:
                payment_error = exc
                raise
            finally:
                # A failed Payment preflight or reset must not leave Education faulty.
                if pair:
                    from scripts.aws_demo.operator_tools import grade_image
                    try:
                        try:
                            if grade_image.configured():
                                grade_image.restore()
                        finally:
                            asyncio.run(paired_image.clear_education())
                    except Exception as exc:
                        print('Education reset blocked: ' + type(exc).__name__ +
                              '; check Grades and Courses manually', flush=True)
                        if payment_error is None:
                            raise
            return
        # Fixed Python launcher binds secrets from pod env without reflecting them in argv/logs.
        launcher = '''import fcntl, os, shutil, subprocess, sys
with open('/tmp/console-driver.lock', 'w') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    # The driver requires owned 0600 regular files; copy the kubelet-rotated tokens fresh per run.
    os.umask(0o077)
    for part in ('payment', 'observer'):
        target = os.path.join('/tmp/console-credentials', part)
        os.makedirs(target, mode=0o700, exist_ok=True)
        for name in ('token', 'ca.crt'):
            shutil.copyfile(os.path.join('/credentials', part, name), os.path.join(target, name) + '.new')
            os.replace(os.path.join(target, name) + '.new', os.path.join(target, name))
    command = sys.argv[1:] + ['--health-stream', os.environ['HEALTH_STREAM'],
        '--ledger-ref', os.environ['SENTINELOPS_KNOWN_GOOD_LEDGER_REF'],
        '--approved-by', os.environ['SENTINELOPS_KNOWN_GOOD_APPROVED_BY']]
    print('Starting one regression. Owner Approve required for remediation. No automatic rollback.', flush=True)
    raise SystemExit(subprocess.call(command))
'''
        command = runner_command(runner['pod'], launcher, *driver_command(args.mode, demo))
        if pair:
            variant = 'payment-regression' if args.mode == 'abrupt' else 'payment-gradual-regression'

            def current():
                live = get('deployment', 'payment-service')
                assert live['metadata']['uid'] == deployment['metadata']['uid']
                container = live['spec']['template']['spec']['containers'][index]
                assert container['name'] == 'payment'
                status = live['status']
                if not (status.get('observedGeneration') == live['metadata']['generation']
                        and status.get('replicas') == status.get('availableReplicas') == 1
                        and status.get('updatedReplicas') == status.get('readyReplicas') == 1):
                    return None
                return {demo[variant]['pinned']: 'faulty', images['application']: 'good'}.get(container['image'])

            raise SystemExit(asyncio.run(paired_image.run(args.mode, command, current)))
        raise SystemExit(subprocess.run(command).returncode)


if __name__ == '__main__':
    try:
        main()
    except (AssertionError, OSError, ValueError, subprocess.SubprocessError, httpx.HTTPError) as exc:
        print('Console adapter blocked: ' + type(exc).__name__ + '; no automatic recovery attempted', flush=True)
        sys.exit(1)
