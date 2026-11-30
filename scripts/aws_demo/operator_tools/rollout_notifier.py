"""CAS replace only the notifier image after exact CI and a quiescent preflight."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import subprocess

import httpx
import yaml

from scripts.aws_demo.operator_tools.build_notifier import FILES, ecr_repository
from scripts.aws_demo.operator_tools.common import kube_args, namespace, repo_root, runtime_dir


def read(command):
    return subprocess.check_output(command, text=True, stderr=subprocess.PIPE)


def validate_ci(ci, source, run_id):
    if (not str(run_id).isdigit() or int(run_id) < 1
            or str(ci.get('databaseId')) != str(run_id) or ci.get('headSha') != source
            or ci.get('status') != 'completed' or ci.get('conclusion') != 'success'
            or not ci.get('jobs') or any(job.get('conclusion') != 'success' for job in ci['jobs'])):
        raise ValueError('the exact source CI run and every job must complete successfully')


def validate_quiescent(status):
    if (status.get('busy') is not False or not status.get('scripts')
            or any(item.get('state') not in ('idle', 'exited') for item in status['scripts'].values())
            or set(status.get('services', {})) != {'payment', 'inventory'}
            or any(item.get('ok') is not True or item.get('mode') != 'healthy' or item.get('delay_ms') != 0
                   for item in status['services'].values())):
        raise ValueError('console must be idle and both service fault endpoints healthy')


def validate_safe_spec(spec):
    """Runtime desired manifests may contain Secret references, never inline credentials."""
    pod = spec['template']['spec']
    for container in pod.get('containers', []) + pod.get('initContainers', []):
        for item in container.get('env', []):
            if 'value' in item and re.search(r'PASSWORD|TOKEN|SECRET|CREDENTIAL|DSN|DATABASE_URL|AUTHORIZATION',
                                             item['name'], re.I):
                raise ValueError('credential environment values must use Secret references')
    def visit(value):
        if isinstance(value, dict):
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, str) and re.search(r'[a-z][a-z0-9+.-]*://[^/\s]+@', value, re.I):
            raise ValueError('credential URL userinfo cannot be written to runtime manifests')
    visit(spec)


def notifier_patch(before, image):
    metadata = before['metadata']
    if (metadata['name'] != 'remediation-controller' or metadata['namespace'] != namespace()
            or metadata.get('deletionTimestamp') or metadata['uid'] != image['controller_uid']
            or image['namespace'] != namespace() or before['status'].get('readyReplicas') != 1
            or before['status'].get('observedGeneration') != metadata['generation']):
        raise ValueError('the bound controller must be Ready on its current generation')
    containers = before['spec']['template']['spec']['containers']
    if {c['name'] for c in containers} != {'notifier', 'remediation-controller', 'operator-ui', 'oom-demo-controller'} or len(containers) != 4:
        raise ValueError('the existing four controller containers must be preserved')
    index = next(i for i, container in enumerate(containers) if container['name'] == 'notifier')
    if containers[index]['image'] != image['previous_notifier']:
        raise ValueError('notifier base changed after the build snapshot')
    if any('--policy-enabled' not in container.get('args', []) for container in containers
           if container['name'] in ('remediation-controller', 'oom-demo-controller')):
        raise ValueError('both existing controller policies must remain enabled')
    validate_safe_spec(before['spec'])
    patch = [{'op': 'test', 'path': '/metadata/' + key, 'value': metadata[key]}
             for key in ('uid', 'resourceVersion', 'generation')]
    patch += [{'op': 'test', 'path': '/spec', 'value': before['spec']},
              {'op': 'replace', 'path': f'/spec/template/spec/containers/{index}/image',
               'value': image['notifier_image']}]
    return index, patch


def controller_evidence(controller):
    containers = controller['spec']['template']['spec']['containers']
    return {'metadata': {key: controller['metadata'][key] for key in ('name', 'namespace', 'uid', 'resourceVersion', 'generation')},
            'images': {container['name']: container['image'] for container in containers},
            'policy_enabled': {container['name']: '--policy-enabled' in container.get('args', [])
                               for container in containers
                               if container['name'] in ('remediation-controller', 'oom-demo-controller')},
            'spec_sha256': hashlib.sha256(json.dumps(controller['spec'], sort_keys=True).encode()).hexdigest()}


def verify_rollout(before, after, index, image):
    expected_spec = deepcopy(before['spec'])
    expected_spec['template']['spec']['containers'][index]['image'] = image
    if (after['metadata']['uid'] != before['metadata']['uid'] or after['spec'] != expected_spec
            or after['metadata']['generation'] != before['metadata']['generation'] + 1
            or after['status'].get('readyReplicas') != 1
            or after['status'].get('observedGeneration') != after['metadata']['generation']):
        raise ValueError('notifier rollout changed other settings or is not Ready; inspect before any recovery')


def replace_desired_controller(docs, desired):
    matches = [doc for doc in docs if doc and doc.get('kind') == 'Deployment'
               and doc['metadata']['name'] == 'remediation-controller']
    if len(matches) != 1:
        raise ValueError('workers desired manifest must contain exactly one controller')
    for doc in docs:
        if doc and doc.get('kind') == 'Deployment':
            validate_safe_spec(doc['spec'])
        if doc and doc.get('kind') == 'Secret' and (doc.get('data') or doc.get('stringData')):
            raise ValueError('workers desired manifests must not contain credential Secret data')
    return [desired if doc is matches[0] else doc for doc in docs]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--account-id', required=True)
    parser.add_argument('--ci-run', required=True, type=int)
    parser.add_argument('--ci-receipt', type=Path, help='Default: runtime/console-ci-ID.json')
    parser.add_argument('--image-receipt', type=Path, help='Default: runtime/notifier-image.json')
    parser.add_argument('--output', type=Path, help='Default: runtime/notifier-rollout.json')
    args = parser.parse_args()
    work, root = runtime_dir(), repo_root()
    image = json.loads((args.image_receipt or work / 'notifier-image.json').read_text())
    source = read(['git', '-C', str(root), 'rev-parse', 'HEAD']).strip()
    if image['source'] != source or image['account_id'] != args.account_id:
        raise ValueError('image receipt must bind this source and expected account')
    hashes = {destination: hashlib.sha256((root / source_file).read_bytes()).hexdigest()
              for source_file, destination in FILES.items()}
    if image.get('uid10001_readability') != 'PASS' or image.get('hashes') != hashes:
        raise ValueError('image receipt must contain the verified UID10001 source hashes')
    old_repository, _, region = ecr_repository(image['previous_notifier'], args.account_id)
    new_repository, _, _ = ecr_repository(image['notifier_image'], args.account_id)
    if old_repository != new_repository or image['notifier_image'] == image['previous_notifier']:
        raise ValueError('overlay must be a distinct pinned digest in the original repository')
    ci = json.loads((args.ci_receipt or work / f'console-ci-{args.ci_run}.json').read_text())
    validate_ci(ci, source, args.ci_run)
    output = args.output or work / 'notifier-rollout.json'
    if output.exists():
        raise FileExistsError('rollout receipt exists; preserve it and select a fresh output path')
    docs = list(yaml.safe_load_all((work / 'workers-desired-with-oom.yaml').read_text()))
    replace_desired_controller(docs, None)  # Validate inputs before sending a mutation.
    account = read(['aws', '--region', region, 'sts', 'get-caller-identity', '--query', 'Account', '--output', 'text']).strip()
    if account != args.account_id:
        raise ValueError('AWS caller account differs from the expected account')
    status = httpx.get('http://127.0.0.1:8765/api/status', timeout=12, trust_env=False)
    status.raise_for_status()
    validate_quiescent(status.json())
    kube = kube_args()
    before = json.loads(read(kube + ['get', 'deployment', 'remediation-controller', '-o', 'json']))
    index, patch = notifier_patch(before, image)
    (work / 'controller-before-notifier.json').write_text(json.dumps(controller_evidence(before), indent=2))
    subprocess.run(kube + ['patch', 'deployment', 'remediation-controller', '--type=json', '--patch-file=/dev/stdin'],
                   input=json.dumps(patch), text=True, check=True, capture_output=True)
    subprocess.run(kube + ['rollout', 'status', 'deployment/remediation-controller', '--timeout=300s'], check=True)
    after = json.loads(read(kube + ['get', 'deployment', 'remediation-controller', '-o', 'json']))
    verify_rollout(before, after, index, image['notifier_image'])
    desired = {key: after[key] for key in ('apiVersion', 'kind', 'spec')}
    desired['metadata'] = {key: after['metadata'][key] for key in ('name', 'namespace', 'labels') if key in after['metadata']}
    (work / 'controller-desired-with-oom.yaml').write_text(yaml.safe_dump(desired, sort_keys=False))
    docs = replace_desired_controller(docs, desired)
    (work / 'workers-desired-with-oom.yaml').write_text(yaml.safe_dump_all(docs, sort_keys=False))
    receipt = {'source': source, 'ci_run': args.ci_run, 'generation': after['metadata']['generation'],
               'image': image['notifier_image'], 'other_containers': 'unchanged', 'ready_replicas': 1,
               'before': controller_evidence(before),
               'after': controller_evidence(after),
               'rollback': {'previous_notifier': image['previous_notifier'],
                            'current_notifier': image['notifier_image'], 'notifier_index': index,
                            'automatic_rollback': False}}
    with output.open('x') as stream:
        json.dump(receipt, stream, indent=2)
    print('NOTIFIER_ONLY_ROLLOUT_PASS')


if __name__ == '__main__':
    main()
