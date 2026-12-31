from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from datetime import datetime,timezone
import json
import logging
from pathlib import Path
import re
import secrets

import asyncpg
from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from starlette.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.concurrency import run_in_threadpool

from sentinelops.api_http import ApiError, RequestSafetyMiddleware
from sentinelops.oidc import OidcVerifier, ScopeMissing, TokenRejected, VerifierUnavailable
from sentinelops.api_settings import LOCAL_ENVIRONMENTS, Settings
from sentinelops.contracts import utc_time,validate_payload,load_schema
from sentinelops.demo import demo_incident
from sentinelops.incidents.domain import IncidentConflict,IncidentNotFound,IncidentWrite
from sentinelops.incidents.repository import IncidentRepository,RepositoryIntegrityError
from sentinelops.telemetry.core import stable_id
from sentinelops.ml.registry import ModelRegistry, ModelUnavailable, IncompatibleFeatures
from sentinelops.telemetry.store import ArtifactStore
from sentinelops.ui.routes import build_ui_router, HEADERS as UI_HEADERS
from sentinelops.remediation.reader import ActionReader, decode_cursor as decode_action_cursor
from sentinelops.operator_evidence import rca_assessment
from sentinelops.remediation.proposal_api import install_routes as install_proposal_routes
from sentinelops.admin.registry import AdminServiceRegistry
from sentinelops.admin.routes import install_routes as install_admin_routes
from sentinelops.admin.telemetry import PrometheusAdminTelemetry
from sentinelops.explanations.service import ExplanationProvider, explain_incident
from sentinelops.explanations.bedrock import bedrock_runtime_provider
from sentinelops.explanations.openai_compatible import openai_responses_provider

logger = logging.getLogger("sentinelops-api")
STATES = {"degrading","incident","recovering","recovered","escalated"}
STORE_ERRORS = (asyncpg.PostgresError,asyncpg.InterfaceError,OSError,TimeoutError)


def expected_revision(request: Request,*,create: bool = False) -> int:
    value = request.headers.get("if-match")
    if value is None:
        raise ApiError(428,"expected_revision_required",'Supply If-Match: "0" to create or the quoted current revision to update')
    if not re.fullmatch(r'"[0-9]{1,19}"',value):
        raise ApiError(422,"invalid_expected_revision","If-Match must contain one quoted numeric revision")
    revision = int(value[1:-1])
    if revision>2**63-2 or (create and revision!=0) or (not create and revision<1):
        raise ApiError(422,"invalid_expected_revision","Expected revision is outside the operation bounds")
    return revision


def idempotency_key(request: Request) -> str:
    value = request.headers.get("idempotency-key","")
    if not value.strip() or value!=value.strip() or len(value)>256:
        raise ApiError(422,"idempotency_key_required","Supply a stable nonempty Idempotency-Key of at most 256 characters")
    return value


def validate_ier(payload: dict) -> None:
    try:
        validate_payload("incident-evidence-record.schema.json",payload)
        if utc_time(payload["detected_at"])>datetime.now(timezone.utc):
            raise ValueError("incident detection timestamp cannot be in the future")
    except ValueError as exc:
        raise ApiError(422,"invalid_payload",str(exc)[:500]) from exc


def encode_cursor(item: dict,filters: dict) -> str:
    value = {"created_at":item["created_at"],"incident_id":item["incident_id"],"filters":stable_id(filters)}
    return base64.urlsafe_b64encode(json.dumps(value,sort_keys=True).encode()).decode().rstrip("=")


def decode_cursor(value: str | None,filters: dict) -> tuple | None:
    if value is None:
        return None
    try:
        if len(value)>2048:
            raise ValueError("oversized cursor")
        item = json.loads(base64.b64decode(value+"="*(-len(value)%4),altchars=b"-_",validate=True))
        if set(item)!={"created_at","incident_id","filters"} or item["filters"]!=stable_id(filters):
            raise ValueError("cursor filters differ")
        if not isinstance(item["incident_id"],str) or not 1<=len(item["incident_id"])<=256:
            raise ValueError("invalid cursor ID")
        return utc_time(item["created_at"]),item["incident_id"]
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise ApiError(422,"invalid_cursor","Cursor is invalid or belongs to different filters") from exc


def revision_headers(response: Response,snapshot: dict) -> None:
    response.headers["ETag"] = f'"{snapshot["revision"]}"'
    response.headers["X-Incident-Revision"] = str(snapshot["revision"])


STREAM_HISTORY_DETAIL = ("The active model scores accepted health-stream history in the incident worker; "
                         "find incidents via GET /v1/incidents?service=<route>, then read service_signals from "
                         "GET /v1/incidents/{id}?revision={revision}")


