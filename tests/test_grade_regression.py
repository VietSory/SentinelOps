"""Offline unit and subprocess tests for the Grades gradual-regression image."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import grade_regression
from scripts.admin_demo import otel
from scripts.payment_regression import GRADUAL_DEFAULTS, gradual_delay_ms, gradual_error_pct

ROOT = Path(__file__).resolve().parents[1]
BASE = '123456789012.dkr.ecr.ap-southeast-1.amazonaws.com/sentinelops/operator-ui@sha256:' + 'a' * 64


def test_dockerfile_matches_static_file_and_hardening():
    text = grade_regression.dockerfile(BASE)
    static = (ROOT / 'docker' / 'Dockerfile.grade-gradual-regression').read_text(encoding='utf-8')
    assert text == static
    assert 'LABEL sentinelops.dev/variant="grade-gradual-regression"' in text
    assert 'sentinelops.dev/base-digest="${BASE}"' in text
    for key, value in GRADUAL_DEFAULTS.items():
        assert f'sentinelops.dev/{key.replace("_", "-")}="{value}"' in text
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    run_idx = next(i for i, line in enumerate(lines) if line.startswith('RUN '))
    assert lines[run_idx - 1] == 'USER 0'
    assert lines[-1] == 'USER 10001:10001'


@pytest.mark.parametrize('bad', [
    '123456789012.dkr.ecr.ap-southeast-1.amazonaws.com/other/operator-ui@sha256:' + 'a' * 64,
    '123456789012.dkr.ecr.ap-southeast-1.amazonaws.com/sentinelops/nested/repo@sha256:' + 'a' * 64,
    '123456789012.dkr.ecr.ap-southeast-1.amazonaws.com/sentinelops/operator-ui:latest',
    '123456789012.dkr.ecr.ap-southeast-1.amazonaws.com/sentinelops/operator-ui@sha256:' + 'A' * 64,
    '123456789012.dkr.ecr.ap-southeast-1.amazonaws.com/sentinelops/operator-ui@sha256:' + 'a' * 63,
])
def test_validate_base_rejects_invalid_refs(bad):
    with pytest.raises(ValueError):
        grade_regression.dockerfile(bad)


def _probe_subprocess(tmp_path: Path, args: list[str]) -> dict:
    probe_dir = tmp_path / 'site'
    probe_dir.mkdir(exist_ok=True)
    (probe_dir / 'real_sitecustomize.py').write_text(
        grade_regression.sitecustomize_source(),
        encoding='utf-8',
    )
    (probe_dir / 'sitecustomize.py').write_text(
        'import json, os\n'
        'import real_sitecustomize\n'
        'from scripts.admin_demo import otel\n'
        'ctrl = otel.FaultController()\n'
        'print(json.dumps({\n'
        '    "module": otel.FaultController.maybe_inject.__module__,\n'
        '    "snapshot": ctrl.snapshot(),\n'
        '    "courses": list(ctrl.maybe_inject("/v1/courses")),\n'
        '}), flush=True)\n'
        'os._exit(0)\n',
        encoding='utf-8',
    )
    env = {
        **os.environ,
        'PYTHONPATH': os.pathsep.join([str(probe_dir), str(ROOT)]),
        'PYTHONDONTWRITEBYTECODE': '1',
    }
    proc = subprocess.run(
        [sys.executable, *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_sitecustomize_activates_only_for_grade_service(tmp_path: Path):
    grade = _probe_subprocess(
        tmp_path,
        ['-u', '-m', 'scripts.admin_demo.student_api', '--service', 'grade-service', '--host', '127.0.0.1', '--port', '0'],
    )
    assert grade['module'] == 'real_sitecustomize'
    assert grade['courses'] == [None, 0]
    assert grade['snapshot'] == {
        'enabled': False,
        'error_rate': 1.0,
        'delay_ms': 0,
        'route': None,
        'status_code': 503,
        'seed': 42,
    }

    course = _probe_subprocess(
        tmp_path,
        ['-u', '-m', 'scripts.admin_demo.student_api', '--service', 'course-service',
         '--host', '127.0.0.1', '--port', '0', '--database', str(tmp_path / 'courses.db')],
    )
    assert course['module'] == 'scripts.admin_demo.otel'
    assert course['courses'] == [None, 0]

    other = _probe_subprocess(tmp_path, ['-c', 'pass'])
    assert other['module'] == 'scripts.admin_demo.otel'


def test_curve_other_routes_and_manual_fault_merge(monkeypatch):
    orig = otel.FaultController.maybe_inject
    clock = {'now': 100.0}
    monkeypatch.setattr('time.monotonic', lambda: clock['now'])
    monkeypatch.setattr(sys, 'orig_argv', ['python', '-u', '-m', 'scripts.admin_demo.student_api', '--service', 'grade-service'])
    try:
        ns = {}
        exec(compile(grade_regression.sitecustomize_source(), 'sitecustomize.py', 'exec'), ns)
        ctrl = otel.FaultController()
        initial_snapshot = ctrl.snapshot()

        expected = [(0, 0, 0), (360, 600, 0), (540, 960, 40), (660, 1200, 100)]
        for elapsed, delay_ms, err_pct in expected:
            clock['now'] = 100.0 + elapsed
            assert gradual_delay_ms(elapsed, **GRADUAL_DEFAULTS) == delay_ms
            assert gradual_error_pct(delay_ms, GRADUAL_DEFAULTS['max_ms']) == err_pct
            results = [ctrl.maybe_inject('/v1/grades') for _ in range(100)]
            assert all(d == delay_ms for _, d in results)
            assert sum(code == 503 for code, _ in results) == err_pct
            assert all(code in (None, 503) for code, _ in results)
            assert ctrl.maybe_inject('/v1/courses') == (None, 0)
            assert ctrl.maybe_inject('/v1/student/grades') == (None, 0)

        assert ctrl.snapshot() == initial_snapshot

        # Manual fault active: keep its error code and take the larger delay.
        clock['now'] = 100.0 + 540
        ctrl.update({'enabled': True, 'error_rate': 1.0, 'delay_ms': 100, 'status_code': 502})
        assert ctrl.maybe_inject('/v1/grades') == (502, 960)
        assert ctrl.maybe_inject('/v1/courses') == (502, 100)

        ctrl.update({'delay_ms': 2000})
        assert ctrl.maybe_inject('/v1/grades') == (502, 2000)

        # Manual delay only (error_rate=0): gradual 503 still applies at 660s.
        clock['now'] = 100.0 + 660
        ctrl.update({'error_rate': 0.0, 'delay_ms': 100, 'status_code': 502})
        assert ctrl.maybe_inject('/v1/grades') == (503, 1200)
    finally:
        otel.FaultController.maybe_inject = orig
