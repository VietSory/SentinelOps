"""Integrated OIDC RBAC, child space role caps, and SNS notification policy tests."""
from __future__ import annotations

import json
import time

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import jwt

from sentinelops.admin.migration import prepare_pair
from sentinelops.admin.preferences import DEFAULT_EVENTS
from sentinelops.api import create_app
from sentinelops.api_settings import Settings
from sentinelops.oidc import OidcConfig, OidcVerifier
from sentinelops.workspace_directory import WorkspaceDirectory
from sentinelops.workspaces import Workspace

ISSUER = "https://idp.example/pool"
AUDIENCE = "sentinelops-ecommerce"
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWKS = {
    "keys": [
        {
            **json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(RSA_KEY.public_key())),
            "kid": "rsa-rbac-1",
            "alg": "RS256",
            "use": "sig",
        }
    ]
}
ALL_SCOPES = (
    "openid "
    "sentinelops/incidents.read "
    "sentinelops/remediation.approve "
    "sentinelops/admin.write"
)


def _make_verifier() -> tuple[OidcConfig, OidcVerifier]:
    cfg = OidcConfig(
        ISSUER,
        AUDIENCE,
        ISSUER + "/.well-known/jwks.json",
        audience_claim="client_id",
        login_domain="https://login.example",
    )

    async def fetch(_url: str):
        return JWKS

    return cfg, OidcVerifier(cfg, fetch=fetch)


def _auth(sub: str, scope: str = ALL_SCOPES) -> dict[str, str]:
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": ISSUER,
            "client_id": AUDIENCE,
            "token_use": "access",
            "sub": sub,
            "iat": now,
            "exp": now + 300,
            "scope": scope,
        },
        RSA_KEY,
        algorithm="RS256",
        headers={"kid": "rsa-rbac-1"},
    )
    return {"Authorization": f"Bearer {token}"}


class _LocalProvider:
    async def discover(self):
        return []

    async def verify(self, name, method, route):
        return {"status": "waiting", "last_seen": None, "requests": 0}

    async def buckets(self, name, method, route):
        return []

    async def aclose(self):
        return None


def _build_app(tmp_path, *, sns_configured: bool = True):
    admin_db = tmp_path / "ecommerce" / "admin.db"
    prepare_pair(admin_db)
    directory = WorkspaceDirectory(
        tmp_path / "directory.db",
        [{"id": "ecommerce", "name": "E-commerce", "kind": "ecommerce", "port": 8011}],
    )
    workspace = Workspace(directory, "ecommerce", "ecommerce", ("ecommerce",))
    oidc_cfg, verifier = _make_verifier()
    settings = Settings(
        environment="aws",
        oidc=oidc_cfg,
        admin_enabled=True,
        admin_endpoints_enabled=True,
        admin_database_path=str(admin_db),
        admin_prometheus_url="http://127.0.0.1:9092",
        admin_jaeger_url="http://127.0.0.1:16688",
        runbook_proposal_store="file:///unused-local-test",
    )
    app = create_app(
        settings,
        identity_verifier=verifier,
        admin_provider=_LocalProvider(),
        workspace=workspace,
    )
    return app, admin_db.parent / "notification-policy.json"


