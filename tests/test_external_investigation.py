import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from sentinelops.admin.investigation import install_investigation_route, investigate
from sentinelops.admin.telemetry import PrometheusAdminTelemetry, TelemetrySourceError
from sentinelops.admin.trace_rca import Span, decode_search, rank
from sentinelops.api_settings import Settings
from sentinelops.telemetry.core import BUSINESS_ROUTES

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
NS = int(START.timestamp()) * 10**9
MS = 10**6
ROW = dict(incident_id="dslo-" + "a"*16, endpoint_id="ep-" + "b"*32, opened_revision=3,
           service="gateway", method="GET", route="/pay", started_at=START.isoformat(),
           thresholds={"p95_ms": 200}, evidence=[
               dict(kind="bucket", outcome="breach", config_revision=3,
                    bucket_end=(START + timedelta(minutes=i)).isoformat()) for i in (1, 2)])
ROOT = Span("a"*32, "1"*16, None, "gateway", "server", NS, NS+900*MS, "GET", "/pay", 503, None, True, 0)


def call(index, start, end, *, service="ledger", route="/a", code=503, attempt=0):
    client = replace(ROOT, id=str(index)*16, parent=ROOT.id, kind="client", start=NS+start*MS,
                     end=NS+end*MS, peer=service, route=route, status=code, error=code>=500, attempt=attempt)
    return [client, replace(client, id=str(index+1)*16, parent=client.id, service=service, peer=None, kind="server")]


def decide(*spans, count=2):
    traces = {str(i): {s.id: replace(s, trace=f"{i+1:032x}") for s in spans} for i in range(count)}
    return rank(traces, ROW, NS, NS+120*10**9)


def test_error_retry_is_not_inferred_from_template_or_successful_sibling():
    first = call(2, 10, 40)
    assert decide(ROOT, *first, *call(4, 45, 80, route="/b", code=200))["qualified_root"] == "ledger"
    assert decide(ROOT, *first, *call(4, 45, 80, code=200))["abstention_reasons"] == ["ambiguous"]
    retried = call(4, 45, 80, code=200, attempt=1)
    assert decide(ROOT, *first, *retried)["qualified_root"] == "gateway"
    assert decide(ROOT, first[0])["abstention_reasons"] == ["unobserved-peer-boundary"]
    assert decide(ROOT, *first, *call(4, 45, 80, service="store"))["qualified_root"] is None
    assert decide(ROOT, *first, count=1)["abstention_reasons"] == ["insufficient-traces"]


def test_latency_uses_union_and_preserves_evidence():
    slow = replace(ROOT, status=200, error=False)
    a = call(2, 0, 400, code=200)
    b = call(4, 420, 820, code=200)
    result = decide(slow, *a, *b, *call(6, 820, 825, service="audit"))
    assert result["qualified_root"] == "ledger"
    assert {e["kind"] for e in result["evidence"]} == {"server", "client"}
    assert decide(slow, *a, *call(4, 0, 400, code=200))["qualified_root"] == "gateway"
    assert decide(replace(ROOT, status=504), *call(2, 50, 710, code=200))["abstention_reasons"] == ["timeout"]
    assert decide(replace(slow, end=NS+2*MS))["status"] == "no_violation"
    assert decide(replace(ROOT, route="/other"))["trace_count"] == 0
    assert decide(replace(ROOT, start=NS-1))["trace_count"] == 0
    assert decide(replace(ROOT, parent="7"*16))["abstention_reasons"] == ["missing-parent"]


def test_partial_traces_do_not_discard_complete_ones():
    def mixed(complete, partial, root=ROOT):
        roots = [root]*complete + [replace(root, parent="7"*16)]*partial
        return rank({str(i): {r.id: replace(r, trace=f"{i+1:032x}")} for i, r in enumerate(roots)},
                    ROW, NS, NS+120*10**9)
    result = mixed(2, 3)
    assert (result["status"], result["qualified_root"]) == ("ranked", "gateway")
    assert (result["trace_count"], result["violating_count"], result["votes"]) == (5, 2, 2)
    assert mixed(1, 3)["abstention_reasons"] == ["missing-parent"]
    # Skipped traces may hide a violation, so the window is not proven healthy.
    healthy = replace(ROOT, status=200, error=False, end=NS+2*MS)
    assert mixed(2, 1, healthy)["abstention_reasons"] == ["missing-parent"]


def test_export_limit_does_not_change_votes():
    result = decide(ROOT, *call(2, 5, 800), count=77)
    assert result["votes"] == 77 and result["evidence_truncated"]
    assert len(result["evidence"]) == 198


def frame(s, status="503"):
    def attr(name, value):
        return dict(key=name, value={"stringValue": value})
    attrs = [attr("http.request.method", s.method), attr("http.route", s.route),
             attr("http.response.status_code", status), attr("secret", "PRIVATE_TEST_VALUE")]
    raw = dict(traceId=s.trace, spanId=s.id, parentSpanId=s.parent, attributes=attrs,
               kind=2 if s.kind == "server" else 3, startTimeUnixNano=str(s.start), endTimeUnixNano=str(s.end))
    resource = dict(resource={"attributes": [attr("service.name", s.service)]}, scopeSpans=[dict(spans=[raw])])
    return json.dumps(dict(result={"resourceSpans": [resource]})).encode()


