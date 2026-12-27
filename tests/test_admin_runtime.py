from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import httpx

from sentinelops.admin.registry import AdminServiceRegistry
from sentinelops.admin.runtime import DynamicSloRuntime, install_operations_routes
from sentinelops.admin.telemetry import DURATION_HISTOGRAM_BOUNDARIES_MS, PrometheusAdminTelemetry
from sentinelops.api_http import ApiError
from sentinelops.telemetry.core import timestamp

BASE = datetime(2026, 12, 27, 1, 0, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> datetime:
        self.now = self.now + timedelta(**kwargs)
        return self.now


def make_service_payload(
    name: str,
    *,
    method: str = "POST",
    route: str = "/v1/orders",
    p95_ms: float = 500.0,
    error_rate_pct: float = 5.0,
    enabled: bool = True,
    revision: int = 0,
) -> dict[str, Any]:
    return {
        "name": name,
        "method": method,
        "route": route,
        "p95_ms": p95_ms,
        "error_rate_pct": error_rate_pct,
        "enabled": enabled,
        "revision": revision,
    }


def make_prometheus_transport(
    series: dict[tuple[str, str, str, str], dict[str, Any]],
) -> httpx.MockTransport:
    """Serve Prometheus /api/v1/query responses compatible with PrometheusAdminTelemetry."""

    def vector(samples: list[tuple[dict[str, str], float]]) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [{"metric": labels, "value": [1, str(value)]} for labels, value in samples],
                },
            },
        )

    def histogram_samples(requests: int, p95_target: str) -> list[tuple[dict[str, str], float]]:
        samples: list[tuple[dict[str, str], float]] = []
        target_bound = 100.0 if p95_target == "healthy" else 1000.0
        for bound in DURATION_HISTOGRAM_BOUNDARIES_MS:
            count = requests if bound >= target_bound else 0
            samples.append(({"le": str(bound)}, float(count)))
        samples.append(({"le": "+Inf"}, float(requests)))
        return samples

    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        eval_epoch = float(request.url.params["time"])
        eval_dt = datetime.fromtimestamp(eval_epoch, timezone.utc)
        end_at = timestamp(eval_dt)

        if "min_over_time(up" in query:
            return vector([({}, 1.0)])
        if "count_over_time(up" in query:
            return vector([({}, 12.0)])
        for (service, method, route), per_bucket in _group_by_endpoint(series).items():
            if f'service="{service}"' not in query or f'route="{route}"' not in query:
                continue
            if f'method="{method}"' not in query:
                continue
            bucket = per_bucket.get(end_at)
            if bucket is None:
                return vector([])
            if bucket == "error":
                return httpx.Response(503, text="upstream down")
            requests = bucket["requests"]
            errors = bucket["errors"]
            if "count_over_time(" in query:
                return vector([({}, 12.0)])
            if 'status_code=~"5[0-9][0-9]"' in query:
                return vector([({}, float(errors))])
            if "sum by (le)" in query:
                return vector(histogram_samples(requests, bucket["latency"]))
            if "sum(increase(" in query:
                return vector([({}, float(requests))])
        return vector([])

    return httpx.MockTransport(handler)


def _group_by_endpoint(
    series: dict[tuple[str, str, str, str], dict[str, Any]],
) -> dict[tuple[str, str, str], dict[str, Any]]:
    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for (service, method, route, end_at), value in series.items():
        grouped.setdefault((service, method, route), {})[end_at] = value
    return grouped


