"""Grades image scenario: exact target, explicit recovery, no Payment change. Offline only."""
import json
from unittest.mock import patch

import pytest

from scripts.aws_demo.operator_tools import console_runner, grade_image

GOOD, FAULTY = ('registry.test/sentinelops/control-plane@sha256:' + c * 64 for c in 'ab')


def deployment(image=GOOD, **metadata):
    return {'metadata': {'uid': 'edu', 'name': 'student-api', 'resourceVersion': '1', 'generation': 2, **metadata},
            'spec': {'replicas': 1, 'template': {'spec': {'containers': [
                {'name': 'course-service', 'image': GOOD}, {'name': 'grade-service', 'image': image}]}}},
            'status': {'observedGeneration': 2, 'replicas': 1, 'availableReplicas': 1,
                       'updatedReplicas': 1, 'readyReplicas': 1}}


@pytest.fixture
def cluster(tmp_path, monkeypatch):
    (tmp_path / 'grade-image.json').write_text(json.dumps(
        {'deployment_uid': 'edu', 'good': GOOD, 'faulty': FAULTY}))
    (tmp_path / 'runtime-model.json').write_text(json.dumps({'cluster_uid': 'cluster'}))
    monkeypatch.setattr(grade_image, 'runtime_dir', lambda: tmp_path)
    live = {'deployment': deployment()}
    events = []

    def get(kind, name, namespace):
        if kind == 'namespace':
            return {'metadata': {'uid': 'cluster'}}
        assert (name, namespace) == ('student-api', 'sentinelops-education')
        return json.loads(json.dumps(live['deployment']))

    def replace(target, index, image, *, namespace):
        assert namespace == 'sentinelops-education' and index == 1
        events.append(image)
        live['deployment']['spec']['template']['spec']['containers'][index]['image'] = image

    async def reachable(*args, **kwargs):
        return None

    monkeypatch.setattr(console_runner, 'get', get)
    monkeypatch.setattr(console_runner, 'replace_image', replace)
    monkeypatch.setattr(grade_image, 'wait_reachable', reachable)
    monkeypatch.setattr(grade_image, 'require_healthy', reachable)
    monkeypatch.setattr(grade_image.drills, 'script_event', lambda phase, **kw: events.append((phase, kw)))
    return live, events


def test_deploy_then_reset_touches_only_grades(cluster, monkeypatch):
    live, events = cluster
    monkeypatch.setattr('sys.argv', ['grade_image'])
    grade_image.main()
    assert events[0] == FAULTY and events[1][0] == 'effect' and set(events[1][1]['observed']) == {'grades'}
    images = [c['image'] for c in live['deployment']['spec']['template']['spec']['containers']]
    assert images == [GOOD, FAULTY]
    with pytest.raises(AssertionError, match='Reset demo'):
        grade_image.main()
    events.clear()
    grade_image.restore()
    assert events[0] == GOOD and events[1][0] == 'cleared' and events[1][1]['image_verified']


def test_check_and_wrong_target_never_mutate(cluster, monkeypatch):
    live, events = cluster
    monkeypatch.setattr('sys.argv', ['grade_image', '--check'])
    grade_image.main()
    for wrong in (deployment(uid='other'), deployment(image=GOOD.replace('a', 'c'))):
        live['deployment'] = wrong
        with pytest.raises(AssertionError):
            grade_image.main()
    assert events == []


def test_image_swap_is_guarded_and_bound_to_its_namespace():
    with patch.object(console_runner, 'call') as call, \
         patch.object(console_runner, 'kube_args', return_value=['kubectl']), \
         patch.object(console_runner.subprocess, 'run') as rollout:
        console_runner.replace_image(deployment(), 1, FAULTY, namespace='sentinelops-education')
    args, payload = call.call_args.args
    assert args[:5] == ['-n', 'sentinelops-education', 'patch', 'deployment', 'student-api']
    operations = json.loads(payload)
    assert all(o['op'] == 'test' for o in operations[:-1]) and operations[-1] == {
        'op': 'replace', 'path': '/spec/template/spec/containers/1/image', 'value': FAULTY}
    assert 'sentinelops-education' in rollout.call_args.args[0]


@pytest.mark.parametrize('overrides', [
    {'replicas': 2, 'availableReplicas': 1},
    {'replicas': 1, 'availableReplicas': 0},
    {'replicas': None, 'availableReplicas': 1},
])
def test_switch_rejects_unsettled_replicas(cluster, overrides):
    live, events = cluster
    live['deployment']['status'].update(overrides)
    with pytest.raises(AssertionError):
        grade_image.restore()
    assert events == []