def test_split_frame_dedup_and_rejections():
    assert len(decode_search(frame(ROOT)+b"\n"+frame(ROOT), ROOT.end)[ROOT.trace]) == 1
    with pytest.raises(ValueError, match="conflicting-spans"):
        decode_search(frame(ROOT)+b"\n"+frame(ROOT,"200"), ROOT.end)
    for body in [frame(ROOT,"999"), frame(ROOT,"abc"), frame(replace(ROOT,service="payment-service")),
                 frame(replace(ROOT,end=ROOT.end+1)), b'{"error":{}}']:
        with pytest.raises(ValueError):
            decode_search(body, ROOT.end)
    for body in [frame(ROOT, "999"), frame(replace(ROOT, service="bad/name"))]:
        with pytest.raises(ValueError, match="invalid-trace"):
            decode_search(body, ROOT.end, allow_core=True)


@pytest.mark.parametrize("service", BUSINESS_ROUTES)
def test_core_investigation_uses_workspace_registry(monkeypatch, service):
    method, route = BUSINESS_ROUTES[service]
    incident = dict(ROW, service=service, method=method, route=route)
    root = replace(ROOT, service=service, method=method, route=route)
    body = b"\n".join(frame(replace(root, trace=t*32)) for t in "ab")

    async def respond(self, request):
        assert request.url.params["query.service_name"] == service
        return httpx.Response(200, content=body)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    for allow_core in (True, False):
        runtime = SimpleNamespace(registry=SimpleNamespace(allow_core=allow_core),
                                  get_incident=lambda key: incident)
        app = FastAPI()
        install_investigation_route(app, runtime, lambda: True, "http://example.test")
        with TestClient(app) as client:
            path = f"/v1/operations/external-incidents/{ROW['incident_id']}/investigation"
            result = client.get(path, params={"allow_core": "true"}).json()
        assert not result["actions_allowed"]
        assert "PRIVATE_TEST_VALUE" not in json.dumps(result)
        if allow_core:
            assert result["qualified_root"] == service and result["votes"] == 2
        else:
            assert result["abstention_reasons"] == ["invalid-trace"] and not result["evidence"]


def test_query_bound_to_incident_and_no_upstream_fields():
    def respond(request):
        assert request.url.path == "/api/v3/traces"
        assert request.url.params["query.service_name"] == "gateway"
        assert json.loads(request.url.params["query.attributes"]) == {"http.route": "/pay", "http.request.method": "GET"}
        assert request.url.params["query.start_time_max"] in ("2026-01-01T00:01:00Z", "2026-01-01T00:02:00Z")
        spans = [ROOT, *call(2, 20, 800)]
        return httpx.Response(200, content=b"\n".join(frame(replace(s, trace=t*32)) for s in spans for t in "ab"))

    result = asyncio.run(investigate(ROW, "http://example.test", asyncio.Semaphore(1),
                                     transport=httpx.MockTransport(respond)))
    assert result["qualified_root"] == "ledger" and not result["actions_allowed"]
    assert result["revision"] == 3 and result["received_at"] and result["edges"][0]["errors"] == 2
    assert "PRIVATE_TEST_VALUE" not in json.dumps(result)


@pytest.mark.parametrize("failure,reason", [("timeout","source-timeout"), ("large","truncated"),
                                           ("bad","invalid-trace"), ("redirect","source-unavailable"),
                                           ("compressed","source-unavailable")])
def test_failed_source_abstains(failure,reason):
    def respond(request):
        if failure == "timeout":
            raise httpx.ReadTimeout("PRIVATE_TEST_VALUE")
        if failure == "large":
            return httpx.Response(200, headers={"Content-Length": str(4*1024**2+1)})
        if failure == "compressed":
            return httpx.Response(200, headers={"Content-Encoding":"gzip"})
        if failure == "redirect":
            return httpx.Response(302, headers={"location": "https://private.invalid"})
        return httpx.Response(200, content=b"PRIVATE_TEST_VALUE")

    result = asyncio.run(investigate(ROW, "http://example.test", asyncio.Semaphore(1),
                                     transport=httpx.MockTransport(respond)))
    assert result["abstention_reasons"] == [reason] and result["qualified_root"] is None
    assert "PRIVATE_TEST_VALUE" not in json.dumps(result)


def test_oversized_second_window_ranks_partial_traces_off_event_loop(monkeypatch):
    def respond(request):
        if request.url.params["query.start_time_min"].endswith("01:00Z"):
            return httpx.Response(200, headers={"Content-Length": str(4 * 1024**2 + 1)})
        spans = [ROOT, *call(2, 20, 800)]
        return httpx.Response(200, content=b"\n".join(frame(replace(s, trace=t*32)) for s in spans for t in "ab"))

    def rank_off_loop(*args):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return rank(*args)

    monkeypatch.setattr("sentinelops.admin.investigation.rank", rank_off_loop)
    result = asyncio.run(investigate(ROW, "http://example.test", asyncio.Semaphore(1),
                                     transport=httpx.MockTransport(respond)))
    assert result["status"] == "abstained" and result["qualified_root"] is None
    assert result["trace_count"] == 2 and result["abstention_reasons"] == ["truncated"]


