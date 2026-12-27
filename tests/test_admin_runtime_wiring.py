from datetime import datetime, timedelta, timezone
import json
import time

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import jwt

from sentinelops.api import create_app
from sentinelops.api_settings import Settings
from sentinelops.oidc import OidcConfig, OidcVerifier
from sentinelops.telemetry.core import timestamp

PRODUCER = "fixture-producer-" + "p" * 40
OPERATOR = "fixture-operator-" + "o" * 40
ADMIN = "fixture-admin-" + "a" * 40
ISSUER, AUDIENCE = "https://idp.example/pool", "sentinelops-api"
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWKS = {"keys": [{**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(RSA_KEY.public_key())), "kid": "rsa-1", "alg": "RS256", "use": "sig"}]}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def oidc_token(scope: str, *, sub: str = "user") -> str:
    now = int(time.time())
    return jwt.encode(
        {"iss": ISSUER, "aud": AUDIENCE, "sub": sub, "iat": now, "exp": now + 300, "scope": scope},
        RSA_KEY,
        algorithm="RS256",
        headers={"kid": "rsa-1"},
    )


def make_verifier():
    async def fetch(url):
        return JWKS
    return OidcVerifier(OidcConfig(ISSUER, AUDIENCE, ISSUER + "/.well-known/jwks.json"), fetch=fetch)


class StubBucketProvider:
    def __init__(self, buckets=None):
        self.bucket_items = buckets if buckets is not None else []
        self.closed = False

    async def discover(self):
        return []

    async def verify(self, name, method, route):
        return {"status": "ready", "last_seen": None, "requests": 0}

    async def buckets(self, name, method, route):
        return list(self.bucket_items)

    async def aclose(self):
        self.closed = True


def _recent_breach_buckets(now: datetime) -> list[dict]:
    base = now.replace(second=0, microsecond=0)
    return [
        {"end_at": timestamp(base - timedelta(minutes=1)), "requests": 50, "errors": 10, "p95_ms": 900.0},
        {"end_at": timestamp(base), "requests": 50, "errors": 10, "p95_ms": 900.0},
    ]


def test_dynamic_slo_runtime_stays_off_when_flag_disabled_or_unconfigured(tmp_path):
    db = str(tmp_path / "admin.db")
    provider = StubBucketProvider()

    # Flag off: runtime not created, route returns 404, no .slo.db created.
    off = create_app(
        Settings(admin_enabled=False, operator_token=OPERATOR, admin_token=ADMIN, admin_database_path=db),
        admin_provider=provider,
    )
    assert off.state.dynamic_slo_runtime is None
    with TestClient(off) as api:
        assert api.get("/v1/operations/external-incidents", headers=bearer(OPERATOR)).status_code == 404
        assert api.get("/ui/auth-config").json() == {"mode": "manual"}
    assert not (tmp_path / "admin.slo.db").exists()

    # Flag on but missing DB path: runtime not created, route stays 404, auth-config omits external_incidents_enabled.
    no_db = create_app(
        Settings(admin_enabled=True, operator_token=OPERATOR, admin_token=ADMIN),
        admin_provider=provider,
    )
    assert no_db.state.dynamic_slo_runtime is None
    with TestClient(no_db) as api:
        assert api.get("/v1/operations/external-incidents", headers=bearer(OPERATOR)).status_code == 404
        assert api.get("/ui/auth-config").json() == {"mode": "manual", "admin_scope": "sentinelops/admin.write"}

    # Flag on but missing provider: runtime not created, route stays 404, auth-config omits external_incidents_enabled.
    no_provider = create_app(
        Settings(admin_enabled=True, operator_token=OPERATOR, admin_token=ADMIN, admin_database_path=db),
    )
    assert no_provider.state.dynamic_slo_runtime is None
    with TestClient(no_provider) as api:
        assert api.get("/v1/operations/external-incidents", headers=bearer(OPERATOR)).status_code == 404
        assert api.get("/ui/auth-config").json() == {"mode": "manual", "admin_scope": "sentinelops/admin.write"}


