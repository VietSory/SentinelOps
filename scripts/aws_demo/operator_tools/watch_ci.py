"""Retain exact-SHA GitHub Actions status without relying on an interactive shell."""
import argparse
import json
import re
import subprocess

from scripts.aws_demo.operator_tools.common import repo_root, runtime_dir


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True, type=int)
    parser.add_argument('--source', required=True)
    args = parser.parse_args()
    if args.run_id <= 0 or not re.fullmatch('[0-9a-f]{40}', args.source):
        parser.error('a positive run-id and full source SHA are required')
    prefix = runtime_dir() / f'console-ci-{args.run_id}'
    with prefix.with_suffix('.log').open('x') as log:
        result = subprocess.run(['gh', 'run', 'watch', str(args.run_id), '--interval', '60', '--exit-status'],
                                cwd=repo_root(), stdout=log, stderr=subprocess.STDOUT)
    status = json.loads(subprocess.check_output(['gh', 'run', 'view', str(args.run_id), '--json',
        'databaseId,headSha,status,conclusion,url,jobs'], cwd=repo_root(), text=True))
    if status['headSha'] != args.source:
        raise ValueError('CI source differs from the requested SHA')
    prefix.with_suffix('.json').write_text(json.dumps(status, indent=2) + '\n')
    prefix.with_suffix('.exit').write_text(str(result.returncode) + '\n')
    print('CI_WATCH_TERMINAL', status['status'], status['conclusion'])
    raise SystemExit(result.returncode)


if __name__ == '__main__':
    main()
