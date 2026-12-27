"""Admin configuration HTTP routes under /v1/admin (feature-flagged, fail closed)."""
from __future__ import annotations

import math
import sqlite3
from typing import Any, Protocol

from fastapi import Depends, Response
from starlette.concurrency import run_in_threadpool

from sentinelops.admin.registry import (
    AdminServiceRegistry,
    RegistryIntegrityError,
    SERVICE_NAME_RE,
    ServiceConflict,
    ServiceNotFound,
    ServiceValidationError,
    HTTP_METHODS,
    ROUTE_RE,
    validate_endpoint,
)
from sentinelops.api_http import ApiError
from sentinelops.contracts import utc_time
from sentinelops.telemetry.core import timestamp

VERIFY_STATUSES = frozenset({"ready", "waiting", "insufficient"})
VERIFY_REQUEST_KEYS = frozenset({"name", "method", "route"})
DISCOVERY_KEYS = frozenset({"name", "method", "route", "last_seen"})
VERIFY_RESPONSE_KEYS = frozenset({"status", "last_seen", "requests"})
STORE_ERRORS = (sqlite3.Error, OSError, RegistryIntegrityError)


class TelemetryProvider(Protocol):
    async def discover(self) -> list[dict[str, Any]]: ...
    async def verify(self, name: str, method: str, route: str) -> dict[str, Any]: ...


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _normalize_utc(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("timestamp must be an ISO UTC string")
    return timestamp(utc_time(value))


def _validate_discovery_items(items: Any) -> list[dict[str, str]]:
    if not isinstance(items, list):
        raise ValueError("discover() must return a list")
    normalized = []
    for item in items:
        if not isinstance(item, dict) or not DISCOVERY_KEYS <= set(item):
            raise ValueError("discovery item is missing required fields")
        name, method, route = item["name"], item["method"], item["route"]
        if not isinstance(name, str) or not 1 <= len(name) <= 128 or any(ord(ch) < 32 for ch in name):
            raise ValueError("discovery item name is invalid")
        if not isinstance(method, str) or method not in HTTP_METHODS:
            raise ValueError("discovery item method is invalid")
        if (not isinstance(route, str) or not 1 <= len(route) <= 256
                or not ROUTE_RE.fullmatch(route) or "//" in route or ".." in route.split("/")):
            raise ValueError("discovery item route is invalid")
        normalized.append({
            "name": name,
            "method": method,
            "route": route,
            "last_seen": _normalize_utc(item["last_seen"]),
        })
    return normalized


def _validate_verify_result(result: Any) -> dict[str, Any]:
    if not isinstance(result, dict) or not VERIFY_RESPONSE_KEYS <= set(result):
        raise ValueError("verify() result is missing required fields")
    status = result["status"]
    if not isinstance(status, str) or status not in VERIFY_STATUSES:
        raise ValueError("verify() status is invalid")
    raw_last_seen = result["last_seen"]
    last_seen = None if raw_last_seen is None else _normalize_utc(raw_last_seen)
    requests = result["requests"]
    if not _is_finite_number(requests) or requests < 0:
        raise ValueError("verify() requests must be a finite nonnegative number")
    return {"status": status, "last_seen": last_seen, "requests": requests}


def install_routes(
    app,
    settings,
    *,
    authorize_admin,
    registry: AdminServiceRegistry | None,
    provider: TelemetryProvider | None,
) -> None:
    def require_enabled() -> None:
        if not settings.admin_enabled:
            raise ApiError(404, "admin_disabled", "Admin API is disabled")

    def require_registry() -> AdminServiceRegistry:
        if registry is None:
            raise ApiError(503, "admin_store_unavailable", "Admin service storage is not configured")
        return registry

    def require_provider() -> TelemetryProvider:
        if provider is None:
            raise ApiError(503, "telemetry_provider_unavailable", "Telemetry provider is not configured")
        return provider

    async def run_store(operation, *args, **kwargs):
        try:
            return await run_in_threadpool(lambda: operation(*args, **kwargs))
        except ServiceValidationError as exc:
            raise ApiError(422, "invalid_service_config", str(exc)[:300]) from None
        except ServiceConflict as exc:
            raise ApiError(409, "service_revision_conflict", str(exc)) from None
        except ServiceNotFound:
            raise ApiError(404, "service_not_found", "Service was not found") from None
        except STORE_ERRORS:
            raise ApiError(503, "admin_store_unavailable", "Admin service storage is unavailable") from None

    @app.get("/v1/admin/services", dependencies=[Depends(require_enabled)])
    async def list_services(actor=Depends(authorize_admin)):
        store = require_registry()
        return {"items": await run_store(store.list_services)}

    @app.put("/v1/admin/services/{name}", dependencies=[Depends(require_enabled)])
    async def put_service(name: str, body: dict, response: Response, actor=Depends(authorize_admin)):
        store = require_registry()
        if not 1 <= len(name) <= 63 or not SERVICE_NAME_RE.fullmatch(name):
            raise ApiError(422, "invalid_service_name", "Service name must be a lowercase slug (1-63 chars)")
        saved = await run_store(store.put_service, name, body, actor=actor)
        response.headers["ETag"] = f'"{saved["revision"]}"'
        return saved

    @app.get("/v1/admin/services/{name}/history", dependencies=[Depends(require_enabled)])
    async def service_history(name: str, actor=Depends(authorize_admin)):
        store = require_registry()
        if not 1 <= len(name) <= 63 or not SERVICE_NAME_RE.fullmatch(name):
            raise ApiError(422, "invalid_service_name", "Service name must be a lowercase slug (1-63 chars)")
        return {"items": await run_store(store.history, name)}

    @app.get("/v1/admin/discovery", dependencies=[Depends(require_enabled)])
    async def discovery(actor=Depends(authorize_admin)):
        telemetry = require_provider()
        try:
            items = await telemetry.discover()
        except Exception:
            raise ApiError(503, "telemetry_provider_unavailable", "Telemetry discovery failed") from None
        try:
            return {"items": _validate_discovery_items(items)}
        except (ValueError, TypeError):
            raise ApiError(503, "invalid_telemetry_response", "Telemetry discovery returned invalid data") from None

    @app.post("/v1/admin/verify", dependencies=[Depends(require_enabled)])
    async def verify(body: dict, actor=Depends(authorize_admin)):
        if not isinstance(body, dict) or set(body) != VERIFY_REQUEST_KEYS:
            raise ApiError(422, "invalid_verify_request", "Supply only name, method and route")
        try:
            name, method, route = validate_endpoint(body["name"], body["method"], body["route"])
        except ServiceValidationError as exc:
            raise ApiError(422, "invalid_verify_request", str(exc)[:300]) from None
        telemetry = require_provider()
        try:
            result = await telemetry.verify(name, method, route)
        except ValueError as exc:
            raise ApiError(422, "invalid_verify_request", str(exc)[:300]) from None
        except Exception:
            raise ApiError(503, "telemetry_provider_unavailable", "Telemetry verification failed") from None
        try:
            return _validate_verify_result(result)
        except (ValueError, TypeError):
            raise ApiError(503, "invalid_telemetry_response", "Telemetry verification returned invalid data") from None
