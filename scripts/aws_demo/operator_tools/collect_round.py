"""Collect original runner receipts after an operator-controlled gradual demo."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

import httpx

from scripts import check_demo_round
from scripts.aws_demo.operator_tools.common import kube_args, runtime_dir


def completed(status):
    # The top-level deployment field belongs to the abrupt script, not gradual.
    driver = status['scripts']['gradual_image']
    if driver['state'] != 'exited':
        return False
    if driver['returncode'] != 0:
        raise ValueError('The gradual driver failed; do not reuse the earlier abrupt result')
    return True


def validate(original, round_value):
    if original.get('round_v2') != round_value:
        raise ValueError('Original receipt and round receipt differ')
    problems = check_demo_round.problems(round_value)
    if original.get('phase') != 'recovered':
        problems.append('native phase')
    if (original.get('dispatches_before') is None or original.get('dispatches_after') is None
            or original['dispatches_after'] - original['dispatches_before'] != 1):
        problems.append('native dispatch count')
    if (original.get('telemetry') or {}).get('status') != 'telemetry_verified':
        problems.append('native telemetry')
    if round_value.get('round') != 1 or not round_value.get('runner_invocation_id'):
        problems.append('one native invocation')
    if problems:
        raise ValueError('Round not accepted: ' + ', '.join(problems))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New, empty evidence directory')
    parser.add_argument('--console-url', default='http://127.0.0.1:8765')
    parser.add_argument('--receipt-dir', help='Exact /tmp/console-<id> directory if more than one round exists')
    parser.add_argument('--timeout-seconds', type=int, default=3600)
    args = parser.parse_args()
    if args.timeout_seconds <= 0:
        parser.error('timeout-seconds must be positive')
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('output must be empty; original evidence is never overwritten')
    args.output.mkdir(parents=True, exist_ok=True)
    binding = json.loads((runtime_dir() / 'console-runner.json').read_text())
    pod = json.loads(subprocess.check_output(kube_args() + ['get', 'pod', binding['pod'], '-o', 'json'], text=True))
    if pod['metadata']['uid'] != binding['pod_uid']:
        raise ValueError('Runner Pod UID differs from its prepared binding')
    deadline = time.monotonic() + args.timeout_seconds
    with httpx.Client(timeout=12, trust_env=False) as client:
        while True:
            if completed(client.get(args.console_url.rstrip('/') + '/api/status').raise_for_status().json()):
                break
            if time.monotonic() >= deadline:
                raise TimeoutError('No native gradual completion observed; never replay the fault')
            time.sleep(10)
    command = kube_args() + ['exec', binding['pod'], '-c', 'runner', '--']
    if args.receipt_dir:
        directory = args.receipt_dir
    else:
        code = ("import json;from pathlib import Path;"
                "print(json.dumps([str(p) for p in Path('/tmp').glob('console-*') "
                "if p.is_dir() and (p/'1.json').is_file() and (p/'round-1.json').is_file()]))")
        candidates = json.loads(subprocess.check_output(command + ['python', '-c', code], text=True, timeout=90))
        if len(candidates) != 1:
            raise ValueError('Specify --receipt-dir: no unique completed receipt directory')
        [directory] = candidates
    if not re.fullmatch(r'/tmp/console-[a-zA-Z0-9_-]+', directory):
        raise ValueError('Invalid receipt directory')
    hashes = {}
    for name in ('1.json', 'round-1.json'):
        data = subprocess.check_output(command + ['cat', directory + '/' + name], timeout=90)
        with (args.output / name).open('xb') as stream:
            stream.write(data)
        hashes[name] = hashlib.sha256(data).hexdigest()
    original = json.loads((args.output / '1.json').read_text())
    round_value = json.loads((args.output / 'round-1.json').read_text())
    validate(original, round_value)
    (args.output / 'acceptance.json').write_text(json.dumps({
        'result': 'PASS', 'checker': 'unchanged scripts.check_demo_round (one gradual round)',
        'source': binding['source'], 'receipt_sha256': hashes,
        'runner_invocation_id': round_value['runner_invocation_id'],
        'inbox_delivery': 'Requires operator confirmation; publish receipts alone do not prove inbox order',
    }, indent=2) + '\n')
    print('FRESH_NATIVE_GRADUAL_ROUND_PASS; originals retained byte-for-byte')


if __name__ == '__main__':
    main()