def test_oidc_parent_and_child_rbac_inheritance_and_sns_policy(monkeypatch, tmp_path):
    monkeypatch.setenv("SENTINELOPS_SNS_CONFIGURED", "1")
    app, policy_path = _build_app(tmp_path, sns_configured=True)

    with TestClient(app, base_url="http://127.0.0.1:8011") as client:
        # SNS policy file is published on startup with default notification settings.
        assert policy_path.is_file()
        assert json.loads(policy_path.read_text(encoding="utf-8")) == {
            "enabled": True,
            "events": list(DEFAULT_EVENTS),
        }

        # Read initial parent preferences via OIDC admin.
        init = client.get("/v1/admin/preferences", headers=_auth("admin-sub"))
        assert init.status_code == 200
        body = init.json()
        assert body["oidc"] is True
        assert body["sns_configured"] is True
        assert body["actor"] == "admin-sub"
        prefs = body["preferences"]
        assert prefs["revision"] == 1

        # Set parent role caps and disable notifications + otel source.
        updated = client.put(
            "/v1/admin/preferences",
            headers=_auth("admin-sub"),
            json={
                "revision": 1,
                "roles": {
                    "admin-sub": "admin",
                    "ops-sub": "operator",
                    "viewer-sub": "viewer",
                },
                "notifications": {"enabled": False, "events": ["incident_opened"]},
                "sources": {"prometheus": True, "jaeger": True, "otel": False},
            },
        )
        assert updated.status_code == 200
        assert updated.json()["preferences"]["revision"] == 2
        assert json.loads(policy_path.read_text(encoding="utf-8")) == {
            "enabled": False,
            "events": ["incident_opened"],
        }

        # Stale revision returns 409 and preserves existing SNS policy file.
        stale = client.put(
            "/v1/admin/preferences",
            headers=_auth("admin-sub"),
            json={
                "revision": 1,
                "roles": {"admin-sub": "admin"},
                "notifications": {"enabled": True, "events": list(DEFAULT_EVENTS)},
                "sources": {"prometheus": True, "jaeger": True, "otel": True},
            },
        )
        assert stale.status_code == 409
        assert json.loads(policy_path.read_text(encoding="utf-8")) == {
            "enabled": False,
            "events": ["incident_opened"],
        }

        # Toggle notifications back on with subset of events.
        toggled = client.put(
            "/v1/admin/preferences",
            headers=_auth("admin-sub"),
            json={
                "revision": 2,
                "roles": {
                    "admin-sub": "admin",
                    "ops-sub": "operator",
                    "viewer-sub": "viewer",
                },
                "notifications": {"enabled": True, "events": ["early_warning", "incident_opened"]},
                "sources": {"prometheus": True, "jaeger": True, "otel": False},
            },
        )
        assert toggled.status_code == 200
        assert toggled.json()["preferences"]["revision"] == 3
        assert json.loads(policy_path.read_text(encoding="utf-8")) == {
            "enabled": True,
            "events": ["early_warning", "incident_opened"],
        }

        # Parent operator role cap: denied admin even with admin OIDC scope, allowed ops.
        assert client.get("/v1/admin/preferences", headers=_auth("ops-sub")).status_code == 403
        assert client.get("/v1/admin/endpoints", headers=_auth("ops-sub")).status_code == 403
        assert client.get("/v1/operations/workspace", headers=_auth("ops-sub")).status_code == 200

        # Parent viewer role cap: denied admin, approval, and writes; allowed read-only ops.
        assert client.get("/v1/admin/preferences", headers=_auth("viewer-sub")).status_code == 403
        assert client.get("/v1/admin/endpoints", headers=_auth("viewer-sub")).status_code == 403
        approve = client.post(
            "/v1/runbook-proposals/prop-1/decision",
            headers=_auth("viewer-sub"),
            json={"decision": "APPROVE", "reason": "blocked"},
        )
        assert approve.status_code == 403
        assert client.post(
            "/v1/admin/spaces",
            headers=_auth("viewer-sub"),
            json={"slug": "denied", "name": "Denied"},
        ).status_code == 403
        assert client.get("/v1/operations/workspace", headers=_auth("viewer-sub")).status_code == 200
        assert client.get("/v1/operations/external-incidents", headers=_auth("viewer-sub")).status_code == 200

        # Create a logical child space and verify default source inheritance + child role caps.
        created = client.post(
            "/v1/admin/spaces",
            headers=_auth("admin-sub"),
            json={"slug": "rbac-lab", "name": "RBAC Lab"},
        )
        assert created.status_code == 200
        space_id = created.json()["id"]

        # Child defaults inherit parent's disabled otel source (effective policy).
        child_init = client.get(f"/v1/admin/space/{space_id}/preferences", headers=_auth("admin-sub"))
        assert child_init.status_code == 200
        assert child_init.json()["preferences"]["sources"]["otel"] is True

        # Set child-specific role caps.
        child_prefs = client.put(
            f"/v1/admin/space/{space_id}/preferences",
            headers=_auth("admin-sub"),
            json={
                "revision": 1,
                "roles": {
                    "admin-sub": "admin",
                    "child-ops": "operator",
                    "child-viewer": "viewer",
                },
                "notifications": {"enabled": True, "events": list(DEFAULT_EVENTS)},
                "sources": {"prometheus": True, "jaeger": True, "otel": True},
            },
        )
        assert child_prefs.status_code == 200
        assert child_prefs.json()["preferences"]["revision"] == 2

        # Child stale revision also returns 409.
        child_stale = client.put(
            f"/v1/admin/space/{space_id}/preferences",
            headers=_auth("admin-sub"),
            json={
                "revision": 1,
                "roles": {"admin-sub": "admin"},
                "notifications": {"enabled": True, "events": list(DEFAULT_EVENTS)},
                "sources": {"prometheus": True, "jaeger": True, "otel": True},
            },
        )
        assert child_stale.status_code == 409

        # Child operator & viewer denied child admin endpoints, allowed child read-only ops.
        assert client.get(f"/v1/admin/space/{space_id}/workspace", headers=_auth("child-ops")).status_code == 403
        assert client.get(f"/v1/admin/space/{space_id}/endpoints", headers=_auth("child-ops")).status_code == 403
        assert client.get(f"/v1/operations/space/{space_id}/workspace", headers=_auth("child-ops")).status_code == 200

        assert client.get(f"/v1/admin/space/{space_id}/workspace", headers=_auth("child-viewer")).status_code == 403
        assert client.get(f"/v1/admin/space/{space_id}/endpoints", headers=_auth("child-viewer")).status_code == 403
        assert client.get(f"/v1/operations/space/{space_id}/workspace", headers=_auth("child-viewer")).status_code == 200
