"""Immutable Grades gradual-regression image definition.

In the education cluster, a ConfigMap mounts over ``/app/scripts/admin_demo``,
so this image does not patch ``student_api.py`` or ``otel.py``. Instead, it
installs ``sitecustomize.py`` into ``site-packages`` (``purelib``) to wrap
``FaultController.maybe_inject`` only when started as ``grade-service``.
"""
from __future__ import annotations

import inspect
import json
import re

from scripts.payment_regression import (
    GRADUAL_DEFAULTS,
    GradualRegression,
    _DIGEST_REF,
    gradual_delay_ms,
    gradual_error_pct,
)

VARIANT = 'grade-gradual-regression'
TARGET_ROUTE = '/v1/grades'
BASE_USER = '10001:10001'
_REPO_PREFIX = re.compile(r'^sentinelops/[a-z0-9][a-z0-9._-]*$')


def validate_base(base: str) -> str:
    """Return a valid digest-pinned ``<registry>/sentinelops/<repo>@sha256:<64hex>`` ref."""
    match = _DIGEST_REF.fullmatch(base)
    if not match or not _REPO_PREFIX.fullmatch(match['repository']):
        raise ValueError(
            'BASE must be a digest-pinned <registry>/sentinelops/<repo>@sha256:<64hex> reference'
        )
    return base


def sitecustomize_source() -> str:
    """Return the self-contained ``sitecustomize.py`` installed in ``purelib``."""
    helpers = '\n\n'.join(
        inspect.getsource(item).rstrip()
        for item in (gradual_delay_ms, gradual_error_pct, GradualRegression)
    )
    start_delay_s = GRADUAL_DEFAULTS['start_delay_s']
    ramp_s = GRADUAL_DEFAULTS['ramp_s']
    max_ms = GRADUAL_DEFAULTS['max_ms']
    return (
        'import sys\n'
        'import threading\n'
        'import time\n'
        '\n'
        f'{helpers}\n'
        '\n'
        '\n'
        'def _is_grade_service(argv):\n'
        '    has_module = any(\n'
        "        argv[i] == '-m' and i + 1 < len(argv) and argv[i + 1] == 'scripts.admin_demo.student_api'\n"
        '        for i in range(len(argv))\n'
        '    )\n'
        '    has_service = (\n'
        "        '--service=grade-service' in argv\n"
        '        or any(\n'
        "            argv[i] == '--service' and i + 1 < len(argv) and argv[i + 1] == 'grade-service'\n"
        '            for i in range(len(argv))\n'
        '        )\n'
        '    )\n'
        '    return has_module and has_service\n'
        '\n'
        '\n'
        'def _install():\n'
        "    if '/app' not in sys.path:\n"
        "        sys.path.append('/app')\n"
        '    from scripts.admin_demo import otel\n'
        '\n'
        '    original = otel.FaultController.maybe_inject\n'
        '    started = time.monotonic()\n'
        '    regression = GradualRegression()\n'
        '    lock = threading.Lock()\n'
        f'    target_route = {TARGET_ROUTE!r}\n'
        f'    start_delay_s = {start_delay_s!r}\n'
        f'    ramp_s = {ramp_s!r}\n'
        f'    max_ms = {max_ms!r}\n'
        '\n'
        '    def maybe_inject(self, route):\n'
        '        code, delay_ms = original(self, route)\n'
        '        if route != target_route:\n'
        '            return code, delay_ms\n'
        '        gradual_ms = gradual_delay_ms(\n'
        '            time.monotonic() - started,\n'
        '            start_delay_s=start_delay_s,\n'
        '            ramp_s=ramp_s,\n'
        '            max_ms=max_ms,\n'
        '        )\n'
        '        out_delay = max(delay_ms, gradual_ms)\n'
        '        if code is not None:\n'
        '            return code, out_delay\n'
        '        with lock:\n'
        '            fail = regression.should_fail(gradual_ms, max_ms)\n'
        '        return (503 if fail else None), out_delay\n'
        '\n'
        '    otel.FaultController.maybe_inject = maybe_inject\n'
        '\n'
        '\n'
        'if _is_grade_service(getattr(sys, "orig_argv", sys.argv)):\n'
        '    _install()\n'
    )


def _install_script() -> str:
    return (
        'import sysconfig\n'
        'from pathlib import Path\n'
        f"source = {sitecustomize_source()!r}\n"
        "Path(sysconfig.get_path('purelib'), 'sitecustomize.py').write_text(source, encoding='utf-8')\n"
    )


def dockerfile(base: str) -> str:
    """Validate *base* and return the canonical Grades gradual-regression Dockerfile."""
    validate_base(base)
    labels = ''.join(
        f' \\\n      sentinelops.dev/{key.replace("_", "-")}="{GRADUAL_DEFAULTS[key]}"'
        for key in sorted(GRADUAL_DEFAULTS)
    )
    return (
        'ARG BASE\n'
        'FROM ${BASE}\n'
        'ARG BASE\n'
        f'LABEL sentinelops.dev/variant="{VARIANT}" \\\n'
        '      sentinelops.dev/base-digest="${BASE}"' + labels + '\n'
        'USER 0\n'
        'RUN ' + json.dumps(['python', '-c', _install_script()]) + '\n'
        f'USER {BASE_USER}\n'
    )
