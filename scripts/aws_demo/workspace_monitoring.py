"""Workspace-specific, read-only Grafana dashboards and in-cluster telemetry routes."""
import json

from scripts.aws_demo import education, render_all
from sentinelops.remediation.domain import image_digest

SHOP = 'sentinelops-b-actions'
SCHOOL = education.NAMESPACE
PROM = {'ecommerce': 'sentinelops-prometheus', 'education': 'education-prometheus'}
ROOT = '/grafana/'
HOME = 'sentinelops-workspaces'
SERVICES = {
    'ecommerce': ['checkout-service', 'inventory-service', 'payment-service'],
    'education': ['student-api', 'grade-service', 'course-service', 'tuition-service'],
}


def _link(title, url):
    return {'title': title, 'url': url, 'type': 'link', 'targetBlank': False}


def _tool(key, kind):
    # Viewer accounts can open dashboards but do not have Grafana Explore access.
    suffix = '-traces' if kind == 'jaeger' else ''
    return f'{ROOT}d/sentinelops-{key}{suffix}/'


def _navigation(key, current=None):
    other = 'education' if key == 'ecommerce' else 'ecommerce'
    links = [
        _link('Workspace', ROOT + 'd/' + HOME + '/'),
        _link(other.capitalize(), ROOT + 'd/sentinelops-' + other + '/'),
    ]
    for kind in ('prometheus', 'jaeger'):
        if current != kind:
            links.append(_link(kind.capitalize() + ' · ' + key.capitalize(), _tool(key, kind)))
    return links


def _dashboard(uid, title, panels, links, tags, **options):
    return json.dumps({'uid': uid, 'title': title, 'schemaVersion': 39, 'editable': False,
                       'tags': tags, 'timezone': 'browser', 'time': {'from': 'now-6h', 'to': 'now'},
                       'refresh': '30s', 'links': links, 'panels': panels, **options}, ensure_ascii=False)


def _registry_panel(source):
    # The collector keeps old series for several minutes. Select only labels
    # belonging to the newest complete snapshot, including an empty registry.
    current = ' == on() group_left() (max(sentinelops_admin_snapshot_seconds) > time() - 90)'
    recent = 'sentinelops_admin_endpoint_seconds' + current
    spaces = 'sentinelops_admin_workspace_seconds' + current
    # Scraping an unchanged counter doesn't mean a request reached the service.
    counter = 'sentinelops_http_requests_total[15m]'
    samples = f'present_over_time({counter})'
    requests = f'sum by(service,method,route) (increase({counter}))'
    match = 'on(service,method,route)'
    expr = (
        f'label_replace(({recent}) and {match} ({requests} > 0), "telemetry", "Có yêu cầu", "service", ".+") or '
        f'label_replace(({recent}) and {match} ({requests} == 0), "telemetry", "Không có yêu cầu", "service", ".+") or '
        f'label_replace((({recent}) and {match} {samples}) unless {match} ({requests}), '
        f'"telemetry", "Chưa đủ mẫu", "service", ".+") or '
        f'label_replace(({recent}) unless {match} {samples}, "telemetry", "Chưa có dữ liệu", "service", ".+") or '
        f'label_replace(({spaces}) unless on(workspace) ({recent}), "telemetry", "Chưa có endpoint", "workspace", ".+")'
    )
    labels = {'workspace_name': 'Workspace', 'service': 'Dịch vụ', 'method': 'HTTP', 'route': 'Endpoint',
              'telemetry': 'Lưu lượng 15 phút', 'p95_ms': 'SLO p95 (ms)', 'error_rate_pct': 'SLO lỗi (%)',
              'enabled': 'Bật', 'workspace': 'ID'}
    widths = {'HTTP': 74, 'Dịch vụ': 156, 'Endpoint': 224, 'Lưu lượng 15 phút': 164,
              'SLO p95 (ms)': 116, 'SLO lỗi (%)': 104, 'Bật': 92}
    return {
        'id': 8, 'type': 'table', 'title': 'Endpoint từ Admin · Ngưỡng SLO và dữ liệu thực tế',
        'description': 'Tự cập nhật từ Admin. Lưu lượng dựa trên mức tăng bộ đếm trong 15 phút. Cần ít nhất hai mẫu để tính mức tăng. Không bao gồm endpoint đã lưu trữ.',
        'gridPos': {'x': 0, 'y': 5, 'w': 24, 'h': 9}, 'datasource': source,
        'targets': [{'refId': 'A', 'datasource': source, 'expr': expr,
                     'instant': True, 'range': False, 'format': 'table'}],
        'transformations': [
            {'id': 'filterFieldsByName', 'options': {'include': {'names': list(labels)}}},
            {'id': 'organize', 'options': {'indexByName': {k: i for i, k in enumerate(labels)},
                                           'renameByName': labels}},
        ],
        'options': {'showHeader': True},
        'fieldConfig': {'defaults': {'custom': {'minWidth': 70}}, 'overrides': [
            {'matcher': {'id': 'byName', 'options': 'Bật'}, 'properties': [{
                'id': 'mappings', 'value': [{'type': 'value', 'options': {
                    'true': {'text': 'Bật', 'color': 'green'}, 'false': {'text': 'Tạm tắt', 'color': 'orange'}}}]}]},
            *[{'matcher': {'id': 'byName', 'options': name},
               'properties': [{'id': 'custom.width', 'value': width}]} for name, width in widths.items()],
        ]},
    }


