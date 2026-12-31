"""Offline input guards, namespace composition and real traffic-driver behavior."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import httpx
import pytest

from scripts.aws_demo import render_all as pipeline


def inputs():
    folder = pipeline.ROOT / 'scripts/aws_demo'
    return (pipeline.read_json(folder / 'k8s-images.example.json'),
            pipeline.terraform_values(pipeline.read_json(folder / 'k8s-terraform.example.json')),
            pipeline.read_json(folder / 'k8s-runtime.example.json'))


def test_namespace_and_observed_uid_composition():
    images, tf, runtime = inputs()
    groups = pipeline.render(images, tf, runtime)
    docs = [doc for group in groups.values() for doc in group]
    identities = [(doc['apiVersion'], doc['kind'], doc['metadata'].get('namespace'), doc['metadata']['name']) for doc in docs]
    assert len(identities) == len(set(identities))
    assert {doc['metadata']['name'] for doc in docs if doc['kind'] == 'Namespace'} == {'sentinelops', 'sentinelops-b-actions'}
    kube = next(doc for doc in docs if doc['kind'] == 'ConfigMap' and doc['metadata']['name'] == pipeline.workers.KUBE_CONFIG)
    data = json.loads(kube['data']['kubernetes.json'])
    assert data['server'] == 'https://eks.example.invalid:443'
    assert data['token_file'] == pipeline.workers.OBSERVER_MOUNT + '/token'
    assert data['ca_file'] == pipeline.workers.OBSERVER_MOUNT + '/ca.crt'
    assert data['deployment_uids'] == runtime['deployment_uids']
    assert data['target']['cluster_uid'] == runtime['cluster_uid']
    assert not any(doc['kind'] == 'Secret' for doc in docs)


def test_early_warning_manifest_uses_live_ui_on_the_controller_pvc():
    images, tf, runtime = inputs()
    repository = tf['image_repository_urls']['control-plane']
    images['operator-ui'] = repository + '@sha256:' + 'a' * 64
    tf.update(edge_domain='demo.example.invalid', edge_api_node_port=30081,
              operator_login_domain='https://login.example.invalid',
              operator_oidc_binding={**runtime['oidc'], 'audience_claim': 'client_id',
                                     'audience': 'operator-client', 'approval_scope': 'sentinelops/remediation.approve'},
              demo_alerts_topic_arn='arn:aws:sns:ap-southeast-1:123456789012:demo-alerts')
    runtime.update(early_warning=True, model_claim='model-artifacts',
                   model_release_ref='artifact://manifests/' + 'f' * 64 + '.json')

    groups = pipeline.render(images, tf, runtime)
    consumers = {}
    for doc in groups['40-workers.yaml']:
        if doc['kind'] != 'Deployment':
            continue
        pod = doc['spec']['template']['spec']
        assert pod['automountServiceAccountToken'] is False
        assert 'incident-observer-credentials' not in str(pod)
        for volume in pod['volumes']:
            if 'projected' not in volume:
                continue
            assert volume['projected']['sources'][0]['serviceAccountToken']['expirationSeconds'] == 3600
            for container in pod['containers'] + pod.get('initContainers', []):
                for mount in container['volumeMounts']:
                    if mount['name'] == volume['name']:
                        assert mount['readOnly'] and 'subPath' not in mount
                        consumers[container['name']] = pod['serviceAccountName']
    assert consumers == {'incident-worker': 'incident-worker', 'remediation-controller': 'payment-rollback'}
    config, service = groups['30-api.yaml']
    assert config['kind'] == 'ConfigMap'
    assert config['data']['SENTINELOPS_OIDC_LOGIN_DOMAIN'] == tf['operator_login_domain']
    assert config['data']['SENTINELOPS_OIDC_AUDIENCE'] == 'operator-client'
    assert service['spec']['ports'][0]['nodePort'] == 30081
    assert service['spec']['selector'] == {'app': 'remediation-controller'}
    deployments = {doc['metadata']['name']: doc for doc in groups['40-workers.yaml'] if doc['kind'] == 'Deployment'}
    controller = deployments['remediation-controller']
    assert config['metadata']['namespace'] == service['metadata']['namespace'] == controller['metadata']['namespace']
    containers = {c['name']: c for c in controller['spec']['template']['spec']['containers']}
    assert containers['operator-ui']['image'] == images['operator-ui']
    assert containers['remediation-controller']['image'] == images['control-plane']
    assert tf['demo_alerts_topic_arn'] in containers['notifier']['args']
    assert 'https://demo.example.invalid/ui/' in containers['notifier']['args']
    incident = deployments['sentinelops-incident-worker']['spec']['template']['spec']['containers']
    assert [c['name'] for c in incident] == ['incident-worker', 'risk-worker']
    assert runtime['model_release_ref'] in incident[1]['args']

    images['operator-ui'] = images['control-plane']
    with pytest.raises(ValueError, match='distinct live overlay digest'):
        pipeline.render(images, tf, runtime)


@pytest.mark.parametrize('change', ['image-tag', 'reader-role', 'missing-uid', 'region', 'repository'])
def test_invalid_bindings_are_rejected(change):
    images, tf, runtime = deepcopy(inputs())
    if change == 'image-tag':
        images['postgres'] = 'postgres:17'
    elif change == 'reader-role':
        tf['collector_bindings']['exporter_role_arn'] = 'arn:aws:iam::123456789012:role/sentinelops-telemetry-reader'
    elif change == 'missing-uid':
        runtime['deployment_uids'].pop('payment-service')
    elif change == 'region':
        tf['region'] = 'eu-central-1'
    else:
        images['control-plane'] = images['control-plane'].replace('123456789012', '111111111111')
    with pytest.raises(ValueError):
        pipeline.render(images, tf, runtime)


def test_existing_driver_hits_all_business_routes_at_60_per_minute_without_network():
    docs = pipeline.traffic(inputs()[0]['application'])
    code = docs[0]['data']['traffic.py']
    scope = {'__name__': 'offline_traffic_test'}
    exec(compile(code, '<traffic ConfigMap>', 'exec'), scope)
    elapsed = [0.0]
    start = datetime(2026, 11, 18, tzinfo=timezone.utc)
    observed = []

    async def sleep(seconds):
        elapsed[0] += seconds

    def respond(request):
        observed.append((request.url.host, request.method, request.url.path))
        return httpx.Response(200, headers={
            'x-trace-id': request.headers['traceparent'].split('-')[1],
            'x-correlation-id': request.headers['x-correlation-id']})

    scope['clock'] = lambda: start + timedelta(seconds=elapsed[0])
    scope['asyncio'] = SimpleNamespace(get_running_loop=lambda: SimpleNamespace(time=lambda: elapsed[0]),
                                       sleep=sleep, gather=asyncio.gather)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            urls = {service: f'http://{service}:8000' for service in scope['BUSINESS_ROUTES']}
            counts = await scope['drive'](client, urls, start + timedelta(seconds=60), False)
            assert counts == {service: {'200': 60} for service in urls}
    asyncio.run(exercise())
    assert set(observed) == {
        ('checkout-service', 'POST', '/v1/checkout'),
        ('payment-service', 'POST', '/v1/payments/charge'),
        ('inventory-service', 'GET', '/v1/inventory/sku-001')}


def test_schema_failure_does_not_publish_output(tmp_path, monkeypatch):
    from scripts.aws_demo import validate_k8s

    folder = pipeline.ROOT / 'scripts/aws_demo'
    output = tmp_path / 'artifacts' / 'k8s'
    schema = tmp_path / 'swagger.json'
    monkeypatch.setattr(sys, 'argv', ['render_all',
        str(folder / 'k8s-images.example.json'), str(folder / 'k8s-terraform.example.json'),
        str(folder / 'k8s-runtime.example.json'), '--output', str(output), '--k8s-schema', str(schema)])
    def reject(files, *, spec_path=None):
        assert spec_path == schema
        assert files and all(path.suffix == '.yaml' for path in files)
        raise ValueError('schema validation failed')
    monkeypatch.setattr(validate_k8s, 'validate_files', reject)
    with pytest.raises(ValueError, match='schema validation failed'):
        pipeline.main()
    assert not output.exists()
    assert not list(output.parent.iterdir())


def test_validate_k8s_strict_136_fail_closed(tmp_path, monkeypatch):
    import hashlib
    import json
    import yaml
    from scripts.aws_demo import validate_k8s

    spec = {
        'definitions': {
            'io.k8s.api.core.v1.Namespace': {
                'type': 'object',
                'x-kubernetes-group-version-kind': [{'group': '', 'version': 'v1', 'kind': 'Namespace'}],
                'properties': {
                    'apiVersion': {'type': 'string'},
                    'kind': {'type': 'string'},
                    'metadata': {
                        'type': 'object',
                        'properties': {'name': {'type': 'string'}},
                    },
                },
            }
        }
    }
    raw = json.dumps(spec).encode('utf-8')
    spec_path = tmp_path / 'swagger.json'
    spec_path.write_bytes(raw)
    manifest = tmp_path / 'ns.yaml'
    manifest.write_text(yaml.safe_dump({'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': 'demo'}}))

    monkeypatch.delenv(validate_k8s.SPEC_ENV, raising=False)
    with pytest.raises(ValueError, match='OpenAPI spec required'):
        validate_k8s.validate_files([manifest])
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        validate_k8s.validate_files([manifest], spec_path=spec_path)

    monkeypatch.setattr(validate_k8s, 'SPEC_SHA256', hashlib.sha256(raw).hexdigest())
    assert validate_k8s.validate_files([manifest], spec_path=spec_path) == 1

    manifest.write_text(yaml.safe_dump({'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': 'demo'}, 'bogus': 1}))
    with pytest.raises(ValueError, match='Additional properties are not allowed'):
        validate_k8s.validate_files([manifest], spec_path=spec_path)

    manifest.write_text(yaml.safe_dump({'apiVersion': 'v1', 'kind': 'Widget', 'metadata': {'name': 'demo'}}))
    with pytest.raises(ValueError, match='unknown Kubernetes 1.36.0 schema'):
        validate_k8s.validate_files([manifest], spec_path=spec_path)


def test_render_includes_trace_facade_the_api_reads():
    from web.deployment import observability_api
    groups = pipeline.render(*inputs())
    config, service, deployment = groups['35-traces.yaml']
    assert config['data']['jaeger_compat.py'] == (pipeline.ROOT / "scripts/aws_demo/jaeger_compat.py").read_text()
    host = f"{service['metadata']['name']}.{service['metadata']['namespace']}.svc.cluster.local:{service['spec']['ports'][0]['port']}"
    assert observability_api.TRACES == 'http://' + host
    container = deployment['spec']['template']['spec']['containers'][0]
    assert container['image'] == inputs()[0]['control-plane']
    assert container['securityContext']['readOnlyRootFilesystem'] is True


def workspace_inputs():
    images, tf, runtime = inputs()
    images['operator-ui'] = tf['image_repository_urls']['control-plane'] + '@sha256:' + 'a' * 64
    tf.update(edge_domain='d111aaa.cloudfront.net', edge_api_node_port=30081,
              operator_login_domain='https://login.example.invalid',
              operator_oidc_binding={**runtime['oidc'], 'audience_claim': 'client_id',
                                     'audience': 'operator-client', 'approval_scope': 'sentinelops/remediation.approve'},
              demo_alerts_topic_arn='arn:aws:sns:ap-southeast-1:123456789012:demo-alerts',
              workspace_binding=dict(education_domain='d222bbb.cloudfront.net', education_node_port=30083,
                                     education_audience='education-client'))
    runtime.update(early_warning=True, model_claim='model-artifacts',
                   model_release_ref='artifact://manifests/' + 'f' * 64 + '.json')
    return images, tf, runtime


@pytest.mark.parametrize('change', [
    {'education_domain': 'd111aaa.cloudfront.net'}, {'education_domain': 'example.invalid'},
    {'education_node_port': 30081}, {'education_audience': 'operator-client'},
    {'education_node_port': 30300, 'grafana_node_port': 30300},
])
def test_eks_rejects_shared_workspace_bindings(change):
    images, tf, runtime = workspace_inputs()
    tf['workspace_binding'].update(change)
    with pytest.raises(ValueError):
        pipeline.render(images, tf, runtime)


def test_eks_workspace_stores_and_identity_are_isolated(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from sentinelops.eks_workspace import create_eks_app

    groups = pipeline.render(*workspace_inputs())
    docs = groups['25-workspaces.yaml']
    shop = next(d for d in groups['40-workers.yaml'] if d['kind'] == 'Deployment'
                and d['metadata']['name'] == 'remediation-controller')
    for worker in groups['40-workers.yaml']:
        if worker['kind'] == 'Deployment':
            template = worker['spec']['template']
            terms = template['spec']['affinity']['podAffinity']['requiredDuringSchedulingIgnoredDuringExecution']
            assert terms[0]['topologyKey'] == 'kubernetes.io/hostname'
            assert terms[0]['labelSelector']['matchLabels'].items() <= template['metadata']['labels'].items()
    pod = shop['spec']['template']['spec']
    ui = next(c for c in pod['containers'] if c['name'] == 'operator-ui')
    assert any(i.get('value') == 'ecommerce' for i in ui['env'])
    assert 'create_eks_app' in ui['command'][2]
    from scripts.aws_demo.education import _sha256
    assert shop['spec']['template']['metadata']['annotations']['sentinelops.io/workspace-config-sha256'] == (
        _sha256(groups['30-api.yaml'][0]['data'])
    )
    assert any(v.get('persistentVolumeClaim', {}).get('claimName') == 'ecommerce-workspace' for v in pod['volumes'])
    school = next(d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'education-ui')
    assert school['spec']['strategy']['type'] == 'Recreate' and school['spec']['replicas'] == 1
    assert 'secretKeyRef' not in str(school) and 'ecommerce-workspace' not in str(school)
    assert school['metadata']['namespace'] != shop['metadata']['namespace']
    assert any(d['kind'] == 'Service' and d['spec']['ports'][0].get('nodePort') == 30083 for d in docs)
    for name in list(os.environ):
        if name.startswith('SENTINELOPS_') or name == 'CONTROL_DATABASE_URL':
            monkeypatch.delenv(name)
    for item in school['spec']['template']['spec']['containers'][0]['env']:
        monkeypatch.setenv(item['name'], item['value'])
    # Interrupt first boot before SQLite can publish the pair. Retry should
    # bootstrap normally, while loss after activation must still fail closed.
    with monkeypatch.context() as patch:
        def interrupted(path):
            raise OSError("interrupted bootstrap")

        patch.setattr("sentinelops.eks_workspace.prepare_pair", interrupted)
        with pytest.raises(OSError, match="interrupted bootstrap"):
            create_eks_app(root=tmp_path)
    assert not (tmp_path / 'directory.db').exists()
    app = create_eks_app(root=tmp_path)
    with TestClient(app, base_url='https://d222bbb.cloudfront.net') as client:
        assert client.get('/health').status_code == 200
        assert client.get('/ui/admin/').status_code == 200
        cfg = client.get('/ui/auth-config').json()
        assert cfg['mode'] == 'oidc' and cfg['client_id'] == 'education-client'
        assert cfg['external_only'] and cfg['external_incidents_enabled'] and cfg['endpoints_enabled']
        assert cfg['workspace']['origin'] == 'https://d222bbb.cloudfront.net'
        assert cfg['admin_scope'] in cfg['scopes'] and 'sentinelops/remediation.approve' not in cfg['scopes']
        assert client.get('/v1/admin/endpoints').status_code == 401
        assert client.get('/v1/incidents').status_code == 404
        assert client.get('/ui/auth-config', headers={'Host': 'd111aaa.cloudfront.net'}).status_code == 421
        rows = app.state.admin_registry.list_endpoints()['items']
        assert len(rows) == 4
        row = next(r for r in rows if r['name'] == 'tuition-service')
        assert row['route'] == '/v1/tuition/estimate'
        row.pop('endpoint_id')
        app.state.admin_registry.save_endpoint({**row, 'enabled': False}, actor='fixture')
    again = create_eks_app(root=tmp_path)
    with TestClient(again):
        rows = again.state.admin_registry.list_endpoints()['items']
        assert len(rows) == 4 and not next(r for r in rows if r['name'] == 'tuition-service')['enabled']
    (tmp_path / 'admin.db').rename(tmp_path / 'offline.db')
    with pytest.raises(ValueError, match='missing'):
        create_eks_app(root=tmp_path)
    assert not (tmp_path / 'admin.db').exists()
    monkeypatch.setenv('CONTROL_DATABASE_URL', 'postgresql://unwanted')
    with pytest.raises(ValueError, match='commerce adapters'):
        create_eks_app(root=tmp_path)


@pytest.mark.parametrize('workspace_id,host,canonical_services_status', [
    ('education', 'd222bbb.cloudfront.net', 401),
    ('ecommerce', 'd111aaa.cloudfront.net', 401),
])
def test_eks_workspace_does_not_emit_http_slash_redirects(
    monkeypatch, tmp_path, workspace_id, host, canonical_services_status
):
    from fastapi.testclient import TestClient
    from sentinelops.eks_workspace import create_eks_app

    for name in list(os.environ):
        if name.startswith('SENTINELOPS_') or name == 'CONTROL_DATABASE_URL':
            monkeypatch.delenv(name)
    monkeypatch.setenv('SENTINELOPS_ENV', 'dev')
    monkeypatch.setenv('SENTINELOPS_WORKSPACE_ID', workspace_id)
    monkeypatch.setenv('SENTINELOPS_ECOMMERCE_DOMAIN', 'd111aaa.cloudfront.net')
    monkeypatch.setenv('SENTINELOPS_EDUCATION_DOMAIN', 'd222bbb.cloudfront.net')
    monkeypatch.setenv('SENTINELOPS_OIDC_ISSUER', 'https://cognito-idp.ap-southeast-1.amazonaws.com/ap-southeast-1_Test')
    monkeypatch.setenv('SENTINELOPS_OIDC_AUDIENCE', f'{workspace_id}-client')
    monkeypatch.setenv(
        'SENTINELOPS_OIDC_JWKS_URL',
        'https://cognito-idp.ap-southeast-1.amazonaws.com/ap-southeast-1_Test/.well-known/jwks.json',
    )
    monkeypatch.setenv('SENTINELOPS_OIDC_AUDIENCE_CLAIM', 'client_id')
    monkeypatch.setenv('SENTINELOPS_OIDC_LOGIN_DOMAIN', 'https://sentinelops-dev-operators.auth.ap-southeast-1.amazoncognito.com')
    if workspace_id == 'ecommerce':
        monkeypatch.setenv('CONTROL_DATABASE_URL', 'postgresql://user:pass@127.0.0.1:5432/sentinelops_control')

    app = create_eks_app(root=tmp_path)
    # Simulate internal ALB plain-HTTP origin traffic; spoofed forwarded headers must not be trusted.
    with TestClient(app, base_url=f'http://{host}', follow_redirects=False) as client:
        headers = {'X-Forwarded-Proto': 'http', 'X-Forwarded-Host': 'evil.example.invalid'}
        for path in ('/v1/admin/workspace/', '/v1/admin/services/'):
            response = client.get(path, headers=headers)
            assert response.status_code == 404
            assert 'location' not in response.headers
        assert client.get('/v1/admin/workspace', headers=headers).status_code == 401
        assert client.get('/v1/admin/services', headers=headers).status_code == canonical_services_status
        ui_redirect = client.get('/ui', headers=headers)
        assert ui_redirect.status_code == 307
        assert ui_redirect.headers['location'] == '/ui/'
        assert client.get('/ui/', headers=headers).status_code == 200
        assert client.get('/ui/admin', headers=headers).status_code == 200
        assert client.get('/ui/admin/', headers=headers).status_code == 200
        other_host = 'd111aaa.cloudfront.net' if workspace_id == 'education' else 'd222bbb.cloudfront.net'
        assert client.get('/ui/admin/', headers={'Host': other_host}).status_code == 421


def test_eks_education_proxy_prefix_strips_scope_and_enforces_host_boundary(monkeypatch, tmp_path):
    import asyncio
    from fastapi.testclient import TestClient
    from sentinelops.eks_workspace import create_eks_app

    def setup(ws_id):
        for name in list(os.environ):
            if name.startswith('SENTINELOPS_') or name == 'CONTROL_DATABASE_URL':
                monkeypatch.delenv(name)
        monkeypatch.setenv('SENTINELOPS_ENV', 'dev')
        monkeypatch.setenv('SENTINELOPS_WORKSPACE_ID', ws_id)
        monkeypatch.setenv('SENTINELOPS_ECOMMERCE_DOMAIN', 'd111aaa.cloudfront.net')
        monkeypatch.setenv('SENTINELOPS_EDUCATION_DOMAIN', 'd222bbb.cloudfront.net')
        monkeypatch.setenv('SENTINELOPS_OIDC_ISSUER', 'https://cognito-idp.ap-southeast-1.amazonaws.com/ap-southeast-1_Test')
        monkeypatch.setenv('SENTINELOPS_OIDC_AUDIENCE', f'{ws_id}-client')
        monkeypatch.setenv(
            'SENTINELOPS_OIDC_JWKS_URL',
            'https://cognito-idp.ap-southeast-1.amazonaws.com/ap-southeast-1_Test/.well-known/jwks.json',
        )
        monkeypatch.setenv('SENTINELOPS_OIDC_AUDIENCE_CLAIM', 'client_id')
        monkeypatch.setenv('SENTINELOPS_OIDC_LOGIN_DOMAIN', 'https://sentinelops-dev-operators.auth.ap-southeast-1.amazoncognito.com')
        if ws_id == 'ecommerce':
            monkeypatch.setenv('CONTROL_DATABASE_URL', 'postgresql://user:pass@127.0.0.1:5432/sentinelops_control')
        return create_eks_app(root=tmp_path / ws_id)

    edu_app = setup('education')
    seen_scopes = []
    # Capture the stripped ASGI scope directly inside Education's inner router.
    prefix = '/v1/workspaces/education'
    with TestClient(edu_app, base_url='http://d111aaa.cloudfront.net', follow_redirects=False) as client:
        assert client.get('/health').status_code == 200
        cfg = client.get(f'{prefix}/ui/auth-config')
        assert cfg.status_code == 200
        assert cfg.json()['workspace']['id'] == 'education'
        assert cfg.json()['client_id'] == 'education-client'
        assert client.get(f'{prefix}/v1/admin/workspace').status_code == 401
        assert client.get(f'{prefix}/v1/admin/endpoints').status_code == 401
        assert client.get(f'{prefix}/v1/operations/external-incidents').status_code == 401

        # Wrong Host (including education's own Host) fails closed with 421.
        for bad_host in ('d222bbb.cloudfront.net', 'evil.example.invalid'):
            assert client.get(f'{prefix}/ui/auth-config', headers={'Host': bad_host}).status_code == 421

        # Disallowed methods, suffixes, and traversal fail closed with 404.
        assert client.post(f'{prefix}/ui/auth-config').status_code == 404
        for bad in (
            prefix, f'{prefix}/', f'{prefix}/ui/', f'{prefix}/ui/admin/',
            f'{prefix}/v1/admin', f'{prefix}/v1/operations', f'{prefix}/v1/incidents',
            f'{prefix}/v1/admin/../incidents', f'{prefix}/v1/admin/%2e%2e/incidents',
        ):
            assert client.get(bad).status_code == 404, bad

        # Existing direct Education host paths stay intact.
        direct = client.get('/ui/auth-config', headers={'Host': 'd222bbb.cloudfront.net'})
        assert direct.status_code == 200 and direct.json()['workspace']['id'] == 'education'
        assert client.get('/ui/auth-config').status_code == 421

    # Verify missing Host and raw_path stripping via raw ASGI call.
    from sentinelops.eks_workspace import _WorkspaceBoundaryMiddleware

    async def capture(scope, receive, send):
        seen_scopes.append((scope['path'], scope['raw_path']))
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        await send({'type': 'http.response.body', 'body': b'ok'})

    mw = _WorkspaceBoundaryMiddleware(capture, key='education',
                                      own_host='d222bbb.cloudfront.net',
                                      ecommerce_host='d111aaa.cloudfront.net')

    async def invoke(headers, path, raw_path, method='GET'):
        events = []
        async def send(msg):
            events.append(msg)
        await mw({'type': 'http', 'method': method, 'path': path, 'raw_path': raw_path,
                  'headers': headers, 'query_string': b''}, lambda: None, send)
        return events[0]['status']

    assert asyncio.run(invoke([], f'{prefix}/ui/auth-config', f'{prefix}/ui/auth-config'.encode())) == 421
    assert asyncio.run(invoke(
        [(b'host', b'd111aaa.cloudfront.net'), (b'host', b'd111aaa.cloudfront.net')],
        f'{prefix}/ui/auth-config', f'{prefix}/ui/auth-config'.encode())) == 421
    assert asyncio.run(invoke(
        [(b'host', b'd111aaa.cloudfront.net')],
        f'{prefix}/v1/operations/external-incidents',
        f'{prefix}/v1/operations/external-incidents'.encode())) == 200
    assert seen_scopes == [('/v1/operations/external-incidents', b'/v1/operations/external-incidents')]

    # Ecommerce pod does not serve the prefixed Education path.
    shop_app = setup('ecommerce')
    with TestClient(shop_app, base_url='http://d111aaa.cloudfront.net', follow_redirects=False) as shop_client:
        assert shop_client.get(f'{prefix}/ui/auth-config').status_code == 404


def test_website_access_is_opt_in_and_restricted_to_the_gateway():
    baseline = pipeline.render(*workspace_inputs())
    assert 'website-access' not in str(baseline)
    groups = pipeline.render(*workspace_inputs(), hosted_sites=True)
    records = {(d['kind'], d['metadata']['name']): d for docs in groups.values() for d in docs}
    service = records['Service', 'student-portal']['spec']
    assert service['type'] == 'ClusterIP' and service['selector'] == {'app': 'student-api'}
    assert [p['port'] for p in service['ports']] == [8105]
    rule = records['NetworkPolicy', 'student-portal-ingress']['spec']['ingress'][0]
    assert rule['ports'] == [{'protocol': 'TCP', 'port': 8105}]
    assert rule['from'][0]['podSelector']['matchLabels'] == {'app': 'remediation-controller'}
    refs = {}
    for (kind, name), item in records.items():
        if kind == 'Deployment':
            for container in item['spec']['template']['spec']['containers']:
                for env in container.get('env', []):
                    if env['name'].startswith('SITE_'):
                        refs.setdefault(container['name'], set()).add(env['name'])
    assert refs == {'operator-ui': {'SITE_CREDENTIAL', 'SITE_STUDENT_KEY'},
                    'student-api': {'SITE_STUDENT_KEY'}, 'course-service': {'SITE_COURSES'}}
