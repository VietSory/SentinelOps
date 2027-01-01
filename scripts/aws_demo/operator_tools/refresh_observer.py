"""Renew only the dev console's existing, short-lived incident observer credential."""
import base64
from datetime import datetime, timezone
import json
import subprocess
import sys

from scripts.aws_demo.operator_tools.common import runtime_dir
from scripts.aws_demo.operator_tools.console_runner import NS, call, get

SECRET = 'incident-observer-credentials'
ACCOUNT = 'incident-worker'
RENEW_BEFORE = 2 * 3600


def expires(token, secret_uid=None):
    # Scheduling only. Authentication and read-only checks belong to the API server.
    payload = token.strip().split('.')[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + '==='))
    if claims['sub'] != f'system:serviceaccount:{NS}:{ACCOUNT}':
        raise ValueError('unexpected observer identity')
    if secret_uid and claims['kubernetes.io']['secret']['uid'] != secret_uid:
        raise ValueError('unexpected token binding')
    return int(claims['exp'])


def refresh():
    runtime = json.loads((runtime_dir() / 'runtime-model.json').read_text())
    if runtime['observer_secret'] != SECRET or NS != 'sentinelops-b-actions':
        raise ValueError('unexpected observer scope')
    for name, key in [('kube-system', 'cluster_uid'), (NS, 'namespace_uid')]:
        if get('namespace', name, None)['metadata']['uid'] != runtime[key]:
            raise ValueError('unexpected cluster or namespace')
    secret = get('secret', SECRET)
    meta = secret['metadata']
    if (meta['name'] != SECRET or meta['namespace'] != NS or secret['type'] != 'Opaque'
            or set(secret['data']) != {'token', 'ca.crt'}):
        raise ValueError('unexpected observer Secret')
    now = datetime.now(timezone.utc).timestamp()
    expiry = expires(base64.b64decode(secret['data']['token'], validate=True).decode())
    if expiry - now >= RENEW_BEFORE:
        return 'current', expiry

    # With two-hour checks, a 23-hour lifetime leaves an hour at the last check.
    # Bind to this Secret. Never put the token in command arguments, files or logs.
    issued = call(['-n', NS, 'create', 'token', ACCOUNT, '--duration=23h',
                   '--bound-object-kind=Secret', '--bound-object-name=' + SECRET,
                   '--bound-object-uid=' + meta['uid']]).strip()
    expiry = expires(issued, meta['uid'])
    if expiry - now < RENEW_BEFORE:
        raise ValueError('issued lifetime too short')
    patch = [{'op': 'test', 'path': '/metadata/' + key, 'value': meta[key]}
             for key in ('uid', 'resourceVersion')]
    patch.append({'op': 'replace', 'path': '/data/token',
                  'value': base64.b64encode(issued.encode()).decode()})
    call(['-n', NS, 'patch', 'secret', SECRET, '--type=json', '--patch-file=/dev/stdin',
          '-o', 'name'], json.dumps(patch))
    return 'renewed', expiry


def main():
    try:
        state, expiry = refresh()
        print('Observer', state, 'until', datetime.fromtimestamp(expiry, timezone.utc).isoformat())
    except (OSError, ValueError, TypeError, LookupError, OverflowError, subprocess.SubprocessError) as exc:
        print('Observer refresh failed:', type(exc).__name__, file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