def _education_sources(source):
    # The collector may continue exposing its last samples after an interruption.
    fresh = ('(sentinelops_education_observed_seconds > time() - 30) '
             'and on() (max(up{job="otel-collector"}) == 1)')

    def query(metric):
        return (f'sum by (route, method, traffic_source) (sentinelops_education_{metric}_60s '
                f'and on(service,method,route) ({fresh}))')

    requests = query('requests')
    counts = (
        f'label_replace(({requests} == 0), "state", "Chưa có lượt dùng", "route", ".+") or '
        f'label_replace((({requests} > 0) < 30), "state", "Ít mẫu", "route", ".+") or '
        f'label_replace(({requests} >= 30), "state", "Từ 30 lượt", "route", ".+") or '
        f'label_replace(((sum by (route, method, traffic_source) '
        f'(present_over_time(sentinelops_education_requests_60s[15m])) unless ({requests})) * NaN), '
        f'"state", "Thiếu telemetry", "route", ".+")'
    )
    labels = {'route': 'Endpoint', 'method': 'HTTP', 'traffic_source': 'Nguồn',
              'Value #A': 'Yêu cầu', 'Value #B': 'Lỗi 5xx', 'state': 'Mẫu trong 60 giây'}
    return {
        'id': 9, 'title': 'Education · Yêu cầu theo nguồn trong 60 giây', 'type': 'table',
        'datasource': source, 'gridPos': {'x': 0, 'y': 32, 'w': 24, 'h': 13},
        'description': 'Theo từng API, gồm cả lời gọi nội bộ. Đếm yêu cầu, không đếm người dùng. '
                       'Bỏ mẫu cũ hơn 30 giây. SLO và dự báo demo vẫn dùng tổng lưu lượng.',
        'targets': [{'refId': ref, 'datasource': source, 'expr': expr, 'instant': True,
                     'range': False, 'format': 'table'} for ref, expr in [('A', counts), ('B', query('errors'))]],
        'transformations': [
            {'id': 'merge', 'options': {}},
            {'id': 'filterFieldsByName', 'options': {'include': {'names': list(labels)}}},
            {'id': 'organize', 'options': {'indexByName': {k: i for i, k in enumerate(labels)},
                                           'renameByName': labels}}],
        'fieldConfig': {'defaults': {'noValue': '—', 'custom': {'minWidth': 70}}, 'overrides': [
            {'matcher': {'id': 'byName', 'options': 'Yêu cầu'}, 'properties': [
                {'id': 'mappings', 'value': [{'type': 'special', 'options': {
                    'match': 'nan', 'result': {'text': '—'}}}]}]},
            {'matcher': {'id': 'byName', 'options': 'Nguồn'}, 'properties': [
                {'id': 'mappings', 'value': [{'type': 'value', 'options': {
                    'portal': {'text': 'Cổng sinh viên'}, 'synthetic': {'text': 'Giả lập'},
                    'unknown': {'text': 'Chưa xác định'}}}]}]},
            {'matcher': {'id': 'byName', 'options': 'Endpoint'},
             'properties': [{'id': 'custom.width', 'value': 225}]},
            {'matcher': {'id': 'byName', 'options': 'Mẫu trong 60 giây'},
             'properties': [{'id': 'custom.width', 'value': 190}]}]},
        'options': {'showHeader': True, 'sortBy': [{'displayName': 'Lỗi 5xx', 'desc': True}]},
    }


