#!/usr/bin/env python3
"""Chromium acceptance check for isolated Ecommerce and Education workspaces.

Runs against two already-running local SentinelOps servers described by a JSON
config file. Never starts services and never prints secret tokens.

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
from typing import Any
from urllib.parse import urlsplit
from urllib.request import urlopen

from playwright.sync_api import Page, expect, sync_playwright

CORE_SERVICES = ("checkout-service", "payment-service", "inventory-service")
EDU_SERVICE = "tuition-service"
EDU_ROUTE = "/v1/tuition/estimate"
WORKSPACES = ("ecommerce", "education")
LOGIN_INPUT_SELECTOR = 'input[aria-label="API access token"]'


def _load_config(path: Path) -> tuple[dict[str, dict[str, Any]], set[str]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Config JSON must be an object")
    parsed: dict[str, dict[str, Any]] = {}
    secrets: set[str] = set()
    for key in WORKSPACES:
        entry = raw.get(key)
        if not isinstance(entry, dict):
            raise ValueError(f"Missing workspace config: {key}")
        port = entry.get("port")
        admin = entry.get("admin")
        op = entry.get("op")
        if type(port) is not int or not (1 <= port <= 65535):
            raise ValueError(f"Invalid port for workspace: {key}")
        if not isinstance(admin, str) or not admin:
            raise ValueError(f"Missing admin token for workspace: {key}")
        if not isinstance(op, str) or not op:
            raise ValueError(f"Missing op token for workspace: {key}")
        parsed[key] = {"port": port, "admin": admin, "op": op, "origin": f"http://127.0.0.1:{port}"}
        secrets.add(admin)
        secrets.add(op)
    if parsed["ecommerce"]["port"] == parsed["education"]["port"]:
        raise ValueError("Ecommerce and Education must use distinct ports")
    return parsed, secrets


def _assert_no_secret(value: str, secrets: set[str], label: str) -> None:
    for secret in secrets:
        if secret and secret in value:
            raise AssertionError(f"Secret leaked in {label}")


def _fetch_auth_config(origin: str) -> dict[str, Any]:
    with urlopen(f"{origin}/ui/auth-config", timeout=10) as resp:
        if resp.status != 200:
            raise AssertionError(f"{origin}/ui/auth-config returned HTTP {resp.status}")
        return json.loads(resp.read().decode("utf-8"))


def _validate_auth_config(cfg: dict[str, Any], expected_id: str, expected_port: int) -> dict[str, Any]:
    ws = cfg.get("workspace")
    if not isinstance(ws, dict):
        raise AssertionError(f"{expected_id}: /ui/auth-config missing workspace object")
    for field in ("id", "name", "kind", "port", "revision"):
        if field not in ws:
            raise AssertionError(f"{expected_id}: workspace missing field {field}")
    if ws["id"] != expected_id:
        raise AssertionError(f"{expected_id}: workspace.id mismatch ({ws['id']!r})")
    if ws["port"] != expected_port:
        raise AssertionError(f"{expected_id}: workspace.port mismatch ({ws['port']!r})")
    if not isinstance(ws["name"], str) or not ws["name"].strip():
        raise AssertionError(f"{expected_id}: workspace.name must be non-empty")
    if type(ws["revision"]) is not int or ws["revision"] < 1:
        raise AssertionError(f"{expected_id}: workspace.revision must be int >= 1")
    listing = cfg.get("workspaces")
    if not isinstance(listing, list) or len(listing) < 2:
        raise AssertionError(f"{expected_id}: /ui/auth-config workspaces must list both workspaces")
    ids = {item.get("id") for item in listing if isinstance(item, dict)}
    if not set(WORKSPACES).issubset(ids):
        raise AssertionError(f"{expected_id}: workspaces missing expected ids ({sorted(ids)})")
    return ws


def _login_input(page: Page):
    return (
        page.locator(LOGIN_INPUT_SELECTOR)
        .or_(page.get_by_label(re.compile(r"api access token", re.I)))
        .or_(page.locator('form input[type="password"]'))
        .first
    )


def _manual_login(page: Page, token: str) -> None:
    inp = _login_input(page)
    inp.wait_for(state="visible", timeout=10000)
    form = inp.locator("xpath=ancestor::form[1]")
    inp.fill(token)
    submit = form.locator('button[type="submit"]').first
    if submit.count() > 0:
        submit.click()
    else:
        form.press("Enter")
    inp.wait_for(state="hidden", timeout=10000)
    page.wait_for_load_state("networkidle", timeout=10000)


def _workspace_select(page: Page):
    return (
        page.get_by_label(re.compile(r"workspace", re.I))
        .locator("xpath=self::select")
        .or_(page.locator('select[aria-label*="workspace" i], select[name*="workspace" i]'))
        .first
    )


def _select_workspace(page: Page, target_id: str, target_port: int, target_name: str) -> None:
    select = _workspace_select(page)
    select.wait_for(state="visible", timeout=10000)
    options = select.evaluate(
        "el => Array.from(el.options).map(o => ({value: o.value, label: (o.textContent || '').trim()}))"
    )
    chosen = None
    for matcher in (
        lambda o: o["value"] == target_id,
        lambda o: f":{target_port}" in o["value"],
        lambda o: target_name.lower() in o["label"].lower(),
        lambda o: target_id.lower() in o["label"].lower(),
    ):
        chosen = next((o for o in options if matcher(o)), None)
        if chosen:
            break
    if not chosen:
        raise AssertionError(f"Workspace selector has no option for {target_id} (port {target_port})")
    select.select_option(value=chosen["value"])


def _check_origin_storage_and_url(page: Page, secrets: set[str], label: str) -> None:
    _assert_no_secret(page.url, secrets, f"url:{label}")
    parsed = urlsplit(page.url)
    for forbidden in ("token=", "access_token=", "authorization="):
        if forbidden in parsed.query.lower() or forbidden in parsed.fragment.lower():
            raise AssertionError(f"Token-like parameter in URL at {label}")
    storage = page.evaluate(
        """() => ({
            local: Object.entries(window.localStorage || {}),
            session: Object.entries(window.sessionStorage || {}),
        })"""
    )
    for store_name in ("local", "session"):
        for key, value in storage[store_name]:
            _assert_no_secret(f"{key}={value}", secrets, f"{store_name}Storage:{label}")
    for cookie in page.context.cookies([page.url]):
        _assert_no_secret(f"{cookie.get('name', '')}={cookie.get('value', '')}", secrets, f"cookie:{label}")


def _verify_switch_clears_session(
    page: Page,
    *,
    target_id: str,
    target_origin: str,
    target_port: int,
    target_name: str,
    secrets: set[str],
    label: str,
) -> None:
    dest_auth_headers: list[str] = []

    def on_request(req: Any) -> None:
        if req.url.startswith(target_origin):
            for header, val in req.headers.items():
                _assert_no_secret(val, secrets, f"header:{header}:{label}")
                if header == "authorization" and val:
                    dest_auth_headers.append(header)

    page.on("request", on_request)
    try:
        with page.expect_navigation(url=re.compile(rf"^{re.escape(target_origin)}"), timeout=10000):
            _select_workspace(page, target_id, target_port, target_name)
        page.wait_for_load_state("networkidle", timeout=10000)
        _login_input(page).wait_for(state="visible", timeout=10000)
        if dest_auth_headers:
            raise AssertionError(f"Authorization header sent to {target_origin} before login ({label})")
        _check_origin_storage_and_url(page, secrets, label)
    finally:
        page.remove_listener("request", on_request)


def _rename_workspace_via_ui(page: Page, new_name: str, expected_rev: int) -> dict[str, Any]:
    name_input_re = re.compile(r"(tên workspace|workspace name|đổi tên workspace|tên không gian)", re.I)
    inp = page.get_by_label(name_input_re).first
    scope = page
    if inp.count() == 0 or not inp.is_visible():
        trigger = page.get_by_role(
            "button",
            name=re.compile(r"(đổi tên|rename|cài đặt workspace|workspace settings|sửa tên)", re.I),
        ).first
        trigger.wait_for(state="visible", timeout=10000)
        trigger.click()
        dialog = page.get_by_role("dialog")
        if dialog.count() > 0 and dialog.first.is_visible():
            scope = dialog.first
            cand = scope.get_by_label(name_input_re).first
            inp = cand if cand.count() > 0 else scope.locator('input[type="text"], input:not([type])').first
        else:
            inp = page.get_by_label(name_input_re).first
    inp.wait_for(state="visible", timeout=5000)
    form = inp.locator("xpath=ancestor::form[1]")
    if form.count() > 0:
        submit = form.locator('button[type="submit"]').first
    else:
        submit = scope.get_by_role("button", name=re.compile(r"^(lưu|save|đổi tên|rename|cập nhật|update)", re.I)).first

    inp.fill(new_name)
    with page.expect_response(
        lambda r: urlsplit(r.url).path == "/v1/admin/workspace" and r.request.method == "PUT",
        timeout=10000,
    ) as resp_info:
        submit.click()
    response = resp_info.value
    req_body = response.request.post_data_json
    if not isinstance(req_body, dict) or req_body.get("name") != new_name or req_body.get("revision") != expected_rev:
        raise AssertionError(
            f"PUT /v1/admin/workspace body mismatch: expected name/rev ({new_name!r}, {expected_rev}), got {req_body!r}"
        )
    if response.status != 200:
        raise AssertionError(f"PUT /v1/admin/workspace returned HTTP {response.status}")
    body = response.json()
    if body.get("name") != new_name or body.get("revision") != expected_rev + 1:
        raise AssertionError(f"PUT /v1/admin/workspace response mismatch: {body!r}")
    return body


def _ensure_education_endpoint(page: Page) -> None:
    row = page.locator("tr", has_text=EDU_SERVICE).filter(has_text=EDU_ROUTE)
    if row.count() > 0 and row.first.is_visible():
        return
    add_btn = page.get_by_role(
        "button", name=re.compile(r"^(thêm endpoint|add endpoint|thêm dịch vụ|add service)$", re.I)
    ).first
    add_btn.wait_for(state="visible", timeout=10000)
    add_btn.click()

    dialog = page.get_by_role("dialog").first
    dialog.wait_for(state="visible", timeout=5000)
    dialog.get_by_label(re.compile(r"^(tên service|service name|tên dịch vụ)\b", re.I)).first.fill(EDU_SERVICE)
    dialog.get_by_label(re.compile(r"^(phương thức|method)\b", re.I)).first.select_option("GET")
    dialog.get_by_label(re.compile(r"^(đường dẫn|route)\b", re.I)).first.fill(EDU_ROUTE)
    p95 = dialog.get_by_label(re.compile(r"p95", re.I)).first
    if p95.count() > 0 and not p95.input_value().strip():
        p95.fill("300")
    err = dialog.get_by_label(re.compile(r"(tỷ lệ lỗi|error rate)", re.I)).first
    if err.count() > 0 and not err.input_value().strip():
        err.fill("1")
    dialog.locator('button[type="submit"]').first.click()
    dialog.wait_for(state="hidden", timeout=10000)
    row.first.wait_for(state="visible", timeout=10000)
    if "GET" not in row.first.inner_text().upper():
        raise AssertionError(f"Expected GET method on {EDU_SERVICE} {EDU_ROUTE}")


def _run_checks(cfg: dict[str, dict[str, Any]], secrets: set[str], out_dir: Path) -> dict[str, Any]:
    ecom = cfg["ecommerce"]
    edu = cfg["education"]
    out_dir.mkdir(parents=True, exist_ok=True)

    ecom_ws = _validate_auth_config(_fetch_auth_config(ecom["origin"]), "ecommerce", ecom["port"])
    edu_ws = _validate_auth_config(_fetch_auth_config(edu["origin"]), "education", edu["port"])

    page_errors: list[str] = []
    console_errors: list[str] = []
    results: dict[str, Any] = {"checks": {}, "screenshots": []}

    def attach_error_hooks(page: Page, active_label: list[str]) -> None:
        page.on("pageerror", lambda err: page_errors.append(f"{active_label[0]}: {err}"))
        page.on(
            "console",
            lambda msg: console_errors.append(f"{active_label[0]}: {msg.text}") if msg.type == "error" else None,
        )

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            # 1. Ecommerce Admin: 3 core services, rename + reload persistence, switch isolation.
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            admin_label = ["ecommerce-admin"]
            attach_error_hooks(page, admin_label)
            page.goto(f"{ecom['origin']}/ui/admin/?lang=vi", wait_until="networkidle")
            _manual_login(page, ecom["admin"])

            for svc in CORE_SERVICES:
                expect(page.get_by_text(svc).first).to_be_visible(timeout=10000)
            results["checks"]["ecommerce_admin_core_services"] = list(CORE_SERVICES)

            orig_name = ecom_ws["name"]
            base_name = orig_name.removesuffix(" (QA)")
            renamed_name = f"{base_name} (QA)" if orig_name == base_name else base_name
            renamed = _rename_workspace_via_ui(page, renamed_name, ecom_ws["revision"])

            page.reload(wait_until="networkidle")
            if _login_input(page).is_visible():
                _manual_login(page, ecom["admin"])
            expect(page.get_by_text(renamed_name).first).to_be_visible(timeout=10000)
            after_reload = _validate_auth_config(_fetch_auth_config(ecom["origin"]), "ecommerce", ecom["port"])
            if after_reload["name"] != renamed_name or after_reload["revision"] != renamed["revision"]:
                raise AssertionError("Renamed workspace name/revision did not persist after reload")
            shot = out_dir / "ecommerce-admin-renamed.png"
            page.screenshot(path=str(shot), full_page=True)
            results["screenshots"].append(shot.name)
            results["checks"]["workspace_rename_persisted"] = {
                "from_revision": ecom_ws["revision"],
                "to_revision": after_reload["revision"],
                "name": renamed_name,
            }

            # Restore original name so repeated runs stay idempotent.
            _rename_workspace_via_ui(page, orig_name, after_reload["revision"])
            ecom_ws = _validate_auth_config(_fetch_auth_config(ecom["origin"]), "ecommerce", ecom["port"])

            # Switch from Ecommerce Admin -> Education must require login and leak no token.
            _verify_switch_clears_session(
                page,
                target_id="education",
                target_origin=edu["origin"],
                target_port=edu["port"],
                target_name=edu_ws["name"],
                secrets=secrets,
                label="admin-ecom-to-edu",
            )
            results["checks"]["admin_switch_requires_relogin_no_leak"] = True

            # 2. Education Admin: configure GET tuition-service /v1/tuition/estimate, no core services leaked.
            admin_label[0] = "education-admin"
            if not urlsplit(page.url).path.startswith("/ui/admin"):
                page.goto(f"{edu['origin']}/ui/admin/?lang=vi", wait_until="networkidle")
            _manual_login(page, edu["admin"])
            _ensure_education_endpoint(page)
            edu_text = page.locator("main").inner_text() if page.locator("main").count() > 0 else page.content()
            for svc in CORE_SERVICES:
                if svc in edu_text:
                    raise AssertionError(f"Ecommerce core service {svc} appeared in Education Admin")
            shot = out_dir / "education-admin.png"
            page.screenshot(path=str(shot), full_page=True)
            results["screenshots"].append(shot.name)
            results["checks"]["education_admin_endpoint"] = f"GET {EDU_SERVICE} {EDU_ROUTE}"
            ctx.close()

            # 3. Ecommerce Operations: no Education service/route leakage, switch clears session.
            ops_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            ops_page = ops_ctx.new_page()
            ops_label = ["ecommerce-ops"]
            attach_error_hooks(ops_page, ops_label)
            ops_page.goto(f"{ecom['origin']}/ui/", wait_until="networkidle")
            _manual_login(ops_page, ecom["op"])
            ops_ecom_text = ops_page.locator("main").inner_text()
            if EDU_SERVICE in ops_ecom_text or EDU_ROUTE in ops_ecom_text:
                raise AssertionError("Education endpoint leaked into Ecommerce Operations")
            shot = out_dir / "ecommerce-ops.png"
            ops_page.screenshot(path=str(shot), full_page=True)
            results["screenshots"].append(shot.name)

            _verify_switch_clears_session(
                ops_page,
                target_id="education",
                target_origin=edu["origin"],
                target_port=edu["port"],
                target_name=edu_ws["name"],
                secrets=secrets,
                label="ops-ecom-to-edu",
            )
            results["checks"]["ops_switch_requires_relogin_no_leak"] = True

            # 4. Education Operations: no Ecommerce core services leaked.
            ops_label[0] = "education-ops"
            _manual_login(ops_page, edu["op"])
            ops_edu_text = ops_page.locator("main").inner_text()
            for svc in CORE_SERVICES:
                if svc in ops_edu_text:
                    raise AssertionError(f"Ecommerce core service {svc} leaked into Education Operations")
            shot = out_dir / "education-ops.png"
            ops_page.screenshot(path=str(shot), full_page=True)
            results["screenshots"].append(shot.name)
            results["checks"]["operations_isolated"] = True
            ops_ctx.close()
        finally:
            browser.close()

    if page_errors:
        raise AssertionError(f"Unexpected page errors: {'; '.join(page_errors)}")
    results["console_errors"] = console_errors
    summary_text = json.dumps(results, ensure_ascii=False, indent=2)
    _assert_no_secret(summary_text, secrets, "summary.json")
    (out_dir / "summary.json").write_text(summary_text + "\n", encoding="utf-8")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify isolated Ecommerce and Education workspaces in Chromium.")
    parser.add_argument("--config", required=True, type=Path, help="Path to JSON config with ecommerce/education ports and tokens.")
    parser.add_argument("--out", required=True, type=Path, help="Directory for screenshots and summary.json.")
    args = parser.parse_args()

    cfg, secrets = _load_config(args.config)
    try:
        results = _run_checks(cfg, secrets, args.out)
    except Exception as exc:
        message = str(exc)
        for secret in secrets:
            if secret:
                message = message.replace(secret, "[REDACTED]")
        print(f"FAILED: {type(exc).__name__}: {message}", file=sys.stderr)
        return 1
    print(f"PASS: {len(results['checks'])} checks, {len(results['screenshots'])} screenshots -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
