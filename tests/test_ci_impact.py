import pytest
from scripts.ci_impact import classify, changed_paths


def test_ui_and_docs_do_not_require_native_measurements_but_core_changes_do():
    assert classify(['docs/TEAM_HANDOFF.md']) == {'native':False,'public_data':False,'ui':False}
    assert classify(['src/sentinelops/ui/assets/styles.css','tests/ui/workspace.test.mjs']) == {'native':False,'public_data':False,'ui':True}
    for path in ('src/sentinelops/api.py','src/sentinelops/ml/models.py','src/sentinelops/workers/incident.py',
                 'infra/control/004-incident-consumer.sql','contracts/incident-envelope.schema.json',
                 'configs/slo_health_policy.json','.github/workflows/ci.yml','unknown/new-module.py'):
        assert all(classify([path]).values())


def test_release_manual_run_requires_all_checks_and_unknown_events_fail_closed():
    assert all(classify([],force_full=True).values())
    assert changed_paths('workflow_dispatch',{}) == ([],True)
    with pytest.raises(ValueError): changed_paths('unrecognized',{})
    with pytest.raises(ValueError): changed_paths('push',{'before':'HEAD~1','after':'bad'})


def test_initial_push_cannot_be_misclassified_as_no_change():
    assert changed_paths('push',{'before':'0'*40,'after':'a'*40}) == ([],True)


def test_renaming_core_into_ui_cannot_escape_native_checks(tmp_path,monkeypatch):
    import subprocess
    def git(*args):
        return subprocess.check_output(['git',*args],cwd=tmp_path,text=True).strip()
    git('init','-q')
    old = tmp_path/'src/sentinelops/workers/worker.py'; old.parent.mkdir(parents=True)
    old.write_text('source-code\n')
    git('add','.')
    git('-c','user.name=Test Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture baseline')
    base = git('rev-parse','HEAD')
    new = tmp_path/'src/sentinelops/ui/worker.py'; new.parent.mkdir(parents=True)
    old.rename(new); git('add','-A')
    git('-c','user.name=Test Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture rename')
    head = git('rev-parse','HEAD')
    monkeypatch.chdir(tmp_path)
    paths, forced = changed_paths('push',{'before':base,'after':head})
    assert 'src/sentinelops/workers/worker.py' in paths and 'src/sentinelops/ui/worker.py' in paths
    assert not forced and all(classify(paths).values())


def test_workflow_summary_requires_requested_jobs_and_allows_only_out_of_scope_skips():
    import json,os,subprocess,sys
    from pathlib import Path
    import yaml
    workflow=yaml.load((Path(__file__).resolve().parents[1]/'.github/workflows/ci.yml').read_text(),Loader=yaml.BaseLoader)
    summary=workflow['jobs']['ci-summary']
    assert summary['if']=='always()' and 'workflow_dispatch' in workflow['on']
    code='\n'.join(summary['steps'][0]['run'].splitlines()[1:-1])
    # Derive the job names from the workflow itself: a hardcoded list silently
    # breaks the summary with a KeyError whenever a job is added.
    names=summary['needs']
    assert 'remediation-integration' in names and 'iac' in names
    assert set(names)=={name for name in workflow['jobs'] if name!='ci-summary'}
    def execute(needs):
        return subprocess.run([sys.executable,'-c',code],env={**os.environ,'NEEDS_JSON':json.dumps(needs)},capture_output=True).returncode
    needs={name:{'result':'success'} for name in names}
    needs['changes']['outputs']={'native':'true','public_data':'true','ui':'true'}
    assert execute(needs)==0
    needs['iac']['result']='failure'; assert execute(needs)!=0
    needs['iac']['result']='skipped'; assert execute(needs)!=0
    needs['iac']['result']='success'
    needs['incident-worker-s5']['result']='failure'; assert execute(needs)!=0
    needs['incident-worker-s5']['result']='skipped'; assert execute(needs)!=0
    needs['incident-worker-s5']['result']='success'
    needs['remediation-integration']['result']='failure'; assert execute(needs)!=0
    needs['remediation-integration']['result']='skipped'; assert execute(needs)!=0
    needs['remediation-integration']['result']='success'
    needs['host-process-integration']['result']='failure'; assert execute(needs)!=0
    needs['host-process-integration']['result']='skipped'; assert execute(needs)!=0
    needs['changes']['outputs']={'native':'false','public_data':'true','ui':'true'}
    assert execute(needs)==0
    needs['changes']['result']='failure'; assert execute(needs)!=0


def test_iac_uses_only_pinned_local_strict_schemas():
    import re
    import shlex
    from pathlib import Path
    import yaml

    workflow = yaml.safe_load((Path(__file__).resolve().parents[1]/'.github/workflows/ci.yml').read_text())
    steps = workflow['jobs']['iac']['steps']
    checkout = next(step for step in steps
                    if step.get('with', {}).get('repository') == 'yannh/kubernetes-json-schema')
    config = checkout['with']
    assert re.fullmatch('[0-9a-f]{40}', config['ref'])
    assert config['persist-credentials'] is False
    validate = next(step for step in steps if 'kubeconform' in step.get('run', ''))
    assert steps.index(checkout) < steps.index(validate)
    args = shlex.split(validate['run'].split('go run ', 1)[1].replace('\\\n', ' '))
    version = args[args.index('-kubernetes-version') + 1]
    assert config['sparse-checkout'] == f'v{version}-standalone-strict'
    assert args.count('-schema-location') == 1
    assert args[args.index('-schema-location') + 1] == config['path']
    assert '-strict' in args and '-ignore-missing-schemas' not in args
    assert {'artifacts/deployment/collector.yaml', 'artifacts/deployment/business-logs.yaml'} <= set(args)
    openapi = next(step for step in steps if 'scripts.aws_demo.validate_k8s' in step.get('run', ''))
    run = openapi['run']
    assert 'kubernetes/kubernetes/v1.36.0/api/openapi-spec/swagger.json' in run
    assert 'dcede2063da1d7ad62ecb5af8adb6d7fabd0b52385a7fa0048afb491dac90450' in run
    assert 'sha256sum --check' in run
    assert all(f in run for f in (
        'artifacts/deployment/collector.yaml',
        'artifacts/deployment/business-logs.yaml',
        'artifacts/deployment/workspaces.yaml',
    ))


def test_host_artifact_globs_do_not_match_nested_vendor_cli_or_private_sessions(tmp_path):
    import glob
    from pathlib import Path
    import yaml
    workflow=yaml.load((Path(__file__).resolve().parents[1]/'.github/workflows/ci.yml').read_text(),Loader=yaml.BaseLoader)
    upload=next(step for step in workflow['jobs']['host-process-integration']['steps']
                if step.get('uses','').startswith('actions/upload-artifact'))
    base='artifacts/lane-b/host-releases/fixture-release/'
    included=[base+p for p in ('release.json','wheels/app.whl','configs/topology.yaml',
                              'configs/rca_policy.json','cli/scripts/run_health_worker.py','launch.py')]
    excluded=[base+'dependencies/pip/_internal/cli/main.py',base+'dependencies/setuptools/launch.py',
              'artifacts/lane-b/host-services/private/session.json']
    for name in included+excluded:
        path=tmp_path/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('software fixture')
    matched={Path(path).relative_to(tmp_path).as_posix() for pattern in upload['with']['path'].splitlines()
             for path in glob.glob(str(tmp_path/pattern),recursive=True) if Path(path).is_file()}
    assert set(included)<=matched and not set(excluded)&matched
