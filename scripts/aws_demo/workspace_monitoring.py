"""Workspace-specific, read-only Grafana dashboards and in-cluster telemetry routes."""
from copy import deepcopy
import json

from scripts.aws_demo import education, render_all
from sentinelops.remediation.domain import image_digest

SHOP = 'sentinelops-b-actions'
SCHOOL = education.NAMESPACE
PROM = {'ecommerce': 'sentinelops-prometheus', 'education': 'education-prometheus'}
ROOT = '/grafana/'
HOME = 'sentinelops-workspaces'
SLO = {'ecommerce': 'sentinelops-slo', 'education': 'sentinelops-education-slo'}
LATENCY_NOTE = 'Độ trễ tính cả phản hồi lỗi. HTTP 503 trả ngay có thể làm p95 giảm dù tỷ lệ lỗi tăng.'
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
    links.append(_link('SLO / SLA', ROOT + 'd/' + SLO[key] + '/'))
    if key == 'ecommerce':
        links.extend(_link(label, ROOT + 'd/sentinelops-' + uid + '/') for uid, label in
                     [('incidents', 'Incidents'), ('workers', 'Workers'), ('risk', 'Risk')])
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


def _outcome_panels(key, column):
    """Show HTTP outcomes over four scrapes without changing SLO evaluation."""
    source = {'type': 'prometheus', 'uid': PROM[key]}

    def rate(status=''):
        selector = 'route=~"/v1/.+"' + (f',status_code=~"{status}"' if status else '')
        return f'sum by (service) (rate(sentinelops_http_requests_total{{{selector}}}[20s]))'

    # A status class can disappear entirely. Only fill it with zero when the
    # service still has requests and the collector is being scraped successfully.
    active = f'(({rate()} > 0) and on() (max(up{{job="otel-collector"}}) == 1))'
    success = f'({rate("2..")} or (0 * {active})) and {active}'
    failure = f'({rate("5..")} or (0 * {active})) / {active}'
    for row, (label, expr, unit, colors) in enumerate([
        ('Thành công 2xx', success, 'reqps', ['cyan', 'light-blue', 'green', 'light-green']),
        ('Tỷ lệ lỗi 5xx', failure, 'percentunit', ['light-red', 'orange', 'red', 'semi-dark-red']),
    ]):
        defaults = {
            'unit': unit, 'min': 0, 'decimals': 1, 'noValue': '—',
            'custom': {'lineInterpolation': 'stepAfter', 'lineWidth': 2, 'fillOpacity': 10,
                       'spanNulls': False, 'showPoints': 'never'},
        }
        if unit == 'percentunit':
            defaults['max'] = 1
        overrides = [
            {'matcher': {'id': 'byName', 'options': service},
             'properties': [
                 {'id': 'color', 'value': {'mode': 'fixed', 'fixedColor': color}},
                 {'id': 'displayName', 'value': service.removesuffix('-service').capitalize()},
             ]}
            for service, color in zip(SERVICES[key], colors)
        ]
        yield {
            'id': 7 + column + 2*row, 'type': 'timeseries',
            'title': f'{key.capitalize()} · {label}',
            'description': 'Theo từng dịch vụ trong 20 giây gần nhất. Tỷ lệ lỗi tính trên tất cả yêu cầu. '
                           'Khoảng trống biểu thị không có lưu lượng hoặc thiếu dữ liệu.',
            'datasource': source, 'gridPos': {'x': 12*column, 'y': 2 + 8*row, 'w': 12, 'h': 8},
            'targets': [{'refId': 'A', 'datasource': source, 'expr': expr, 'legendFormat': '{{service}}',
                         'instant': False, 'range': True, 'interval': '5s'}],
            'fieldConfig': {'defaults': defaults, 'overrides': overrides},
            'options': {'tooltip': {'mode': 'multi', 'sort': 'desc'},
                        'legend': {'showLegend': True, 'placement': 'bottom',
                                   'displayMode': 'list', 'calcs': ['last']}},
        }


