"""Render the bounded OOM sidecar and its RBAC from a captured controller.

Offline only: no cluster calls, Secret reads, apply or approval. The guarded JSON
patch preserves controller settings and the authenticated operator UI. Enabling
the new incident source also requires an explicitly reviewed reader image.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re

import yaml

from sentinelops.remediation.domain import image_digest
from sentinelops.remediation.pod_memory import MemoryTarget, NAME, NAMESPACE

SERVER = 'https://kubernetes.default.svc'
CONTROLLER = 'remediation-controller'
SIDECAR = 'oom-demo-controller'
POLICY = 'sentinelops-oom-demo-policy'


def render_rbac(*, node_names=(), operator_username=None):
    """Supplement existing SA reads with one exact patch target and pinned nodes."""
    if any(not isinstance(n, str) or not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?', n)
           for n in node_names) or len(set(node_names)) != len(node_names):
        raise ValueError('explicit unique Kubernetes node names are required')
    if operator_username is not None and (
        not node_names or not isinstance(operator_username, str) or not 1 <= len(operator_username) <= 2048
        or operator_username.startswith('system:')
        or any(c.isspace() or ord(c) < 33 or c == '*' for c in operator_username)
    ):
        raise ValueError('operator node reads require an exact non-system username and pinned node names')
    metadata = {'name': POLICY, 'namespace': NAMESPACE}
    subject = {'kind': 'ServiceAccount', 'name': 'payment-rollback', 'namespace': NAMESPACE}
    docs = [
        {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'Role', 'metadata': metadata, 'rules': [
            {'apiGroups': ['apps'], 'resources': ['deployments'], 'resourceNames': [NAME], 'verbs': ['get', 'patch']}]},
        {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'RoleBinding', 'metadata': metadata,
         'subjects': [subject], 'roleRef': {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'Role', 'name': POLICY}},
    ]
    if node_names:
        docs += [
            {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'ClusterRole',
             'metadata': {'name': POLICY}, 'rules': [
                 {'apiGroups': [''], 'resources': ['nodes'], 'resourceNames': list(node_names), 'verbs': ['get']}]},
            {'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'ClusterRoleBinding',
             'metadata': {'name': POLICY}, 'subjects': [subject],
             'roleRef': {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'ClusterRole', 'name': POLICY}},
        ]
        if operator_username is not None:
            docs.append({
                'apiVersion': 'rbac.authorization.k8s.io/v1', 'kind': 'ClusterRoleBinding',
                'metadata': {'name': POLICY + '-operator'},
                'subjects': [{'kind': 'User', 'apiGroup': 'rbac.authorization.k8s.io',
                              'name': operator_username}],
                'roleRef': {'apiGroup': 'rbac.authorization.k8s.io', 'kind': 'ClusterRole', 'name': POLICY},
            })
    return docs


def render(controller, target, image, *, enabled=False, node_names=(), reader_image=None,
           metrics_otlp_endpoint=None, operator_username=None):
    """Return (ConfigMap/RBAC documents, race-guarded controller JSON patch)."""
    image_digest(image)
    if metrics_otlp_endpoint is not None:
        from sentinelops.remediation.pod_memory_metrics import metrics_endpoint
        metrics_otlp_endpoint = metrics_endpoint(metrics_otlp_endpoint)
    if enabled and not reader_image:
        raise ValueError('enabled OOM policy requires an explicitly reviewed compatible reader image')
    if reader_image is not None:
        image_digest(reader_image)
    target = MemoryTarget(**target)
    meta, spec = controller['metadata'], controller['spec']['template']['spec']
    if (meta['name'] != CONTROLLER or meta['namespace'] != NAMESPACE
        or not meta.get('uid') or not meta.get('resourceVersion')
        or spec.get('serviceAccountName') != 'payment-rollback'):
        raise ValueError('capture the existing namespaced remediation-controller with its UID/version and SA')
    containers, volumes = spec['containers'], spec['volumes']
    by_name = {c['name']: c for c in containers}
    if SIDECAR in by_name or POLICY in {v['name'] for v in volumes}:
        raise ValueError('OOM sidecar already present; review current deployment instead of appending twice')
    ui = by_name['operator-ui']
    if CONTROLLER not in by_name:
        raise ValueError('existing remediation controller is required')
    if reader_image is not None:
        image_digest(by_name[CONTROLLER]['image'])
    env = {e['name']: e for e in ui['env']}
    database_env = []
    for key in ('CONTROL_DATABASE_URL', 'UI_DATABASE_PASSWORD'):
        item = env[key]
        if set(item) != {'name', 'valueFrom'} or set(item['valueFrom']) != {'secretKeyRef'}:
            raise ValueError('reuse existing database Secret references only; never render credentials')
        database_env.append(deepcopy(item))
    mounts = {m['name']: m for m in by_name[CONTROLLER]['volumeMounts']}
    expected_mounts = {'tmp': '/tmp', 'credentials': '/credentials',
                       'database-ca': '/etc/sentinelops/tls', 'remediation-artifacts': '/artifacts/remediation'}
    for name, path in expected_mounts.items():
        if mounts.get(name, {}).get('mountPath') != path:
            raise ValueError('existing shared credentials, CA and remediation mounts are required')
    if any(not mounts[name].get('readOnly', False) for name in ('credentials', 'database-ca')):
        raise ValueError('credentials and database CA mounts must be read-only')
    if mounts['remediation-artifacts'].get('readOnly', False):
        raise ValueError('shared remediation store must be writable')
    target_json = json.dumps(asdict(target), sort_keys=True)
    data = {'target.json': target_json}
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    sidecar = {
        'name': SIDECAR, 'image': image, 'imagePullPolicy': 'IfNotPresent',
        'workingDir': '/opt/sentinelops', 'command': ['python', 'scripts/run_pod_memory_demo.py'],
        'args': ['--target', '/etc/sentinelops/oom/target.json', '--store', '/artifacts/remediation',
                 '--token-file', '/credentials/token', '--ca-file', '/credentials/ca.crt',
                 '--kill-switch', '/artifacts/remediation/KILL_SWITCH', '--server', SERVER]
                + (['--policy-enabled'] if enabled else [])
                + (['--metrics-otlp-endpoint', metrics_otlp_endpoint] if metrics_otlp_endpoint else []),
        'env': database_env + [
            {'name': 'SENTINELOPS_ENV', 'value': 'aws-dev'},
            {'name': 'SENTINELOPS_KUBERNETES_REMOTE_SERVER', 'value': SERVER},
            {'name': 'SSL_CERT_FILE', 'value': '/etc/sentinelops/tls/ca-bundle.crt'},
            {'name': 'PGSSLROOTCERT', 'value': '/etc/sentinelops/tls/ca-bundle.crt'},
            {'name': 'PYTHONUNBUFFERED', 'value': '1'},
            {'name': 'PYTHONDONTWRITEBYTECODE', 'value': '1'}],
        'securityContext': {'readOnlyRootFilesystem': True, 'allowPrivilegeEscalation': False,
                            'capabilities': {'drop': ['ALL']}},
        'resources': {'requests': {'cpu': '25m', 'memory': '64Mi'},
                      'limits': {'cpu': '250m', 'memory': '256Mi'}},
        'volumeMounts': [deepcopy(mounts[n]) for n in expected_mounts]
                        + [{'name': POLICY, 'mountPath': '/etc/sentinelops/oom', 'readOnly': True}],
    }
    annotations = deepcopy(controller['spec']['template'].get('metadata', {}).get('annotations', {}))
    annotations['sentinelops.io/oom-policy-sha256'] = digest
    if reader_image is not None:
        annotations['sentinelops.io/oom-reader-base-image'] = by_name[CONTROLLER]['image']
        annotations['sentinelops.io/oom-reader-image'] = reader_image
    patch = [
        {'op': 'test', 'path': '/metadata/uid', 'value': meta['uid']},
        {'op': 'test', 'path': '/metadata/resourceVersion', 'value': meta['resourceVersion']},
        {'op': 'test', 'path': '/spec/template/spec/containers', 'value': deepcopy(containers)},
        {'op': 'test', 'path': '/spec/template/spec/volumes', 'value': deepcopy(volumes)},
        {'op': 'add', 'path': '/spec/template/spec/containers/-', 'value': sidecar},
        {'op': 'add', 'path': '/spec/template/spec/volumes/-',
         'value': {'name': POLICY, 'configMap': {'name': POLICY, 'optional': False}}},
        {'op': 'add', 'path': '/spec/template/metadata/annotations', 'value': annotations},
    ]
    if reader_image is not None:
        reader_index = next(i for i, value in enumerate(containers) if value['name'] == CONTROLLER)
        patch.append({'op': 'replace', 'path': f'/spec/template/spec/containers/{reader_index}/image',
                      'value': reader_image})
    docs = [{'apiVersion': 'v1', 'kind': 'ConfigMap',
             'metadata': {'name': POLICY, 'namespace': NAMESPACE}, 'data': data}]
    docs += render_rbac(node_names=node_names, operator_username=operator_username)
    return docs, patch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--controller', type=Path, required=True, help='Fresh kubectl get deployment -o json capture')
    parser.add_argument('--target', type=Path, required=True, help='Pinned MemoryTarget JSON from actual workload UIDs')
    parser.add_argument('--image', required=True, help='Built controller image, pinned by digest')
    parser.add_argument('--reader-image',
                        help='Reviewed reader compatibility image digest; required with --policy-enabled')
    parser.add_argument('--policy-enabled', action='store_true')
    parser.add_argument('--metrics-otlp-endpoint', help='Optional allowlisted observation-only OTLP endpoint')
    parser.add_argument('--node-name', action='append', default=[], help='Allow get only these observed node names')
    parser.add_argument('--operator-username', help='Also bind this exact operator username to pinned node GET only')
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    docs, patch = render(json.loads(args.controller.read_text()), json.loads(args.target.read_text()),
                         args.image, enabled=args.policy_enabled, node_names=args.node_name,
                         reader_image=args.reader_image, metrics_otlp_endpoint=args.metrics_otlp_endpoint,
                         operator_username=args.operator_username)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with (args.output_dir / 'oom-policy.yaml').open('x') as stream:
        yaml.safe_dump_all(docs, stream, sort_keys=False)
    with (args.output_dir / 'oom-controller-patch.json').open('x') as stream:
        json.dump(patch, stream, indent=2)
        stream.write('\n')
    print('Rendered OOM policy/RBAC and guarded controller patch; no apply or approval performed')


if __name__ == '__main__':
    main()
