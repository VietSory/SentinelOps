"""Single-workspace startup for the two independent EKS operator UI pods."""
from dataclasses import replace
import os
from pathlib import Path
import re

from fastapi import FastAPI
from starlette.responses import JSONResponse

from sentinelops.admin.migration import prepare_pair, slo_path, verify_pair
from sentinelops.admin.registry import AdminServiceRegistry, ServiceNotFound, endpoint_id
from sentinelops.api import create_app
from sentinelops.api_settings import LOCAL_ENVIRONMENTS, Settings
from sentinelops.ui.routes import ASSETS
from sentinelops.workspace_directory import WorkspaceDirectory
from sentinelops.workspaces import (
    ECOMMERCE_ADMIN_MARKER,
    Workspace,
    _check_store,
    _write_marker,
    is_education_proxy_path,
    strip_education_proxy_prefix,
)

EDUCATION_ENDPOINTS = (
    ("student-api", "POST", "/v1/student/enroll"),
    ("course-service", "GET", "/v1/courses"),
    ("grade-service", "GET", "/v1/grades"),
    ("tuition-service", "GET", "/v1/tuition/estimate"),
)
ECOMMERCE_PROMETHEUS_URL = "http://prometheus.sentinelops-b-actions.svc.cluster.local:9090"
ECOMMERCE_JAEGER_URL = "http://jaeger.sentinelops-b-actions.svc.cluster.local:16686"


def workspace_origins(shop: str, school: str) -> dict[str, str]:
    if shop == school or not all(isinstance(host, str) and re.fullmatch(
        r"[a-z0-9]{1,63}\.cloudfront\.net", host
    ) for host in (shop, school)):
        raise ValueError("Expected two distinct CloudFront distribution domains")
    return {"ecommerce": "https://" + shop, "education": "https://" + school}


class _WorkspaceBoundaryMiddleware:
    """Enforce exact Host and education proxy prefix stripping at the ASGI boundary."""

    def __init__(self, app, *, key: str, own_host: str, ecommerce_host: str) -> None:
        self.app = app
        self.key = key
        self.own_host = own_host.encode("ascii")
        self.ecommerce_host = ecommerce_host.encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        hosts = [v for k, v in scope.get("headers", ()) if k == b"host"]
        path = scope.get("path", "")
        raw_path = scope.get("raw_path")
        if self.key == "education" and is_education_proxy_path(path, raw_path):
            if hosts != [self.ecommerce_host]:
                return await JSONResponse({"code": "wrong_origin"}, 421)(scope, receive, send)
            stripped = strip_education_proxy_prefix(scope.get("method", ""), path, raw_path)
            if stripped is None:
                return await JSONResponse({"code": "not_found"}, 404)(scope, receive, send)
            new_path, new_raw_path = stripped
            return await self.app({**scope, "path": new_path, "raw_path": new_raw_path}, receive, send)
        # ALB health checks use the node IP. All UI/API requests must have
        # the exact viewer Host forwarded by the distribution.
        if path != "/health" and hosts != [self.own_host]:
            return await JSONResponse({"code": "wrong_origin"}, 421)(scope, receive, send)
        if self.key == "education" and path not in ("/health", "/ui") and not path.startswith(
            ("/ui/", "/v1/admin/", "/v1/operations/")
        ):
            return await JSONResponse({"code": "not_found"}, 404)(scope, receive, send)
        return await self.app(scope, receive, send)


def _list_all_endpoint_ids(registry: AdminServiceRegistry) -> set[str]:
    existing: set[str] = set()
    offset = 0
    while True:
        page = registry.list_endpoints(limit=100, offset=offset)
        items = page["items"]
        existing.update(row["endpoint_id"] for row in items)
        offset += len(items)
        if not items or offset >= page["total"]:
            return existing


def _endpoint_exists(registry: AdminServiceRegistry, key: str, existing: set[str]) -> bool:
    if key in existing:
        return True
    try:
        registry.endpoint_history(key, limit=1)
        return True
    except ServiceNotFound:
        return False


