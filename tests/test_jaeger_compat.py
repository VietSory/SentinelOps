"""The read-only facade turns Jaeger v3 OTLP frames into the v1 JSON the API reads."""
import json

import httpx
from fastapi.testclient import TestClient

from scripts.aws_demo import jaeger_compat

TRACE, ROOT_SPAN, CHILD = 'ab' * 16, '01' * 8, '02' * 8


def frame():
    spans = [{'traceId': TRACE, 'spanId': ROOT_SPAN, 'name': 'POST /charge', 'kind': 'SPAN_KIND_SERVER',
              'startTimeUnixNano': '1000000000', 'endTimeUnixNano': '1500000000'},
             {'traceId': TRACE, 'spanId': CHILD, 'parentSpanId': ROOT_SPAN, 'name': 'SELECT',
              'status': {'code': 2}, 'startTimeUnixNano': '1100000000', 'endTimeUnixNano': '1200000000'}]
    resource = {'resource': {'attributes': [{'key': 'service.name', 'value': {'stringValue': 'payment-service'}}]},
                'scopeSpans': [{'spans': spans}]}
    return json.dumps({'result': {'resourceSpans': [resource]}})


def test_trace_by_id_returns_v1_spans_with_parent_and_error():
    seen = []

    def upstream(request):
        seen.append(request.url.path)
        return httpx.Response(200, text=frame())

    with TestClient(jaeger_compat.create_app(httpx.MockTransport(upstream))) as client:
        body = client.get('/api/traces/' + TRACE).json()
    assert seen == ['/api/v3/traces/' + TRACE]
    [trace] = body['data']
    spans = {span['spanID']: span for span in trace['spans']}
    assert spans[ROOT_SPAN]['duration'] == 500_000
    assert spans[CHILD]['references'] == [{'refType': 'CHILD_OF', 'traceID': TRACE, 'spanID': ROOT_SPAN}]
    assert {'key': 'error', 'type': 'bool', 'value': True} in spans[CHILD]['tags']
    assert trace['processes'][spans[ROOT_SPAN]['processID']]['serviceName'] == 'payment-service'
