"""Offline checks for scripts.aws_demo.education manifest rendering."""
from __future__ import annotations

import pytest
import yaml

from scripts.aws_demo import education

IMAGES = {
    'operator-ui': '123456789012.dkr.ecr.ap-southeast-1.amazonaws.com/sentinelops/control-plane@sha256:' + 'a' * 64,
    'otel-collector': 'otel/opentelemetry-collector-contrib@sha256:' + 'b' * 64,
    'prometheus': 'prom/prometheus@sha256:' + 'c' * 64,
    'jaeger': 'cr.jaegertracing.io/jaegertracing/jaeger@sha256:' + 'd' * 64,
}


def _by_kind(docs: list[dict], kind: str) -> dict[str, dict]:
    return {doc['metadata']['name']: doc for doc in docs if doc['kind'] == kind}


def test_render_rejects_bad_images():
    with pytest.raises(ValueError):
        education.render({k: v for k, v in IMAGES.items() if k != 'jaeger'})
    with pytest.raises(ValueError):
        education.render({**IMAGES, 'extra': IMAGES['jaeger']})
    with pytest.raises(ValueError):
        education.render({**IMAGES, 'operator-ui': 'sentinelops/control-plane:latest'})


def test_render_namespace_services_storage_and_no_ui():
    docs = education.render(IMAGES)
    namespaces = _by_kind(docs, 'Namespace')
    assert list(namespaces) == ['sentinelops-education']

    for doc in docs:
        if doc['kind'] != 'Namespace':
            assert doc['metadata']['namespace'] == 'sentinelops-education'
        assert doc['kind'] not in {'Ingress', 'Secret', 'ServiceAccount', 'Role', 'ClusterRole'}

    services = _by_kind(docs, 'Service')
    assert set(services) == {'otel-collector', 'prometheus', 'jaeger'}
    for svc in services.values():
        assert svc['spec']['type'] == 'ClusterIP'
    assert {p['port'] for p in services['otel-collector']['spec']['ports']} == {4318, 8889}
    assert [p['port'] for p in services['prometheus']['spec']['ports']] == [9090]
    assert {p['port'] for p in services['jaeger']['spec']['ports']} == {16686, 4317}

    policies = _by_kind(docs, 'NetworkPolicy')
    assert set(policies) == {'jaeger-ingress', 'otel-collector-ingress', 'prometheus-ingress'}
    for name, expected_ports in (
        ('jaeger-ingress', {16686, 4317}),
        ('otel-collector-ingress', {4318, 8889}),
        ('prometheus-ingress', {9090}),
    ):
        spec = policies[name]['spec']
        assert spec['policyTypes'] == ['Ingress']
        assert spec['ingress'][0]['from'] == [
            {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'sentinelops-education'}}}
        ]
        assert {p['port'] for p in spec['ingress'][0]['ports']} == expected_ports

    pvcs = _by_kind(docs, 'PersistentVolumeClaim')
    assert set(pvcs) == {'education-courses', 'education-prometheus'}
    for pvc in pvcs.values():
        assert pvc['spec']['storageClassName'] == 'sentinelops-gp3-kms'
        assert pvc['spec']['accessModes'] == ['ReadWriteOnce']


