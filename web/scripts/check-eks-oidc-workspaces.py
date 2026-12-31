#!/usr/bin/env python3
"""Playwright regression harness for dual-origin EKS HTTPS OIDC workspaces.

Simulates two CloudFront HTTPS origins sharing port 443 with separate Cognito
client_ids and route interception only (no EKS calls, no external network).

Usage:
  python web/scripts/check-eks-oidc-workspaces.py --self-test
  python web/scripts/check-eks-oidc-workspaces.py --dist <web/dist> [--repo <repo-root>] [--out <dir>]
"""
from __future__ import annotations

import argparse
import copy
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit


def _load_admin_harness():
    path = Path(__file__).with_name("check-admin-ui.py")
    spec = spec_from_file_location("check_admin_ui", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {path}")
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_HARNESS = _load_admin_harness()
ADMIN_SCOPE = _HARNESS.ADMIN_SCOPE
READ_SCOPE = _HARNESS.READ_SCOPE
APPROVAL_SCOPE = _HARNESS.APPROVAL_SCOPE
make_signer = _HARNESS.make_signer

ECOM_ORIGIN = "https://d111aaa.cloudfront.net"
EDU_ORIGIN = "https://d222bbb.cloudfront.net"
ECOM_CLIENT_ID = "ecommerce-client"
EDU_CLIENT_ID = "education-client"
ISSUER = "https://issuer.test/pool"
DOMAIN = "https://login.test"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
COMMERCE_PATHS = (
    "/ready",
    "/ready/incidents",
    "/v1/incidents",
    "/v1/runbook-proposals",
    "/v1/observability/",
)
COMMERCE_MARKERS = (
    "checkout-service",
    "payment-service",
    "inventory-service",
    "INC-COMMERCE-ONLY",
)
EDU_INCIDENT_ID = "dslo-1111222233334444"
EDU_PREFIX = "/v1/workspaces/education"
WS_TRIGGER_LABEL = re.compile(r"(quản lý workspace|manage workspace)", re.I)
ADMIN_SETTINGS_LABEL = re.compile(r"^(cấu hình admin|admin settings)$", re.I)
LOGIN_BUTTON = re.compile(r"Cognito|Đăng nhập|Sign in", re.I)
RETRY_BUTTON = re.compile(r"^(Thử lại|Retry)$", re.I)
REFRESH_EXT_BUTTON = re.compile(r"(Làm mới sự cố dịch vụ ngoài|Refresh external incidents)", re.I)
SESSION_EXPIRED_RE = re.compile(r"hết hạn|đăng nhập lại|expired|Sign in again", re.I)


def build_external_incident(incident_id: str = EDU_INCIDENT_ID) -> dict[str, Any]:
    ts_start = "2026-12-27T04:00:00Z"
    ts_confirm = "2026-12-27T04:02:00Z"
    return {
        "incident_id": incident_id,
        "source": "dynamic-slo",
        "service": "student-api",
        "method": "POST",
        "route": "/v1/student/enroll",
        "status": "open",
        "state": "incident",
        "started_at": ts_start,
        "confirmed_at": ts_confirm,
        "recovered_at": None,
        "last_bucket_end": ts_confirm,
        "opened_revision": 1,
        "last_revision": 1,
        "recovered_revision": None,
        "thresholds": {"p95_ms": 300.0, "error_rate_pct": 1.0},
        "peak_p95_ms": 620.5,
        "peak_error_rate_pct": 4.5,
        "breach_buckets": 2,
        "recovery_buckets": 0,
        "evidence_count": 1,
        "recovery_source": None,
        "updated_at": ts_confirm,
    }


def build_workspaces() -> dict[str, dict[str, Any]]:
    return {
        "ecommerce": {
            "id": "ecommerce",
            "name": "Commerce Prod",
            "kind": "ecommerce",
            "port": 443,
            "origin": ECOM_ORIGIN,
            "revision": 1,
        },
        "education": {
            "id": "education",
            "name": "Education Prod",
            "kind": "education",
            "port": 443,
            "origin": EDU_ORIGIN,
            "revision": 2,
        },
    }


def build_auth_configs(workspaces: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    listing = [copy.deepcopy(workspaces["ecommerce"]), copy.deepcopy(workspaces["education"])]
    ecom = {
        "mode": "oidc",
        "issuer": ISSUER,
        "client_id": ECOM_CLIENT_ID,
        "domain": DOMAIN,
        "jwks_url": JWKS_URL,
        "scopes": ["openid", READ_SCOPE, APPROVAL_SCOPE, ADMIN_SCOPE],
        "read_scope": READ_SCOPE,
        "approval_scope": APPROVAL_SCOPE,
        "admin_scope": ADMIN_SCOPE,
        "callback_path": "/ui/callback",
        "commerce_feed_configured": True,
        "commerce_observability_configured": False,
        "commerce_proposals_configured": False,
        "commerce_actions_configured": False,
        "workspace": copy.deepcopy(workspaces["ecommerce"]),
        "workspaces": copy.deepcopy(listing),
    }
    edu = {
        "mode": "oidc",
        "issuer": ISSUER,
        "client_id": EDU_CLIENT_ID,
        "domain": DOMAIN,
        "jwks_url": JWKS_URL,
        "scopes": ["openid", READ_SCOPE, ADMIN_SCOPE],
        "read_scope": READ_SCOPE,
        "admin_scope": ADMIN_SCOPE,
        "callback_path": "/ui/callback",
        "external_incidents_enabled": True,
        "external_only": True,
        "endpoints_enabled": True,
        "workspace": copy.deepcopy(workspaces["education"]),
        "workspaces": copy.deepcopy(listing),
    }
    return {ECOM_ORIGIN: ecom, EDU_ORIGIN: edu}


def _assert_clean_switch_url(url: str, expected_origin: str, expected_path: str, expected_lang: str, secrets: set[str]) -> None:
    parsed = urlsplit(url)
    expected = urlsplit(expected_origin)
    if (parsed.scheme, parsed.netloc, parsed.path) != ("https", expected.netloc, expected_path):
        raise AssertionError(f"Unexpected workspace switch URL: {url}")
    if parsed.fragment or parsed.username or parsed.password:
        raise AssertionError(f"Forbidden fragment/userinfo in switch URL: {url}")
    params = parse_qs(parsed.query, keep_blank_values=True)
    if params != {"lang": [expected_lang]}:
        raise AssertionError(f"Expected only lang={expected_lang} in switch URL, got {params}")
    for secret in secrets:
        if secret and secret in url:
            raise AssertionError("Token leaked in switch URL")


def _assert_same_origin_url(url: str, expected_url: str, secrets: set[str], label: str) -> None:
    if url != expected_url:
        raise AssertionError(f"Expected unchanged URL {expected_url} ({label}), got {url}")
    parsed = urlsplit(url)
    expected = urlsplit(ECOM_ORIGIN)
    if (parsed.scheme, parsed.netloc) != ("https", expected.netloc):
        raise AssertionError(f"Expected ECOM_ORIGIN URL ({label}): {url}")
    if parsed.fragment or parsed.username or parsed.password:
        raise AssertionError(f"Forbidden fragment/userinfo in URL ({label}): {url}")
    for secret in secrets:
        if secret and secret in url:
            raise AssertionError(f"Token leaked in URL ({label})")


def _strip_edu_prefix(path: str) -> str | None:
    if path == EDU_PREFIX:
        return "/"
    if path.startswith(EDU_PREFIX + "/"):
        return path[len(EDU_PREFIX):]
    return None


def run_self_test() -> dict[str, Any]:
    workspaces = build_workspaces()
    configs = build_auth_configs(workspaces)
    ecom, edu = configs[ECOM_ORIGIN], configs[EDU_ORIGIN]

    assert ecom["client_id"] != edu["client_id"]
    assert ecom["workspace"]["port"] == edu["workspace"]["port"] == 443
    assert ecom["workspace"]["origin"] != edu["workspace"]["origin"]
    assert edu["external_only"] is True
    assert edu["external_incidents_enabled"] is True
    assert edu["admin_scope"] == ADMIN_SCOPE
    assert "approval_scope" not in edu
    assert all("remediation.approve" not in scope for scope in edu["scopes"])
    assert "approval_scope" in ecom and APPROVAL_SCOPE in ecom["scopes"]

    _assert_clean_switch_url(f"{ECOM_ORIGIN}/ui/?lang=vi", ECOM_ORIGIN, "/ui/", "vi", {"tok-secret"})
    _assert_clean_switch_url(f"{ECOM_ORIGIN}/ui/admin/?lang=en", ECOM_ORIGIN, "/ui/admin/", "en", {"tok-secret"})
    _assert_same_origin_url(f"{ECOM_ORIGIN}/ui/?lang=vi", f"{ECOM_ORIGIN}/ui/?lang=vi", {"tok-secret"}, "self-test")
    assert _strip_edu_prefix(f"{EDU_PREFIX}/ui/auth-config") == "/ui/auth-config"
    assert _strip_edu_prefix(f"{EDU_PREFIX}/v1/admin/workspace") == "/v1/admin/workspace"
    assert _strip_edu_prefix("/v1/incidents") is None

    sign, jwk = make_signer()
    tok = sign({"iss": ISSUER, "client_id": EDU_CLIENT_ID, "scope": f"{READ_SCOPE} {ADMIN_SCOPE}"})
    assert len(tok.split(".")) == 3 and jwk["kty"] == "RSA"

    inc = build_external_incident()
    assert inc["incident_id"] == EDU_INCIDENT_ID and inc["status"] == "open"
    assert not any(marker in json.dumps(inc) for marker in COMMERCE_MARKERS)
    _assert_no_commerce_text("student-api POST /v1/student/enroll", "self-test")
    try:
        _assert_no_commerce_text("checkout-service leaked", "self-test")
    except AssertionError:
        pass
    else:
        raise AssertionError("Expected commerce marker detection to fail")

    return {
        "ok": True,
        "self_test": "passed",
        "checks": [
            "distinct_client_ids",
            "shared_port_443_distinct_cloudfront_metadata_origins",
            "edu_external_only_no_approval_scope",
            "same_origin_and_edu_prefix_helpers",
            "switch_url_validation",
            "rs256_signer",
            "external_incident_fixture_and_commerce_marker_guard",
        ],
    }


def _assert_no_commerce_text(text: str, label: str) -> None:
    hit = [marker for marker in COMMERCE_MARKERS if marker in text]
    if hit:
        raise AssertionError(f"Commerce data leaked into Education ({label}): {hit}")


def _assert_no_token_leak(page, secrets: set[str], label: str) -> None:
    if any(secret and secret in page.url for secret in secrets):
        raise AssertionError(f"Token leaked in URL ({label})")
    parsed = urlsplit(page.url)
    query_frag = (parsed.query + "&" + parsed.fragment).lower()
    if any(key in query_frag for key in ("token=", "access_token=", "id_token=", "authorization=")):
        raise AssertionError(f"Token parameter in URL ({label})")
    text = page.locator("body").inner_text()
    if any(secret and secret in text for secret in secrets):
        raise AssertionError(f"Token leaked in DOM ({label})")
    if "127.0.0.1" in text:
        raise AssertionError(f"127.0.0.1 must not appear on cloud UI ({label})")
    storage = page.evaluate("() => [Object.entries(localStorage), Object.entries(sessionStorage)]")
    for name, entries in zip(("localStorage", "sessionStorage"), storage):
        for k, v in entries:
            if any(secret and secret in f"{k}={v}" for secret in secrets):
                raise AssertionError(f"Token leaked in {name} ({label})")
    for cookie in page.context.cookies([page.url]):
        pair = f"{cookie.get('name', '')}={cookie.get('value', '')}"
        if any(secret and secret in pair for secret in secrets):
            raise AssertionError(f"Token leaked in cookie ({label})")


def run_browser_check(dist_dir: Path, repo_root: Path, out_dir: Path) -> dict[str, Any]:
    from playwright.sync_api import expect, sync_playwright

    if not (dist_dir / "index.html").is_file():
        raise FileNotFoundError(f"Missing dist index.html: {dist_dir / 'index.html'}")
    out_dir.mkdir(parents=True, exist_ok=True)
    ui_assets_dir = repo_root / "src" / "sentinelops" / "ui" / "assets"
    dist_assets_dir = dist_dir / "assets"

    workspaces = build_workspaces()
    configs = build_auth_configs(workspaces)
    sign, jwk = make_signer()
    secrets: set[str] = set()
    edu_incident = build_external_incident()
    state: dict[str, Any] = {
        "authorize": {},
        "last_authorize_origin": None,
        "token_clients": {},
        "last_token": {},
        "revoked_tokens": set(),
        "revoked_token_reused": [],
        "token_client_mismatches": [],
        "unexpected_auth_headers": [],
        "edu_origin_requests": [],
        "edu_ext_mode": "abort",
        "edu_external_attempts": [],
        "edu_commerce_calls": [],
        "edu_external_calls": [],
        "ecom_calls": [],
        "edu_admin_calls": [],
        "ecom_admin_calls": [],
        "external_calls": [],
        "page_errors": [],
        "flows": [],
    }

    def handler(route):
        req = route.request
        url = urlsplit(req.url)
        origin = f"{url.scheme}://{url.netloc}"
        query = parse_qs(url.query)
        auth = req.headers.get("authorization", "")

        if origin == EDU_ORIGIN:
            state["edu_origin_requests"].append(f"{req.method} {req.url}")
            route.fulfill(status=500, json={"error": "must_not_request_edu_origin"})
            return

        edu_subpath = _strip_edu_prefix(url.path) if origin == ECOM_ORIGIN else None
        if auth:
            if origin != ECOM_ORIGIN:
                state["unexpected_auth_headers"].append(f"{origin}{url.path}")
            elif auth.startswith("Bearer "):
                tok = auth[len("Bearer "):]
                if tok in state["revoked_tokens"]:
                    state["revoked_token_reused"].append(f"{origin}{url.path}")
                expected_client = EDU_CLIENT_ID if edu_subpath is not None else ECOM_CLIENT_ID
                tok_client = state["token_clients"].get(tok)
                if tok_client != expected_client:
                    state["token_client_mismatches"].append(f"{origin}{url.path}:{tok_client}")

        if origin == DOMAIN and url.path == "/logout":
            route.fulfill(content_type="text/html", body="<p>Fixture Cognito logout</p>")
            return
        if req.url.startswith(DOMAIN + "/oauth2/authorize?"):
            client_id = (query.get("client_id") or [""])[0]
            state["authorize"][client_id] = query
            state["last_authorize_origin"] = EDU_ORIGIN if client_id == EDU_CLIENT_ID else ECOM_ORIGIN
            route.fulfill(content_type="text/html", body="<p>Fixture OAuth authorize</p>")
            return
        if req.url == DOMAIN + "/oauth2/token":
            form = parse_qs(req.post_data or "")
            client_id = (form.get("client_id") or [""])[0]
            auth_q = state["authorize"].get(client_id)
            if not auth_q:
                route.fulfill(status=400, json={"error": "missing_authorize"})
                return
            ts = int(time.time())
            nonce = auth_q["nonce"][0]
            jti = f"{client_id}-{len(state['token_clients']) + 1}"
            scope = f"{READ_SCOPE} {ADMIN_SCOPE}"
            access = sign({"iss": ISSUER, "client_id": client_id, "sub": "fixture-user", "token_use": "access", "jti": jti, "exp": ts + 300, "scope": scope})
            identity = sign({"iss": ISSUER, "aud": client_id, "sub": "fixture-user", "token_use": "id", "iat": ts, "exp": ts + 300, "nonce": nonce})
            secrets.update((access, identity))
            state["token_clients"][access] = client_id
            state["last_token"][client_id] = access
            route.fulfill(json={"token_type": "Bearer", "access_token": access, "id_token": identity, "expires_in": 300})
            return
        if req.url == JWKS_URL:
            route.fulfill(json={"keys": [jwk]})
            return
        if origin != ECOM_ORIGIN:
            state["external_calls"].append(req.url)
            route.abort()
            return

        p = url.path
        if p in ("/ui/", "/ui/admin", "/ui/admin/", "/ui/callback"):
            route.fulfill(path=dist_dir / "index.html", content_type="text/html")
            return
        if p.startswith("/ui/assets/"):
            rel = p[len("/ui/assets/"):]
            asset = next((c for c in (ui_assets_dir / rel, dist_assets_dir / rel, ui_assets_dir / Path(rel).name, dist_assets_dir / Path(rel).name) if c.is_file()), None)
            if asset:
                route.fulfill(path=asset, content_type="text/css" if asset.suffix == ".css" else "text/javascript")
            else:
                route.fulfill(status=404)
            return
        if p == "/ui/auth-config":
            route.fulfill(json=configs[ECOM_ORIGIN])
            return

        if edu_subpath is not None:
            if edu_subpath == "/ui/auth-config":
                route.fulfill(json=configs[EDU_ORIGIN])
                return
            if any(edu_subpath.startswith(prefix) for prefix in COMMERCE_PATHS):
                state["edu_commerce_calls"].append(f"{req.method} {p}")
                route.fulfill(status=500, json={"error": "education_must_not_call_commerce"})
                return
            if edu_subpath == "/v1/operations/external-incidents":
                state["edu_external_calls"].append(f"{req.method} {p}")
                ext_mode = state["edu_ext_mode"]
                state["edu_external_attempts"].append(ext_mode)
                if ext_mode == "abort":
                    route.abort("failed")
                    return
                if ext_mode == "forbidden":
                    route.fulfill(status=403, json={"code": "insufficient_scope"})
                    return
                if ext_mode == "unauthorized":
                    if auth.startswith("Bearer "):
                        state["revoked_tokens"].add(auth[len("Bearer "):])
                    route.fulfill(status=401, json={"code": "unauthorized"})
                    return
                route.fulfill(json={"items": [copy.deepcopy(edu_incident)], "total": 1, "limit": 100, "offset": 0})
                return
            if edu_subpath.startswith("/v1/admin/"):
                state["edu_admin_calls"].append(f"{req.method} {p}")
                if edu_subpath == "/v1/admin/workspace" and req.method == "PUT":
                    body = req.post_data_json or {}
                    ws_obj = workspaces["education"]
                    if body.get("revision") != ws_obj["revision"]:
                        route.fulfill(status=409, json={"detail": "revision_conflict"})
                        return
                    ws_obj["name"] = str(body.get("name", "")).strip()
                    ws_obj["revision"] += 1
                    configs[EDU_ORIGIN]["workspace"] = copy.deepcopy(ws_obj)
                    for cfg in configs.values():
                        for item in cfg["workspaces"]:
                            if item["id"] == "education":
                                item.update(ws_obj)
                    route.fulfill(json=ws_obj)
                    return
                if edu_subpath == "/v1/admin/workspace" and req.method == "GET":
                    route.fulfill(json=workspaces["education"])
                    return
                if edu_subpath == "/v1/admin/endpoints":
                    route.fulfill(json={"items": [], "total": 0})
                    return
                if edu_subpath == "/v1/admin/discovery":
                    route.fulfill(json={"items": []})
                    return
            route.fulfill(status=404, json={"code": "not_found"})
            return

        state["ecom_calls"].append(f"{req.method} {p}")
        if p == "/ready/incidents":
            route.fulfill(json={"ready": True})
            return
        if p == "/v1/incidents":
            route.fulfill(json={"items": [], "next_cursor": None})
            return
        if p.startswith("/v1/admin/"):
            state["ecom_admin_calls"].append(f"{req.method} {p}")
            if state.get("deny_admin"):
                route.fulfill(status=403, json={"code": "admin_scope_required"})
                return
            if p == "/v1/admin/workspace" and req.method == "GET":
                route.fulfill(json=workspaces["ecommerce"])
                return

        route.fulfill(status=404, json={"code": "not_found"})

    def visible_workspace_trigger(page, label: str):
        triggers = page.get_by_test_id("workspace-selector").locator("visible=true")
        expect(triggers).to_have_count(1, timeout=10000)
        trigger = triggers.first
        if not trigger.evaluate("el => el.tagName === 'BUTTON' || el.getAttribute('role') === 'button'"):
            raise AssertionError(f"Workspace selector trigger must be a button ({label})")
        name = ((trigger.get_attribute("aria-label") or "") + " " + trigger.inner_text()).strip()
        if not WS_TRIGGER_LABEL.search(name):
            raise AssertionError(f"Unexpected workspace trigger label ({label}): {name!r}")
        return trigger

    def assert_no_admin_settings_on_ops(page, label: str) -> None:
        if urlsplit(page.url).path.rstrip("/") != "/ui":
            raise AssertionError(f"Expected /ui/ path at {label}, got {urlsplit(page.url).path}")
        for role in ("button", "link"):
            if page.get_by_role(role, name=ADMIN_SETTINGS_LABEL).locator("visible=true").count():
                raise AssertionError(f"Admin Settings {role} must not appear on /ui/ ({label})")

    def check_dialog_focus_escape(page, current_id: str, label: str) -> None:
        trigger = visible_workspace_trigger(page, label)
        trigger.click()
        dialog = page.locator("dialog[open]")
        expect(dialog).to_have_count(1, timeout=5000)
        current_opt = dialog.get_by_test_id(f"workspace-option-{current_id}")
        expect(current_opt).to_have_attribute("aria-current", "true")
        expect(current_opt).to_be_focused(timeout=5000)
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0, timeout=5000)
        expect(trigger).to_be_focused(timeout=5000)

    def switch_workspace(page, current_id: str, target_id: str, label: str, *, check_reload: bool = True) -> None:
        before_url = page.url
        trigger = visible_workspace_trigger(page, label)
        trigger.click()
        dialog = page.locator("dialog[open]")
        expect(dialog).to_have_count(1, timeout=5000)
        expect(dialog.get_by_test_id(f"workspace-option-{current_id}")).to_have_attribute("aria-current", "true")
        target_opt = dialog.get_by_test_id(f"workspace-option-{target_id}")
        expect(target_opt).to_be_visible(timeout=5000)
        if target_opt.get_attribute("aria-current") == "true":
            raise AssertionError(f"Target workspace {target_id} must not be current ({label})")
        target_opt.click()
        expect(dialog).to_have_count(0, timeout=5000)
        page.wait_for_load_state("networkidle")
        _assert_same_origin_url(page.url, before_url, secrets, label)
        page.get_by_role("button", name=LOGIN_BUTTON).wait_for()
        _assert_no_token_leak(page, secrets, label)
        if check_reload:
            page.reload(wait_until="networkidle")
            _assert_same_origin_url(page.url, before_url, secrets, f"{label}_reload")
            page.get_by_role("button", name=LOGIN_BUTTON).wait_for()
            after_trigger = visible_workspace_trigger(page, f"{label}_reload")
            after_trigger.click()
            expect(dialog).to_have_count(1, timeout=5000)
            expect(dialog.get_by_test_id(f"workspace-option-{target_id}")).to_have_attribute("aria-current", "true")
            page.keyboard.press("Escape")
            expect(dialog).to_have_count(0, timeout=5000)
            _assert_no_token_leak(page, secrets, f"{label}_reload")

    def oidc_login(page, path: str, expected_client_id: str, lang: str, *, navigate: bool = True) -> str:
        if navigate:
            page.goto(f"{ECOM_ORIGIN}{path}?lang={lang}", wait_until="networkidle")
        page.get_by_role("button", name=LOGIN_BUTTON).click()
        page.wait_for_url(DOMAIN + "/oauth2/authorize?*")
        auth_q = state["authorize"][expected_client_id]
        assert auth_q.get("client_id") == [expected_client_id], auth_q.get("client_id")
        assert auth_q.get("redirect_uri") == [f"{ECOM_ORIGIN}/ui/callback"], auth_q.get("redirect_uri")
        if expected_client_id == EDU_CLIENT_ID:
            scopes = (auth_q.get("scope") or [""])[0].split()
            assert not any("remediation.approve" in s for s in scopes), f"Education requested approval scope: {scopes}"
        page.goto(f"{ECOM_ORIGIN}/ui/callback?code=fixture&state={auth_q['state'][0]}", wait_until="networkidle")
        return state["last_token"][expected_client_id]

    def switch_account(page, client_id: str, target_path: str) -> None:
        page.get_by_role("button", name=re.compile("Switch account|Đổi tài khoản")).click()
        page.wait_for_url(DOMAIN + "/logout?*")
        assert parse_qs(urlsplit(page.url).query) == {"client_id": [client_id], "logout_uri": [ECOM_ORIGIN + target_path]}
        _assert_no_token_leak(page, secrets, "switch_account")

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block", timezone_id="UTC")
            page = ctx.new_page()
            page.set_default_timeout(10000)
            page.on("pageerror", lambda err: state["page_errors"].append(str(err)))
            ctx.route("**/*", handler)

            # 1) Select Education on ECOM_ORIGIN /ui/?lang=vi (focus/Escape + reload preserves URL & selection)
            page.goto(f"{ECOM_ORIGIN}/ui/?lang=vi", wait_until="networkidle")
            initial_assets = page.evaluate("performance.getEntriesByType('resource').map(r => new URL(r.name).pathname)")
            assert not any(re.search(r'/assets/(?:App|AdminApp)-', path) for path in initial_assets), initial_assets
            check_dialog_focus_escape(page, "ecommerce", "ops_gate_focus_escape")
            switch_workspace(page, "ecommerce", "education", "select_edu_ops_gate")
            state["flows"].append("dialog_focus_escape_and_edu_selection_reload")

            # Education OIDC Operations: network disconnect -> natural Retry -> 401 re-login
            first_edu_token = oidc_login(page, "/ui/", EDU_CLIENT_ID, "vi", navigate=False)
            _assert_same_origin_url(page.url, f"{ECOM_ORIGIN}/ui/", secrets, "edu_ops")
            assert_no_admin_settings_on_ops(page, "edu_ops")
            panel = page.get_by_test_id("external-incidents-section")
            err_box = panel.get_by_test_id("external-incidents-error")
            err_box.wait_for()
            assert "Hãy kiểm tra kết nối" in err_box.inner_text()
            page.get_by_role("button", name=re.compile("^en$", re.I)).click()
            err_box.get_by_text(re.compile("Check your connection")).wait_for()
            page.get_by_role("button", name=re.compile("^vi$", re.I)).click()
            err_box.get_by_text(re.compile("Hãy kiểm tra kết nối")).wait_for()
            assert panel.get_by_test_id("external-incidents-empty").count() == 0
            assert all(not re.search(r"\d", label) for label in panel.get_by_role("tab").all_inner_texts())
            _assert_no_token_leak(page, secrets, "edu_ops_disconnect")
            _assert_no_commerce_text(page.locator("body").inner_text(), "edu_ops_disconnect")
            assert not state["edu_commerce_calls"], f"Education called commerce APIs: {state['edu_commerce_calls']}"
            state["flows"].append("edu_oidc_ops_disconnect_error")

            state["edu_ext_mode"] = "ok"
            err_box.get_by_role("button", name=RETRY_BUTTON).click()
            panel.get_by_test_id(f"external-incident-{EDU_INCIDENT_ID}").wait_for()
            panel.get_by_text("student-api", exact=True).wait_for()
            assert err_box.count() == 0
            _assert_no_token_leak(page, secrets, "edu_ops_retry")
            _assert_no_commerce_text(page.locator("body").inner_text(), "edu_ops_retry")
            assert not state["edu_commerce_calls"], f"Education called commerce APIs: {state['edu_commerce_calls']}"
            assert f"GET {EDU_PREFIX}/v1/operations/external-incidents" in state["edu_external_calls"], state["edu_external_calls"]
            state["flows"].append("edu_oidc_ops_natural_retry")

            state["edu_ext_mode"] = "unauthorized"
            panel.get_by_role("button", name=REFRESH_EXT_BUTTON).click()
            page.get_by_role("button", name=LOGIN_BUTTON).wait_for()
            page.get_by_role("alert").filter(has_text=SESSION_EXPIRED_RE).wait_for()
            assert panel.count() == 0
            expired_body = page.locator("body").inner_text()
            assert EDU_INCIDENT_ID not in expired_body and "student-api" not in expired_body
            _assert_no_token_leak(page, secrets, "edu_ops_401")
            _assert_no_commerce_text(expired_body, "edu_ops_401")
            assert first_edu_token in state["revoked_tokens"]
            state["flows"].append("edu_oidc_ops_401_clears_session")

            state["edu_ext_mode"] = "ok"
            relogin_edu_token = oidc_login(page, "/ui/", EDU_CLIENT_ID, "vi", navigate=False)
            assert relogin_edu_token != first_edu_token
            panel.get_by_test_id(f"external-incident-{EDU_INCIDENT_ID}").wait_for()
            _assert_no_token_leak(page, secrets, "edu_ops_relogin")
            _assert_no_commerce_text(page.locator("body").inner_text(), "edu_ops_relogin")
            assert not state["edu_commerce_calls"], f"Education called commerce APIs: {state['edu_commerce_calls']}"
            state["flows"].append("edu_oidc_ops_relogin_fresh_token")

            # 2) Switch Education -> Ecommerce on ECOM_ORIGIN (session cleared, URL & selection preserved on reload)
            switch_workspace(page, "education", "ecommerce", "switch_edu_to_ecom_ops")
            state["flows"].append("switch_edu_to_ecom_ops_clears_session")

            # 3) Ecommerce OIDC Operations login uses its own client_id on ECOM_ORIGIN
            ecom_ops_token = oidc_login(page, "/ui/", ECOM_CLIENT_ID, "vi", navigate=False)
            assert ecom_ops_token not in (first_edu_token, relogin_edu_token)
            assert_no_admin_settings_on_ops(page, "ecom_ops")
            _assert_no_token_leak(page, secrets, "ecom_ops")
            assert any(call == "GET /ready/incidents" for call in state["ecom_calls"]), state["ecom_calls"]
            state["flows"].append("ecom_oidc_ops")

            # 4) Education Admin OIDC on ECOM_ORIGIN + rename + no commerce + switch to Ecommerce Admin
            page.goto(f"{ECOM_ORIGIN}/ui/admin/?lang=en", wait_until="networkidle")
            switch_workspace(page, "ecommerce", "education", "select_edu_admin_gate")
            oidc_login(page, "/ui/admin/", EDU_CLIENT_ID, "en", navigate=False)
            _assert_same_origin_url(page.url, f"{ECOM_ORIGIN}/ui/admin/", secrets, "edu_admin")
            _assert_no_token_leak(page, secrets, "edu_admin")
            page.get_by_label("Workspace name").fill("Education Renamed")
            page.get_by_role("button", name="Save").click()
            page.get_by_test_id("workspace-settings-card").get_by_text("r3").wait_for()
            page.get_by_test_id("education-suggested-services").wait_for()
            _assert_no_commerce_text(page.locator("body").inner_text(), "edu_admin")
            assert not state["edu_commerce_calls"], f"Education Admin called commerce: {state['edu_commerce_calls']}"
            state["flows"].append("edu_oidc_admin_rename")

            switch_workspace(page, "education", "ecommerce", "switch_edu_to_ecom_admin")
            state["flows"].append("switch_edu_to_ecom_admin_clears_session")

            # 5) Ecommerce Admin verifies GET /v1/admin/workspace and renders read-only core services
            oidc_login(page, "/ui/admin/", ECOM_CLIENT_ID, "en", navigate=False)
            page.get_by_test_id("ecommerce-core-services").wait_for()
            assert "GET /v1/admin/workspace" in state["ecom_admin_calls"], state["ecom_admin_calls"]
            _assert_no_token_leak(page, secrets, "ecom_admin")
            state["flows"].append("ecom_oidc_admin_readonly")

            # A valid OAuth scope does not imply membership in the workspace admin group.
            state["deny_admin"] = True
            oidc_login(page, "/ui/admin/", ECOM_CLIENT_ID, "en")
            page.get_by_role("alert").filter(has_text="403").wait_for()
            assert not page.get_by_role("button", name="Retry").count()
            assert page.get_by_role("button", name="Back to Operations").count()
            switch_account(page, ECOM_CLIENT_ID, "/ui/admin/")
            state["flows"].append("ecom_admin_denied_switch_account")

            state["edu_ext_mode"] = "forbidden"
            page.goto(f"{ECOM_ORIGIN}/ui/?lang=vi", wait_until="networkidle")
            switch_workspace(page, "ecommerce", "education", "select_edu_ops_forbidden", check_reload=False)
            oidc_login(page, "/ui/", EDU_CLIENT_ID, "vi", navigate=False)
            page.get_by_role("alert").filter(has_text="403").wait_for()
            assert not SESSION_EXPIRED_RE.search(page.locator("body").inner_text())
            assert not panel.count()
            page.get_by_role("button", name=re.compile("^en$", re.I)).click()
            page.get_by_role("alert").filter(has_text="permission").wait_for()
            switch_account(page, EDU_CLIENT_ID, "/ui/")
            state["flows"].append("edu_ops_denied_switch_account")

            assert not state["edu_origin_requests"], f"Unexpected EDU_ORIGIN requests: {state['edu_origin_requests']}"
            assert not state["revoked_token_reused"], f"Revoked token reused: {state['revoked_token_reused']}"
            assert not state["token_client_mismatches"], f"Client/origin token mismatch: {state['token_client_mismatches']}"
            assert not state["unexpected_auth_headers"], f"Auth header leaked off-origin: {state['unexpected_auth_headers']}"
            assert not state["external_calls"], f"Unexpected external calls: {state['external_calls']}"
            assert not state["page_errors"], f"Page errors: {state['page_errors']}"
            ctx.close()
        finally:
            browser.close()

    report = {
        "ok": True,
        "flows": state["flows"],
        "edu_origin_requests": state["edu_origin_requests"],
        "edu_external_attempts": state["edu_external_attempts"],
        "edu_commerce_calls": state["edu_commerce_calls"],
        "edu_external_calls": state["edu_external_calls"],
        "ecom_admin_calls": state["ecom_admin_calls"],
        "edu_admin_calls": state["edu_admin_calls"],
        "revoked_token_reused": state["revoked_token_reused"],
        "token_client_mismatches": state["token_client_mismatches"],
        "unexpected_auth_headers": state["unexpected_auth_headers"],
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--dist", type=Path)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--out", type=Path, default=Path("artifacts/eks-oidc-workspaces"))
    args = parser.parse_args()
    if args.self_test:
        print(json.dumps(run_self_test(), indent=2))
        return
    if not args.dist:
        parser.error("--dist is required unless --self-test is set")
    print(json.dumps(run_browser_check(args.dist.resolve(), args.repo.resolve(), args.out.resolve()), indent=2))


if __name__ == "__main__":
    main()
