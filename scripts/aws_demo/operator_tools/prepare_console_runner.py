"""Prepare the source one-round driver in an idle pod; never invoke a fault."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

import yaml

from scripts.aws_demo.operator_tools.common import kube_args, namespace, repo_root, runtime_dir
from scripts.aws_demo.validate_k8s import SPEC_ENV, validate_files
from sentinelops.remediation.domain import image_digest


def render(name, images, runtime):
    if not isinstance(name, str) or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,54}[a-z0-9])?', name):
        raise ValueError('runner name must be an explicit DNS label of at most 56 characters')
    image_digest(images['control-plane'])
    root = repo_root()
    driver = (root / 'scripts/run_runbook_demo.py').read_text()
    checker = (root / 'scripts/check_risk_quiet.py').read_text()
    assert "parser.add_argument('--approve-as'" in driver
    config = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {
        'name': name + '-script', 'namespace': namespace()},
        'data': {'run_runbook_demo.py': driver, 'check_risk_quiet.py': checker}}
    job = yaml.safe_load((root / 'scripts/aws_demo/demo-runner.yaml').read_text())
    job['metadata'].update(name=name, namespace=namespace())
    claims = {'health-artifacts': runtime['health_store_claim'],
        'review-artifacts': runtime['known_good_store_claim'],
        'deployment-change-artifacts': runtime['deployment_change_store_claim'],
        'remediation-artifacts': runtime['remediation_store_claim']}
    pod = job['spec']['template']['spec']
    for container in pod['containers'] + pod['initContainers']:
        container['image'] = images['control-plane']
    for item in pod['containers'][0]['env']:
        if item['name'] == 'HEALTH_ROOT':
            item['value'] = '/artifacts/health'
    for volume in pod['volumes']:
        if 'persistentVolumeClaim' in volume:
            volume['persistentVolumeClaim']['claimName'] = claims[volume['persistentVolumeClaim']['claimName']]
        if volume['name'] == 'driver':
            volume['configMap']['name'] = config['metadata']['name']
    return [config, deployment(name, job)], hashlib.sha256(driver.encode()).hexdigest()


def deployment(name, job):
    """A Job dies at its 4h deadline and its init-copied token expires with it.

    The console runner is a single-replica Deployment instead: no deadline, and the
    containers read the kubelet-rotated projected token directly.
    """
    pod = job['spec']['template']
    spec = pod['spec']
    labels = {**pod['metadata'].get('labels', {}), 'app': name}
    pod['metadata']['labels'] = labels
    spec.pop('activeDeadlineSeconds', None)
    spec.pop('initContainers', None)
    spec['restartPolicy'] = 'Always'
    runner = spec['containers'][0]
    runner['command'] = ['sleep', 'infinity']
    runner['volumeMounts'] = [m for m in runner['volumeMounts'] if m['name'] != 'credentials'] + [
        {'name': 'payment-token', 'mountPath': '/credentials/payment', 'readOnly': True},
        {'name': 'observer-token', 'mountPath': '/credentials/observer', 'readOnly': True}]
    spec['volumes'] = [v for v in spec['volumes'] if v['name'] != 'credentials']
    metadata = {k: job['metadata'][k] for k in ('name', 'namespace')}
    metadata['labels'] = labels
    return {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': metadata,
            'spec': {'replicas': 1, 'strategy': {'type': 'Recreate'},
                     'selector': {'matchLabels': {'app': name}}, 'template': pod}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', default=os.environ.get('SENTINELOPS_CONSOLE_RUNNER_NAME'),
                        help='new explicit runner Deployment name; an existing one is never replaced')
    parser.add_argument('--k8s-schema', type=Path,
                        help=f'Path to pinned Kubernetes 1.36.0 swagger.json (or set {SPEC_ENV})')
    args = parser.parse_args()
    if not args.name:
        parser.error('--name or SENTINELOPS_CONSOLE_RUNNER_NAME is required')
    work = runtime_dir()
    runtime = json.loads((work / 'runtime-model.json').read_text())
    documents, driver_hash = render(args.name,
        json.loads((work / 'runtime-images.json').read_text()),
        runtime)
    for name, expected in (('kube-system', runtime['cluster_uid']), (namespace(), runtime['namespace_uid'])):
        actual = json.loads(subprocess.check_output(kube_args(namespaced=False) +
            ['get', 'namespace', name, '-o', 'json'], text=True, stderr=subprocess.PIPE, timeout=30))
        assert actual['metadata']['uid'] == expected, 'runner target cluster/namespace UID differs'
    path = work / 'console-runner.yaml'
    path.write_text(yaml.safe_dump_all(documents, sort_keys=False))
    validate_files([path], spec_path=args.k8s_schema)
    kube = kube_args()
    subprocess.run(kube + ['create', '-f', str(path)], check=True)
    subprocess.run(kube + ['rollout', 'status', 'deployment/' + args.name, '--timeout=300s'], check=True)
    runner = json.loads(subprocess.check_output(kube + ['get', 'deployment', args.name, '-o', 'json'], text=True))
    (work / 'console-runner.json').write_text(json.dumps({'deployment': args.name,
        'deployment_uid': runner['metadata']['uid'],
        'source': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo_root(), text=True).strip(),
        'driver_sha256': driver_hash, 'fault_started': False, 'automatic_approval': False}, indent=2))
    print('IDLE_CONSOLE_RUNNER_READY; no driver, fault or approval invoked', flush=True)

if __name__ == '__main__':
    main()
