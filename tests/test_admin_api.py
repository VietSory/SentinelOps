import asyncio
import json
import time

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import httpx
import jwt
import pytest

from sentinelops.api import create_app
from sentinelops.api_settings import Settings, oidc_from_env
from sentinelops.oidc import OidcConfig, OidcVerifier

ISSUER, AUDIENCE = "https://idp.example/pool", "sentinelops-api"
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWKS = {"keys": [{**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(RSA_KEY.public_key())), "kid": "rsa-1", "alg": "RS256", "use": "sig"}]}

PRODUCER = "fixture-producer-" + "p" * 40
OPERATOR = "fixture-operator-" + "o" * 40
ADMIN = "fixture-admin-" + "a" * 40


def bearer(token):
    return {"Authorization": "Bearer " + token}


def oidc_token(scope, *, sub="admin-user"):
    now = int(time.time())
    return jwt.encode(
        {"iss": ISSUER, "aud": AUDIENCE, "sub": sub, "iat": now, "exp": now + 300, "scope": scope},
        RSA_KEY,
        algorithm="RS256",
        headers={"kid": "rsa-1"},
    )


def make_verifier(document=JWKS, **config):
    async def fetch(url):
        if isinstance(document, Exception):
            raise document
        return document
    return OidcVerifier(OidcConfig(ISSUER, AUDIENCE, ISSUER + "/.well-known/jwks.json", **config), fetch=fetch)


def service_body(**overrides):
    data = {
        "name": "orders-service",
        "method": "POST",
        "route": "/v1/orders",
        "p95_ms": 450,
        "error_rate_pct": 2.5,
        "enabled": True,
        "revision": 0,
    }
    data.update(overrides)
    return data


class StubProvider:
    def __init__(self, *, discover_result=None, verify_result=None, error=None):
        self.discover_result = discover_result
        self.verify_result = verify_result
        self.error = error
        self.calls = []

    async def discover(self):
        self.calls.append(("discover",))
        if self.error:
            raise self.error
        return self.discover_result

    async def verify(self, name, method, route):
        self.calls.append(("verify", name, method, route))
        if self.error:
            raise self.error
        return self.verify_result


def test_admin_feature_flag_defaults_off_and_returns_404(tmp_path):
    provider = StubProvider(discover_result=[], verify_result={"status": "ready", "last_seen": None, "requests": 0})
    settings = Settings(admin_token=ADMIN, admin_database_path=str(tmp_path / "admin.db"))
    assert settings.admin_enabled is False
    with TestClient(create_app(settings, admin_provider=provider)) as api:
        for method, path, body in (
            ("GET", "/v1/admin/services", None),
            ("PUT", "/v1/admin/services/orders-service", service_body()),
            ("GET", "/v1/admin/services/orders-service/history", None),
            ("GET", "/v1/admin/discovery", None),
            ("POST", "/v1/admin/verify", {"name": "orders-service", "method": "POST", "route": "/v1/orders"}),
        ):
            res = api.request(method, path, headers=bearer(ADMIN), json=body)
            assert res.status_code == 404 and res.json()["code"] == "admin_disabled"
    assert provider.calls == []
    assert not (tmp_path / "admin.db").exists()


