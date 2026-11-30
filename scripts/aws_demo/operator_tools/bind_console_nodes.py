"""Render exact operator node reads; --apply temporarily bootstraps and revokes admin."""
import argparse
import json
import re
import subprocess
import time

from scripts.aws_demo.oom_controller import POLICY, render_rbac
from scripts.aws_demo.operator_tools.common import kube_args, runtime_dir

ADMIN_POLICY = 'arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy'


def render_binding(node_names, operator_username, name='sentinelops-console-node-read'):
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', name):
        raise ValueError('binding name must be a DNS label of at most 63 characters')
    binding = render_rbac(node_names=node_names, operator_username=operator_username)[-1]
    assert binding['kind'] == 'ClusterRoleBinding'
    binding['metadata']['name'] = name
    return binding


def apply_binding(binding, node_names, *, cluster_name, principal_arn, region):
    aws = ['aws', '--region', region, 'eks']
    scope = ['--cluster-name', cluster_name, '--principal-arn', principal_arn]
    policy = ['--policy-arn', ADMIN_POLICY]
    kube = kube_args(namespaced=False) + ['--request-timeout=10s']
    endpoint = subprocess.check_output(aws + ['describe-cluster', '--name', cluster_name,
        '--query', 'cluster.endpoint', '--output', 'text'], text=True,
        stderr=subprocess.PIPE, timeout=30).strip().rstrip('/')
    configured = subprocess.check_output(kube + ['config', 'view', '--minify', '-o',
        'jsonpath={.clusters[0].cluster.server}'], text=True,
        stderr=subprocess.PIPE, timeout=30).strip().rstrip('/')
    if not endpoint.startswith('https://') or configured != endpoint:
        raise ValueError('AWS cluster endpoint differs from the explicit kubeconfig/context')
    existing = json.loads(subprocess.check_output(aws + ['list-associated-access-policies'] + scope +
        ['--output', 'json'], text=True, stderr=subprocess.PIPE, timeout=30))
    if any(item['policyArn'] == ADMIN_POLICY for item in existing['associatedAccessPolicies']):
        raise ValueError('bootstrap admin already exists; refusing to change or revoke pre-existing access')
    expected = json.loads((runtime_dir() / 'runtime-model.json').read_text())['cluster_uid']
    actual = json.loads(subprocess.check_output(kube + ['get', 'namespace', 'kube-system', '-o', 'json'],
                                               text=True, stderr=subprocess.PIPE, timeout=30))
    if actual['metadata']['uid'] != expected:
        raise ValueError('node binding target cluster UID differs from the reviewed runtime')
    try:
        subprocess.run(aws + ['associate-access-policy'] + scope + policy +
            ['--access-scope', 'type=cluster'], check=True, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, timeout=30)
        deadline = time.monotonic() + 60
        while True:
            result = subprocess.run(kube + ['auth', 'can-i', 'create', 'clusterrolebindings'],
                                    capture_output=True, text=True, timeout=15)
            if result.returncode == 0 and result.stdout.strip() == 'yes':
                break
            if time.monotonic() >= deadline:
                raise ValueError('bootstrap propagation timed out')
            time.sleep(5)
        role = json.loads(subprocess.check_output(kube + ['get', 'clusterrole', POLICY, '-o', 'json'],
                                                 text=True, stderr=subprocess.PIPE, timeout=30))
        rules = role.get('rules', [])
        if (role['metadata']['name'] != POLICY or role.get('aggregationRule') or len(rules) != 1
            or set(rules[0]) != {'apiGroups', 'resources', 'resourceNames', 'verbs'}
            or rules[0]['apiGroups'] != [''] or rules[0]['resources'] != ['nodes']
            or rules[0]['verbs'] != ['get'] or len(rules[0]['resourceNames']) != len(node_names)
            or set(rules[0]['resourceNames']) != set(node_names)):
            raise ValueError('live role must permit GET only on the exact reviewed node names')
        subprocess.run(kube + ['create', '-f', '-'], input=json.dumps(binding), text=True,
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    finally:
        subprocess.run(aws + ['disassociate-access-policy'] + scope + policy, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
    print('EXACT_NODE_GET_BOUND; BOOTSTRAP_ADMIN_REVOKED')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--operator-username', required=True, help='exact kubectl auth whoami username')
    parser.add_argument('--node-name', action='append', required=True, help='one observed node name per flag')
    parser.add_argument('--name', default='sentinelops-console-node-read')
    parser.add_argument('--apply', action='store_true', help='explicitly create the binding using temporary bootstrap access')
    parser.add_argument('--cluster-name')
    parser.add_argument('--principal-arn')
    parser.add_argument('--region')
    args = parser.parse_args()
    if args.apply and not all((args.cluster_name, args.principal_arn, args.region)):
        parser.error('--apply requires --cluster-name, --principal-arn and --region')
    binding = render_binding(args.node_name, args.operator_username, args.name)
    path = runtime_dir() / 'console-node-read.json'
    path.write_text(json.dumps(binding, indent=2))
    if not args.apply:
        print('RENDERED_NODE_GET_BINDING; no AWS or Kubernetes mutation performed')
        return
    apply_binding(binding, args.node_name, cluster_name=args.cluster_name,
                  principal_arn=args.principal_arn, region=args.region)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        raise SystemExit('Node binding blocked: ' + reason + '; verify bootstrap access before retrying') from None