def make_auth_app(runtime: DynamicSloRuntime | None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if runtime is not None:
            await runtime.start()
        try:
            yield
        finally:
            if runtime is not None:
                await runtime.stop()

    app = FastAPI(lifespan=lifespan)

    @app.exception_handler(ApiError)
    async def api_error_handler(_request: Request, exc: ApiError):
        return JSONResponse({"code": exc.code, "message": exc.message}, status_code=exc.status)

    async def authorize_operator(request: Request) -> str:
        header = request.headers.get("authorization", "")
        if header == "Bearer operator-token":
            return "local-operator:test"
        if header == "Bearer producer-token":
            raise ApiError(403, "operator_required", "Operator token required")
        raise ApiError(401, "unauthorized", "Authentication required")

    install_operations_routes(app, runtime=runtime, authorize_operator=authorize_operator)
    return app


def test_end_to_end_lifespan_async_prometheus_and_operator_routes(tmp_path):
    async def run() -> None:
        clock = FakeClock(BASE + timedelta(minutes=3, seconds=10))
        registry = AdminServiceRegistry(tmp_path / "admin.sqlite3")
        # Created at BASE + 1m00s: buckets ending at BASE+0m and BASE+1m are retroactive!
        registry.put_service(
            "orders-api",
            make_service_payload("orders-api", revision=0),
            actor="admin",
            at=timestamp(BASE + timedelta(minutes=1)),
        )

        # Buckets ending at 0m, 1m are retroactive; 2m, 3m are valid post-creation breaches.
        series = {
            ("orders-api", "POST", "/v1/orders", timestamp(BASE)): {"requests": 60, "errors": 20, "latency": "slow"},
            ("orders-api", "POST", "/v1/orders", timestamp(BASE + timedelta(minutes=1))): {"requests": 60, "errors": 20, "latency": "slow"},
            ("orders-api", "POST", "/v1/orders", timestamp(BASE + timedelta(minutes=2))): {"requests": 60, "errors": 10, "latency": "slow"},
            ("orders-api", "POST", "/v1/orders", timestamp(BASE + timedelta(minutes=3))): {"requests": 60, "errors": 12, "latency": "slow"},
            ("orders-api", "POST", "/v1/orders", timestamp(BASE + timedelta(minutes=4))): {"requests": 60, "errors": 0, "latency": "healthy"},
            ("orders-api", "POST", "/v1/orders", timestamp(BASE + timedelta(minutes=5))): {"requests": 60, "errors": 0, "latency": "healthy"},
        }
        provider = PrometheusAdminTelemetry(
            "http://prom.local:9090",
            transport=make_prometheus_transport(series),
            clock=clock,
            watermark_seconds=30,
            bucket_count=5,
        )
        runtime = DynamicSloRuntime(
            db_path=tmp_path / "slo.sqlite3",
            registry=registry,
            provider=provider,
            poll_interval_seconds=None,
            clock=clock,
            close_provider=True,
        )
        app = make_auth_app(runtime)

        async with app.router.lifespan_context(app):
            # Poll inside watermark window (:10 -> latest completed bucket is +2m, lag 70s <= 90s!)
            first = await runtime.run_once()
            svc_report = first["services"]["orders-api"]
            assert svc_report["status"] == "ok"
            assert svc_report["filtered_retroactive"] >= 1
            assert svc_report["result"]["opened_incidents"] == []
            assert svc_report["result"]["breach_streak"] == 1

            # Advance to +4m10s -> bucket +3m completes -> 2nd consecutive breach opens 1 incident
            clock.advance(minutes=1)
            second = await runtime.run_once()
            opened = second["services"]["orders-api"]["result"]["opened_incidents"]
            assert len(opened) == 1
            inc_id = opened[0]

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://api.local",
            ) as client:
                # Auth enforcement: only operator allowed
                assert (await client.get("/v1/operations/external-incidents")).status_code == 401
                assert (
                    await client.get(
                        "/v1/operations/external-incidents",
                        headers={"Authorization": "Bearer producer-token"},
                    )
                ).status_code == 403
                assert (
                    await client.get(
                        f"/v1/operations/external-incidents/{inc_id}",
                        headers={"Authorization": "Bearer producer-token"},
                    )
                ).status_code == 403

                # Operator list matches runtime.list_incidents()
                resp_list = await client.get(
                    "/v1/operations/external-incidents?service=orders-api&status=open",
                    headers={"Authorization": "Bearer operator-token"},
                )
                assert resp_list.status_code == 200
                body_list = resp_list.json()
                assert body_list == runtime.list_incidents(service="orders-api", status="open")
                assert body_list["total"] == 1
                assert body_list["items"][0]["incident_id"] == inc_id

                # Invalid status filter rejected
                bad_status = await client.get(
                    "/v1/operations/external-incidents?status=bogus",
                    headers={"Authorization": "Bearer operator-token"},
                )
                assert bad_status.status_code == 422

                # Missing incident -> 404
                missing = await client.get(
                    "/v1/operations/external-incidents/dslo-missing",
                    headers={"Authorization": "Bearer operator-token"},
                )
                assert missing.status_code == 404

                # Operator detail matches runtime.get_incident()
                resp_detail = await client.get(
                    f"/v1/operations/external-incidents/{inc_id}",
                    headers={"Authorization": "Bearer operator-token"},
                )
                assert resp_detail.status_code == 200
                detail = resp_detail.json()
                assert detail == runtime.get_incident(inc_id)
                assert detail["started_at"] == timestamp(BASE + timedelta(minutes=1))

            # Advance to +6m10s -> buckets +4m and +5m recover the incident
            clock.advance(minutes=2)
            third = await runtime.run_once()
            assert third["services"]["orders-api"]["result"]["recovered_incidents"] == [inc_id]
            assert runtime.get_incident(inc_id)["status"] == "recovered"

        assert not runtime.running
        assert provider._client.is_closed

    asyncio.run(run())


