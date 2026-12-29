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
            assert 'readinessProbe' in container and 'livenessProbe' in container
            assert container['resources']['requests'] and container['resources']['limits']

    student_dep = deployments['student-api']
    assert student_dep['spec']['strategy'] == {'type': 'Recreate'}
    prom_dep = deployments['prometheus']
    assert prom_dep['spec']['strategy'] == {'type': 'Recreate'}
    assert {'name': 'data', 'persistentVolumeClaim': {'claimName': 'education-prometheus'}} in prom_dep['spec']['template']['spec']['volumes']
    containers = {c['name']: c for c in student_dep['spec']['template']['spec']['containers']}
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
