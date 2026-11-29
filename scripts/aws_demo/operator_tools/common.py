"""Explicit local bindings shared by the AWS operator commands."""
from __future__ import annotations

import os
from pathlib import Path
import re

if not __debug__:
    raise RuntimeError('Operator safety checks require Python without -O/PYTHONOPTIMIZE')


def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def runtime_dir() -> Path:
    value = os.environ.get('SENTINELOPS_AWS_RUNTIME')
    if not value or not Path(value).expanduser().is_absolute():
        raise ValueError('SENTINELOPS_AWS_RUNTIME must name an absolute existing runtime directory')
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise ValueError('SENTINELOPS_AWS_RUNTIME directory does not exist')
    return path


def context() -> str:
    value = os.environ.get('SENTINELOPS_AWS_CONTEXT', '').strip()
    if not value:
        raise ValueError('SENTINELOPS_AWS_CONTEXT is required; the current context is never assumed')
    return value


def namespace() -> str:
    value = os.environ.get('SENTINELOPS_AWS_NAMESPACE', 'sentinelops-b-actions')
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', value):
        raise ValueError('SENTINELOPS_AWS_NAMESPACE must be a nonempty Kubernetes namespace')
    return value


def kube_args(*, namespaced: bool = True) -> list[str]:
    args = ['kubectl', '--kubeconfig', str(runtime_dir() / 'kubeconfig'), '--context', context()]
    return args + ['-n', namespace()] if namespaced else args