def _reject_direct_inference(registry):
    """ADR-016 relative models need accepted v2 history a single FeatureWindow cannot carry."""
    if getattr(registry, "is_alibaba", False):
        raise ApiError(409, "model_requires_stream_history", STREAM_HISTORY_DETAIL)


def create_app(settings: Settings | None = None,*,repository=None,model_registry=None,action_reader=None,
               explanation_provider: ExplanationProvider | None = None, identity_verifier=None,
               admin_registry: AdminServiceRegistry | None = None, admin_provider=None,
               workspace=None, registry_metrics=False) -> FastAPI:
    settings = settings or Settings.from_env()
    if explanation_provider is not None and not isinstance(explanation_provider, ExplanationProvider):
        raise ValueError("explanation provider must use the bounded backend adapter")
    if identity_verifier is not None and (settings.oidc is None or identity_verifier.config != settings.oidc):
        raise ValueError("identity verifier must match the configured OIDC settings")
    verifier = identity_verifier or (OidcVerifier(settings.oidc) if settings.oidc is not None else None)
    registry = model_registry if model_registry is not None else ModelRegistry()
    if model_registry is None and settings.model_store:
        registry = ModelRegistry.load(ArtifactStore(settings.model_store), settings.model_release_ref)
    bedrock_runtime = None
    llm_runtime = None
    owned_admin_provider = None
    allow_core = bool(workspace is not None and workspace.kind == "ecommerce")
    resolved_admin_provider = admin_provider
    if resolved_admin_provider is None and settings.admin_enabled and settings.admin_prometheus_url:
        owned_admin_provider = PrometheusAdminTelemetry(settings.admin_prometheus_url, allow_core=allow_core)
        resolved_admin_provider = owned_admin_provider
    resolved_admin_registry = admin_registry
    if resolved_admin_registry is None and settings.admin_enabled and settings.admin_database_path:
        if allow_core:
            resolved_admin_registry = AdminServiceRegistry(
                settings.admin_database_path, endpoints_enabled=settings.admin_endpoints_enabled, allow_core=True
            )
        else:
            resolved_admin_registry = AdminServiceRegistry(
                settings.admin_database_path, endpoints_enabled=settings.admin_endpoints_enabled
            )
    management = None
    if workspace is not None and getattr(resolved_admin_registry, "endpoints_enabled", False):
        from sentinelops.admin.management import Management

        management = Management(workspace, settings, resolved_admin_registry, resolved_admin_provider)
    dynamic_slo_runtime = None
    if (
        settings.admin_enabled
        and resolved_admin_registry is not None
        and getattr(resolved_admin_registry, "path", None) is not None
        and resolved_admin_provider is not None
        and callable(getattr(resolved_admin_provider, "buckets", None))
    ):
        from sentinelops.admin.runtime import DynamicSloRuntime

        runtime_db_path = Path(resolved_admin_registry.path).with_name(
            f"{Path(resolved_admin_registry.path).stem}.slo.db"
        )
        dynamic_slo_runtime = DynamicSloRuntime(
            db_path=runtime_db_path,
            registry=resolved_admin_registry,
            provider=resolved_admin_provider,
            close_provider=False, skip_core=False,
        )
    signals_enabled = bool(
        dynamic_slo_runtime and getattr(resolved_admin_registry, "endpoints_enabled", False)
        and settings.external_ml_bundle and settings.external_lane_b_root
        and callable(getattr(resolved_admin_provider, "latency_history", None))
    )
    if explanation_provider is None:
        if settings.llm_base_url is not None:
            llm_runtime, explanation_provider = openai_responses_provider(
                base_url=settings.llm_base_url, model=settings.llm_model, api_key=settings.llm_api_key,
                actor_authorization=settings.llm_actor_authorization)
        elif settings.bedrock_region is not None:
            bedrock_runtime, explanation_provider = bedrock_runtime_provider(
                region=settings.bedrock_region, model_id=settings.bedrock_model_id)

    poll_signals = None

    @asynccontextmanager
    async def lifespan(app):
        signal_task = None
        registry_task = None
        pool = action_pool = None
        try:
            if repository is not None:
                app.state.incident_repository = repository
            elif settings.control_database_url:
                # Lazy connections allow liveness during a source outage. Each use
                # rechecks readiness, so a restored DB can recover without restart.
                try:
                    pool = await asyncpg.create_pool(settings.control_database_url,min_size=0,max_size=10,
                                                    command_timeout=5,timeout=5)
                    app.state.incident_repository = IncidentRepository(pool)
                except (ValueError,*STORE_ERRORS):
                    logger.error("control_store_configuration_invalid")
            if action_reader is None and settings.action_database_url:
                try:
                    action_pool = await asyncpg.create_pool(settings.action_database_url,min_size=0,max_size=4,
                                                          command_timeout=5,timeout=5)
                    health_artifacts = ArtifactStore(settings.health_artifact_store) if settings.health_artifact_store else None
                    app.state.action_reader = ActionReader(action_pool, health_artifacts=health_artifacts)
                except (ValueError,*STORE_ERRORS):
                    logger.error("action_reader_configuration_invalid")
            if dynamic_slo_runtime is not None:
                await dynamic_slo_runtime.start()
            if management:
                await management.start()
                if registry_metrics:
                    from sentinelops.admin.registry_metrics import publish
                    registry_task = asyncio.create_task(publish(management), name="admin-registry-metrics")
            if poll_signals:
                signal_task = asyncio.create_task(poll_signals(), name="external-latency-ml")
            yield
        finally:
            try:
                if registry_task:
                    registry_task.cancel()
                    await asyncio.gather(registry_task, return_exceptions=True)
                if signal_task:
                    signal_task.cancel()
                    await asyncio.gather(signal_task, return_exceptions=True)
                if management:
                    await management.stop()
                if dynamic_slo_runtime is not None:
                    await dynamic_slo_runtime.stop()
            finally:
                try:
                    if action_pool is not None:
                        await action_pool.close()
                finally:
                    try:
                        if pool is not None:
                            await pool.close()
                    finally:
                        if bedrock_runtime is not None:
                            await bedrock_runtime.close()
                        if llm_runtime is not None:
                            await llm_runtime.close()
                        if owned_admin_provider is not None:
                            await owned_admin_provider.aclose()

    app = FastAPI(title="SentinelOps API",version="0.2.1",lifespan=lifespan,
                  description="Incident persistence with revision headers. Real inference is unavailable until a model is activated; local demo mode is explicit.")
    app.state.incident_repository = repository
    app.state.action_reader = action_reader
    app.add_middleware(RequestSafetyMiddleware)
    admin_ui_dist = settings.admin_ui_dist if settings.admin_enabled else None
    ui_router, serve_ui_index = build_ui_router(admin_ui_dist)
    app.include_router(ui_router)

    @app.middleware('http')
    async def ui_auth_headers(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(('/v1/admin/', '/v1/operations/', '/ui/auth-config')):
            response.headers['X-Content-Type-Options'] = 'nosniff'
            response.headers['Cache-Control'] = 'no-store'
        if (request.url.path == '/ui' or request.url.path.startswith('/ui/')) and settings.oidc and settings.oidc.login_domain:
            from urllib.parse import urlsplit
            issuer = urlsplit(settings.oidc.issuer)
            origin = f'{issuer.scheme}://{issuer.netloc}'
            if request.url.path.startswith('/ui/assets/'):
                response.headers['Strict-Transport-Security'] = 'max-age=31536000'
            if request.url.path.startswith('/ui/sites/') and 'Content-Security-Policy' in response.headers:
                return response
            response.headers['Content-Security-Policy'] = UI_HEADERS['Content-Security-Policy'].replace(
                "connect-src 'self'", f"connect-src 'self' {settings.oidc.login_domain} {origin}")
        return response

    @app.api_route('/ui/callback', methods=['GET', 'HEAD'], include_in_schema=False)
    async def oauth_callback():
        # The browser consumes and immediately removes the authorization code;
        # the backend never exchanges, logs or persists browser tokens.
        return serve_ui_index()

    @app.get('/ui/auth-config', include_in_schema=False)
    async def ui_auth_config():
        oidc = settings.oidc
        if oidc and oidc.login_domain:
            scopes = ['openid', oidc.operator_scope, oidc.approval_scope]
            payload = {'mode': 'oidc', 'issuer': oidc.issuer, 'client_id': oidc.audience,
                    'domain': oidc.login_domain, 'jwks_url': oidc.jwks_url,
                    'scopes': scopes,
                    'read_scope': oidc.operator_scope, 'approval_scope': oidc.approval_scope,
                    'callback_path': '/ui/callback'}
            if settings.admin_enabled:
                scopes.append(oidc.admin_scope)
                payload['admin_scope'] = oidc.admin_scope
            if workspace is not None and workspace.kind == "education":
                scopes.remove(oidc.approval_scope)
                del payload["approval_scope"]
        elif settings.environment in LOCAL_ENVIRONMENTS and oidc is None:
            payload = {'mode': 'manual'}
            if settings.admin_enabled and settings.admin_token:
                payload['admin_scope'] = 'sentinelops/admin.write'
        else:
            return {'mode': 'unavailable'}
        if settings.admin_enabled and getattr(resolved_admin_registry, 'endpoints_enabled', False):
            payload['endpoints_enabled'] = True
        if dynamic_slo_runtime is not None:
            payload['external_incidents_enabled'] = True
        if signals_enabled:
            payload['latency_signals_enabled'] = True
        if workspace is not None:
            payload.update(await run_in_threadpool(workspace.public_config))
            if management:
                if dynamic_slo_runtime is not None:
                    payload['workspace_operations_enabled'] = True
                payload.update(management_enabled=True, spaces=await run_in_threadpool(management.catalog.list))
            if workspace.kind == "ecommerce":
                payload.update(
                    commerce_feed_configured=repository is not None or bool(settings.control_database_url),
                    commerce_observability_configured=any(
                        route.path == "/v1/observability/overview" for route in app.routes
                    ),
                    commerce_actions_configured=action_reader is not None or bool(settings.action_database_url),
                    commerce_proposals_configured=bool(settings.runbook_proposal_store),
                )
            else:
                payload['external_only'] = True
        # A standalone endpoint demo has no internal incident or observability feeds.
        # A configured but unhealthy store must still surface its errors.
        if ((workspace is None or workspace.kind != "ecommerce")
                and dynamic_slo_runtime is not None and payload.get('endpoints_enabled')
                and repository is None and not settings.control_database_url
                and not settings.runbook_proposal_store
                and not any(route.path.startswith('/v1/observability/') for route in app.routes)):
            payload['external_only'] = True
        return payload

    @app.exception_handler(ApiError)
    async def api_error(request,exc):
        headers = {"WWW-Authenticate":"Bearer"} if exc.status==401 else None
        return JSONResponse({"code":exc.code,"message":exc.message,"request_id":request.state.request_id},status_code=exc.status,headers=headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request,exc):
        return JSONResponse({"code":"invalid_request","message":"Request parameters/body are invalid","request_id":request.state.request_id},status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request,exc):
        return JSONResponse({"code":"http_error","message":"Resource or HTTP operation is unavailable",
                             "request_id":request.state.request_id},status_code=exc.status_code)

    async def authenticate(request: Request, *, required_scope=None) -> str:
        if verifier is not None:
            scheme,_,token = request.headers.get("authorization","").partition(" ")
            if scheme.lower()!="bearer":
                raise ApiError(401,"unauthorized","A valid bearer token is required")
            try:
                if required_scope is None:
                    role,subject = await verifier.identify(token.strip())
                else:
                    role,subject = await verifier.identify(token.strip(), required_scope=required_scope)
            except TokenRejected:
                raise ApiError(401,"unauthorized","A valid bearer token is required") from None
            except ScopeMissing:
                if settings.oidc and required_scope == settings.oidc.approval_scope:
                    code = 'approval_scope_required'
                elif settings.oidc and required_scope == settings.oidc.admin_scope:
                    code = 'admin_scope_required'
                else:
                    code = 'insufficient_scope'
                raise ApiError(403,code,"The token does not carry the required SentinelOps scope") from None
            except VerifierUnavailable:
                raise ApiError(503,"authentication_unavailable","The identity provider keys are unavailable") from None
            if management:
                management.restrict(subject, admin=required_scope == settings.oidc.admin_scope,
                                    approval=required_scope == settings.oidc.approval_scope,
                                    write=request.method not in ("GET", "HEAD"))
            return f"oidc-{role}:{subject}"
        if settings.environment not in LOCAL_ENVIRONMENTS:
            raise ApiError(503,"authentication_adapter_unavailable","Production identity adapter is not configured")
        if not (settings.api_token or settings.operator_token):
            raise ApiError(503,"authentication_unavailable","Incident API authentication is not configured")
        value = request.headers.get("authorization","")
        scheme,_,token = value.partition(" ")
        producer = bool(settings.api_token) and secrets.compare_digest(token.encode(),settings.api_token.encode())
        operator = bool(settings.operator_token) and secrets.compare_digest(token.encode(),settings.operator_token.encode())
        if scheme.lower()!="bearer" or not (producer or operator):
            raise ApiError(401,"unauthorized","A valid bearer token is required")
        return "local-trusted-producer" if producer else "local-read-only-operator"

    async def authorize(request: Request) -> str:
        return await authenticate(request)

    async def authorize_producer(request: Request) -> str:
        identity = await authorize(request)
        if identity != "local-trusted-producer" and not identity.startswith("oidc-producer:"):
            raise ApiError(403,"read_only_credential","Operator credentials cannot import or revise incidents")
        return identity

    async def authorize_operator(request: Request) -> str:
        identity = await authenticate(request, required_scope=settings.oidc.operator_scope if verifier else None)
        if identity == "local-read-only-operator":
            return "local-operator:" + stable_id(settings.operator_token)[:24]
        if not identity.startswith("oidc-operator:"):
            raise ApiError(403,"operator_required","An operator token is required to review runbook proposals")
        return identity

    async def authorize_approver(request: Request) -> str:
        if verifier is None:
            return await authorize_operator(request)
        return await authenticate(request, required_scope=settings.oidc.approval_scope)

    async def authorize_admin(request: Request) -> str:
        if verifier is not None:
            return await authenticate(request, required_scope=settings.oidc.admin_scope)
        if settings.environment not in LOCAL_ENVIRONMENTS:
            raise ApiError(503,"authentication_adapter_unavailable","Production identity adapter is not configured")
        if not settings.admin_token:
            raise ApiError(503,"authentication_unavailable","Admin API authentication is not configured")
        scheme,_,token = request.headers.get("authorization","").partition(" ")
        if scheme.lower()!="bearer":
            raise ApiError(401,"unauthorized","A valid bearer token is required")
        presented = token.encode()
        if secrets.compare_digest(presented,settings.admin_token.encode()):
            return "local-admin:" + stable_id(settings.admin_token)[:24]
        if ((settings.api_token and secrets.compare_digest(presented,settings.api_token.encode()))
                or (settings.operator_token and secrets.compare_digest(presented,settings.operator_token.encode()))):
            raise ApiError(403,"admin_scope_required","An admin credential is required")
        raise ApiError(401,"unauthorized","A valid bearer token is required")

    async def require_repository(request: Request):
        repo = request.app.state.incident_repository
        if repo is None:
            raise ApiError(503,"control_store_unavailable","Incident storage is not configured")
        try:
            await repo.check_ready()
        except (*STORE_ERRORS,RuntimeError):
            raise ApiError(503,"control_store_unavailable","Incident storage is unavailable or has invalid runtime privileges") from None
        return repo

    async def call(operation):
        try:
            return await operation
        except IncidentNotFound:
            raise ApiError(404,"incident_not_found","Incident/revision was not found") from None
        except IncidentConflict as exc:
            raise ApiError(409,"incident_conflict",str(exc)) from None
        except RepositoryIntegrityError:
            raise ApiError(503,"stored_record_invalid","Stored incident snapshot failed integrity checks") from None
        except ValueError as exc:
            raise ApiError(422,"invalid_payload",str(exc)[:500]) from None
        except STORE_ERRORS:
            raise ApiError(503,"control_store_unavailable","Incident storage is unavailable") from None

    async def require_actions(request: Request):
        reader = request.app.state.action_reader
        if reader is None:
            raise ApiError(503,"action_store_unavailable","Read-only action storage is not configured")
        try:
            await reader.check_ready()
        except (*STORE_ERRORS,RuntimeError):
            raise ApiError(503,"action_store_unavailable","Action storage is unavailable or lacks safe read-only privileges") from None
        return reader

    async def read_actions(operation,schema):
        try:
            result = await operation
            if result is not None:
                validate_payload(schema,result)
            return result
        except (*STORE_ERRORS,RuntimeError,ValueError):
            raise ApiError(503,"stored_action_unavailable","Stored action observation could not be verified") from None

    @app.get("/health")
    async def health():
        return {"status":"ok","service":"sentinelops-api","version":"0.2.1"}

    @app.get("/ready")
    async def ready(request: Request):
        storage = False
        try:
            await require_repository(request)
            storage = True
        except ApiError:
            pass
        dependencies = {"incident_store": storage,
            "authentication": verifier is not None or (bool(settings.api_token or settings.operator_token)
                                                       and settings.environment in LOCAL_ENVIRONMENTS),
            "model": registry.available}
        ready = all(dependencies.values())
        return JSONResponse({"status":"ready" if ready else "not_ready","dependencies":dependencies,
            "demo_mode":settings.demo_mode,
            "direct_inference":registry.available and not getattr(registry,"is_alibaba",False)},
            status_code=200 if ready else 503)

    @app.get("/ready/incidents")
    async def incidents_ready(identity=Depends(authorize),repo=Depends(require_repository)):
        return {"status":"ready","component":"incident-store"}

    @app.get("/ready/actions")
    async def actions_ready(identity=Depends(authorize),reader=Depends(require_actions)):
        return {"status":"ready","component":"action-observations","dispatch_enabled":False}

    @app.get("/v1/actions/{action_id}",responses={200:{"description":"Verified read-only action journal observation",
        "content":{"application/json":{"schema":load_schema('action-observation.schema.json')}}}})
    async def get_action(action_id: str,request: Request,response: Response,
                         identity=Depends(authorize),reader=Depends(require_actions)):
        if not re.fullmatch(r'[0-9a-f]{64}',action_id):
            raise ApiError(422,"invalid_action_id","Action ID must be a SHA-256 identity")
        result = await read_actions(reader.get(action_id),'action-observation.schema.json')
        if result is None:
            raise ApiError(404,"action_not_found","Action was not found")
        response.headers['ETag'] = '"'+str(result['action_revision'])+'"'
        response.headers['X-Action-Revision'] = str(result['action_revision'])
        if request.headers.get('if-none-match')==response.headers['ETag']:
            response.status_code=304
            return response
        return result

    @app.get("/v1/incidents/{incident_id}/actions",responses={200:{"description":"Action observations through the pinned incident revision",
        "content":{"application/json":{"schema":load_schema('action-list.schema.json')}}}})
    async def incident_actions(incident_id: str,response: Response,
                               revision: int | None = Query(None,ge=1,le=2**63-1),
                               limit: int = Query(10,ge=1,le=25),cursor: str | None = None,
                               identity=Depends(authorize),repo=Depends(require_repository),reader=Depends(require_actions)):
        snapshot = await call(repo.get(incident_id,revision))
        try:
            after = decode_action_cursor(cursor,incident_id,snapshot['revision'])
        except ValueError:
            raise ApiError(422,"invalid_action_cursor","Cursor does not match the pinned incident revision") from None
        result = await read_actions(reader.list(incident_id,snapshot['revision'],limit=limit,after=after),'action-list.schema.json')
        revision_headers(response,snapshot)
        return result

    @app.get("/v1/actions/{action_id}/quarantine",responses={200:{"description":"Read-only per-action manual quarantine receipt; never a recovery decision",
        "content":{"application/json":{"schema":load_schema('quarantine-status.schema.json')}}}})
    async def action_quarantine(action_id: str,request: Request,response: Response,
                                identity=Depends(authorize),reader=Depends(require_actions)):
        if not re.fullmatch(r'[0-9a-f]{64}',action_id):
            raise ApiError(422,"invalid_action_id","Action ID must be a SHA-256 identity")
        result=await read_actions(reader.quarantine(action_id),'quarantine-status.schema.json')
        if result is None: raise ApiError(404,"action_not_found","Action was not found")
        response.headers['ETag']='"'+stable_id(result)+'"'
        if request.headers.get('if-none-match')==response.headers['ETag']:
            response.status_code=304
            return response
        return result

    @app.post("/v1/detect")
    async def detect(feature_window: dict,response: Response,request: Request):
        try:
            validate_payload("feature-window.schema.json",feature_window)
        except ValueError as exc:
            raise ApiError(422,"invalid_payload",str(exc)[:500]) from exc
        if not settings.demo_mode:
            _reject_direct_inference(registry)
            try:
                result = registry.infer(feature_window, source_profile=request.headers.get("x-sentinelops-source-profile"))
            except ModelUnavailable:
                raise ApiError(503,"model_unavailable","No validated model bundle is activated") from None
            except (IncompatibleFeatures, ValueError):
                raise ApiError(422,"incompatible_feature_set","Feature schema, source or availability is incompatible") from None
            response.headers["X-SentinelOps-Model-Version"] = result["model_version"]
            return result["detection"]
        response.headers["X-SentinelOps-Mode"] = "demo"
        result = {"schema_version":"1.0","service":feature_window["service"],"observed_at":feature_window["window_end"],
            "anomaly_score":.5,"is_anomalous":False,"model_name":"isolation-forest","model_version":"skeleton-v0"}
        validate_payload("detection-result.schema.json",result)
        return result

    @app.post("/v1/risk")
    async def risk(feature_window: dict,response: Response,request: Request):
        try:
            validate_payload("feature-window.schema.json", feature_window)
        except ValueError as exc:
            raise ApiError(422,"invalid_payload",str(exc)[:500]) from exc
        _reject_direct_inference(registry)
        try:
            result = registry.infer(feature_window, source_profile=request.headers.get("x-sentinelops-source-profile"))
        except ModelUnavailable:
            raise ApiError(503,"model_unavailable","No validated model bundle is activated") from None
        except (IncompatibleFeatures, ValueError):
            raise ApiError(422,"incompatible_feature_set","Feature schema, source or availability is incompatible") from None
        if result["risk"] is None:
            raise ApiError(503,"risk_model_unavailable","No validated degradation-risk model is activated")
        response.headers["X-SentinelOps-Model-Version"] = result["model_version"]
        return result["risk"]

    @app.post("/v1/incidents/demo")
    async def demo(response: Response):
        if not settings.demo_mode:
            raise ApiError(404,"demo_disabled","Demo fixtures are disabled")
        response.headers["X-SentinelOps-Mode"] = "demo"
        return demo_incident()

    @app.post("/v1/incidents",status_code=201)
    async def create_incident(payload: dict,request: Request,response: Response,
                              identity=Depends(authorize_producer),repo=Depends(require_repository)):
        validate_ier(payload)
        revision = expected_revision(request,create=True)
        digest = stable_id(payload)
        source_refs = sorted({item["source_ref"] for item in payload["evidence"] if item.get("source_ref")}) or ["submitted-ier://"+digest]
        # This is an imported/manual assertion, not computed SLO/model evidence.
        # Its emission time must be retry-stable, so use supplied detected_at.
        context = {"availability":"UNKNOWN","recovery_source":None,"source_refs":source_refs,
            "config_refs":["config://trusted-ier-import/v1"],"trigger_sources":[{"source":"manual","signal_id":digest,
                "emitted_at":payload["detected_at"],"source_ref":"submitted-ier://"+digest}]}
        stored = await call(repo.write(IncidentWrite(payload,"OPEN",revision,idempotency_key(request),identity,"trusted IER import",context)))
        revision_headers(response,stored)
        response.headers["Location"] = "/v1/incidents/"+payload["incident_id"]
        return stored["payload"]

    @app.post("/v1/incidents/{incident_id}/revisions")
    async def update_incident(incident_id: str,body: dict,request: Request,response: Response,
                              identity=Depends(authorize_producer),repo=Depends(require_repository)):
        try:
            validate_payload("incident-write.schema.json",body)
        except ValueError as exc:
            raise ApiError(422,"invalid_payload",str(exc)[:500]) from exc
        validate_ier(body["payload"])
        if body["payload"]["incident_id"]!=incident_id:
            raise ApiError(422,"incident_id_mismatch","Path and payload incident IDs differ")
        # Future explanation/action/verification writers must supply validated
        # results through their own adapters; an import token cannot forge them.
        if body["lifecycle_stage"] not in ("OPEN","RCA_READY","ESCALATED"):
            raise ApiError(503,"lifecycle_writer_unavailable","Explanation/action/recovery writers are not integrated")
        stored = await call(repo.write(IncidentWrite(body["payload"],body["lifecycle_stage"],expected_revision(request),
                            idempotency_key(request),identity,body["reason"],body["context"])))
        revision_headers(response,stored)
        return stored["payload"]

    @app.get("/v1/incidents")
    async def list_incidents(limit: int = Query(50,ge=1,le=100),cursor: str | None = None,
                             state: str | None = None,service: str | None = Query(None,max_length=256),
                             identity=Depends(authorize),repo=Depends(require_repository)):
        if state is not None and state not in STATES:
            raise ApiError(422,"invalid_state","Unknown incident state filter")
        filters = {"state":state,"service":service}
        rows = await call(repo.list_current(limit=limit,after=decode_cursor(cursor,filters),state=state,service=service))
        items = [{"incident_id":row["incident_id"],"revision":row["revision"],
                  **{key:row["payload"][key] for key in (
                      "state","severity","detected_at","affected_services")},
                  "root_cause_ranking":row["payload"].get("root_cause_ranking",[])}
                 for row in rows[:limit]]
        result = {"schema_version":"1.0","items":items,
                  "next_cursor":encode_cursor(rows[limit-1],filters) if len(rows)>limit else None}
        validate_payload("incident-list.schema.json",result)
        return result

    @app.get("/v1/incidents/{incident_id}")
    async def get_incident(incident_id: str,request: Request,response: Response,
                           revision: int | None = Query(None,ge=1,le=2**63-1),identity=Depends(authorize),repo=Depends(require_repository)):
        stored = await call(repo.get(incident_id,revision))
        revision_headers(response,stored)
        if request.headers.get("if-none-match")==response.headers["ETag"]:
            response.status_code = 304
            return response
        return stored["payload"]

    @app.get("/v1/incidents/{incident_id}/explanation",responses={200:{
        "description":"Read-only explanation of a pinned incident revision; no lifecycle or action mutation",
        "content":{"application/json":{"schema":load_schema('explanation-response.schema.json')}}}})
    async def explanation(incident_id: str,response: Response,
                          revision: int | None = Query(None,ge=1,le=2**63-1),
                          identity=Depends(authorize),repo=Depends(require_repository)):
        stored = await call(repo.get(incident_id,revision))
        # Pin subsequent reads to the selected immutable revision, even if a new
        # current revision commits while this request is being processed.
        events = await call(repo.history(incident_id,after_revision=0,limit=50,max_revision=stored["revision"]))
        next_after = events[-1]["revision"] if events and events[-1]["revision"]<stored["revision"] else None
        envelope = {**stored,"timeline":{"events":events,"next_after_revision":next_after}}
        try:
            validate_payload("incident-envelope.schema.json",envelope)
            rendered = await explain_incident(envelope,provider=explanation_provider)
            if not isinstance(rendered,dict) or set(rendered)!={"payload","provider","fallback"}:
                raise ValueError("unsupported explanation backend result")
            result = {"schema_version":"1.0","incident_id":stored["incident_id"],"revision":stored["revision"],
                      "generated_at":datetime.now(timezone.utc).isoformat().replace("+00:00","Z"),**rendered}
            validate_payload("explanation-response.schema.json",result)
            known = {item["id"] for item in stored["payload"]["evidence"]}
            if any(not set(claim["evidence_refs"]) <= known for claim in result["payload"]["claims"]):
                raise ValueError("explanation refers outside the selected revision")
        except (ValueError,TypeError,KeyError):
            raise ApiError(503,"explanation_unavailable","Explanation could not be verified for this revision") from None
        # generated_at/provider selection can vary. Do not use the IER ETag to
        # promise a cached representation or return 304 for this read-only view.
        response.headers["X-Incident-Revision"] = str(stored["revision"])
        return result

    @app.get("/v1/incidents/{incident_id}/context")
    async def context(incident_id: str,response: Response,revision: int | None = Query(None,ge=1,le=2**63-1),
                      after_revision: int = Query(0,ge=0,le=2**63-1),limit: int = Query(50,ge=1,le=100),
                      identity=Depends(authorize),repo=Depends(require_repository)):
        stored = await call(repo.get(incident_id,revision))
        events = await call(repo.history(incident_id,after_revision=after_revision,limit=limit,max_revision=stored["revision"]))
        revision_headers(response,stored)
        next_after = events[-1]["revision"] if events and events[-1]["revision"]<stored["revision"] else None
        result = {**stored,"timeline":{"events":events,"next_after_revision":next_after}}
        if settings.incident_artifact_store:
            assessment = await run_in_threadpool(rca_assessment, ArtifactStore(settings.incident_artifact_store), stored)
            if assessment is not None:
                result["rca_assessment"] = assessment
                if not assessment["abstained"] and assessment["coverage"]:
                    result["rca_coverage"] = assessment["coverage"]
        validate_payload("incident-envelope.schema.json",result)
        return result

    install_proposal_routes(app, settings, authorize_operator=authorize_operator,
                           authorize_decider=authorize_approver, require_repository=require_repository, call=call)
    app.state.admin_registry = resolved_admin_registry
    app.state.admin_provider = resolved_admin_provider
    app.state.dynamic_slo_runtime = dynamic_slo_runtime
    if workspace is not None:
        workspace.install(app, authorize_admin, authorize_operator)
        if management:
            management.install(app, authorize_admin, authorize_operator, dynamic_slo_runtime)
    if workspace is None or workspace.kind != "ecommerce" or resolved_admin_registry is not None:
        install_admin_routes(app, settings, authorize_admin=authorize_admin,
                             registry=resolved_admin_registry, provider=resolved_admin_provider)
    if dynamic_slo_runtime is not None:
        from sentinelops.admin.runtime import install_operations_routes

        install_operations_routes(app, runtime=dynamic_slo_runtime, authorize_operator=authorize_operator)
        from sentinelops.admin.investigation import install_investigation_route

        if getattr(resolved_admin_registry, "endpoints_enabled", False):
            install_investigation_route(app, dynamic_slo_runtime, authorize_operator, settings.admin_jaeger_url,
                                        source_policy=management.sources if management else None)
    if signals_enabled:
        from sentinelops.admin.latency_routes import SharedLatencyModels, install_latency_routes

        shared_latency_models = SharedLatencyModels(settings)
        if management is not None:
            management.latency_models = shared_latency_models
        poll_signals = install_latency_routes(
            app, settings, resolved_admin_registry, resolved_admin_provider, authorize_operator,
            model_store=shared_latency_models,
        )
    return app
