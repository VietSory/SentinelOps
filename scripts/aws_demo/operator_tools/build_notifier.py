"""Build a notifier-only source overlay without changing base dependencies."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

from sentinelops.remediation.domain import image_digest
from scripts.aws_demo.operator_tools.common import namespace, repo_root, runtime_dir

FILES = {
    'scripts/run_notifier.py': '/opt/sentinelops/scripts/run_notifier.py',
    'src/sentinelops/notifications/__init__.py':
        '/opt/venv/lib/python3.11/site-packages/sentinelops/notifications/__init__.py',
    'src/sentinelops/notifications/events.py':
        '/opt/venv/lib/python3.11/site-packages/sentinelops/notifications/events.py',
}


def read(command):
    return subprocess.check_output(command, cwd=repo_root(), text=True, stderr=subprocess.PIPE).strip()


def ecr_repository(image, account_id):
    """Keep the overlay in the exact repository of the reviewed pinned base."""
    if not re.fullmatch(r'[0-9]{12}', account_id):
        raise ValueError('account ID must contain exactly 12 digits')
    image_digest(image)
    repository = image.split('@', 1)[0]
    registry = repository.split('/', 1)[0]
    match = re.fullmatch(r'(\d{12})\.dkr\.ecr\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?', registry)
    if not match or match.group(1) != account_id or '/' not in repository:
        raise ValueError('pinned base must use ECR in the expected account')
    return repository, registry, match.group(2)


def build_plan(controller, account_id, source, root):
    if not re.fullmatch(r'[0-9a-f]{40}', source):
        raise ValueError('source must be an exact Git SHA')
    metadata = controller['metadata']
    if (metadata['name'] != 'remediation-controller' or metadata['namespace'] != namespace()
            or not metadata.get('uid')):
        raise ValueError('snapshot must identify the reviewed namespaced controller')
    notifiers = [c for c in controller['spec']['template']['spec']['containers'] if c['name'] == 'notifier']
    if len(notifiers) != 1:
        raise ValueError('controller snapshot must have exactly one notifier')
    base = notifiers[0]['image']
    repository, registry, region = ecr_repository(base, account_id)
    hashes = {destination: hashlib.sha256((root / source_file).read_bytes()).hexdigest()
              for source_file, destination in FILES.items()}
    return {'source': source, 'account_id': account_id, 'controller_uid': metadata['uid'],
            'namespace': metadata['namespace'], 'previous_notifier': base,
            'repository': repository, 'registry': registry, 'region': region,
            'tag': 'notifier-' + source[:12], 'hashes': hashes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--controller-snapshot', type=Path, required=True)
    parser.add_argument('--account-id', required=True)
    parser.add_argument('--output', type=Path, help='Default: runtime/notifier-image.json')
    args = parser.parse_args()
    root, work = repo_root(), runtime_dir()
    source = read(['git', 'rev-parse', 'HEAD'])
    if read(['git', 'status', '--porcelain', '--untracked-files=no']):
        raise ValueError('build requires a clean tracked checkout')
    plan = build_plan(json.loads(args.controller_snapshot.read_text()), args.account_id, source, root)
    output = args.output or work / 'notifier-image.json'
    if output.exists():
        raise FileExistsError('image receipt exists; preserve it and select a fresh output path')
    aws = ['aws', '--region', plan['region']]
    if read(aws + ['sts', 'get-caller-identity', '--query', 'Account', '--output', 'text']) != args.account_id:
        raise ValueError('AWS caller account differs from the expected account')
    tagged = plan['repository'] + ':' + plan['tag']
    with tempfile.TemporaryDirectory(prefix='sentinelops-notifier-build-') as directory:
        context = Path(directory) / 'context'
        context.mkdir()
        config = Path(directory) / 'docker'
        config.mkdir()
        for index, source_file in enumerate(FILES):
            (context / str(index)).write_bytes((root / source_file).read_bytes())
        dockerfile = ('FROM ' + plan['previous_notifier'] + '\nARG SOURCE_REVISION\n'
                      'LABEL org.opencontainers.image.revision="${SOURCE_REVISION}"\n')
        for index, destination in enumerate(FILES.values()):
            dockerfile += f'COPY --chown=10001:10001 {index} {destination}\n'
        (context / 'Dockerfile').write_text(dockerfile)
        docker = ['docker', '--config', str(config)]
        token = read(aws + ['ecr', 'get-login-password'])
        subprocess.run(docker + ['login', '--username', 'AWS', '--password-stdin', plan['registry']],
                       input=token, text=True, check=True)
        del token
        subprocess.run(docker + ['build', '--platform', 'linux/amd64', '--progress=plain',
                       '--build-arg', 'SOURCE_REVISION=' + source, '-t', tagged, str(context)], check=True)
        check = ('import hashlib,json;from pathlib import Path;paths=' + repr(list(FILES.values()))
                 + ';print(json.dumps({p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in paths}))')
        actual = json.loads(read(docker + ['run', '--rm', '--network=none', '--user', '10001:10001',
                                          '--entrypoint', 'python', tagged, '-c', check]))
        if actual != plan['hashes']:
            raise ValueError('UID10001 source hash/readability verification failed')
        subprocess.run(docker + ['push', tagged], check=True)
        digest = read(aws + ['ecr', 'describe-images', '--repository-name', plan['repository'].split('/', 1)[1],
                            '--image-ids', 'imageTag=' + plan['tag'], '--query',
                            'imageDetails[0].imageDigest', '--output', 'text'])
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
            raise ValueError('ECR did not return a pinned image digest')
    receipt = {key: plan[key] for key in ('source', 'account_id', 'controller_uid', 'namespace',
                                         'previous_notifier', 'hashes')}
    receipt.update(notifier_image=plan['repository'] + '@' + digest,
                   uid10001_readability='PASS', dependencies='unchanged base layer')
    with output.open('x') as stream:
        json.dump(receipt, stream, indent=2)
    print('NOTIFIER_IMAGE_PINNED')


if __name__ == '__main__':
    main()