def test_server_only_urls_and_absent_source():
    with pytest.raises(ValueError):
        Settings(admin_jaeger_url="https://user:pw@example.test")
    class Runtime:
        def get_incident(self, key):
            return ROW
    app = FastAPI()
    install_investigation_route(app, Runtime(), lambda: True, None)
    with TestClient(app) as client:
        result = client.get(f"/v1/operations/external-incidents/{ROW['incident_id']}/investigation?url=https://private.invalid")
        assert result.status_code == 200 and result.json()["status"] == "unavailable"


def test_prometheus_caps_and_shared_scrape_queries():
    async def probe():
        peak = current = queries = 0
        async def respond(request):
            nonlocal peak,current,queries
            queries += 1
            current += 1
            peak = max(peak,current)
            await asyncio.sleep(0.01)
            current -= 1
            if request.url.params["query"] == "large":
                return httpx.Response(200, content=b"x"*(1024**2+1))
            data = [{"metric": {}, "value": [float(request.url.params["time"]), "1"]}] if "up{" in request.url.params["query"] else []
            return httpx.Response(200,json={"status":"success","data":{"resultType":"vector","result":data}})
        async with PrometheusAdminTelemetry(transport=httpx.MockTransport(respond),clock=lambda:START) as provider:
            await asyncio.gather(provider.buckets("ledger","GET","/a"), provider.buckets("ledger","GET","/b"))
            assert queries == 60 and peak == 8
            with pytest.raises(TelemetrySourceError):
                await provider._query("large",START)
    asyncio.run(probe())


def test_unresolved_database_rate_limit_and_long_wait_do_not_blame_caller():
    db = replace(call(2, 10, 860)[0], kind="database", status=None, peer=None)
    assert decide(ROOT, db)["qualified_root"] is None
    slow = replace(ROOT, status=200, error=False)
    assert decide(slow, replace(db, error=False))["qualified_root"] is None
    assert decide(ROOT, *call(2, 10, 800, code=429))["qualified_root"] is None
    unknown = replace(db, kind="client", error=False)
    assert decide(ROOT, unknown)["qualified_root"] is None


def test_nested_delay_must_dominate_entry_not_just_immediate_parent():
    slow = replace(ROOT, status=200, error=False)
    client, child = call(2, 0, 540, code=200)
    deeper, leaf = call(4, 0, 324, code=200, service="store")
    deeper = replace(deeper, parent=child.id, service=child.service)
    assert decide(slow, client, child, deeper, leaf)["qualified_root"] is None
    assert decide(slow, client, replace(child, end=NS+280*MS))["qualified_root"] is None


def test_overlapping_search_windows_merge_spans_not_whole_traces():
    def respond(request):
        body = frame(ROOT)
        if request.url.params["query.start_time_min"].endswith("01:00Z"):
            body += b"\n" + frame(call(2, 10, 300)[0])
        return httpx.Response(200, content=body)
    result = asyncio.run(investigate(ROW, "http://example.test", asyncio.Semaphore(1),
                                     transport=httpx.MockTransport(respond)))
    assert result["trace_count"] == 1
    assert result["abstention_reasons"] == ["unobserved-peer-boundary"]


def test_busy_is_not_a_source_failure_and_bad_length_is_unavailable():
    def respond(request):
        return httpx.Response(200, headers={"Content-Length": "not-numeric"})
    for slots, reason in [(0, "source-busy"), (1, "source-unavailable")]:
        result = asyncio.run(investigate(ROW, "http://example.test", asyncio.Semaphore(slots),
                                         transport=httpx.MockTransport(respond)))
        assert result["abstention_reasons"] == [reason]


def test_recent_samples_only_include_the_registered_server_and_no_private_attributes():
    from sentinelops.admin.operations import recent_traces

    def respond(request):
        assert request.url.path == "/api/v3/traces"
        assert request.url.params["query.service_name"] == "gateway"
        spans = [ROOT, replace(ROOT, id="2"*16, route="/other"), replace(ROOT, id="3"*16, kind="client"),
                 replace(ROOT, id="4"*16, service="other"), replace(ROOT, id="5"*16, start=NS-100)]
        return httpx.Response(200, content=b"\n".join(frame(s) for s in spans))

    rows = asyncio.run(recent_traces(
        "http://127.0.0.1:16687", {"name": "gateway", "method": "GET", "route": "/pay"},
        START, START + timedelta(seconds=1), transport=httpx.MockTransport(respond),
    ))
    assert len(rows) == 1 and rows[0]["span_id"] == ROOT.id
    assert "PRIVATE_TEST_VALUE" not in json.dumps(rows)
