#!/usr/bin/env python3
"""Chromium acceptance check for isolated Ecommerce and Education workspaces.

Config JSON shape:
  {"ecommerce": {"port": 18001, "admin": "...", "op": "..."},
   "education": {"port": 18002, "admin": "...", "op": "..."}}

Usage:
  python web/scripts/check-workspaces.py --config PATH --out DIR
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

from playwright.sync_api import Page, expect, sync_playwright

CORE_SERVICES = ("checkout-service", "payment-service", "inventory-service")
FORBIDDEN_FEED_PATHS = (
    "/ready",
    "/ready/incidents",
    "/v1/incidents",
    "/v1/runbook-proposals",
    "/v1/observability/overview",
    "/v1/observability/risk",
)
OPS_WORKSPACE_PATH = "/v1/operations/workspace"
EDU_PREFIX = "/v1/workspaces/education"
EDU_SERVICE = "tuition-service"
EDU_ROUTE = "/v1/tuition/estimate"
WORKSPACES = ("ecommerce", "education")
LOGIN_INPUT = 'input[aria-label="API access token"]'
WS_TRIGGER_LABEL = re.compile(r"(quản lý workspace|manage workspace)", re.I)
ADMIN_SETTINGS_LABEL = re.compile(r"^(cấu hình admin|admin settings)$", re.I)
NAV_OVERVIEW_LABEL = re.compile(r"(tổng quan|overview)", re.I)
NAV_WORKSPACES_LABEL = re.compile(r"(workspaces?|không gian)", re.I)
NAV_SERVICES_LABEL = re.compile(r"(dịch vụ|services)", re.I)
NAV_DISCOVERY_LABEL = re.compile(r"(khám phá|discovery)", re.I)
TAB_ARCHIVED_LABEL = re.compile(r"(đã lưu trữ|archived)", re.I)
BTN_ARCHIVE_LABEL = re.compile(r"^(lưu trữ|archive)$", re.I)
BTN_RESTORE_LABEL = re.compile(r"^(khôi phục|restore)$", re.I)


def _redact(text: str, secrets: set[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text


def _assert_no_secret(value: str, secrets: set[str], label: str) -> None:
    if any(secret and secret in value for secret in secrets):
        raise AssertionError(f"Secret leaked in {label}")


def _assert_local_origin(url: str, expected_port: int) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.port != expected_port:
        raise AssertionError(f"Refusing non-local or unexpected origin (expected 127.0.0.1:{expected_port})")
    if parsed.username or parsed.password:
        raise AssertionError("Unexpected userinfo in origin URL")


def _load_config(path: Path) -> tuple[dict[str, dict[str, Any]], set[str]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Config JSON must be an object")
    cfg: dict[str, dict[str, Any]] = {}
    secrets: set[str] = set()
    for key in WORKSPACES:
        entry = raw.get(key)
        if not isinstance(entry, dict):
            raise ValueError(f"Missing workspace config: {key}")
        port, admin, op = entry.get("port"), entry.get("admin"), entry.get("op")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError(f"Invalid port for workspace: {key}")
        if not isinstance(admin, str) or not admin or not isinstance(op, str) or not op:
            raise ValueError(f"Missing admin/op token for workspace: {key}")
        origin = f"http://127.0.0.1:{port}"
        _assert_local_origin(origin, port)
        cfg[key] = {"port": port, "admin": admin, "op": op, "origin": origin}
        secrets.update((admin, op))
    if cfg["ecommerce"]["port"] == cfg["education"]["port"]:
        raise ValueError("Ecommerce and Education must use distinct ports")
    return cfg, secrets


def _fetch_auth_config(origin: str, expected_id: str, expected_port: int) -> dict[str, Any]:
    _assert_local_origin(origin, expected_port)
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(f"{origin}/ui/auth-config", timeout=10) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    break
                last_err = AssertionError(f"/ui/auth-config returned HTTP {resp.status}")
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_err = exc
        if attempt < 2:
            time.sleep(0.25)
    else:
        raise AssertionError(f"{expected_id}: failed to read /ui/auth-config ({last_err})")
    ws = data.get("workspace")
    listing = data.get("workspaces")
    if not isinstance(ws, dict) or not {"id", "name", "kind", "port", "revision"}.issubset(ws):
        raise AssertionError(f"{expected_id}: invalid workspace object in /ui/auth-config")
    if ws["id"] != expected_id or ws["port"] != expected_port:
        raise AssertionError(f"{expected_id}: workspace id/port mismatch")
    if not isinstance(ws["name"], str) or not ws["name"].strip() or type(ws["revision"]) is not int or ws["revision"] < 1:
        raise AssertionError(f"{expected_id}: invalid workspace name/revision")
    ids = {item.get("id") for item in listing if isinstance(item, dict)} if isinstance(listing, list) else set()
    if not set(WORKSPACES).issubset(ids):
        raise AssertionError(f"{expected_id}: workspaces list missing ecommerce/education")
    return data


def _has_edu_endpoint(page: Page, origin: str, expected_port: int, token: str) -> bool:
    _assert_local_origin(origin, expected_port)
    resp = page.request.get(f"{origin}/v1/admin/endpoints?limit=100", max_redirects=0, timeout=10000,
                            headers={"Authorization": f"Bearer {token}"})
    if resp.status != 200:
        raise AssertionError(f"GET /v1/admin/endpoints returned HTTP {resp.status}")
    items = resp.json().get("items", [])
    return any(
        i.get("name") == EDU_SERVICE and i.get("method") == "GET" and i.get("route") == EDU_ROUTE
        for i in items
        if isinstance(i, dict)
    )


def _check_no_overflow(page: Page, label: str) -> None:
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if overflow > 1:
        raise AssertionError(f"Horizontal overflow at {label} ({overflow}px)")


def _login(page: Page, token: str, expected_port: int) -> None:
    inp = page.locator(LOGIN_INPUT)
    inp.wait_for(state="visible", timeout=10000)
    form = inp.locator("xpath=ancestor::form[1]")
    _assert_local_origin(page.url, expected_port)
    inp.fill(token)
    form.locator('button[type="submit"]').click()
    inp.wait_for(state="hidden", timeout=10000)
    page.wait_for_load_state("networkidle", timeout=10000)


def _check_no_token_leak(page: Page, secrets: set[str], label: str) -> None:
    _assert_no_secret(page.url, secrets, f"url:{label}")
    parsed = urlsplit(page.url)
    query_frag = (parsed.query + "&" + parsed.fragment).lower()
    if any(k in query_frag for k in ("token=", "access_token=", "authorization=")):
        raise AssertionError(f"Token parameter in URL at {label}")
    storage = page.evaluate("() => [Object.entries(localStorage), Object.entries(sessionStorage)]")
    for name, entries in zip(("localStorage", "sessionStorage"), storage):
        for k, v in entries:
            _assert_no_secret(f"{k}={v}", secrets, f"{name}:{label}")
    for c in page.context.cookies([page.url]):
        _assert_no_secret(f"{c.get('name', '')}={c.get('value', '')}", secrets, f"cookie:{label}")


def _visible_workspace_trigger(page: Page, label: str):
    triggers = page.get_by_test_id("workspace-selector").locator("visible=true")
    expect(triggers).to_have_count(1, timeout=10000)
    trigger = triggers.first
    if not trigger.evaluate("el => el.tagName === 'BUTTON' || el.getAttribute('role') === 'button'"):
        raise AssertionError(f"Workspace selector trigger must be a button ({label})")
    name = ((trigger.get_attribute("aria-label") or "") + " " + trigger.inner_text()).strip()
    if not WS_TRIGGER_LABEL.search(name):
        raise AssertionError(f"Unexpected workspace trigger label ({label}): {name!r}")
    return trigger


def _assert_no_admin_settings_on_ops(page: Page, label: str) -> None:
    if urlsplit(page.url).path.rstrip("/") != "/ui":
        raise AssertionError(f"Expected /ui/ path at {label}, got {urlsplit(page.url).path}")
    for role in ("button", "link"):
        if page.get_by_role(role, name=ADMIN_SETTINGS_LABEL).locator("visible=true").count():
            raise AssertionError(f"Admin Settings {role} must not appear on /ui/ with workspaces ({label})")


def _assert_session_choice(page: Page, expected_id: str, secrets: set[str], label: str) -> None:
    entries = page.evaluate("() => Object.entries(sessionStorage)")
    for k, v in entries:
        _assert_no_secret(f"{k}={v}", secrets, f"sessionStorage:{label}")
    if not any(expected_id in v for _, v in entries):
        raise AssertionError(f"sessionStorage did not retain active workspace {expected_id} ({label})")


def _switch_workspace(
    page: Page,
    current_id: str,
    target_id: str,
    secrets: set[str],
    label: str,
) -> None:
    before_url = page.url
    origin = f"{urlsplit(before_url).scheme}://{urlsplit(before_url).netloc}"
    trigger = _visible_workspace_trigger(page, label)
    trigger.click()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_have_count(1, timeout=5000)
    current_option = dialog.get_by_test_id(f"workspace-option-{current_id}")
    expect(current_option).to_be_visible(timeout=5000)
    expect(current_option).to_have_attribute("aria-current", "true")
    target_option = dialog.get_by_test_id(f"workspace-option-{target_id}")
    expect(target_option).to_be_visible(timeout=5000)
    if not target_option.evaluate("el => el.tagName === 'BUTTON' || el.getAttribute('role') === 'button'"):
        raise AssertionError(f"Workspace option {target_id} must be a button ({label})")
    if target_option.get_attribute("aria-current") == "true":
        raise AssertionError(f"Target workspace {target_id} must not have aria-current=true ({label})")
    auth_headers: list[str] = []

    def on_request(req: Any) -> None:
        if req.url.startswith(origin):
            for k, v in req.headers.items():
                if any(secret and secret in v for secret in secrets):
                    auth_headers.append(f"secret:{k}:{urlsplit(req.url).path}")
                elif k == "authorization" and v:
                    auth_headers.append(f"{k}:{urlsplit(req.url).path}")

    page.on("request", on_request)
    try:
        target_option.click()
        page.locator(LOGIN_INPUT).wait_for(state="visible", timeout=10000)
        page.wait_for_load_state("networkidle", timeout=10000)
        if page.url != before_url:
            raise AssertionError(f"Address changed on switch ({label}): expected {before_url}, got {page.url}")
        if auth_headers:
            raise AssertionError(f"Authorization header leaked on switch ({label}): {auth_headers}")
        _assert_session_choice(page, target_id, secrets, label)
        _check_no_token_leak(page, secrets, label)
    finally:
        page.remove_listener("request", on_request)


def _assert_reload_retains_choice(
    page: Page,
    expected_url: str,
    expected_id: str,
    secrets: set[str],
    label: str,
) -> list[str]:
    origin = f"{urlsplit(expected_url).scheme}://{urlsplit(expected_url).netloc}"
    paths: list[str] = []

    def on_req(req: Any) -> None:
        if req.url.startswith(origin):
            paths.append(urlsplit(req.url).path)

    page.on("request", on_req)
    try:
        page.reload(wait_until="networkidle", timeout=10000)
        if page.url != expected_url:
            raise AssertionError(f"Address changed on reload ({label}): expected {expected_url}, got {page.url}")
        page.locator(LOGIN_INPUT).wait_for(state="visible", timeout=10000)
        _assert_session_choice(page, expected_id, secrets, label)
        _check_no_token_leak(page, secrets, label)
        return paths
    finally:
        page.remove_listener("request", on_req)


def _rename_workspace(page: Page, expected_port: int, new_name: str, expected_rev: int) -> dict[str, Any]:
    _assert_local_origin(page.url, expected_port)
    name_inp = page.get_by_label(re.compile(r"^(tên workspace|workspace name)$", re.I))
    if not name_inp.is_visible():
        page.get_by_role("button", name=re.compile(r"^(đổi tên|rename|đổi tên workspace)$", re.I)).click()
        name_inp.wait_for(state="visible", timeout=5000)
    form = name_inp.locator("xpath=ancestor::form[1]")
    name_inp.fill(new_name)
    with page.expect_response(
        lambda r: urlsplit(r.url).path == "/v1/admin/workspace" and r.request.method == "PUT", timeout=10000
    ) as info:
        form.locator('button[type="submit"]').click()
    resp = info.value
    payload = resp.request.post_data_json
    if not isinstance(payload, dict) or payload.get("name") != new_name or payload.get("revision") != expected_rev:
        raise AssertionError(f"PUT /v1/admin/workspace payload mismatch (expected rev {expected_rev})")
    if resp.status != 200:
        raise AssertionError(f"PUT /v1/admin/workspace returned HTTP {resp.status}")
    body = resp.json()
    if body.get("name") != new_name or body.get("revision") != expected_rev + 1:
        raise AssertionError("PUT /v1/admin/workspace response mismatch")
    return body


def _open_admin_section(page: Page, pattern: re.Pattern[str], label: str) -> None:
    nav = page.locator("nav:visible").first
    btn = nav.get_by_role("button", name=pattern).first
    expect(btn).to_be_visible(timeout=10000)
    btn.click()
    page.wait_for_load_state("networkidle", timeout=10000)
    expect(btn).to_have_attribute("aria-current", "page", timeout=5000)
    _check_no_overflow(page, label)


def _check_management_nav_and_archive(page: Page, label: str, *, expect_core_guarded: bool) -> None:
    nav = page.locator("nav:visible").first
    for pattern in (NAV_OVERVIEW_LABEL, NAV_WORKSPACES_LABEL, NAV_SERVICES_LABEL, NAV_DISCOVERY_LABEL):
        expect(nav.get_by_role("button", name=pattern).first).to_be_visible(timeout=10000)
    _open_admin_section(page, NAV_SERVICES_LABEL, f"{label}-services")
    if expect_core_guarded:
        for svc in CORE_SERVICES:
            row = page.locator("table tbody tr", has_text=svc).first
            expect(row).to_be_visible(timeout=10000)
            expect(row.get_by_role("button", name=BTN_ARCHIVE_LABEL)).to_have_count(0)
    # Verify Archived tab renders cleanly and exposes no unexpected errors.
    archived_tab = page.get_by_role("tab", name=TAB_ARCHIVED_LABEL).first
    if archived_tab.count() and archived_tab.is_visible():
        archived_tab.click()
        page.wait_for_load_state("networkidle", timeout=5000)
        all_tab = page.get_by_role("tab", name=re.compile(r"(tất cả|all)", re.I)).first
        if all_tab.count() and all_tab.is_visible():
            all_tab.click()


def _ensure_edu_endpoint(page: Page, browser_port: int, edu_origin: str, edu_port: int, token: str) -> None:
    _assert_local_origin(page.url, browser_port)
    if not _has_edu_endpoint(page, edu_origin, edu_port, token):
        card = page.get_by_test_id("education-suggested-services").get_by_text(EDU_SERVICE, exact=True).locator("../..")
        card.get_by_role("button", name=re.compile(r"^(thêm|add)$", re.I)).click()
        dialog = page.get_by_role("dialog")
        dialog.wait_for(state="visible", timeout=5000)
        expect(dialog.get_by_label(re.compile(r"^(tên service|service name)\b", re.I))).to_have_value(EDU_SERVICE)
        expect(dialog.get_by_label(re.compile(r"^(phương thức|method)\b", re.I))).to_have_value("GET")
        expect(dialog.get_by_label(re.compile(r"^(đường dẫn route|route)\b", re.I))).to_have_value(EDU_ROUTE)
        dialog.get_by_label(re.compile(r"p95", re.I)).fill("300")
        dialog.get_by_label(re.compile(r"(tỷ lệ lỗi|error rate)", re.I)).fill("1")
        with page.expect_response(
            lambda r: urlsplit(r.url).path == f"{EDU_PREFIX}/v1/admin/endpoints" and r.request.method == "POST",
            timeout=10000,
        ) as info:
            dialog.locator('button[type="submit"]').click()
        if info.value.status not in (200, 201):
            raise AssertionError(f"POST {EDU_PREFIX}/v1/admin/endpoints returned HTTP {info.value.status}")
        dialog.wait_for(state="hidden", timeout=10000)
    if not _has_edu_endpoint(page, edu_origin, edu_port, token):
        raise AssertionError(f"Endpoint GET {EDU_SERVICE} {EDU_ROUTE} not persisted in /v1/admin/endpoints")
    row = page.locator("table tbody tr", has_text=EDU_SERVICE).filter(has_text=EDU_ROUTE)
    expect(row.first).to_be_visible(timeout=10000)
    if "GET" not in row.first.inner_text().upper():
        raise AssertionError(f"Expected GET method for {EDU_SERVICE} {EDU_ROUTE}")


def _run_checks(cfg: dict[str, dict[str, Any]], secrets: set[str], out_dir: Path) -> dict[str, Any]:
    ecom, edu = cfg["ecommerce"], cfg["education"]
    _assert_local_origin(ecom["origin"], ecom["port"])
    _assert_local_origin(edu["origin"], edu["port"])
    if ecom["port"] == edu["port"]:
        raise AssertionError("Ecommerce and Education must use distinct ports")

    ecom_auth = _fetch_auth_config(ecom["origin"], "ecommerce", ecom["port"])
    ecom_ws = ecom_auth["workspace"]
    ecom_feed_off = ecom_auth.get("commerce_feed_configured") is False
    ecom_mgmt = ecom_auth.get("management_enabled") is True
    edu_auth = _fetch_auth_config(edu["origin"], "education", edu["port"])
    edu_mgmt = edu_auth.get("management_enabled") is True
    out_dir.mkdir(parents=True, exist_ok=True)
    page_errors: list[str] = []
    console_errors: list[str] = []
    http_errors: list[str] = []
    results: dict[str, Any] = {"checks": {}, "screenshots": []}

    def track(page: Page, label: list[str]) -> None:
        page.on("pageerror", lambda e: page_errors.append(f"{label[0]}: {_redact(str(e), secrets)}"))
        page.on("console", lambda m: console_errors.append(f"{label[0]}: {_redact(m.text, secrets)}") if m.type == "error" else None)
        page.on(
            "response",
            lambda r: http_errors.append(f"{label[0]}: {r.status} {r.request.method} {_redact(urlsplit(r.url).path, secrets)}")
            if r.status >= 400
            else None,
        )

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        edu_origin_requests: list[str] = []

        def guard_edu_origin(page: Page, label: list[str]) -> None:
            page.on(
                "request",
                lambda r: edu_origin_requests.append(f"{label[0]}: {urlsplit(r.url).path}")
                if r.url.startswith(edu["origin"])
                else None,
            )

        def assert_edu_prefix(paths: list[str], api_prefix: str, label: str) -> None:
            if "/ui/auth-config" not in paths:
                raise AssertionError(f"Shared catalog /ui/auth-config not fetched ({label})")
            if f"{EDU_PREFIX}/ui/auth-config" not in paths:
                raise AssertionError(f"Prefixed {EDU_PREFIX}/ui/auth-config not fetched ({label})")
            if not any(path.startswith(f"{EDU_PREFIX}{api_prefix}") for path in paths):
                raise AssertionError(f"Missing prefixed {EDU_PREFIX}{api_prefix}* request ({label})")
            unprefixed = [path for path in paths if path.startswith(("/v1/admin/", "/v1/operations/"))]
            if unprefixed:
                raise AssertionError(f"Unexpected unprefixed API request in Education ({label}): {sorted(set(unprefixed))}")

        try:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            label = ["ecommerce-admin"]
            track(page, label)
            guard_edu_origin(page, label)
            admin_start_url = f"{ecom['origin']}/ui/admin/?lang=vi"
            page.goto(admin_start_url, wait_until="networkidle")
            _login(page, ecom["admin"], ecom["port"])
            if ecom_mgmt:
                _check_management_nav_and_archive(page, "ecommerce-admin", expect_core_guarded=True)
                _open_admin_section(page, NAV_WORKSPACES_LABEL, "ecommerce-admin-workspaces")
                expect(page.get_by_test_id("workspace-settings-card")).to_be_visible(timeout=10000)
                results["checks"]["ecommerce_management_enabled"] = True
            else:
                for svc in CORE_SERVICES:
                    expect(page.get_by_text(svc).first).to_be_visible(timeout=10000)
            _check_no_overflow(page, "ecommerce-admin")
            results["checks"]["ecommerce_core_services"] = list(CORE_SERVICES)

            orig = ecom_ws["name"]
            base = orig.removesuffix(" (QA)")
            target_name = f"{base} (QA)" if orig == base else base
            renamed = _rename_workspace(page, ecom["port"], target_name, ecom_ws["revision"])
            page.reload(wait_until="networkidle")
            if page.locator(LOGIN_INPUT).is_visible():
                _login(page, ecom["admin"], ecom["port"])
            if ecom_mgmt:
                _open_admin_section(page, NAV_WORKSPACES_LABEL, "ecommerce-admin-workspaces-reload")
            expect(page.get_by_text(target_name).first).to_be_visible(timeout=10000)
            persisted = _fetch_auth_config(ecom["origin"], "ecommerce", ecom["port"])["workspace"]
            if persisted["name"] != target_name or persisted["revision"] != renamed["revision"]:
                raise AssertionError("Renamed workspace did not persist after reload")
            page.screenshot(path=str(out_dir / "ecommerce-admin-renamed.png"), full_page=True)
            results["screenshots"].append("ecommerce-admin-renamed.png")
            results["checks"]["rename_persisted"] = {"from": ecom_ws["revision"], "to": persisted["revision"]}
            _rename_workspace(page, ecom["port"], orig, persisted["revision"])

            _switch_workspace(page, "ecommerce", "education", secrets, "admin-ecom-to-edu")
            admin_reload_paths = _assert_reload_retains_choice(page, admin_start_url, "education", secrets, "admin-edu-reload")
            results["checks"]["admin_switch_isolated"] = True

            label[0] = "education-admin"
            edu_admin_paths: list[str] = list(admin_reload_paths)
            ecom_token_leaks: list[str] = []

            def on_edu_admin_req(req: Any) -> None:
                if req.url.startswith(ecom["origin"]):
                    path = urlsplit(req.url).path
                    edu_admin_paths.append(path)
                    auth = req.headers.get("authorization", "")
                    if path.startswith(EDU_PREFIX) and auth in (f"Bearer {ecom['admin']}", f"Bearer {ecom['op']}"):
                        ecom_token_leaks.append(path)

            page.on("request", on_edu_admin_req)
            _login(page, edu["admin"], ecom["port"])
            _visible_workspace_trigger(page, "education-admin")
            if edu_mgmt:
                _check_management_nav_and_archive(page, "education-admin", expect_core_guarded=False)
                results["checks"]["education_management_enabled"] = True
            _ensure_edu_endpoint(page, ecom["port"], edu["origin"], edu["port"], edu["admin"])
            assert_edu_prefix(edu_admin_paths, "/v1/admin/", "education-admin")
            if ecom_token_leaks:
                raise AssertionError(f"Ecommerce token sent to Education prefix: {ecom_token_leaks}")
            edu_text = page.locator("main").inner_text()
            if any(svc in edu_text for svc in CORE_SERVICES):
                raise AssertionError("Ecommerce core service appeared in Education Admin")
            _check_no_overflow(page, "education-admin")
            page.screenshot(path=str(out_dir / "education-admin.png"), full_page=True)
            results["screenshots"].append("education-admin.png")
            results["checks"]["education_endpoint"] = f"GET {EDU_SERVICE} {EDU_ROUTE}"
            page.remove_listener("request", on_edu_admin_req)
            ctx.close()

            ops_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            ops = ops_ctx.new_page()
            ops_label = ["ecommerce-ops"]
            track(ops, ops_label)
            guard_edu_origin(ops, ops_label)
            forbidden_seen: list[str] = []
            ops_ws_statuses: list[int] = []

            def on_ecom_ops_req(req: Any) -> None:
                if ops_label[0] == "ecommerce-ops" and req.url.startswith(ecom["origin"]):
                    path = urlsplit(req.url).path
                    if path in FORBIDDEN_FEED_PATHS or path.startswith("/v1/observability/"):
                        forbidden_seen.append(path)

            def on_ecom_ops_resp(resp: Any) -> None:
                if ops_label[0] == "ecommerce-ops" and resp.url.startswith(ecom["origin"]):
                    if resp.request.method == "GET" and urlsplit(resp.url).path == OPS_WORKSPACE_PATH:
                        ops_ws_statuses.append(resp.status)

            ops.on("request", on_ecom_ops_req)
            ops.on("response", on_ecom_ops_resp)
            ops_start_url = f"{ecom['origin']}/ui/"
            ops.goto(ops_start_url, wait_until="networkidle")
            _login(ops, ecom["op"], ecom["port"])
            ecom_ops_text = ops.locator("main").inner_text()
            if EDU_SERVICE in ecom_ops_text or EDU_ROUTE in ecom_ops_text:
                raise AssertionError("Education endpoint leaked into Ecommerce Operations")
            if ecom_feed_off:
                for svc in CORE_SERVICES:
                    expect(ops.locator("main").get_by_text(svc).first).to_be_visible(timeout=10000)
                if forbidden_seen:
                    raise AssertionError(f"Ecommerce polled disabled feed endpoints: {sorted(set(forbidden_seen))}")
                if 200 not in ops_ws_statuses:
                    raise AssertionError(f"Ecommerce Ops did not receive HTTP 200 from GET {OPS_WORKSPACE_PATH}")
                results["checks"]["ecommerce_ops_workspace_mode"] = True
            _check_no_overflow(ops, "ecommerce-ops")
            _assert_no_admin_settings_on_ops(ops, "ecommerce-ops")
            _visible_workspace_trigger(ops, "ecommerce-ops")
            ops.screenshot(path=str(out_dir / "ecommerce-ops.png"), full_page=True)
            results["screenshots"].append("ecommerce-ops.png")

            _switch_workspace(ops, "ecommerce", "education", secrets, "ops-ecom-to-edu")
            ops_reload_paths = _assert_reload_retains_choice(ops, ops_start_url, "education", secrets, "ops-edu-reload")
            results["checks"]["ops_switch_isolated"] = True

            ops_label[0] = "education-ops"
            edu_ops_paths: list[str] = list(ops_reload_paths)
            ops_ecom_leaks: list[str] = []

            def on_edu_ops_req(req: Any) -> None:
                if req.url.startswith(ecom["origin"]):
                    path = urlsplit(req.url).path
                    edu_ops_paths.append(path)
                    auth = req.headers.get("authorization", "")
                    if path.startswith(EDU_PREFIX) and auth in (f"Bearer {ecom['admin']}", f"Bearer {ecom['op']}"):
                        ops_ecom_leaks.append(path)

            ops.on("request", on_edu_ops_req)
            _login(ops, edu["op"], ecom["port"])
            # App loads lazily after login. Wait for a real result before auditing the requests.
            if edu_auth.get("workspace_operations_enabled"):
                dashboard = ops.get_by_test_id("workspace-operations")
                expect(dashboard.get_by_text(EDU_SERVICE, exact=True).first).to_be_visible(timeout=10000)
            else:
                expect(ops.get_by_test_id("external-incidents-section")).to_be_visible(timeout=10000)
            assert_edu_prefix(edu_ops_paths, "/v1/operations/", "education-ops")
            if ops_ecom_leaks:
                raise AssertionError(f"Ecommerce token sent to Education prefix: {ops_ecom_leaks}")
            _assert_no_admin_settings_on_ops(ops, "education-ops")
            _visible_workspace_trigger(ops, "education-ops")
            results["checks"]["no_admin_settings_on_ops"] = True
            edu_ops_text = ops.locator("main").inner_text()
            if any(svc in edu_ops_text for svc in CORE_SERVICES):
                raise AssertionError("Ecommerce core service leaked into Education Operations")
            if edu_auth.get("workspace_operations_enabled"):
                nav = ops.locator("nav:visible").first.get_by_role("button")
                expect(nav).to_have_count(6)
                for index in (1, 2, 3, 4, 5, 0):
                    nav.nth(index).click()
                    expect(nav.nth(index)).to_have_attribute("aria-current", "page")
                    if index == 1:
                        expect(ops.get_by_test_id("external-incidents-section")).to_be_visible()
                    elif index == 2:
                        expect(ops.get_by_role("combobox", name="Endpoint", exact=True)).to_be_visible()
                    else:
                        expect(dashboard).to_be_visible()
                    _check_no_overflow(ops, f"education-section-{index}")
                results["checks"]["education_operations_sections"] = 6
            _check_no_overflow(ops, "education-ops")
            ops.screenshot(path=str(out_dir / "education-ops.png"), full_page=True)
            results["screenshots"].append("education-ops.png")
            results["checks"]["operations_isolated"] = True
            results["checks"]["same_origin_edu_prefix"] = EDU_PREFIX
            results["checks"]["reload_retains_choice_clears_auth"] = True
            ops.remove_listener("request", on_edu_ops_req)
            ops_ctx.close()
            if edu_origin_requests:
                raise AssertionError(f"Browser sent requests directly to Education origin: {edu_origin_requests}")
        finally:
            browser.close()

    results.update(page_errors=page_errors, console_errors=console_errors, http_errors=http_errors)
    summary = json.dumps(results, ensure_ascii=False, indent=2)
    _assert_no_secret(summary, secrets, "summary.json")
    (out_dir / "summary.json").write_text(summary + "\n", encoding="utf-8")
    if page_errors or console_errors or http_errors:
        raise AssertionError(
            f"Unexpected browser errors (page={len(page_errors)}, console={len(console_errors)}, http={len(http_errors)}): "
            + "; ".join(page_errors + console_errors + http_errors)
        )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify isolated Ecommerce and Education workspaces.")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    secrets: set[str] = set()
    try:
        cfg, secrets = _load_config(args.config)
        results = _run_checks(cfg, secrets, args.out)
    except Exception as exc:
        print(f"FAILED: {type(exc).__name__}: {_redact(str(exc), secrets)}", file=sys.stderr)
        return 1
    print(f"PASS: {len(results['checks'])} checks, {len(results['screenshots'])} screenshots -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