def test_admin_settings_and_env_validation(monkeypatch, tmp_path):
    for bad in ("short", "", True):
        with pytest.raises(ValueError):
            Settings(admin_token=bad)
    with pytest.raises(ValueError, match="distinct"):
        Settings(operator_token=ADMIN, admin_token=ADMIN)
    with pytest.raises(ValueError, match="distinct"):
        Settings(api_token=ADMIN, admin_token=ADMIN)
    with pytest.raises(ValueError, match="static bearer tokens"):
        Settings(environment="aws", admin_token=ADMIN)
    with pytest.raises(ValueError, match="either OIDC or static"):
        Settings(environment="local", oidc=make_verifier().config, admin_token=ADMIN)
    with pytest.raises(ValueError, match="local SQLite"):
        Settings(admin_database_path=":memory:")
    with pytest.raises(ValueError, match="local SQLite"):
        Settings(admin_database_path="postgresql://u:p@host/db")

    monkeypatch.setenv("SENTINELOPS_ENABLE_ADMIN", "true")
    monkeypatch.setenv("SENTINELOPS_ADMIN_TOKEN", ADMIN)
    monkeypatch.setenv("SENTINELOPS_ADMIN_DATABASE_PATH", str(tmp_path / "env.db"))
    settings = Settings.from_env()
    assert settings.admin_enabled is True
    assert settings.admin_token == ADMIN
    assert ADMIN not in repr(settings)
    assert settings.admin_database_path == str(tmp_path / "env.db")

    monkeypatch.setenv("SENTINELOPS_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("SENTINELOPS_OIDC_AUDIENCE", AUDIENCE)
    monkeypatch.setenv("SENTINELOPS_OIDC_JWKS_URL", ISSUER + "/jwks")
    monkeypatch.setenv("SENTINELOPS_OIDC_ADMIN_SCOPE", "sentinelops/custom.admin")
    assert oidc_from_env().admin_scope == "sentinelops/custom.admin"
    with pytest.raises(ValueError, match="distinct"):
        OidcConfig(ISSUER, AUDIENCE, ISSUER + "/jwks", admin_scope="sentinelops/incidents.read")


def test_admin_auth_fails_closed_for_local_and_demo_modes(tmp_path):
    provider = StubProvider(discover_result=[])
    db = str(tmp_path / "admin.db")

    # Missing admin_token fails closed even when producer/operator tokens and demo_mode are enabled.
    unconfigured = Settings(
        admin_enabled=True, demo_mode=True, api_token=PRODUCER, operator_token=OPERATOR, admin_database_path=db
    )
    with TestClient(create_app(unconfigured, admin_provider=provider)) as api:
        for token in (PRODUCER, OPERATOR, ADMIN):
            res = api.get("/v1/admin/services", headers=bearer(token))
            assert res.status_code == 503 and res.json()["code"] == "authentication_unavailable"
        assert api.get("/v1/admin/services").status_code == 503
    assert provider.calls == []

    # Production without OIDC fails closed.
    with TestClient(create_app(Settings(environment="aws", admin_enabled=True, admin_database_path=db))) as api:
        res = api.get("/v1/admin/services", headers=bearer(ADMIN))
        assert res.status_code == 503 and res.json()["code"] == "authentication_adapter_unavailable"

    # Explicit admin_token works safely in demo mode, keeps producer/operator out, and cannot read incidents.
    class ReadyRepo:
        async def check_ready(self):
            pass

    configured = Settings(
        admin_enabled=True, demo_mode=True, api_token=PRODUCER, operator_token=OPERATOR,
        admin_token=ADMIN, admin_database_path=db,
    )
    with TestClient(create_app(configured, repository=ReadyRepo(), admin_provider=provider)) as api:
        assert api.get("/v1/admin/services").status_code == 401
        assert api.get("/v1/admin/services", headers={"Authorization": "Basic " + ADMIN}).status_code == 401
        assert api.get("/v1/admin/services", headers=bearer("wrong")).status_code == 401
        for non_admin in (PRODUCER, OPERATOR):
            res = api.get("/v1/admin/services", headers={**bearer(non_admin), "X-Role": "admin"})
            assert res.status_code == 403 and res.json()["code"] == "admin_scope_required"
            assert api.get("/v1/admin/discovery", headers=bearer(non_admin)).status_code == 403
        assert api.get("/v1/admin/services", headers=bearer(ADMIN)).status_code == 200
        assert api.get("/ready/incidents", headers=bearer(ADMIN)).status_code == 401
        assert api.get("/ready").json()["dependencies"]["authentication"] is True
    assert provider.calls == []

    # Admin token alone never marks incident API auth ready.
    admin_only = Settings(admin_enabled=True, admin_token=ADMIN, admin_database_path=db)
    with TestClient(create_app(admin_only)) as api:
        assert api.get("/ready").json()["dependencies"]["authentication"] is False


def test_admin_oidc_requires_exact_admin_scope_and_isolates_roles(tmp_path):
    v = make_verifier()
    cfg = v.config
    provider = StubProvider(discover_result=[])
    settings = Settings(environment="aws", admin_enabled=True, oidc=cfg, admin_database_path=str(tmp_path / "oidc.db"))

    class ReadyRepo:
        async def check_ready(self):
            pass

    with TestClient(create_app(settings, repository=ReadyRepo(), identity_verifier=v, admin_provider=provider)) as api:
        for scope in (
            "openid",
            cfg.operator_scope,
            cfg.producer_scope,
            cfg.approval_scope,
            f"{cfg.operator_scope} {cfg.approval_scope}",
        ):
            res = api.get("/v1/admin/services", headers=bearer(oidc_token(scope)))
            assert res.status_code == 403 and res.json()["code"] == "admin_scope_required"

        # Admin-only token cannot access incident routes.
        assert api.get("/ready/incidents", headers=bearer(oidc_token(cfg.admin_scope))).json()["code"] == "insufficient_scope"

        # Admin-only token can access admin endpoints and actor is recorded from token sub.
        res = api.put("/v1/admin/services/orders-service", headers=bearer(oidc_token(cfg.admin_scope, sub="alice")), json=service_body())
        assert res.status_code == 200 and res.json()["revision"] == 1
        hist = api.get("/v1/admin/services/orders-service/history", headers=bearer(oidc_token(cfg.admin_scope)))
        assert hist.status_code == 200 and hist.json()["items"][0]["actor"] == "oidc-admin:alice"

    # JWKS outage fails closed with 503.
    down = make_verifier(document=ConnectionError("idp down"))
    with TestClient(create_app(settings, identity_verifier=down)) as api:
        res = api.get("/v1/admin/services", headers=bearer(oidc_token(cfg.admin_scope)))
        assert res.status_code == 503 and res.json()["code"] == "authentication_unavailable"


def test_admin_services_crud_conflict_restart_restore_and_validation(tmp_path):
    db = str(tmp_path / "svc.db")
    settings = Settings(admin_enabled=True, admin_token=ADMIN, admin_database_path=db)

    with TestClient(create_app(settings)) as api:
        assert api.get("/v1/admin/services", headers=bearer(ADMIN)).json() == {"items": []}

        res1 = api.put("/v1/admin/services/orders-service", headers=bearer(ADMIN), json=service_body(revision=0))
        assert res1.status_code == 200 and res1.headers["etag"] == '"1"'
        svc1 = res1.json()
        assert svc1["revision"] == 1

        # Mismatched path/body name and invalid fields return 422.
        assert api.put("/v1/admin/services/other-service", headers=bearer(ADMIN), json=service_body(revision=0)).status_code == 422
        assert api.put("/v1/admin/services/orders-service", headers=bearer(ADMIN), json=service_body(error_rate_pct=101, revision=1)).status_code == 422
        assert api.put("/v1/admin/services/orders-service", headers=bearer(ADMIN), json=service_body(revision=1, actor="forged")).status_code == 422
        assert api.put("/v1/admin/services/BadName", headers=bearer(ADMIN), json=service_body(name="BadName")).status_code == 422

        res2 = api.put(
            "/v1/admin/services/orders-service",
            headers=bearer(ADMIN),
            json=service_body(p95_ms=900, error_rate_pct=10, enabled=False, revision=1),
        )
        assert res2.status_code == 200 and res2.json()["revision"] == 2

        # Stale write returns 409.
        stale = api.put("/v1/admin/services/orders-service", headers=bearer(ADMIN), json=service_body(p95_ms=300, revision=1))
        assert stale.status_code == 409 and stale.json()["code"] == "service_revision_conflict"

    # Restart with a new FastAPI app instance against the same SQLite file.
    with TestClient(create_app(settings)) as api:
        listing = api.get("/v1/admin/services", headers=bearer(ADMIN))
        assert listing.status_code == 200 and len(listing.json()["items"]) == 1
        assert listing.json()["items"][0]["revision"] == 2

        history = api.get("/v1/admin/services/orders-service/history", headers=bearer(ADMIN)).json()["items"]
        assert [h["config"]["revision"] for h in history] == [2, 1]
        assert history[0]["at"].endswith("Z")

        # Restore old values via PUT with current revision.
        restore_body = {**history[1]["config"], "revision": 2}
        restored = api.put("/v1/admin/services/orders-service", headers=bearer(ADMIN), json=restore_body)
        assert restored.status_code == 200 and restored.json() == {**history[1]["config"], "revision": 3}

        assert api.get("/v1/admin/services/missing-service/history", headers=bearer(ADMIN)).status_code == 404


def test_admin_concurrent_http_puts_conflict(tmp_path):
    settings = Settings(admin_enabled=True, admin_token=ADMIN, admin_database_path=str(tmp_path / "race.db"))
    app = create_app(settings)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api") as client:
            responses = await asyncio.gather(*[
                client.put("/v1/admin/services/orders-service", headers=bearer(ADMIN), json=service_body(p95_ms=200 + i, revision=0))
                for i in range(5)
            ])
            codes = sorted(r.status_code for r in responses)
            assert codes == [200, 409, 409, 409, 409]

    asyncio.run(run())


def test_admin_store_unconfigured_returns_503_without_blocking_discovery():
    provider = StubProvider(discover_result=[{
        "name": "orders-service", "method": "POST", "route": "/v1/orders", "last_seen": "2026-12-26T10:00:00+00:00",
    }])
    settings = Settings(admin_enabled=True, admin_token=ADMIN)
    with TestClient(create_app(settings, admin_provider=provider)) as api:
        assert api.get("/v1/admin/services", headers=bearer(ADMIN)).status_code == 503
        res = api.get("/v1/admin/discovery", headers=bearer(ADMIN))
        assert res.status_code == 200
        assert res.json() == {"items": [{
            "name": "orders-service", "method": "POST", "route": "/v1/orders", "last_seen": "2026-12-26T10:00:00Z",
        }]}


def test_admin_discovery_and_verify_provider_missing_stub_and_errors(tmp_path):
    settings = Settings(admin_enabled=True, admin_token=ADMIN, admin_database_path=str(tmp_path / "admin.db"))

    # Missing provider returns 503.
    with TestClient(create_app(settings)) as api:
        d = api.get("/v1/admin/discovery", headers=bearer(ADMIN))
        v = api.post("/v1/admin/verify", headers=bearer(ADMIN), json={"name": "orders-service", "method": "POST", "route": "/v1/orders"})
        assert d.status_code == 503 and d.json()["code"] == "telemetry_provider_unavailable"
        assert v.status_code == 503 and v.json()["code"] == "telemetry_provider_unavailable"

    # Valid stub responses for ready, waiting, insufficient.
    for payload in (
        {"status": "ready", "last_seen": "2026-12-26T10:00:00Z", "requests": 42},
        {"status": "waiting", "last_seen": None, "requests": 0},
        {"status": "insufficient", "last_seen": "2026-12-26T09:59:00+00:00", "requests": 5},
    ):
        provider = StubProvider(
            discover_result=[{"name": "orders-service", "method": "POST", "route": "/v1/orders", "last_seen": "2026-12-26T10:00:00Z", "extra": "dropped"}],
            verify_result={**payload, "extra": "dropped"},
        )
        with TestClient(create_app(settings, admin_provider=provider)) as api:
            d = api.get("/v1/admin/discovery", headers=bearer(ADMIN))
            assert d.status_code == 200
            assert d.json() == {"items": [{"name": "orders-service", "method": "POST", "route": "/v1/orders", "last_seen": "2026-12-26T10:00:00Z"}]}
            v = api.post("/v1/admin/verify", headers=bearer(ADMIN), json={"name": "orders-service", "method": "POST", "route": "/v1/orders"})
            assert v.status_code == 200
            expected = {**payload}
            if expected["last_seen"] is not None:
                expected["last_seen"] = expected["last_seen"].replace("+00:00", "Z")
            assert v.json() == expected
            assert api.post("/v1/admin/verify", headers=bearer(ADMIN), json={"name": "orders-service", "method": "POST", "route": "/v1/orders", "extra": 1}).status_code == 422

    # Provider exception is sanitized.
    failing = StubProvider(error=RuntimeError("SECRET_PROVIDER_DSN"))
    with TestClient(create_app(settings, admin_provider=failing)) as api:
        d = api.get("/v1/admin/discovery", headers=bearer(ADMIN))
        v = api.post("/v1/admin/verify", headers=bearer(ADMIN), json={"name": "orders-service", "method": "POST", "route": "/v1/orders"})
        assert d.status_code == 503 and "SECRET" not in d.text
        assert v.status_code == 503 and "SECRET" not in v.text

    # Invalid provider response shape fails closed with 503.
    bad = StubProvider(discover_result="not-a-list", verify_result={"status": "unknown", "last_seen": None, "requests": -1})
    with TestClient(create_app(settings, admin_provider=bad)) as api:
        assert api.get("/v1/admin/discovery", headers=bearer(ADMIN)).json()["code"] == "invalid_telemetry_response"
        assert api.post("/v1/admin/verify", headers=bearer(ADMIN), json={"name": "orders-service", "method": "POST", "route": "/v1/orders"}).json()["code"] == "invalid_telemetry_response"


def test_admin_package_init_does_not_import_fastapi():
    import subprocess
    import sys

    code = (
        "import sys; "
        "import sentinelops.admin; "
        "import sentinelops.admin.registry; "
        "import sentinelops.admin.telemetry; "
        "assert 'fastapi' not in sys.modules and 'starlette' not in sys.modules, "
        "[m for m in ('fastapi', 'starlette') if m in sys.modules]"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_shared_validator_blocks_core_and_probe_routes_on_all_endpoints(tmp_path):
    settings = Settings(
        admin_enabled=True,
        admin_token=ADMIN,
        admin_database_path=str(tmp_path / "admin.db"),
    )
    app = create_app(settings, admin_provider=StubProvider(discover_result=[]))
    with TestClient(app) as api:
        # PUT service rejects core service & probe/internal routes with 422.
        for bad_name, bad_method, bad_route in (
            ("checkout-service", "POST", "/v1/checkout"),
            ("payment-service", "POST", "/v1/payments/charge"),
            ("orders-service", "GET", "/health"),
            ("orders-service", "GET", "/internal/metrics"),
        ):
            resp = api.put(
                f"/v1/admin/services/{bad_name}",
                headers=bearer(ADMIN),
                json={
                    "name": bad_name,
                    "method": bad_method,
                    "route": bad_route,
                    "p95_ms": 400,
                    "error_rate_pct": 1.0,
                    "enabled": True,
                    "revision": 0,
                },
            )
            assert resp.status_code == 422, (bad_name, bad_route, resp.status_code, resp.text)

            v_resp = api.post(
                "/v1/admin/verify",
                headers=bearer(ADMIN),
                json={"name": bad_name, "method": bad_method, "route": bad_route},
            )
            assert v_resp.status_code == 422, (bad_name, bad_route, v_resp.status_code, v_resp.text)

    # Discovery rejects invalid/core/probe items returned by provider with 503.
    for bad_item in (
        {"name": "checkout-service", "method": "POST", "route": "/v1/checkout", "last_seen": "2026-12-27T05:00:00Z"},
        {"name": "orders-service", "method": "GET", "route": "/health", "last_seen": "2026-12-27T05:00:00Z"},
        {"name": "orders-service", "method": "GET", "route": "/internal/debug", "last_seen": "2026-12-27T05:00:00Z"},
        {"name": "bad--slug", "method": "GET", "route": "/v1/ok", "last_seen": "2026-12-27T05:00:00Z"},
    ):
        disc_app = create_app(
            Settings(
                admin_enabled=True,
                admin_token=ADMIN,
                admin_database_path=str(tmp_path / "disc.db"),
            ),
            admin_provider=StubProvider(discover_result=[bad_item]),
        )
        with TestClient(disc_app) as api:
            resp = api.get("/v1/admin/discovery", headers=bearer(ADMIN))
            assert resp.status_code == 503, (bad_item, resp.status_code, resp.text)


def test_ui_auth_config_includes_admin_scope_only_when_admin_enabled():
    oidc = OidcConfig(
        ISSUER,
        AUDIENCE,
        ISSUER + "/.well-known/jwks.json",
        audience_claim="client_id",
        login_domain="https://login.example",
    )
    with TestClient(create_app(Settings(environment="aws-dev", oidc=oidc, admin_enabled=False))) as api:
        cfg = api.get("/ui/auth-config").json()
        assert "admin_scope" not in cfg
        assert "external_incidents_enabled" not in cfg
        assert oidc.admin_scope not in cfg["scopes"]

    with TestClient(create_app(Settings(environment="aws-dev", oidc=oidc, admin_enabled=True))) as api:
        cfg = api.get("/ui/auth-config").json()
        assert cfg["admin_scope"] == oidc.admin_scope
        assert "external_incidents_enabled" not in cfg
        assert cfg["scopes"] == ["openid", oidc.operator_scope, oidc.approval_scope, oidc.admin_scope]
        assert cfg["read_scope"] == oidc.operator_scope
        assert cfg["approval_scope"] == oidc.approval_scope
        assert cfg["callback_path"] == "/ui/callback"


def test_ui_auth_config_manual_mode_exposes_admin_scope_only_with_flag_and_token():
    with TestClient(create_app(Settings())) as api:
        assert api.get("/ui/auth-config").json() == {"mode": "manual"}
    with TestClient(create_app(Settings(admin_enabled=False, admin_token=ADMIN))) as api:
        assert api.get("/ui/auth-config").json() == {"mode": "manual"}
    with TestClient(create_app(Settings(admin_enabled=True))) as api:
        assert api.get("/ui/auth-config").json() == {"mode": "manual"}
    with TestClient(create_app(Settings(admin_enabled=True, admin_token=ADMIN))) as api:
        res = api.get("/ui/auth-config")
        assert res.status_code == 200
        assert res.json() == {"mode": "manual", "admin_scope": "sentinelops/admin.write"}
        assert ADMIN not in res.text


def test_admin_prometheus_url_settings_validation(monkeypatch):
    for bad in (
        "",
        "ftp://127.0.0.1:9090",
        "http://user:pass@127.0.0.1:9090",
        "http://127.0.0.1:9090?foo=bar",
        "http://127.0.0.1:9090#frag",
        "http://127.0.0.1:99999",
    ):
        with pytest.raises(ValueError):
            Settings(admin_prometheus_url=bad)

    monkeypatch.setenv("SENTINELOPS_ADMIN_PROMETHEUS_URL", "http://127.0.0.1:9090")
    assert Settings.from_env().admin_prometheus_url == "http://127.0.0.1:9090"


def test_real_prometheus_provider_wiring_lifecycle_and_validation(tmp_path):
    from datetime import datetime, timezone
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from urllib.parse import parse_qs, urlsplit

    from sentinelops.admin.telemetry import DURATION_HISTOGRAM_BOUNDARIES_MS, PrometheusAdminTelemetry

    state = {"fail": False, "seen_paths": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            parsed = urlsplit(self.path)
            state["seen_paths"].append(parsed.path)
            if state["fail"]:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"SECRET_PROMETHEUS_ERROR")
                return
            params = parse_qs(parsed.query)
            expr = params.get("query", [""])[0]
            at = float(params.get("time", [str(time.time())])[0])
            now_ts = datetime.now(timezone.utc).timestamp()
            result = []
            if "max by (job, service, method, route)" in expr:
                result = [{
                    "metric": {"job": "orders-api", "service": "orders-api", "method": "GET", "route": "/v1/orders"},
                    "value": [at, str(now_ts - 5)],
                }]
            elif expr.startswith("max(timestamp("):
                result = [{"metric": {}, "value": [at, str(now_ts - 5)]}]
            elif "sum by (le)" in expr:
                result = [
                    {"metric": {"le": str(bound)}, "value": [at, str(50 if bound == "+Inf" or bound >= 250 else 10)]}
                    for bound in (*DURATION_HISTOGRAM_BOUNDARIES_MS, "+Inf")
                ]
            elif "min_over_time(up" in expr:
                result = [{"metric": {}, "value": [at, "1"]}]
            elif "count_over_time(" in expr:
                result = [{"metric": {}, "value": [at, "12"]}]
            elif "status_code=~" in expr:
                result = [{"metric": {}, "value": [at, "1"]}]
            elif expr.startswith("sum(increase("):
                result = [{"metric": {}, "value": [at, "50"]}]
            body = json.dumps({"status": "success", "data": {"resultType": "vector", "result": result}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        prom_url = f"http://127.0.0.1:{server.server_address[1]}"
        db = str(tmp_path / "admin.db")

        # Flag off: no provider allocated.
        off_app = create_app(Settings(admin_enabled=False, admin_token=ADMIN, admin_prometheus_url=prom_url))
        assert off_app.state.admin_provider is None

        # Explicit stub injection wins over admin_prometheus_url.
        stub = StubProvider(discover_result=[])
        injected_app = create_app(
            Settings(admin_enabled=True, admin_token=ADMIN, admin_prometheus_url=prom_url),
            admin_provider=stub,
        )
        assert injected_app.state.admin_provider is stub

        # Real provider wired from server config, ignoring browser URL inputs and closing cleanly on shutdown.
        app = create_app(Settings(admin_enabled=True, admin_token=ADMIN, admin_database_path=db, admin_prometheus_url=prom_url))
        assert isinstance(app.state.admin_provider, PrometheusAdminTelemetry)
        with TestClient(app) as api:
            disc = api.get("/v1/admin/discovery?prometheus_url=http://127.0.0.1:1", headers=bearer(ADMIN))
            assert disc.status_code == 200
            assert len(disc.json()["items"]) == 1
            assert disc.json()["items"][0]["name"] == "orders-api"
            assert disc.json()["items"][0]["last_seen"].endswith("Z")

            ver = api.post(
                "/v1/admin/verify",
                headers=bearer(ADMIN),
                json={"name": "orders-api", "method": "GET", "route": "/v1/orders"},
            )
            assert ver.status_code == 200 and ver.json()["status"] == "ready" and ver.json()["requests"] == 50

            # Browser cannot inject a Prometheus URL into verify body.
            bad_body = api.post(
                "/v1/admin/verify",
                headers=bearer(ADMIN),
                json={"name": "orders-api", "method": "GET", "route": "/v1/orders", "prometheus_url": "http://127.0.0.1:1"},
            )
            assert bad_body.status_code == 422

            # Core service rejected by PrometheusAdminTelemetry returns 422, not 503.
            core = api.post(
                "/v1/admin/verify",
                headers=bearer(ADMIN),
                json={"name": "payment-service", "method": "POST", "route": "/v1/payments/charge"},
            )
            assert core.status_code == 422 and core.json()["code"] == "invalid_verify_request"

            # Upstream failure returns sanitized 503.
            state["fail"] = True
            fail = api.get("/v1/admin/discovery", headers=bearer(ADMIN))
            assert fail.status_code == 503 and "SECRET" not in fail.text
        assert app.state.admin_provider._client.is_closed is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
