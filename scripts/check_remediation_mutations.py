"""Run four negative controls against pytest's in-memory remediation fixtures."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ('controller', 'unapproved_v2_proposal_waits_without_expiry_and_never_dispatches',
     "raise Blocked('approval-missing')", "return {}"),
    ('controller', 'proposals_never_dispatch_without_approval_and_survive_restart[low-oncall]',
     "if snapshot['revision'] != proposal['incident_revision']:\n                return 'incident-changed'",
     "if False:\n                return 'incident-changed'"),
    ('executor', 'patch_is_verifying_until_new_pod_and_current_post_action_telemetry_succeed',
     'receipt=await self.kube.patch(before,good.image,dry_run=False)',
     'for _ in range(2): receipt=await self.kube.patch(before,good.image,dry_run=False)'),
    ('executor', 'ready_deployment_without_telemetry_times_out_and_no_bad_image_compensation',
     "if verdict['status']=='telemetry_verified':", "if verdict['status']!='telemetry_verified': return dict(state,phase='recovered')\n        if verdict['status']=='telemetry_verified':"),
)


def run(folder, module, case, mutation=None):
    # Only the temporary package is on the import path ahead of the installed copy.
    package = folder / 'src/sentinelops'
    source = package / 'remediation' / (module + '.py')
    original = source.read_text()
    if mutation:
        old, new = mutation
        if original.count(old) != 1:
            raise RuntimeError('Mutation no longer matches exactly once: ' + case)
        source.write_text(original.replace(old, new))
    report = folder / 'report.xml'
    report.unlink(missing_ok=True)
    env = {'PATH': os.defpath, 'HOME': str(folder), 'PYTHONPATH': str(folder / 'src') + os.pathsep + str(ROOT),
           'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1'}
    try:
        result = subprocess.run(
            [sys.executable, '-B', '-m', 'pytest', '-o', 'pythonpath=', '-p', 'no:cacheprovider',
             '-q', '--tb=short', '--junitxml', str(report),
             f'tests/test_remediation_{module}.py::test_{case}'],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    finally:
        source.write_text(original)
    cases = ElementTree.parse(report).findall('.//testcase') if report.exists() else []
    if len(cases) == 1 and cases[0].get('name') == 'test_' + case:
        if not mutation and result.returncode == 0 and not len(cases[0]):
            return
        failure = cases[0].find('failure')
        if mutation and result.returncode == 1 and failure is not None and 'assert ' in (failure.text or ''):
            print('Detected:', case)
            return
    raise RuntimeError(f'Unexpected test result for {case} (mutated={bool(mutation)})\n'
                       + result.stdout[-1600:] + result.stderr[-500:])


def main():
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        for name in ("contracts", "configs", "samples"):
            shutil.copytree(ROOT / name, folder / name)
        shutil.copytree(ROOT / 'src/sentinelops', folder / 'src/sentinelops',
                        ignore=shutil.ignore_patterns('__pycache__'))
        for module, case, old, new in CASES:
            run(folder, module, case)
            run(folder, module, case, (old, new))


if __name__ == '__main__':
    main()