def _workspace_registry(
    path: Path,
    *,
    label: str,
    first_start: bool,
    allow_core: bool = False,
    seed_endpoints: tuple[tuple[str, str, str], ...] = (),
    marker: Path | None = None,
) -> AdminServiceRegistry:
    for file in (path, slo_path(path), path.with_name(path.name + ".pair.json")):
        _check_store(file)
    if marker is not None:
        _check_store(marker)
    partial = slo_path(path).exists() or path.with_name(path.name + ".pair.json").exists()
    if path.exists():
        verify_pair(path)
    elif marker is not None:
        if marker.exists() or partial:
            raise ValueError(f"{label} workspace store missing. Restore the original database pair.")
        prepare_pair(path)
    elif first_start:
        prepare_pair(path)
    else:
        raise ValueError(f"{label} workspace store missing. Restore the original database pair.")
    registry = (
        AdminServiceRegistry(path, endpoints_enabled=True, allow_core=True)
        if allow_core
        else AdminServiceRegistry(path, endpoints_enabled=True)
    )
    if seed_endpoints:
        # Reconcile only missing rows so an interrupted bootstrap can resume.
        # Disabled or archived endpoints still exist in history and must never be resurrected.
        existing = _list_all_endpoint_ids(registry)
        for name, method, route in seed_endpoints:
            if not _endpoint_exists(registry, endpoint_id(name, method, route), existing):
                registry.save_endpoint(dict(name=name, method=method, route=route, revision=0,
                                            p95_ms=300, error_rate_pct=1, enabled=True), actor="eks-bootstrap")
    if marker is not None:
        _write_marker(marker)
    return registry


def _education_registry(path: Path, *, first_start: bool) -> AdminServiceRegistry:
    return _workspace_registry(
        path, label="Education", first_start=first_start, allow_core=False, seed_endpoints=EDUCATION_ENDPOINTS
    )


def create_eks_app(settings: Settings | None = None, *, root: Path = Path("/workspace")) -> FastAPI:
    settings = settings or Settings.from_env()
    key = os.environ["SENTINELOPS_WORKSPACE_ID"]
    origins = workspace_origins(os.environ["SENTINELOPS_ECOMMERCE_DOMAIN"], os.environ["SENTINELOPS_EDUCATION_DOMAIN"])
    if (key not in origins or settings.environment in LOCAL_ENVIRONMENTS
            or not settings.oidc or not settings.oidc.login_domain):
        raise ValueError("EKS workspaces require hosted Cognito login")
    if settings.admin_database_path or settings.admin_prometheus_url or settings.admin_jaeger_url:
        raise ValueError("Workspace storage and telemetry are bound by the deployment")
    if key == "education" and any((settings.control_database_url, settings.runbook_proposal_store,
                                   settings.action_database_url, settings.incident_artifact_store,
                                   settings.health_artifact_store, settings.model_store)):
        raise ValueError("Education must not inherit commerce adapters")
    if key == "ecommerce" and not settings.control_database_url:
        raise ValueError("Ecommerce requires its control store")

    catalog = root / "directory.db"
    _check_store(catalog)
    settings = replace(settings, oidc=replace(settings.oidc, workspace_id=key),
                       admin_enabled=True, admin_ui_dist=str(ASSETS))
    path = root / "admin.db"
    if key == "education":
        registry = _education_registry(path, first_start=not catalog.exists())
        settings = replace(settings, admin_endpoints_enabled=True, admin_database_path=str(path),
                           admin_prometheus_url="http://prometheus:9090", admin_jaeger_url="http://jaeger:16686")
    else:
        registry = _workspace_registry(
            path, label="Ecommerce", first_start=not catalog.exists(),
            allow_core=True, marker=root / ECOMMERCE_ADMIN_MARKER,
        )
        settings = replace(settings, admin_endpoints_enabled=True, admin_database_path=str(path),
                           admin_prometheus_url=ECOMMERCE_PROMETHEUS_URL, admin_jaeger_url=ECOMMERCE_JAEGER_URL)
    # Publish the catalog only after bootstrap. If startup stops before that,
    # a retry may create a new pair or verify one already published.
    directory = WorkspaceDirectory(catalog, [dict(id=key, kind=key, name=key.capitalize(), port=443)])
    workspace = Workspace(directory, key, key, tuple(origins), origins)
    app = create_app(settings, workspace=workspace, admin_registry=registry,
                     registry_metrics=os.getenv("SENTINELOPS_REGISTRY_METRICS") == "1")
    # CloudFront connects to the internal ALB over HTTP and uvicorn does not trust
    # forwarded headers. Disable automatic slash redirects so noncanonical API
    # paths return 404 instead of emitting an absolute http:// 307 Location.
    app.router.redirect_slashes = False
    if key == "ecommerce" and os.environ.get("SITE_CREDENTIAL"):
        from scripts.public_sites import install_sites

        install_sites(app, root, origins[key])

    app.add_middleware(
        _WorkspaceBoundaryMiddleware,
        key=key,
        own_host=origins[key].removeprefix("https://"),
        ecommerce_host=origins["ecommerce"].removeprefix("https://"),
    )

    return app