def _service_sli(service, allowance):
    """Use only business requests. Readiness probes can succeed during a complete outage."""
    selector = f'service="{service}",route=~"/v1/.+"'
    requests = 'sentinelops_http_requests_total'
    histogram = 'sentinelops_http_request_duration_ms_milliseconds_bucket'

    def rate(window, status=''):
        return f'sum(rate({requests}{{{selector}{status}}}[{window}]))'

    traffic = rate('1m')
    recent = f'({traffic} > 0)'
    enough = f'({traffic} >= 0.5)'

    def error_ratio(window):
        errors = rate(window, ',status_code=~"5.."')
        total = rate(window)
        return f'(({errors} or (0 * {total})) / ({total} > 0))'

    def latency(q):
        buckets = f'sum by (le) (rate({histogram}{{{selector}}}[5m]))'
        return f'(histogram_quantile({q}, {buckets}) >= 0) and {recent}'

    success = [(f'(1 - {error_ratio(window)}) and {recent}', label) for window, label in
               [('5m', '5 phút'), ('1h', '1 giờ'), ('6h', '6 giờ')]]
    quantiles = [(latency(q / 100), f'p{q} · 5 phút') for q in (50, 95, 99)]
    budget = f'clamp(1 - {error_ratio("6h")} / {allowance}, 0, 1) and {enough}'
    return traffic, enough, success, quantiles, budget


