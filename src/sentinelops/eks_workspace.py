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
from sentinelops.ui.routes import ASSETS
from sentinelops.workspace_directory import WorkspaceDirectory
from sentinelops.workspaces import Workspace, _check_store

EDUCATION_ENDPOINTS = (
    ("student-api", "POST", "/v1/student/enroll"),
    ("course-service", "GET", "/v1/courses"),
    ("grade-service", "GET", "/v1/grades"),
    ("tuition-service", "GET", "/v1/tuition/estimate"),
)


def workspace_origins(shop: str, school: str) -> dict[str, str]:
    if shop == school or not all(isinstance(host, str) and re.fullmatch(
        r"[a-z0-9]{1,63}\.cloudfront\.net", host
    ) for host in (shop, school)):
        raise ValueError("Expected two distinct CloudFront distribution domains")
    return {"ecommerce": "https://" + shop, "education": "https://" + school}


def _education_registry(path: Path, *, first_start: bool) -> AdminServiceRegistry:
    for file in (path, slo_path(path), path.with_name(path.name + ".pair.json")):
        _check_store(file)
    if path.exists():
        verify_pair(path)
    elif first_start:
        prepare_pair(path)
    else:
        raise ValueError("Education workspace store missing. Restore the original database pair.")
    registry = AdminServiceRegistry(path, endpoints_enabled=True)
    # Reconcile only missing rows so an interrupted bootstrap can resume.
    # A disabled endpoint is intentional and must never be re-enabled here.
    existing = {row["endpoint_id"] for row in registry.list_endpoints()["items"]}
    for name, method, route in EDUCATION_ENDPOINTS:
        if endpoint_id(name, method, route) not in existing:
            registry.save_endpoint(dict(name=name, method=method, route=route, revision=0,
                                        p95_ms=300, error_rate_pct=1, enabled=True), actor="eks-bootstrap")
    return registry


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
    registry = None
    if key == "education":
        path = root / "admin.db"
        registry = _education_registry(path, first_start=not catalog.exists())
        settings = replace(settings, admin_endpoints_enabled=True, admin_database_path=str(path),
                           admin_prometheus_url="http://prometheus:9090", admin_jaeger_url="http://jaeger:16686")
    # Publish the catalog only after bootstrap. If startup stops before that,
    # a retry may create a new pair or verify one already published.
    directory = WorkspaceDirectory(catalog, [dict(id=key, kind=key, name=key.capitalize(), port=443)])
    workspace = Workspace(directory, key, key, tuple(origins), origins)
    app = create_app(settings, workspace=workspace, admin_registry=registry)
    # CloudFront connects to the internal ALB over HTTP and uvicorn does not trust
    # forwarded headers. Disable automatic slash redirects so noncanonical API
    # paths return 404 instead of emitting an absolute http:// 307 Location.
    app.router.redirect_slashes = False

    @app.middleware("http")
    async def workspace_boundary(request, call_next):
        path = request.url.path
        # ALB health checks use the node IP. All UI/API requests must have
        # the exact viewer Host forwarded by the distribution.
        if path != "/health" and request.headers.getlist("host") != [origins[key].removeprefix("https://")]:
            return JSONResponse({"code": "wrong_origin"}, 421)
        if key == "education" and path not in ("/health", "/ui") and not path.startswith(
            ("/ui/", "/v1/admin/", "/v1/operations/")
        ):
            return JSONResponse({"code": "not_found"}, 404)
        return await call_next(request)

    return app