def test_student_pod_hardening_loopback_and_configs():
    docs = education.render(IMAGES)
    deployments = _by_kind(docs, 'Deployment')
    assert set(deployments) == {'student-api', 'otel-collector', 'prometheus', 'jaeger'}

    for name, dep in deployments.items():
        pod_spec = dep['spec']['template']['spec']
        assert pod_spec['automountServiceAccountToken'] is False
        pod_sc = pod_spec['securityContext']
        assert pod_sc['runAsNonRoot'] is True
        assert pod_sc['seccompProfile'] == {'type': 'RuntimeDefault'}
        for container in pod_spec['containers']:
            assert '@sha256:' in container['image']
            sc = container['securityContext']
            assert sc['allowPrivilegeEscalation'] is False
            assert sc['readOnlyRootFilesystem'] is True
            assert sc['capabilities'] == {'drop': ['ALL']}
            if container['name'] != 'education-traffic':
                assert 'readinessProbe' in container and 'livenessProbe' in container
            assert container['resources']['requests'] and container['resources']['limits']

    student_dep = deployments['student-api']
    assert student_dep['spec']['strategy'] == {'type': 'Recreate'}
    prom_dep = deployments['prometheus']
    assert prom_dep['spec']['strategy'] == {'type': 'Recreate'}
    assert {'name': 'data', 'persistentVolumeClaim': {'claimName': 'education-prometheus'}} in prom_dep['spec']['template']['spec']['volumes']
    containers = {c['name']: c for c in student_dep['spec']['template']['spec']['containers']}
    driver = containers.pop('education-traffic')
    assert driver['image'] == IMAGES['operator-ui']
    assert driver['command'] == ['python', '-B', '-u', '/driver/traffic.py']
    assert driver['volumeMounts'] == [{'name': 'traffic', 'mountPath': '/driver', 'readOnly': True}]
    assert not {'env', 'envFrom', 'ports', 'readinessProbe'} & driver.keys()
    template = student_dep['spec']['template']
    assert {'name': 'traffic', 'configMap': {'name': 'education-traffic'}} in template['spec']['volumes']
    data = _by_kind(docs, 'ConfigMap')['education-traffic']['data']
    assert template['metadata']['annotations']['sentinelops.io/traffic-sha256'] == education._sha256(data)
    assert set(containers) == {'student-api', 'course-service', 'grade-service', 'tuition-service'}
    port_names = [p['name'] for c in containers.values() for p in c['ports']]
    assert len(port_names) == len(set(port_names)) == 4
    for c in containers.values():
        assert c['image'] == IMAGES['operator-ui']
        assert '--host' in c['command'] and '127.0.0.1' in c['command']
        assert any(e['name'] == 'OTEL_EXPORTER_OTLP_ENDPOINT' and e['value'] == 'http://otel-collector:4318' for e in c['env'])
        assert 'exec' in c['readinessProbe']
    course_mounts = {m['mountPath']: m for m in containers['course-service']['volumeMounts']}
    assert '/data' in course_mounts and not course_mounts['/data'].get('readOnly')
    assert '--database' in containers['course-service']['command'] and '/data/courses.db' in containers['course-service']['command']
    assert '--course-port' in containers['tuition-service']['command'] and '8103' in containers['tuition-service']['command']
    assert '--grade-port' not in containers['tuition-service']['command']
    assert '--course-port' in containers['student-api']['command'] and '--grade-port' in containers['student-api']['command']

    cms = _by_kind(docs, 'ConfigMap')
    assert {'__init__.py', 'otel.py', 'student_api.py'} == set(cms['education-scripts']['data'])
    otel = yaml.safe_load(cms['education-otel-config']['data']['config.yaml'])
    assert otel['exporters']['otlp'] == {'endpoint': 'jaeger:4317', 'tls': {'insecure': True}}
    assert otel['service']['pipelines']['metrics']['processors'] == []
    prom = yaml.safe_load(cms['education-prometheus-config']['data']['prometheus.yml'])
    assert prom['scrape_configs'][0]['honor_labels'] is True
    assert prom['scrape_configs'][0]['static_configs'][0]['targets'] == ['otel-collector:8889']
    jaeger = yaml.safe_load(cms['education-jaeger-config']['data']['config.yaml'])
    assert jaeger['extensions']['jaeger_query']['http']['endpoint'] == '0.0.0.0:16686'
    assert len(list(yaml.safe_load_all(yaml.safe_dump_all(docs, sort_keys=False)))) == len(docs)


def test_education_traffic_only_reads_fixed_loopback_routes(monkeypatch):
    from unittest.mock import MagicMock

    code = _by_kind(education.render(IMAGES), 'ConfigMap')['education-traffic']['data']['traffic.py']
    scope = {'__name__': 'offline_test'}
    exec(compile(code, '<traffic ConfigMap>', 'exec'), scope)
    connection = MagicMock()
    monkeypatch.setitem(scope, 'HTTPConnection', connection)
    response = connection.return_value.getresponse.return_value.__enter__.return_value
    response.status = 503
    assert scope['ROUTES'] == ((8101, '/v1/student/courses'), (8101, '/v1/student/grades'),
                               (8104, '/v1/tuition/estimate'))
    for port, path in scope['ROUTES']:
        connection.reset_mock()
        assert scope['read'](port, path) == '503'
        connection.assert_called_once_with('127.0.0.1', port, timeout=4)
        connection.return_value.request.assert_called_once_with(
            'GET', path, headers={'User-Agent': 'SentinelOps-education-demo/1', 'X-SentinelOps-Demo': '1'})
        connection.return_value.close.assert_called_once()


def test_education_traffic_rate_and_failure_recovery(monkeypatch, capsys):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.aws_demo import education_traffic as traffic

    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(traffic, 'time', SimpleNamespace(monotonic=Mock(side_effect=[0, 0, .1, 1, 4, 4, 30])))
    monkeypatch.setattr(traffic, 'read', Mock(side_effect=[ConnectionRefusedError(), '503', '200']))
    monkeypatch.setattr(traffic, 'asyncio', SimpleNamespace(sleep=sleep, to_thread=asyncio.to_thread))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(traffic.entry(*traffic.ROUTES[0]))
    assert sleeps == [.9, 0, 0]
    assert yaml.safe_load(capsys.readouterr().out)['counts'] == {'ConnectionRefusedError': 1, '503': 1, '200': 1}