def _workspace_slo(template, key):
    """Keep Payment panel IDs and styles. Education has raw metrics but no recording rules."""
    styles = {panel['id']: panel for panel in template['panels']}
    source = {'type': 'prometheus', 'uid': PROM[key]}
    school = key == 'education'
    services = SERVICES[key] if school else ['checkout-service', 'payment-service', 'inventory-service']
    allowance = .01 if school else .005
    goal = '99%' if school else '99,5%'
    description = (
        f'Tỷ lệ thành công mục tiêu {goal} tính trên yêu cầu /v1/ không trả 5xx. '
        'Đồng hồ thành công và ngân sách lỗi cần ít nhất 0,5 yêu cầu/giây trong phút vừa qua. '
        'Các mốc tham chiếu theo dịch vụ độc lập với ngưỡng theo endpoint trong Admin. '
        'Cửa sổ 6 giờ chỉ dùng lịch sử còn lưu, không chứng nhận SLA trọn kỳ. ' + LATENCY_NOTE)
    panels = []

    def panel(style, identifier, title, x, y, width, text, expressions=()):
        item = deepcopy(styles[style])
        item.update(id=identifier, title=title, description=text, datasource=source)
        item['gridPos'].update(x=x, y=y, w=width)
        if item['type'] == 'gauge':
            item['options']['showThresholdLabels'] = False
        for target, (expr, legend) in zip(item.get('targets', []), expressions, strict=True):
            expr = f'({expr}) and on() (max(up{{job="otel-collector"}}) == 1)'
            target.update(datasource=source, expr=expr, legendFormat=legend)
        panels.append(item)
        return item.get('fieldConfig', {}).get('defaults')

    panel(1, 1, 'Trạng thái SLO · 5 phút', 0, 0, 24, description)
    # Two gauges per service, then a row of three charts per service.
    first_row = 2 + 2*len(services)
    first_y = 13 if school else 7
    budget_id = first_row + 4*len(services)
    budget_y = first_y + 9*len(services)
    width = 24 // len(services)
    panel(20, budget_id, 'Error budget · 6 giờ', 0, budget_y, 24, description)
    for i, service in enumerate(services):
        name = 'Student API' if service == 'student-api' else service.removesuffix('-service').capitalize()
        limit = (500 if service == 'student-api' else 300) if school else 750
        traffic, enough, success, quantiles, budget = _service_sli(service, allowance)
        success_note = f'{service} · Tỷ lệ phản hồi không phải 5xx trên /v1/. Mục tiêu {goal}.'
        latency_note = f'{service} · p95 tham chiếu {limit} ms trên 5 phút. ' + LATENCY_NOTE
        x = width*i
        gauge_width = width if school else width // 2
        gauge = panel(2, 2 + 2*i, f'{name} · ≥ {goal}', x, 1, gauge_width, success_note,
                      [(f'({success[0][0]}) and {enough}', service)])
        gauge['thresholds']['steps'][1]['value'] = 1 - allowance
        gauge['thresholds']['steps'][2]['value'] = .995 if school else .997
        gauge = panel(3, 3 + 2*i, f'{name} · p95', x if school else x + gauge_width,
                      7 if school else 1, gauge_width, latency_note, [quantiles[1]])
        gauge['thresholds']['steps'][-1]['value'] = limit

        y, row = first_y + 9*i, first_row + 4*i
        panel(8, row, service, 0, y, 24, success_note + ' ' + latency_note)
        panel(9, row+1, 'Request rate · req/s', 0, y+1, 8, f'Tổng yêu cầu /v1/ của {service} trong 1 phút.',
              [(traffic, service)])
        chart = panel(10, row+2, f'Success % · mục tiêu ≥ {goal}', 8, y+1, 8, success_note, success)
        chart['thresholds']['steps'][-1]['value'] = 1 - allowance
        chart['custom']['axisLabel'] = f'Success · mục tiêu {goal}'
        chart = panel(11, row+3, 'Latency · p50 / p95 / p99', 16, y+1, 8, latency_note, quantiles)
        chart['thresholds']['steps'][-1]['value'] = limit
        panel(21, budget_id+1+i, f'{name} · Error Budget Remaining', x, budget_y+1, width, description,
              [(budget, service)])

    if not school:
        # Incident counters are exported only by the Ecommerce worker.
        panels.extend(styles[i] for i in (24, 25, 26))
    panels.sort(key=lambda p: (p['gridPos']['y'], p['gridPos']['x']))
    other, label = ('ecommerce', 'Payment') if school else ('education', 'Education')
    links = [_link('SLO / SLA · ' + label, ROOT + 'd/' + SLO[other] + '/'), *_navigation(key)]
    title = 'SentinelOps — SLO / SLA · Education' if school else template['title']
    return json.dumps({**template, 'uid': SLO[key], 'title': title, 'description': description,
                       'panels': panels, 'links': links, 'tags': [key, 'sentinelops', 'slo']}, ensure_ascii=False)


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
    template = json.loads(dashboards[SLO['ecommerce'] + '.json'])
    for key, uid in SLO.items():
        dashboards[uid + '.json'] = _workspace_slo(template, key)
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
        text = (f'**{title}** · [SLO / SLA]({ROOT}d/{SLO[key]}/) · [Prometheus]({_tool(key, "prometheus")}) · '
                f'[Jaeger]({_tool(key, "jaeger")})  \n'
                '2xx và 5xx trong 20 giây gần nhất')
        panels.append({'id': i+1, 'type': 'text', 'title': '', 'gridPos': {'x': 12*i, 'y': 0, 'w': 12, 'h': 2},
                       'options': {'mode': 'markdown', 'content': text}})
        panels.extend(_outcome_panels(key, i))
        by_id = {panel['id']: panel for panel in charts}
        for row, panel_id in enumerate((4, 5)):
            chart = by_id[panel_id].copy()
            chart['id'] = 3 + i + 2*row
            label = 'Tổng lưu lượng · 5 phút' if panel_id == 4 else chart['title']
            chart['title'] = title + ' · ' + label
            chart['gridPos'] = {**chart['gridPos'], 'x': i*12, 'y': 18 + row*9}
            panels.append(chart)
    dashboards[HOME + '.json'] = _dashboard(HOME, 'Giám sát theo workspace', panels, [], ['sentinelops'],
                                           time={'from': 'now-30m', 'to': 'now'}, refresh='10s', graphTooltip=1)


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
