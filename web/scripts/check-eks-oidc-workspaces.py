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
WS_LABEL = re.compile(r"^workspace$", re.I)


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

    sign, jwk = make_signer()
    tok = sign({"iss": ISSUER, "client_id": EDU_CLIENT_ID, "scope": f"{READ_SCOPE} {ADMIN_SCOPE}"})
    assert len(tok.split(".")) == 3 and jwk["kty"] == "RSA"
    return {
        "ok": True,
        "self_test": "passed",
        "checks": [
            "distinct_client_ids",
            "shared_port_443_distinct_cloudfront_origins",
            "edu_external_only_no_approval_scope",
            "switch_url_validation",
            "rs256_signer",
        ],
    }


def _assert_no_token_leak(page, secrets: set[str], label: str) -> None:
    if any(secret and secret in page.url for secret in secrets):
        raise AssertionError(f"Token leaked in URL ({label})")
    text = page.locator("body").inner_text()
    if any(secret and secret in text for secret in secrets):
        raise AssertionError(f"Token leaked in DOM ({label})")
    if "127.0.0.1" in text:
        raise AssertionError(f"127.0.0.1 must not appear on cloud UI ({label})")


def run_browser_check(dist_dir: Path, repo_root: Path, out_dir: Path) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    if not (dist_dir / "index.html").is_file():
        raise FileNotFoundError(f"Missing dist index.html: {dist_dir / 'index.html'}")
    out_dir.mkdir(parents=True, exist_ok=True)
    ui_assets_dir = repo_root / "src" / "sentinelops" / "ui" / "assets"
    dist_assets_dir = dist_dir / "assets"

    workspaces = build_workspaces()
    configs = build_auth_configs(workspaces)
    sign, jwk = make_signer()
    secrets: set[str] = set()
    state: dict[str, Any] = {
        "authorize": {},
        "last_authorize_origin": None,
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
            scope = f"{READ_SCOPE} {ADMIN_SCOPE}"
            access = sign({"iss": ISSUER, "client_id": client_id, "sub": "fixture-user", "token_use": "access", "exp": ts + 300, "scope": scope})
            identity = sign({"iss": ISSUER, "aud": client_id, "sub": "fixture-user", "token_use": "id", "iat": ts, "exp": ts + 300, "nonce": nonce})
            secrets.update((access, identity))
            route.fulfill(json={"token_type": "Bearer", "access_token": access, "id_token": identity, "expires_in": 300})
            return
        if req.url == JWKS_URL:
            route.fulfill(json={"keys": [jwk]})
            return
        if origin not in configs:
            state["external_calls"].append(req.url)
            route.abort()
            return

        cfg = configs[origin]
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
            route.fulfill(json=cfg)
            return

        if origin == EDU_ORIGIN:
            if any(p.startswith(prefix) for prefix in COMMERCE_PATHS):
                state["edu_commerce_calls"].append(f"{req.method} {p}")
                route.fulfill(status=500, json={"error": "education_must_not_call_commerce"})
                return
            if p == "/v1/operations/external-incidents":
                state["edu_external_calls"].append(f"{req.method} {p}")
                route.fulfill(json={"items": [], "total": 0, "limit": 20, "offset": 0})
                return
            if p.startswith("/v1/admin/"):
                state["edu_admin_calls"].append(f"{req.method} {p}")
                if p == "/v1/admin/workspace" and req.method == "PUT":
                    body = req.post_data_json or {}
                    ws_obj = workspaces["education"]
                    if body.get("revision") != ws_obj["revision"]:
                        route.fulfill(status=409, json={"detail": "revision_conflict"})
                        return
                    ws_obj["name"] = str(body.get("name", "")).strip()
                    ws_obj["revision"] += 1
                    configs[EDU_ORIGIN]["workspace"] = copy.deepcopy(ws_obj)
                    for item in configs[ECOM_ORIGIN]["workspaces"]:
                        if item["id"] == "education":
                            item.update(ws_obj)
                    for item in configs[EDU_ORIGIN]["workspaces"]:
                        if item["id"] == "education":
                            item.update(ws_obj)
                    route.fulfill(json=ws_obj)
                    return
                if p == "/v1/admin/endpoints":
                    route.fulfill(json={"items": [], "total": 0})
                    return
                if p == "/v1/admin/discovery":
                    route.fulfill(json={"items": []})
                    return

        if origin == ECOM_ORIGIN:
            state["ecom_calls"].append(f"{req.method} {p}")
            if p == "/ready/incidents":
                route.fulfill(json={"ready": True})
                return
            if p == "/v1/incidents":
                route.fulfill(json={"items": [], "next_cursor": None})
                return
            if p.startswith("/v1/admin/"):
                state["ecom_admin_calls"].append(f"{req.method} {p}")
                if p == "/v1/admin/workspace" and req.method == "GET":
                    route.fulfill(json=workspaces["ecommerce"])
                    return

        route.fulfill(status=404, json={"code": "not_found"})

    def oidc_login(page, origin: str, path: str, expected_client_id: str, lang: str) -> None:
        page.goto(f"{origin}{path}?lang={lang}", wait_until="networkidle")
        page.get_by_role("button", name=re.compile(r"Cognito|Đăng nhập|Sign in", re.I)).click()
        page.wait_for_url(DOMAIN + "/oauth2/authorize?*")
        auth_q = state["authorize"][expected_client_id]
        if expected_client_id == EDU_CLIENT_ID:
            scopes = (auth_q.get("scope") or [""])[0].split()
            assert not any("remediation.approve" in s for s in scopes), f"Education requested approval scope: {scopes}"
        page.goto(f"{origin}/ui/callback?code=fixture&state={auth_q['state'][0]}", wait_until="networkidle")

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block", timezone_id="UTC")
            page = ctx.new_page()
            page.set_default_timeout(10000)
            page.on("pageerror", lambda err: state["page_errors"].append(str(err)))
            ctx.route("**/*", handler)

            # 1) Education OIDC Operations login (external_only, no commerce calls)
            oidc_login(page, EDU_ORIGIN, "/ui/", EDU_CLIENT_ID, "vi")
            assert urlsplit(page.url).path == "/ui/"
            _assert_no_token_leak(page, secrets, "edu_ops")
            assert not state["edu_commerce_calls"], f"Education called commerce APIs: {state['edu_commerce_calls']}"
            assert any(call == "GET /v1/operations/external-incidents" for call in state["edu_external_calls"]), state["edu_external_calls"]
            state["flows"].append("edu_oidc_ops_external_only")

            # 2) Switch Education -> Ecommerce over HTTPS (session cleared, only lang kept)
            page.get_by_role("combobox", name=WS_LABEL).select_option("ecommerce")
            page.wait_for_url(f"{ECOM_ORIGIN}/ui/?lang=vi")
            _assert_clean_switch_url(page.url, ECOM_ORIGIN, "/ui/", "vi", secrets)
            page.get_by_role("button", name=re.compile(r"Cognito|Đăng nhập|Sign in", re.I)).wait_for()
            _assert_no_token_leak(page, secrets, "switch_edu_to_ecom")
            state["flows"].append("switch_edu_to_ecom_ops_clears_session")

            # 3) Ecommerce OIDC Operations login uses its own client_id and workspace
            oidc_login(page, ECOM_ORIGIN, "/ui/", ECOM_CLIENT_ID, "vi")
            _assert_no_token_leak(page, secrets, "ecom_ops")
            assert any(call == "GET /ready/incidents" for call in state["ecom_calls"]), state["ecom_calls"]
            state["flows"].append("ecom_oidc_ops")

            # 4) Education Admin OIDC + rename + no commerce + switch to Ecommerce Admin
            oidc_login(page, EDU_ORIGIN, "/ui/admin/", EDU_CLIENT_ID, "en")
            assert urlsplit(page.url).path.startswith("/ui/admin")
            _assert_no_token_leak(page, secrets, "edu_admin")
            page.get_by_label("Workspace name").fill("Education Renamed")
            page.get_by_role("button", name="Save").click()
            page.get_by_test_id("workspace-settings-card").get_by_text("r3").wait_for()
            page.get_by_test_id("education-suggested-services").wait_for()
            assert not state["edu_commerce_calls"], f"Education Admin called commerce: {state['edu_commerce_calls']}"
            state["flows"].append("edu_oidc_admin_rename")

            page.get_by_role("combobox", name=WS_LABEL).select_option("ecommerce")
            page.wait_for_url(f"{ECOM_ORIGIN}/ui/admin/?lang=en")
            _assert_clean_switch_url(page.url, ECOM_ORIGIN, "/ui/admin/", "en", secrets)
            page.get_by_role("button", name=re.compile(r"Cognito|Sign in|Đăng nhập", re.I)).wait_for()
            _assert_no_token_leak(page, secrets, "switch_edu_to_ecom_admin")
            state["flows"].append("switch_edu_to_ecom_admin_clears_session")

            # 5) Ecommerce Admin verifies GET /v1/admin/workspace and renders read-only core services
            oidc_login(page, ECOM_ORIGIN, "/ui/admin/", ECOM_CLIENT_ID, "en")
            page.get_by_test_id("ecommerce-core-services").wait_for()
            assert "GET /v1/admin/workspace" in state["ecom_admin_calls"], state["ecom_admin_calls"]
            _assert_no_token_leak(page, secrets, "ecom_admin")
            state["flows"].append("ecom_oidc_admin_readonly")

            assert not state["external_calls"], f"Unexpected external calls: {state['external_calls']}"
            assert not state["page_errors"], f"Page errors: {state['page_errors']}"
            ctx.close()
        finally:
            browser.close()

    report = {
        "ok": True,
        "flows": state["flows"],
        "edu_commerce_calls": state["edu_commerce_calls"],
        "edu_external_calls": state["edu_external_calls"],
        "ecom_admin_calls": state["ecom_admin_calls"],
        "edu_admin_calls": state["edu_admin_calls"],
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
