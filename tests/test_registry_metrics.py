from types import SimpleNamespace

from sentinelops.admin.migration import prepare_pair
from sentinelops.admin.registry import AdminServiceRegistry
from sentinelops.admin.registry_metrics import snapshot


def test_snapshot_tracks_catalog_changes_without_exporting_identity_or_credentials(tmp_path):
    prepare_pair(tmp_path/"parent.db")
    prepare_pair(tmp_path/"child.db")
    parent = AdminServiceRegistry(tmp_path/'parent.db', endpoints_enabled=True)
    child = AdminServiceRegistry(tmp_path/'child.db', endpoints_enabled=True)
    spaces = [{'id': 'education--science', 'name': 'Science'}]
    management = SimpleNamespace(
        catalog=SimpleNamespace(list=lambda: spaces),
        workspace=SimpleNamespace(public_config=lambda: {
            'workspace': {'id': 'education', 'name': 'Education', 'origin': 'private-origin'}}),
        registry=parent,
    )
    children = {'education--science': child}

    def read():
        payload = snapshot(management, children)
        assert 'private-' not in str(payload)
        metrics = payload['resourceMetrics'][0]['scopeMetrics'][0]['metrics']
        assert len({p['asDouble'] for m in metrics for p in m['gauge']['dataPoints']}) == 1
        return {m['name']: [{a['key']: a['value']['stringValue'] for a in p['attributes']}
                            for p in m['gauge']['dataPoints']] for m in metrics}

    endpoints = 'sentinelops_admin_endpoint_seconds'
    assert len(read()['sentinelops_admin_workspace_seconds']) == 2
    data = dict(name='catalog-api', method='GET', route='/v1/list', p95_ms=300,
                error_rate_pct=1, enabled=True, revision=0)
    key = child.save_endpoint(data, actor='private-actor')['endpoint_id']
    item, = read()[endpoints]
    assert item['workspace'] == 'education--science' and item['service'] == 'catalog-api'
    spaces[0]['name'] = 'Courses'
    child.save_endpoint(dict(data, revision=1, enabled=False, p95_ms=410), actor='private-actor')
    item, = read()[endpoints]
    assert item['workspace_name'] == 'Courses' and item['enabled'] == 'false' and float(item['p95_ms']) == 410
    child.archive_endpoint(key, 2, actor='private-actor')
    assert endpoints not in read()
    child.save_endpoint(dict(data, revision=3), actor='private-actor')
    assert read()[endpoints][0]['enabled'] == 'true'
    spaces.clear()
    assert endpoints not in read() and len(read()['sentinelops_admin_workspace_seconds']) == 1
