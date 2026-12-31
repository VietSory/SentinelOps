"""Admin configuration HTTP routes under /v1/admin (feature-flagged, fail closed)."""
from __future__ import annotations

import math
import re
import sqlite3
from typing import Any, Protocol

from fastapi import Depends, Header, Query, Response
from starlette.concurrency import run_in_threadpool

from sentinelops.admin.registry import (
    AdminServiceRegistry,
    AmbiguousService,
    MAX_REVISION,
    SERVICE_KEYS,
    endpoint_id,
    validate_service_payload,
    RegistryIntegrityError,
    SERVICE_NAME_RE,
    ServiceConflict,
    ServiceNotFound,
    ServiceValidationError,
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


def _validate_discovery_items(items: Any, *, allow_core: bool = False) -> list[dict[str, str]]:
    if not isinstance(items, list):
        raise ValueError("discover() must return a list")
    normalized = []
    for item in items:
        if not isinstance(item, dict) or not DISCOVERY_KEYS <= set(item):
            raise ValueError("discovery item is missing required fields")
        name, method, route = validate_endpoint(
            item["name"], item["method"], item["route"], allow_core=allow_core
        )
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
        except AmbiguousService as exc:
            raise ApiError(409, "ambiguous_service_endpoints", str(exc)) from None
        except ServiceConflict as exc:
            raise ApiError(409, "service_revision_conflict", str(exc)) from None
        except ServiceNotFound:
            raise ApiError(404, "service_not_found", "Service was not found") from None
        except STORE_ERRORS:
            raise ApiError(503, "admin_store_unavailable", "Admin service storage is unavailable") from None

    if getattr(registry, "endpoints_enabled", False):
        def parse_if_match(if_match: str | None) -> int:
            if if_match is None:
                raise ApiError(428, "expected_revision_required", "Supply If-Match")
            if not re.fullmatch(r'"[1-9][0-9]{0,18}"', if_match):
                raise ApiError(412, "endpoint_revision_conflict", "Invalid If-Match")
            return int(if_match[1:-1])

        @app.get("/v1/admin/endpoints", dependencies=[Depends(require_enabled)])
        async def list_endpoints(
            limit: int = Query(100, ge=1, le=100), offset: int = Query(0, ge=0, le=MAX_REVISION),
            archived: bool = Query(False), actor=Depends(authorize_admin),
        ):
            return await run_store(lambda: require_registry().list_endpoints(limit, offset, archived=archived))

        @app.post("/v1/admin/endpoints", status_code=201, dependencies=[Depends(require_enabled)])
        async def create_endpoint(body: dict, response: Response, actor=Depends(authorize_admin)):
            if set(body) != SERVICE_KEYS - {"revision"}:
                raise ApiError(422, "invalid_service_config", "Invalid endpoint fields")
            saved = await run_store(require_registry().save_endpoint, {**body, "revision": 0}, actor=actor)
            response.headers["ETag"] = '"1"'
            return saved

        @app.put("/v1/admin/endpoints/{key}", dependencies=[Depends(require_enabled)])
        async def update_endpoint(
            key: str, body: dict, response: Response, if_match: str | None = Header(None),
            actor=Depends(authorize_admin),
        ):
            expected = parse_if_match(if_match)
            if body.pop("endpoint_id", None) != key or "revision" in body:
                raise ApiError(422, "invalid_service_config", "Invalid endpoint identity or revision")
            store = require_registry()
            config = await run_store(
                lambda: validate_service_payload({**body, "revision": expected}, allow_core=store.allow_core)
            )
            if endpoint_id(config["name"], config["method"], config["route"]) != key:
                raise ApiError(409, "immutable_endpoint_identity", "Create a new endpoint for a different route")
            try:
                saved = await run_in_threadpool(store.save_endpoint, config, actor=actor)
            except ServiceValidationError as exc:
                raise ApiError(422, "invalid_service_config", str(exc)[:300]) from None
            except ServiceConflict:
                raise ApiError(412, "endpoint_revision_conflict", "Reload the current endpoint") from None
            except STORE_ERRORS:
                raise ApiError(503, "admin_store_unavailable", "Admin service storage is unavailable") from None
            response.headers["ETag"] = f'"{saved["revision"]}"'
            return saved

        @app.delete("/v1/admin/endpoints/{key}", dependencies=[Depends(require_enabled)])
        async def delete_endpoint(
            key: str, response: Response, if_match: str | None = Header(None),
            actor=Depends(authorize_admin),
        ):
            expected = parse_if_match(if_match)
            try:
                saved = await run_in_threadpool(
                    require_registry().archive_endpoint, key, expected, actor=actor
                )
            except ServiceNotFound:
                raise ApiError(404, "service_not_found", "Service was not found") from None
            except ServiceValidationError as exc:
                raise ApiError(422, "invalid_service_config", str(exc)[:300]) from None
            except ServiceConflict:
                raise ApiError(412, "endpoint_revision_conflict", "Reload the current endpoint") from None
            except STORE_ERRORS:
                raise ApiError(503, "admin_store_unavailable", "Admin service storage is unavailable") from None
            response.headers["ETag"] = f'"{saved["revision"]}"'
            return saved

        @app.get("/v1/admin/endpoints/{key}/history", dependencies=[Depends(require_enabled)])
        async def get_endpoint_history(
            key: str, limit: int = Query(50, ge=1, le=100),
            after_revision: int = Query(0, ge=0, le=MAX_REVISION + 1),
            actor=Depends(authorize_admin),
        ):
            return await run_store(require_registry().endpoint_history, key, limit=limit, after_revision=after_revision)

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
            allow_core = bool(getattr(registry, "allow_core", False))
            return {"items": _validate_discovery_items(items, allow_core=allow_core)}
        except (ValueError, TypeError):
            raise ApiError(503, "invalid_telemetry_response", "Telemetry discovery returned invalid data") from None

    @app.post("/v1/admin/verify", dependencies=[Depends(require_enabled)])
    async def verify(body: dict, actor=Depends(authorize_admin)):
        if not isinstance(body, dict) or set(body) != VERIFY_REQUEST_KEYS:
            raise ApiError(422, "invalid_verify_request", "Supply only name, method and route")
        allow_core = bool(getattr(registry, "allow_core", False))
        try:
            name, method, route = validate_endpoint(
                body["name"], body["method"], body["route"], allow_core=allow_core
            )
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