def test_worker_isolates_provider_errors_revision_changes_and_disable(tmp_path):
    async def run() -> None:
        clock = FakeClock(BASE + timedelta(minutes=5))
        registry = AdminServiceRegistry(tmp_path / "admin.sqlite3")
        registry.put_service(
            "healthy-svc",
            make_service_payload("healthy-svc", route="/v1/ok", revision=0),
            actor="admin",
            at=timestamp(BASE),
        )
        registry.put_service(
            "broken-svc",
            make_service_payload("broken-svc", route="/v1/fail", revision=0),
            actor="admin",
            at=timestamp(BASE),
        )
        registry.put_service(
            "changing-svc",
            make_service_payload("changing-svc", route="/v1/change", revision=0),
            actor="admin",
            at=timestamp(BASE),
        )

        provider_calls: list[str] = []
        bucket_data: dict[str, list[dict[str, Any]]] = {
            "healthy-svc": [
                {"end_at": timestamp(BASE + timedelta(minutes=3)), "requests": 50, "errors": 10, "p95_ms": 900},
                {"end_at": timestamp(BASE + timedelta(minutes=4)), "requests": 50, "errors": 10, "p95_ms": 900},
            ],
            "changing-svc": [
                {"end_at": timestamp(BASE + timedelta(minutes=2)), "requests": 50, "errors": 10, "p95_ms": 900},
                {"end_at": timestamp(BASE + timedelta(minutes=3)), "requests": 50, "errors": 10, "p95_ms": 900},
                {"end_at": timestamp(BASE + timedelta(minutes=4)), "requests": 50, "errors": 10, "p95_ms": 900},
            ],
        }

        class StubProvider:
            async def buckets(self, name: str, method: str, route: str) -> list[dict[str, Any]]:
                provider_calls.append(name)
                if name == "broken-svc":
                    raise RuntimeError("prometheus unavailable")
                return list(bucket_data.get(name, []))

        runtime = DynamicSloRuntime(
            db_path=tmp_path / "slo.sqlite3",
            registry=registry,
            provider=StubProvider(),
            poll_interval_seconds=None,
            clock=clock,
        )

        async with runtime:
            c1 = await runtime.run_once()
            assert "broken-svc" in c1["errors"]
            assert len(c1["services"]["healthy-svc"]["result"]["opened_incidents"]) == 1
            assert len(c1["services"]["changing-svc"]["result"]["opened_incidents"]) == 1
            changing_inc = c1["services"]["changing-svc"]["result"]["opened_incidents"][0]

            # Update changing-svc to rev=2 (disabled) and loosen healthy-svc threshold at rev=2
            registry.put_service(
                "changing-svc",
                make_service_payload("changing-svc", route="/v1/change", enabled=False, revision=1),
                actor="admin",
                at=timestamp(BASE + timedelta(minutes=5)),
            )
            registry.put_service(
                "healthy-svc",
                make_service_payload("healthy-svc", route="/v1/ok", p95_ms=2000.0, error_rate_pct=50.0, revision=1),
                actor="admin",
                at=timestamp(BASE + timedelta(minutes=5)),
            )

            provider_calls.clear()
            c2 = await runtime.run_once()
            # Disabled service must not call provider.buckets and must stay open
            assert "changing-svc" not in provider_calls
            assert c2["services"]["changing-svc"]["status"] == "disabled"
            assert runtime.get_incident(changing_inc)["status"] == "open"
            # Threshold update at rev=2 must not retroactively evaluate buckets from minutes 3..4
            assert c2["services"]["healthy-svc"]["filtered_retroactive"] == 2
            assert c2["services"]["healthy-svc"]["result"]["revision_changed"] is True
            assert runtime.list_incidents(status="open")["total"] == 2

    asyncio.run(run())