def test_ui_auth_config_decouples_external_incidents_from_admin_scope(tmp_path):
    db = str(tmp_path / "admin.db")
    provider = StubBucketProvider()

    # Manual operator + runtime WITHOUT admin_token: exposes external_incidents_enabled, hides admin_scope.
    ops_only = create_app(
        Settings(admin_enabled=True, operator_token=OPERATOR, admin_database_path=db),
        admin_provider=provider,
    )
    assert ops_only.state.dynamic_slo_runtime is not None
    with TestClient(ops_only) as api:
        assert api.get("/ui/auth-config").json() == {"mode": "manual", "external_incidents_enabled": True}
        assert api.get("/v1/operations/external-incidents", headers=bearer(OPERATOR)).status_code == 200
        assert api.get("/v1/admin/services", headers=bearer(OPERATOR)).status_code == 503

    # Manual admin + runtime + operator: exposes both flags independently.
    both = create_app(
        Settings(admin_enabled=True, operator_token=OPERATOR, admin_token=ADMIN, admin_database_path=db),
        admin_provider=provider,
    )
    with TestClient(both) as api:
        assert api.get("/ui/auth-config").json() == {
            "mode": "manual",
            "admin_scope": "sentinelops/admin.write",
            "external_incidents_enabled": True,
        }

    # OIDC with login_domain: external_incidents_enabled tracks runtime mount, admin_scope tracks admin_enabled.
    oidc_cfg = OidcConfig(
        ISSUER,
        AUDIENCE,
        ISSUER + "/.well-known/jwks.json",
        audience_claim="client_id",
        login_domain="https://login.example",
    )
    async def fetch(url):
        return JWKS
    verifier = OidcVerifier(oidc_cfg, fetch=fetch)

    oidc_no_runtime = create_app(
        Settings(environment="aws", admin_enabled=True, oidc=oidc_cfg),
        identity_verifier=verifier,
    )
    with TestClient(oidc_no_runtime) as api:
        cfg = api.get("/ui/auth-config").json()
        assert cfg["admin_scope"] == oidc_cfg.admin_scope
        assert "external_incidents_enabled" not in cfg

    oidc_with_runtime = create_app(
        Settings(environment="aws", admin_enabled=True, oidc=oidc_cfg, admin_database_path=db),
        identity_verifier=verifier,
        admin_provider=provider,
    )
    with TestClient(oidc_with_runtime) as api:
        cfg = api.get("/ui/auth-config").json()
        assert cfg["admin_scope"] == oidc_cfg.admin_scope
        assert cfg["external_incidents_enabled"] is True

    oidc_flag_off = create_app(
        Settings(environment="aws", admin_enabled=False, oidc=oidc_cfg, admin_database_path=db),
        identity_verifier=verifier,
        admin_provider=provider,
    )
    with TestClient(oidc_flag_off) as api:
        cfg = api.get("/ui/auth-config").json()
        assert "admin_scope" not in cfg
        assert "external_incidents_enabled" not in cfg


