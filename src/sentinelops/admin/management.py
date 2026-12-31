"""Workspace preferences and logical spaces on an existing single-writer deployment."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Request
import httpx
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from sentinelops.admin.audit import audit_items
from sentinelops.admin.investigation import install_investigation_route
from sentinelops.admin.latency_routes import SharedLatencyModels, install_latency_routes
from sentinelops.admin.migration import prepare_pair, slo_path
from sentinelops.admin.preferences import AdminPreferences, PreferenceConflict
from sentinelops.admin.registry import AdminServiceRegistry, RegistryIntegrityError
from sentinelops.admin.routes import install_routes
from sentinelops.admin.runtime import DynamicSloRuntime, install_operations_routes
from sentinelops.admin.spaces import SpaceCatalog, SpaceConflict
from sentinelops.admin.telemetry import PrometheusAdminTelemetry
from sentinelops.api_http import ApiError


@contextmanager
def store_errors():
    try:
        yield
    except (PreferenceConflict, SpaceConflict):
        raise ApiError(409, "workspace_conflict", "Duplicate, at capacity or stale revision") from None
    except KeyError:
        raise ApiError(404, "space_missing", "Space not found") from None
    except ValueError:
        raise ApiError(422, "invalid_workspace", "Invalid workspace settings") from None
    except (sqlite3.Error, OSError, RegistryIntegrityError):
        raise ApiError(503, "workspace_unavailable", "Workspace store unavailable") from None


async def connections(settings, sources):
    """Probe only server-bound sources. Collector readiness comes from Prometheus."""
    async with httpx.AsyncClient(timeout=1.5, trust_env=False) as client:
        async def probe(url):
            if not url:
                return None
            try:
                response = await client.get(url)
                if response.is_success:
                    return response.json()
            except (httpx.HTTPError, ValueError):
                pass
            return None

        prom = settings.admin_prometheus_url if sources["prometheus"] and sources["otel"] else None
        jaeger = settings.admin_jaeger_url if sources["jaeger"] else None
        metrics, traces = await asyncio.gather(
            probe(prom and prom + '/api/v1/query?query=up{job="otel-collector"}'),
            probe(jaeger and jaeger + "/api/v3/services"),
        )
    return source_status(metrics, traces)


def source_status(metrics, traces):
    data = metrics.get("data") if isinstance(metrics, dict) and metrics.get("status") == "success" else None
    rows = data.get("result") if isinstance(data, dict) else None
    collector = isinstance(rows, list) and any(
        isinstance(row, dict) and isinstance(row.get("value"), list)
        and len(row["value"]) == 2 and row["value"][1] == "1" for row in rows
    )
    return {"prometheus": isinstance(rows, list), "otel": collector,
            "jaeger": isinstance(traces, dict) and isinstance(traces.get("services"), list)}


class Management:
    def __init__(self, workspace, settings, registry, provider, *, parent=None,
                 latency_models: SharedLatencyModels | None = None):
        self.workspace = workspace
        self.settings = settings
        self.registry = registry
        self.root = Path(registry.path).parent
        # Keep access limits in the verified registry file, including after restoration.
        self.preferences = AdminPreferences(registry.path)
        self.snapshot = self.preferences.get()
        self.parent = parent
        self.latency_models = latency_models
        self.catalog = None
        self.children = {}
        self.lock = asyncio.Lock()
        self.sns = workspace.kind == "ecommerce" and os.getenv("SENTINELOPS_SNS_CONFIGURED") == "1"
        if self.sns:
            self.publish_policy()
        if parent is None:
            item = workspace.public_config()["workspace"]
            self.catalog = SpaceCatalog(registry.path, workspace.id, item["port"], item.get("origin"))
        if isinstance(provider, PrometheusAdminTelemetry):
            provider.set_source_policy(self.sources)

    def sources(self):
        sources = self.snapshot["sources"]
        if self.parent:
            inherited = self.parent.sources()
            return {key: value and inherited[key] for key, value in sources.items()}
        return sources

    def restrict(self, subject, *, admin=False, approval=False, write=False):
        role = self.snapshot["roles"].get(subject)
        if admin and role in ("viewer", "operator"):
            raise ApiError(403, "admin_scope_required", "Workspace access is restricted")
        if role == "viewer" and (approval or write):
            raise ApiError(403, "insufficient_scope", "Read-only workspace access")

    def publish_policy(self):
        with tempfile.NamedTemporaryFile("w", dir=self.root, delete=False) as tmp:
            try:
                json.dump(self.snapshot["notifications"], tmp)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, self.root / "notification-policy.json")
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def save(self, body, subject):
        with store_errors():
            self.snapshot = self.preferences.save(body, actor=subject)
            if self.sns:
                self.publish_policy()

    def install(self, app, admin, operator, runtime=None):
        self.admin, self.operator = admin, operator
        if runtime is not None and self.workspace.kind != "ecommerce":
            from sentinelops.admin.operations import install_workspace_operations

            install_workspace_operations(app, runtime, operator, self.sources, self.settings.admin_jaeger_url)

        @app.get("/v1/admin/preferences")
        async def read(actor=Depends(admin)):
            return dict(actor=actor.split(":", 1)[-1], oidc=self.settings.oidc is not None,
                        sns_configured=self.sns, preferences=self.snapshot,
                        connections=await connections(self.settings, self.sources()))

        @app.put("/v1/admin/preferences")
        async def update(body: dict, actor=Depends(admin)):
            async with self.lock:
                await run_in_threadpool(self.save, body, actor.split(":", 1)[-1])
            return await read(actor)

        @app.get("/v1/admin/audit")
        def audit(actor=Depends(admin)):
            with store_errors():
                return {"items": audit_items(self.registry, self.preferences, self.catalog, self.workspace)}

        if self.catalog is None:
            return

        self.handlers = app.exception_handlers
        app.mount("/v1/admin/space", self.dispatch)
        app.mount("/v1/operations/space", self.dispatch)

        @app.get("/v1/admin/spaces")
        def spaces(actor=Depends(admin)):
            with store_errors():
                return {"items": self.catalog.list() + self.catalog.list(archived=True)}

        @app.post("/v1/admin/spaces")
        async def create(body: dict, actor=Depends(admin)):
            if set(body) != {"slug", "name"}:
                raise ApiError(422, "invalid_space", "Supply slug and name")
            async with self.lock:
                with store_errors():
                    item = await run_in_threadpool(self.catalog.create, **body, actor=actor,
                                                   initialize=lambda key: prepare_pair(self.path(key)))
                    await self.activate(item["id"])
                    return item

        @app.put("/v1/admin/spaces/{key}")
        async def edit(key: str, body: dict, actor=Depends(admin)):
            if set(body) != {"name", "revision", "archived"}:
                raise ApiError(422, "invalid_space", "Supply name, revision and archived")
            async with self.lock:
                with store_errors():
                    if body["archived"] is False and key not in self.children:
                        current = await run_in_threadpool(self.catalog.get, key)
                        if current["archived"]:
                            # Verify the original database pair before making it selectable again.
                            await run_in_threadpool(self.verify_child, key)
                    item = await run_in_threadpool(self.catalog.update, key, **body, actor=actor)
                    if item["archived"]:
                        child = self.children.pop(key, None)
                        if child:
                            await child.state.runtime.stop()
                    else:
                        await self.activate(key)
                    return item

    def path(self, key):
        from sentinelops.workspaces import _check_store

        folder = self.root / "spaces" / key
        if folder.parent.is_symlink() or folder.is_symlink() or not re.fullmatch("[a-z0-9-]+", key):
            raise ValueError("Invalid workspace folder")
        path = folder / "admin.db"
        for file in (path, slo_path(path), path.with_name("admin.db.pair.json")):
            _check_store(file)
        return path

    def verify_child(self, key):
        from sentinelops.admin.migration import verify_pair

        verify_pair(self.path(key))

    def build(self, key):
        # Only these routers are available in a child. No control/action database
        # or parent credentials are copied into child storage.
        registry = AdminServiceRegistry(self.path(key), endpoints_enabled=True)
        provider = PrometheusAdminTelemetry(self.settings.admin_prometheus_url)
        runtime = DynamicSloRuntime(db_path=slo_path(registry.path), registry=registry,
                                    provider=provider, close_provider=True)
        child = FastAPI(openapi_url=None, redirect_slashes=False, exception_handlers=self.handlers.copy())
        child.state.runtime = runtime
        management = Management(SimpleNamespace(id=key, kind="external"), self.settings, registry,
                                provider, parent=self)

        async def admin(actor=Depends(self.admin)):
            management.restrict(actor.split(":", 1)[-1], admin=True)
            return actor

        async def operator(request: Request, actor=Depends(self.operator)):
            management.restrict(actor.split(":", 1)[-1], write=request.method not in ("GET", "HEAD"))
            return actor

        @child.get("/v1/admin/workspace", dependencies=[Depends(admin)])
        @child.get("/v1/operations/workspace", dependencies=[Depends(operator)])
        def current():
            return self.catalog.get(key)

        @child.put("/v1/admin/workspace")
        def rename(body: dict, actor=Depends(admin)):
            if set(body) != {"name", "revision"}:
                raise ApiError(422, "invalid_space", "Supply name and revision")
            with store_errors():
                return self.catalog.update(key, **body, archived=False, actor=actor)

        management.install(child, admin, operator, runtime)
        install_routes(child, self.settings, authorize_admin=admin, registry=registry, provider=provider)
        install_operations_routes(child, runtime=runtime, authorize_operator=operator)
        install_investigation_route(child, runtime, operator, self.settings.admin_jaeger_url,
                                    source_policy=management.sources)
        if (self.parent is None and self.latency_models is not None
                and self.settings.external_ml_bundle and self.settings.external_lane_b_root
                and callable(getattr(provider, "latency_history", None))):
            # On-demand only for child spaces: reuse the parent's shared model bundle
            # and never spawn additional polling tasks.
            install_latency_routes(child, self.settings, registry, provider, operator,
                                   model_store=self.latency_models, cache_namespace=key)
        return child

    async def activate(self, key):
        if key not in self.children:
            child = await run_in_threadpool(self.build, key)
            try:
                await child.state.runtime.start()
            except BaseException:
                await child.state.runtime.stop()
                raise
            self.children[key] = child

    async def start(self):
        for item in await run_in_threadpool(self.catalog.list):
            await self.activate(item["id"])

    async def stop(self):
        children, self.children = self.children, {}
        await asyncio.gather(*(child.state.runtime.stop() for child in children.values()))

    async def dispatch(self, scope, receive, send):
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        if re.search(rb"%(?:2e|2f|5c|25)", scope.get("raw_path") or b"", re.I):
            raise HTTPException(404)
        match = re.fullmatch(r"/v1/(admin|operations)/space/([a-z0-9-]+)/(.+)", scope["path"])
        if not match or match[2] not in self.children or ".." in scope["path"] or "//" in scope["path"]:
            raise HTTPException(404)
        path = f"/v1/{match[1]}/{match[3]}"
        await self.children[match[2]](dict(scope, path=path, raw_path=path.encode(), root_path="",
                                           path_params={}), receive, send)