def test_runtime_background_loop_runs_and_stops_cleanly(tmp_path):
    async def run() -> None:
        clock = FakeClock(BASE + timedelta(minutes=2))
        registry = AdminServiceRegistry(tmp_path / "admin.sqlite3")
        registry.put_service(
            "loop-svc",
            make_service_payload("loop-svc", route="/v1/loop", revision=0),
            actor="admin",
            at=timestamp(BASE),
        )
        seen = asyncio.Event()

        class SignalProvider:
            async def buckets(self, name: str, method: str, route: str) -> list[dict[str, Any]]:
                seen.set()
                return []

        runtime = DynamicSloRuntime(
            db_path=tmp_path / "slo.sqlite3",
            registry=registry,
            provider=SignalProvider(),
            poll_interval_seconds=0.05,
            clock=clock,
        )
        await runtime.start()
        assert runtime.running
        await asyncio.wait_for(seen.wait(), timeout=2.0)
        await runtime.stop()
        assert not runtime.running

    asyncio.run(run())


def test_operations_routes_return_503_when_runtime_missing_or_stopped(tmp_path):
    async def run() -> None:
        app = make_auth_app(None)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://api.local",
        ) as client:
            # Auth still runs before 503
            assert (await client.get("/v1/operations/external-incidents")).status_code == 401
            assert (
                await client.get(
                    "/v1/operations/external-incidents",
                    headers={"Authorization": "Bearer operator-token"},
                )
            ).status_code == 503
            assert (
                await client.get(
                    "/v1/operations/external-incidents/dslo-any",
                    headers={"Authorization": "Bearer operator-token"},
                )
            ).status_code == 503

        registry = AdminServiceRegistry(tmp_path / "admin.sqlite3")

        class EmptyProvider:
            async def buckets(self, name: str, method: str, route: str) -> list[dict[str, Any]]:
                return []

        runtime = DynamicSloRuntime(
            db_path=tmp_path / "slo.sqlite3",
            registry=registry,
            provider=EmptyProvider(),
            poll_interval_seconds=60.0,
        )
        stopped_app = make_auth_app(runtime)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=stopped_app),
            base_url="http://api.local",
        ) as client:
            assert (
                await client.get(
                    "/v1/operations/external-incidents",
                    headers={"Authorization": "Bearer operator-token"},
                )
            ).status_code == 503
            assert (
                await client.get(
                    "/v1/operations/external-incidents/dslo-any",
                    headers={"Authorization": "Bearer operator-token"},
                )
            ).status_code == 503

    asyncio.run(run())