def test_dynamic_slo_runtime_wires_api_auth_live_config_update_and_separate_db(tmp_path):
    db = tmp_path / "admin.db"
    expected_slo_db = tmp_path / "admin.slo.db"
    provider = StubBucketProvider()
    settings = Settings(
        admin_enabled=True,
        api_token=PRODUCER,
        operator_token=OPERATOR,
        admin_token=ADMIN,
        admin_database_path=str(db),
    )
    app = create_app(settings, admin_provider=provider)
    runtime = app.state.dynamic_slo_runtime
    assert runtime is not None
    assert runtime.db_path == expected_slo_db
    assert runtime.db_path != db
    assert runtime._close_provider is False

    with TestClient(app) as api:
        assert runtime.running is True
        # Operator-only authorization.
        assert api.get("/v1/operations/external-incidents").status_code == 401
        assert api.get("/v1/operations/external-incidents", headers=bearer(ADMIN)).status_code == 401
        assert api.get("/v1/operations/external-incidents", headers=bearer(PRODUCER)).status_code == 403
        assert api.get("/v1/operations/external-incidents", headers=bearer(OPERATOR)).status_code == 200

        # Create service via admin API.
        created = api.put(
            "/v1/admin/services/orders-api",
            headers=bearer(ADMIN),
            json={
                "name": "orders-api",
                "method": "GET",
                "route": "/v1/orders",
                "p95_ms": 500,
                "error_rate_pct": 5,
                "enabled": True,
                "revision": 0,
            },
        )
        assert created.status_code == 200 and created.json()["revision"] == 1

        # Supply buckets strictly after revision effective_at and evaluate on the live lifespan loop without restart.
        future_now = datetime.now(timezone.utc) + timedelta(minutes=5)
        provider.bucket_items = _recent_breach_buckets(future_now)
        runtime._clock = lambda: future_now
        summary = api.portal.call(runtime.run_once)
        assert summary["errors"] == {} and summary["registry_error"] is None

        listing = api.get("/v1/operations/external-incidents", headers=bearer(OPERATOR))
        assert listing.status_code == 200
        items = listing.json()["items"]
        assert len(items) == 1 and items[0]["status"] == "open"
        incident_id = items[0]["incident_id"]

        detail = api.get(f"/v1/operations/external-incidents/{incident_id}", headers=bearer(OPERATOR))
        assert detail.status_code == 200 and detail.json()["incident_id"] == incident_id

        # Disable service via admin API without restarting and verify runtime reacts immediately.
        updated = api.put(
            "/v1/admin/services/orders-api",
            headers=bearer(ADMIN),
            json={
                "name": "orders-api",
                "method": "GET",
                "route": "/v1/orders",
                "p95_ms": 500,
                "error_rate_pct": 5,
                "enabled": False,
                "revision": 1,
            },
        )
        assert updated.status_code == 200 and updated.json()["revision"] == 2
        summary2 = api.portal.call(runtime.run_once)
        assert summary2["services"]["orders-api"]["status"] == "disabled"
        assert expected_slo_db.exists() and db.exists()

    # Injected provider is never closed when close_provider=False.
    assert runtime.running is False
    assert provider.closed is False


def test_dynamic_slo_runtime_oidc_operator_isolation(tmp_path):
    v = make_verifier()
    cfg = v.config
    settings = Settings(
        environment="aws",
        admin_enabled=True,
        oidc=cfg,
        admin_database_path=str(tmp_path / "admin.db"),
    )
    app = create_app(settings, identity_verifier=v, admin_provider=StubBucketProvider())
    with TestClient(app) as api:
        assert api.get("/v1/operations/external-incidents", headers=bearer(oidc_token(cfg.admin_scope))).status_code == 403
        assert api.get("/v1/operations/external-incidents", headers=bearer(oidc_token(cfg.producer_scope))).status_code == 403
        assert api.get("/v1/operations/external-incidents", headers=bearer(oidc_token(cfg.operator_scope))).status_code == 200


def test_lifespan_stops_runtime_before_closing_owned_provider(tmp_path):
    events = []
    settings = Settings(
        admin_enabled=True,
        operator_token=OPERATOR,
        admin_token=ADMIN,
        admin_database_path=str(tmp_path / "admin.db"),
        admin_prometheus_url="http://127.0.0.1:9090",
    )
    app = create_app(settings)
    runtime = app.state.dynamic_slo_runtime
    provider = app.state.admin_provider
    assert runtime is not None and provider is not None
    assert runtime._close_provider is False

    orig_stop = runtime.stop
    orig_aclose = provider.aclose

    async def tracked_stop():
        events.append("runtime.stop")
        await orig_stop()

    async def tracked_aclose():
        events.append("provider.aclose")
        await orig_aclose()

    runtime.stop = tracked_stop
    provider.aclose = tracked_aclose

    with TestClient(app):
        assert runtime.running is True

    assert events == ["runtime.stop", "provider.aclose"]
    assert provider._client.is_closed is True
