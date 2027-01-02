"""Start a loopback Fault Console with configured adapters; never start a fault."""
import argparse
import os
import shlex
import subprocess
import sys

from scripts.aws_demo.operator_tools.common import context, namespace, repo_root, runtime_dir


def wrappers(work, python):
    paths = {}
    for mode in ('abrupt', 'gradual', 'reset', 'oom', 'grade'):
        module = {'oom': 'console_oom', 'grade': 'grade_image'}.get(mode, 'console_runner')
        command = [python, '-B', '-u', '-m', 'scripts.aws_demo.operator_tools.' + module]
        if module == 'console_runner':
            command.append(mode)
        path = work / ('console-' + mode + '.sh')
        path.write_text('#!/usr/bin/env bash\nset -euo pipefail\n'
                        'if (( $# )) && [[ $# != 1 || $1 != --check ]]; then exit 2; fi\n'
                        'exec ' + shlex.join(command) + ' "$@"\n')
        path.chmod(0o700)
        paths[mode] = str(path)
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--unit', default='sentinelops-fault-console')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--payment-url', default='http://127.0.0.1:18081')
    parser.add_argument('--inventory-url', default='http://127.0.0.1:18082')
    parser.add_argument('--enable-faults', action='store_true')
    parser.add_argument('--pair-education', action='store_true')
    parser.add_argument('--enable-oom', action='store_true')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('port must be between 1024 and 65535')
    if args.enable_oom and not args.enable_faults:
        parser.error('enable-oom requires enable-faults')
    work, root = runtime_dir(), repo_root()
    scripts = wrappers(work, sys.executable)
    env = {'SENTINELOPS_AWS_RUNTIME': str(work), 'SENTINELOPS_AWS_CONTEXT': context(),
        'SENTINELOPS_AWS_NAMESPACE': namespace(), 'KUBECONFIG': str(work / 'kubeconfig'),
        'PATH': os.environ.get('PATH', os.defpath), 'PYTHONPATH': str(root / 'src') + ':' + str(root),
        'PYTHONDONTWRITEBYTECODE': '1', 'DEMO_CONSOLE_PORT': str(args.port),
        'DEMO_CONSOLE_PAIR_EDUCATION': str(args.pair_education).lower(),
        'DEMO_CONSOLE_ENABLE_FAULTS': str(args.enable_faults).lower(),
        'DEMO_CONSOLE_PAYMENT_URL': args.payment_url, 'DEMO_CONSOLE_INVENTORY_URL': args.inventory_url,
        'DEMO_CONSOLE_DEPLOY_SCRIPT': scripts['abrupt'], 'DEMO_CONSOLE_GRADUAL_SCRIPT': scripts['gradual'],
        'DEMO_CONSOLE_GRADE_SCRIPT': scripts['grade'],
        'DEMO_CONSOLE_RESET_SCRIPT': scripts['reset'], 'DEMO_CONSOLE_OOM_SCRIPT': scripts['oom'],
        'DEMO_CONSOLE_ENABLE_OOM': str(args.enable_oom).lower(),
        'DEMO_CONSOLE_OOM_EXECUTE': '1' if args.enable_oom else '0',
        'DEMO_CONSOLE_OOM_CLOCK_SOURCE': 'amazon-time-sync',
        'DEMO_CONSOLE_OOM_CONFIG': str(work / 'oom-console-config.json'),
        'DEMO_CONSOLE_KUBECONFIG': str(work / 'kubeconfig'), 'DEMO_CONSOLE_KUBE_CONTEXT': context()}
    if os.environ.get('AWS_PROFILE'):
        env['AWS_PROFILE'] = os.environ['AWS_PROFILE']
    subprocess.run(['systemd-run', '--user', '--unit=' + args.unit, '--property=Restart=on-failure',
        '--property=RestartSec=3', '--working-directory=' + str(root),
        *['--setenv=' + key + '=' + value for key, value in env.items()],
        sys.executable, '-B', '-u', '-m', 'scripts.demo_console'], check=True)
    print(f'CONSOLE_STARTED http://127.0.0.1:{args.port}/; no fault or approval invoked')


if __name__ == '__main__':
    main()