def test_registry_errors_and_revision_race_are_isolated(tmp_path):
    async def run() -> None:
        clock = FakeClock(BASE + timedelta(minutes=5))
        svc_a = make_service_payload("race-svc", route="/v1/race", revision=0)
        svc_b = make_service_payload("ok-svc", route="/v1/ok", revision=0)
        svc_a_saved = {**svc_a, "revision": 1}
        svc_b_saved = {**svc_b, "revision": 1}

        class RacingRegistry:
            def list_services(self) -> list[dict[str, Any]]:
                return [svc_a_saved, svc_b_saved]

            def current_revision_at(self, name: str, revision: int) -> str | None:
                # A concurrent edit moved race-svc to revision 2 after listing.
                current = 2 if name == "race-svc" else 1
                return timestamp(BASE) if current == revision else None

        class StaticProvider:
            async def buckets(self, name: str, method: str, route: str) -> list[dict[str, Any]]:
                if name == "race-svc":
                    raise AssertionError("provider.buckets must not run on revision race")
                return [
                    {"end_at": timestamp(BASE + timedelta(minutes=3)), "requests": 50, "errors": 10, "p95_ms": 900},
                    {"end_at": timestamp(BASE + timedelta(minutes=4)), "requests": 50, "errors": 10, "p95_ms": 900},
                ]

        runtime = DynamicSloRuntime(
            db_path=tmp_path / "slo.sqlite3",
            registry=RacingRegistry(),  # type: ignore[arg-type]
            provider=StaticProvider(),
            poll_interval_seconds=None,
            clock=clock,
        )
        async with runtime:
            summary = await runtime.run_once()
            assert summary["services"]["race-svc"]["status"] == "skipped_revision_race"
            assert len(summary["services"]["ok-svc"]["result"]["opened_incidents"]) == 1

        class FailingRegistry:
            def list_services(self) -> list[dict[str, Any]]:
                raise RuntimeError("db locked")

        failing_runtime = DynamicSloRuntime(
            db_path=tmp_path / "slo2.sqlite3",
            registry=FailingRegistry(),  # type: ignore[arg-type]
            provider=StaticProvider(),
            poll_interval_seconds=None,
            clock=clock,
        )
        async with failing_runtime:
            summary = await failing_runtime.run_once()
            assert summary["registry_error"] == "RuntimeError"
            assert summary["services"] == {}

    asyncio.run(run())


def test_configuration_changed_during_telemetry_fetch_cannot_open_incident(tmp_path):
    async def run() -> None:
        registry = AdminServiceRegistry(tmp_path / "admin.db")
        updates = {"paused": {"enabled": False}, "adjusted": {"error_rate_pct": 50.0}}
        configs = {
            name: registry.put_service(name, make_service_payload(name), actor="admin", at=timestamp(BASE))
            for name in updates
        }

        class SlowProvider:
            async def buckets(self, name, method, route):
                registry.put_service(
                    name, {**configs[name], **updates[name]}, actor="admin",
                    at=timestamp(BASE + timedelta(minutes=5)),
                )
                return [
                    {"end_at": timestamp(BASE + timedelta(minutes=i)), "requests": 50,
                     "errors": 10, "p95_ms": 100}
                    for i in (3, 4)
                ]

        async with DynamicSloRuntime(
            db_path=tmp_path / "slo.db", registry=registry, provider=SlowProvider(),
            poll_interval_seconds=None, clock=FakeClock(BASE + timedelta(minutes=5)),
        ) as runtime:
            result = await runtime.run_once()
            assert result["errors"] == {}
            assert runtime.list_incidents()["total"] == 0
            for name in updates:
                assert result["services"][name]["status"] == "skipped_revision_race"

    asyncio.run(run())


def test_slow_fetch_rechecks_window_freshness_for_each_service(tmp_path):
    async def run() -> None:
        clock = FakeClock(BASE + timedelta(minutes=2, seconds=30))
        registry = AdminServiceRegistry(tmp_path / "admin.db")
        for name in ("delayed", "fresh"):
            registry.put_service(name, make_service_payload(name), actor="admin", at=timestamp(BASE))

        class Provider:
            async def buckets(self, name, method, route):
                if name == "delayed":
                    clock.advance(minutes=2)
                return [
                    {"end_at": timestamp(BASE + timedelta(minutes=i)), "requests": 50,
                     "errors": 10, "p95_ms": 100}
                    for i in ((1, 2) if name == "delayed" else (3, 4))
                ]

        async with DynamicSloRuntime(
            db_path=tmp_path / "slo.db", registry=registry, provider=Provider(),
            poll_interval_seconds=None, clock=clock,
        ) as runtime:
            result = await runtime.run_once()
            assert result["errors"] == {}
            incidents = runtime.list_incidents()["items"]
            assert [item["service"] for item in incidents] == ["fresh"]
            assert incidents[0]["confirmed_at"] == timestamp(clock())
            assert result["services"]["delayed"]["result"]["stale_data"]

    asyncio.run(run())
