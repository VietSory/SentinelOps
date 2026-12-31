"""Tests for dynamic source policy toggles on Prometheus and Jaeger paths."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from sentinelops.admin.investigation import install_investigation_route
from sentinelops.admin.migration import prepare_pair, slo_path
from sentinelops.admin.registry import AdminServiceRegistry
from sentinelops.admin.runtime import DynamicSloRuntime
from sentinelops.admin.telemetry import PrometheusAdminTelemetry, TelemetrySourceError
from sentinelops.telemetry.core import BUSINESS_ROUTES, timestamp

BASE = datetime(2026, 12, 30, 12, 5, tzinfo=timezone.utc)


def _fail_transport(calls: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        raise AssertionError(f"unexpected upstream call: {request.url}")

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    "policy",
    [
        {"prometheus": False, "jaeger": True, "otel": True},
        {"prometheus": True, "jaeger": True, "otel": False},
        {"prometheus": False, "jaeger": False, "otel": False},
        {"prometheus": "yes", "jaeger": True, "otel": True},
        {},
    ],
)
def test_prometheus_policy_blocks_all_queries_without_contact(policy):
    calls: list[str] = []

    async def run():
        async with PrometheusAdminTelemetry(
            "http://prom.invalid:9090",
            transport=_fail_transport(calls),
            clock=lambda: BASE,
        ) as provider:
            assert provider.set_source_policy(lambda: policy) is None
            with pytest.raises(TelemetrySourceError):
                await provider.discover()
            with pytest.raises(TelemetrySourceError):
                await provider.verify("student-api", "GET", "/v1/courses")
            with pytest.raises(TelemetrySourceError):
                await provider.buckets("student-api", "GET", "/v1/courses")
            with pytest.raises(TelemetrySourceError):
                await provider.latency_history(
                    "student-api",
                    "GET",
                    "/v1/courses",
                    effective_at=BASE - timedelta(minutes=10),
                    end=BASE,
                )

    asyncio.run(run())
    assert calls == []


def test_prometheus_policy_callback_error_fails_closed():
    calls: list[str] = []

    def broken():
        raise RuntimeError("policy read failed")

    async def run():
        async with PrometheusAdminTelemetry(
            "http://prom.invalid:9090",
            transport=_fail_transport(calls),
            clock=lambda: BASE,
        ) as provider:
            provider.set_source_policy(broken)
            with pytest.raises(TelemetrySourceError):
                await provider.discover()

    asyncio.run(run())
    assert calls == []


def test_allow_core_telemetry_accepts_only_exact_business_routes():
    def handler(request: httpx.Request) -> httpx.Response:
        now_ts = BASE.timestamp() - 5
        result = [
            {"metric": {"job": "otel-collector", "service": "payment-service", "method": "POST", "route": "/v1/payments/charge"}, "value": [BASE.timestamp(), str(now_ts)]},
            {"metric": {"job": "otel-collector", "service": "payment-service", "method": "GET", "route": "/v1/payments/other"}, "value": [BASE.timestamp(), str(now_ts)]},
        ]
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": result}})

    async def run():
        async with PrometheusAdminTelemetry(
            "http://prom.invalid:9090",
            allow_core=True,
            transport=httpx.MockTransport(handler),
            clock=lambda: BASE,
        ) as provider:
            found = await provider.discover()
            assert [(r["name"], r["method"], r["route"]) for r in found] == [
                ("payment-service", *BUSINESS_ROUTES["payment-service"])
            ]
            with pytest.raises(ValueError, match="BUSINESS_ROUTES"):
                await provider.verify("payment-service", "GET", "/v1/payments/other")

    asyncio.run(run())


def test_runtime_skip_core_false_evaluates_core_endpoints(tmp_path):
    target = tmp_path / "admin.db"
    prepare_pair(target)
    reg = AdminServiceRegistry(target, endpoints_enabled=True, allow_core=True)
    polled: list[tuple[str, str, str]] = []

    class Provider:
        async def buckets(self, name, method, route):
            polled.append((name, method, route))
            return [{"end_at": timestamp(BASE), "requests": 60, "errors": 0, "p95_ms": 50}]

    async def run():
        async with DynamicSloRuntime(
            db_path=slo_path(target),
            registry=reg,
            provider=Provider(),
            poll_interval_seconds=None,
            skip_core=False,
            clock=lambda: BASE + timedelta(minutes=1),
        ) as runtime:
            return await runtime.run_once()

    summary = asyncio.run(run())
    assert not summary["errors"]
    assert set(polled) == {(name, *pair) for name, pair in BUSINESS_ROUTES.items()}


def test_investigation_route_respects_jaeger_policy(monkeypatch):
    incident_id = "dslo-" + "a" * 16
    incident = {
        "incident_id": incident_id,
        "endpoint_id": "ep-" + "1" * 32,
        "service": "student-api",
        "method": "GET",
        "route": "/v1/courses",
        "opened_revision": 1,
        "started_at": timestamp(BASE - timedelta(minutes=3)),
        "evidence": [
            {"kind": "bucket", "outcome": "breach", "config_revision": 1, "bucket_end": timestamp(BASE - timedelta(minutes=2))},
            {"kind": "bucket", "outcome": "breach", "config_revision": 1, "bucket_end": timestamp(BASE - timedelta(minutes=1))},
        ],
    }

    class FakeRuntime:
        def get_incident(self, key):
            return incident if key == incident_id else None

    seen_urls: list[str | None] = []

    async def fake_investigate(inc, url, slots, *, transport=None, allow_core=False):
        assert allow_core is False
        seen_urls.append(url)
        return {"incident_id": inc["incident_id"], "status": "unavailable" if url is None else "ok", "abstention_reasons": ["source-unavailable"] if url is None else []}

    import sentinelops.admin.investigation as inv_mod
    monkeypatch.setattr(inv_mod, "investigate", fake_investigate)

    policy = {"prometheus": True, "jaeger": False, "otel": True}
    app = FastAPI()
    install_investigation_route(app, FakeRuntime(), lambda: "op", "http://jaeger.invalid:16686", source_policy=lambda: policy)
    client = TestClient(app)

    off = client.get(f"/v1/operations/external-incidents/{incident_id}/investigation")
    assert off.status_code == 200
    assert off.json()["status"] == "unavailable"
    assert off.json()["abstention_reasons"] == ["source-unavailable"]
    assert seen_urls == [None]

    policy["jaeger"] = True
    on = client.get(f"/v1/operations/external-incidents/{incident_id}/investigation")
    assert on.status_code == 200
    assert on.json()["status"] == "ok"
    assert seen_urls == [None, "http://jaeger.invalid:16686"]
