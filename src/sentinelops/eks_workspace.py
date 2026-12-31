"""Single-workspace startup for the two independent EKS operator UI pods."""
from dataclasses import replace
import os
from pathlib import Path
import re

from fastapi import FastAPI
from starlette.responses import JSONResponse

from sentinelops.admin.migration import prepare_pair, slo_path, verify_pair
from sentinelops.admin.registry import AdminServiceRegistry, endpoint_id
from sentinelops.api import create_app
from sentinelops.api_settings import LOCAL_ENVIRONMENTS, Settings
from sentinelops.telemetry.core import BUSINESS_ROUTES
from sentinelops.ui.routes import ASSETS
from sentinelops.workspace_directory import WorkspaceDirectory
from sentinelops.workspaces import (
    Workspace,
    _check_store,
    is_education_proxy_path,
    strip_education_proxy_prefix,
)

EDUCATION_ENDPOINTS = (
    ("student-api", "POST", "/v1/student/enroll"),
    ("course-service", "GET", "/v1/courses"),
    ("grade-service", "GET", "/v1/grades"),
    ("tuition-service", "GET", "/v1/tuition/estimate"),
)
ECOMMERCE_ENDPOINTS = tuple((name, method, route) for name, (method, route) in BUSINESS_ROUTES.items())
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


def _workspace_registry(
    path: Path,
    *,
    label: str,
    first_start: bool,
    allow_core: bool = False,
    seed_endpoints: tuple[tuple[str, str, str], ...] = (),
) -> AdminServiceRegistry:
    for file in (path, slo_path(path), path.with_name(path.name + ".pair.json")):
        _check_store(file)
    if path.exists():
        verify_pair(path)
    elif first_start:
        prepare_pair(path)
    else:
        raise ValueError(f"{label} workspace store missing. Restore the original database pair.")
    registry = (
        AdminServiceRegistry(path, endpoints_enabled=True, allow_core=True)
        if allow_core
        else AdminServiceRegistry(path, endpoints_enabled=True)
    )
    # Reconcile only missing rows so an interrupted bootstrap can resume.
    # A disabled endpoint is intentional and must never be re-enabled here.
    existing = {row["endpoint_id"] for row in registry.list_endpoints()["items"]}
    for name, method, route in seed_endpoints:
        if endpoint_id(name, method, route) not in existing:
            registry.save_endpoint(dict(name=name, method=method, route=route, revision=0,
                                        p95_ms=300, error_rate_pct=1, enabled=True), actor="eks-bootstrap")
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
            allow_core=True, seed_endpoints=ECOMMERCE_ENDPOINTS,
        )
        settings = replace(settings, admin_endpoints_enabled=True, admin_database_path=str(path),
                           admin_prometheus_url=ECOMMERCE_PROMETHEUS_URL, admin_jaeger_url=ECOMMERCE_JAEGER_URL)
    # Publish the catalog only after bootstrap. If startup stops before that,
    # a retry may create a new pair or verify one already published.
    directory = WorkspaceDirectory(catalog, [dict(id=key, kind=key, name=key.capitalize(), port=443)])
    workspace = Workspace(directory, key, key, tuple(origins), origins)
    app = create_app(settings, workspace=workspace, admin_registry=registry)
    # CloudFront connects to the internal ALB over HTTP and uvicorn does not trust
    # forwarded headers. Disable automatic slash redirects so noncanonical API
    # paths return 404 instead of emitting an absolute http:// 307 Location.
    app.router.redirect_slashes = False

    app.add_middleware(
        _WorkspaceBoundaryMiddleware,
        key=key,
        own_host=origins[key].removeprefix("https://"),
        ecommerce_host=origins["ecommerce"].removeprefix("https://"),
    )

    return app