def _overview(key):
    source = {'type': 'prometheus', 'uid': PROM[key]}
    requests = 'sentinelops_http_requests_total{route=~"/v1/.+"}'
    histogram = 'sentinelops_http_request_duration_ms_milliseconds_bucket{route=~"/v1/.+"}'
    # A missing series stays missing. A last scrape is not a request timestamp.
    rate = 'sum by (service) (rate(' + requests + '[5m]))'
    latency = 'histogram_quantile(0.95, sum by (le, service) (rate(' + histogram + '[5m])))'
    queries = [
        ('Thu thập OpenTelemetry', 'max(up{job="otel-collector"})', 'short', 'stat', 'Collector'),
        ('Dịch vụ có dữ liệu trong 24 giờ', 'count(count by (service) (last_over_time(' + requests + '[24h])))',
         'short', 'stat', 'Dịch vụ'),
        ('Lần thu thập API gần nhất · 24 giờ',
         '1000 * max(max_over_time(timestamp(' + requests + ')[24h:1m]))', 'dateTimeAsLocal', 'stat', 'API'),
        ('Lưu lượng · trung bình 5 phút', rate, 'reqps', 'timeseries', '{{service}}'),
        ('Độ trễ p95 · 5 phút', latency, 'ms', 'timeseries', '{{service}}'),
        ('Yêu cầu theo mã HTTP · 5 phút', 'sum by (service, status_code) (increase(' + requests + '[5m]))',
         'short', 'timeseries', '{{service}} · {{status_code}}'),
        ('Lưu lượng theo endpoint · 5 phút', 'sum by (method, route) (rate(' + requests + '[5m]))',
         'reqps', 'timeseries', '{{method}} {{route}}'),
    ]
    panels = []
    for i, (label, expr, unit, kind, legend) in enumerate(queries):
        stat = kind == 'stat'
        grid = ({'x': 8*i, 'y': 0, 'w': 8, 'h': 5} if stat else
                {'x': 12*((i-3) % 2), 'y': 14 + 9*((i-3)//2), 'w': 12, 'h': 9})
        defaults = {'unit': unit, 'noValue': 'Chưa có mẫu trong khoảng đã chọn'}
        if stat:
            defaults['color'] = {'mode': 'fixed', 'fixedColor': 'blue'}
        if i == 0:
            defaults['mappings'] = [{'type': 'value', 'options': {
                '1': {'text': 'Đang hoạt động', 'color': 'green'},
                '0': {'text': 'Mất kết nối', 'color': 'red'}}}]
        panels.append({'id': i+1, 'title': label, 'type': kind, 'datasource': source, 'gridPos': grid,
                       'fieldConfig': {'defaults': defaults, 'overrides': []},
                       'targets': [{'refId': 'A', 'datasource': source, 'expr': expr, 'instant': stat,
                                    'range': not stat, 'legendFormat': legend}]})
    panels.insert(3, _registry_panel(source))
    if key == 'education':
        panels.append(_education_sources(source))
    links = _navigation(key, 'prometheus')
    if key == 'ecommerce':
        links.extend(_link(label, ROOT + 'd/sentinelops-' + uid + '/') for uid, label in
                     [('slo', 'SLO'), ('incidents', 'Incidents'), ('workers', 'Workers'), ('risk', 'Risk')])
    return panels, links


def _traces(key, ui_origin):
    source = {'type': 'jaeger', 'uid': key + '-traces'}
    services = SERVICES[key]
    variable = {'name': 'service', 'label': 'Dịch vụ', 'type': 'custom',
                'query': ','.join(services), 'multi': False, 'includeAll': False,
                'current': {'text': services[0], 'value': services[0]},
                'options': [{'text': s, 'value': s, 'selected': s == services[0]} for s in services]}
    # Jaeger's default Trace ID action opens Explore, which redirects Viewers to Home.
    # Grafana prefixes relative data links with its own /grafana/ subpath.
    detail = f'{ui_origin}/ui/?view=trace&workspace={key}&traceId=' + '${__value.raw}'
    panel = {'id': 1, 'title': 'Trace gần nhất · ${service}', 'type': 'table',
             'description': 'Chọn khoảng thời gian tối đa 24 giờ. Jaeger giữ các trace gần nhất trong bộ nhớ.',
             'gridPos': {'x': 0, 'y': 0, 'w': 24, 'h': 17}, 'datasource': source,
             'targets': [{'refId': 'A', 'datasource': source, 'queryType': 'search',
                          'service': '${service}', 'limit': 50}],
             'fieldConfig': {'overrides': [{
                 'matcher': {'id': 'byName', 'options': 'Trace ID'},
                 'properties': [{'id': 'links', 'value': [{'title': 'Xem trace', 'url': detail}]}],
             }]},
             'options': {'showHeader': True, 'sortBy': [{'displayName': 'startTime', 'desc': True}]}}
    return _dashboard('sentinelops-' + key + '-traces', key.capitalize() + ' · Jaeger',
                      [panel], _navigation(key, 'jaeger'), [key, 'sentinelops'], templating={'list': [variable]})


def configure(datasource, dashboards, *, ui_origin):
    sources = datasource['datasources']
    original, = sources
    sources.append({**original, 'name': 'Education · Prometheus', 'uid': PROM['education'],
                    'url': f'http://prometheus.{SCHOOL}.svc.cluster.local:9090', 'isDefault': False})
    for name, text in dashboards.items():
        doc = json.loads(text)
        doc['tags'] = sorted(set(doc.get('tags', [])) | {'ecommerce'})
        doc['links'] = [_link('Ecommerce', ROOT + 'd/sentinelops-ecommerce/'), *_navigation('ecommerce', 'prometheus'),
                        *doc.get('links', [])]
        dashboards[name] = json.dumps(doc, ensure_ascii=False)
    panels = []
    for i, (key, namespace) in enumerate([('ecommerce', SHOP), ('education', SCHOOL)]):
        title = key.capitalize()
        sources.append({'type': 'jaeger', 'name': title + ' · Jaeger', 'uid': key + '-traces',
                        'access': 'proxy', 'isDefault': False, 'editable': False,
                        'url': f'http://jaeger-grafana-compat.{namespace}.svc.cluster.local:16687'})
        charts, links = _overview(key)
        dashboards[f'sentinelops-{key}.json'] = _dashboard(
            'sentinelops-' + key, title + ' · Prometheus', charts, links, [key, 'sentinelops'])
        dashboards[f'sentinelops-{key}-traces.json'] = _traces(key, ui_origin)
        description = ('Đặt hàng, tồn kho và thanh toán' if key == 'ecommerce' else
                       'Điểm, học phần và học phí')
        text = (f'## [{title}]({_tool(key, "prometheus")}) · {description}\n\n'
                f'[Prometheus · Chỉ số]({_tool(key, "prometheus")}) · '
                f'[Jaeger · Trace]({_tool(key, "jaeger")})')
        panels.append({'id': i+1, 'type': 'text', 'title': '', 'gridPos': {'x': 12*i, 'y': 0, 'w': 12, 'h': 5},
                       'options': {'mode': 'markdown', 'content': text}})
        for row, panel in enumerate(charts[4:6]):
            chart = panel.copy()
            chart['id'] = 3 + i + 2*row
            chart['title'] = title + ' · ' + chart['title']
            chart['gridPos'] = {**chart['gridPos'], 'x': i*12, 'y': 5 + row*9}
            panels.append(chart)
    dashboards[HOME + '.json'] = _dashboard(HOME, 'Giám sát theo workspace', panels, [], ['sentinelops'])


def infrastructure(bridge_image):
    """Only Grafana may cross into Education on the two read-only query ports."""
    docs = render_all.jaeger_compat(image_digest(bridge_image), namespace=SCHOOL)
    policies = []
    for app, port in [('prometheus', 9090), ('jaeger-grafana-compat', 16687)]:
        policy = education._network_policy(app, [('http', port)])
        policy['metadata']['name'] = app + '-grafana-read'
        policy['spec']['ingress'][0]['from'] = [{
            'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': SHOP}},
            'podSelector': {'matchLabels': {'app': 'grafana'}},
        }]
        policies.append(policy)
    return [*policies, *docs]
