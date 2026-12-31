#!/usr/bin/env python3
"""Playwright smoke check for unified Workspace Admin management (local only).

Config JSON shape (same as check-workspaces.py):
  {"ecommerce": {"port": 18001, "admin": "...", "op": "..."},
   "education": {"port": 18002, "admin": "...", "op": "..."}}

Usage:
  python web/scripts/check-management.py --config PATH [--out DIR]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import Page, expect, sync_playwright

CORE_SERVICES = ("checkout-service", "payment-service", "inventory-service")
LOGIN_INPUT = 'input[aria-label="API access token"]'
WS_TRIGGER_LABEL = re.compile(r"(quản lý workspace|manage workspace)", re.I)
SECTIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("overview", re.compile(r"(tổng quan|overview)", re.I)),
    ("services", re.compile(r"(dịch vụ|services)", re.I)),
    ("discovery", re.compile(r"(khám phá|discovery)", re.I)),
    ("workspaces", re.compile(r"(không gian|workspaces?)", re.I)),
    ("sources", re.compile(r"(nguồn dữ liệu|sources)", re.I)),
    ("access", re.compile(r"(phân quyền|access)", re.I)),
    ("notifications", re.compile(r"(thông báo|notifications?)", re.I)),
    ("audit", re.compile(r"(nhật ký|audit)", re.I)),
)
BTN_ADD_ENDPOINT = re.compile(r"^(thêm endpoint|add endpoint)$", re.I)
BTN_EDIT = re.compile(r"^(sửa|chỉnh sửa|edit)$", re.I)
BTN_RENAME = re.compile(r"^(đổi tên|rename)$", re.I)
BTN_SAVE = re.compile(r"^(lưu|save)$", re.I)
BTN_CLOSE = re.compile(r"^(đóng|close)$", re.I)
BTN_HISTORY = re.compile(r"^(lịch sử|history)$", re.I)
BTN_VERIFY = re.compile(r"^(xác minh|kiểm tra|verify)$", re.I)
BTN_ARCHIVE = re.compile(r"^(lưu trữ|archive)$", re.I)
BTN_CONFIRM_ARCHIVE = re.compile(r"^(xác nhận lưu trữ|confirm archive)$", re.I)
BTN_RESTORE = re.compile(r"^(khôi phục|kích hoạt lại|restore|reactivate)$", re.I)
TAB_ARCHIVED = re.compile(r"(đã lưu trữ|archived)", re.I)
TAB_ALL = re.compile(r"(tất cả|all)", re.I)


def _redact(text: str, secrets: set[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text


def _assert_local_origin(url: str, expected_port: int) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.port != expected_port:
        raise AssertionError(f"Refusing non-local origin (expected 127.0.0.1:{expected_port})")
    if parsed.username or parsed.password:
        raise AssertionError("Unexpected userinfo in origin URL")


def _load_config(path: Path) -> tuple[dict[str, dict[str, Any]], set[str]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Config JSON must be an object")
    entry = raw.get("ecommerce")
    if not isinstance(entry, dict):
        raise ValueError("Missing workspace config: ecommerce")
    port, admin, op = entry.get("port"), entry.get("admin"), entry.get("op")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid port for ecommerce")
    if not isinstance(admin, str) or not admin or not isinstance(op, str) or not op:
        raise ValueError("Missing admin/op token for ecommerce")
    origin = f"http://127.0.0.1:{port}"
    _assert_local_origin(origin, port)
    secrets = {admin, op}
    result: dict[str, dict[str, Any]] = {
        "ecommerce": {"port": port, "admin": admin, "op": op, "origin": origin}
    }
    edu = raw.get("education")
    if isinstance(edu, dict):
        e_port, e_admin, e_op = edu.get("port"), edu.get("admin"), edu.get("op")
        for key in ("admin", "op"):
            val = edu.get(key)
            if isinstance(val, str) and val:
                secrets.add(val)
        if (
            type(e_port) is int
            and 1 <= e_port <= 65535
            and isinstance(e_admin, str)
            and e_admin
            and isinstance(e_op, str)
            and e_op
        ):
            result["education"] = {
                "port": e_port,
                "admin": e_admin,
                "op": e_op,
                "origin": f"http://127.0.0.1:{e_port}",
            }
    return result, secrets


def _login(page: Page, token: str, expected_port: int) -> None:
    inp = page.locator(LOGIN_INPUT)
    inp.wait_for(state="visible", timeout=10000)
    _assert_local_origin(page.url, expected_port)
    inp.fill(token)
    inp.locator("xpath=ancestor::form[1]").locator('button[type="submit"]').click()
    inp.wait_for(state="hidden", timeout=10000)
    page.wait_for_load_state("networkidle", timeout=10000)


def _check_no_overflow(page: Page, label: str) -> None:
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    if overflow > 1:
        raise AssertionError(f"Horizontal overflow at {label} ({overflow}px)")


def _open_section(page: Page, pattern: re.Pattern[str], label: str) -> None:
    nav = page.locator("nav:visible").first
    btn = nav.get_by_role("button", name=pattern).first
    expect(btn).to_be_visible(timeout=10000)
    btn.click()
    page.wait_for_load_state("networkidle", timeout=10000)
    expect(btn).to_have_attribute("aria-current", "page", timeout=5000)
    _check_no_overflow(page, label)


def _fetch_endpoint_ids(page: Page, origin: str, port: int, token: str) -> list[str]:
    _assert_local_origin(origin, port)
    resp = page.request.get(
        f"{origin}/v1/admin/endpoints?limit=100",
        max_redirects=0,
        timeout=10000,
        headers={"Authorization": f"Bearer {token}"},
    )
    if resp.status != 200:
        raise AssertionError(f"GET /v1/admin/endpoints returned HTTP {resp.status}")
    items = resp.json().get("items", [])
    return sorted(str(i.get("endpoint_id")) for i in items if isinstance(i, dict) and i.get("endpoint_id"))


def _visible_selector_trigger(page: Page, label: str):
    triggers = page.get_by_test_id("workspace-selector").locator("visible=true")
    expect(triggers).to_have_count(1, timeout=10000)
    trigger = triggers.first
    name = ((trigger.get_attribute("aria-label") or "") + " " + trigger.inner_text()).strip()
    if not WS_TRIGGER_LABEL.search(name):
        raise AssertionError(f"Unexpected workspace trigger label ({label}): {name!r}")
    return trigger


def _switch_workspace(page: Page, target_id: str, label: str) -> None:
    trigger = _visible_selector_trigger(page, label)
    before_url = page.url
    trigger.click()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_have_count(1, timeout=5000)
    target_option = dialog.get_by_test_id(f"workspace-option-{target_id}")
    expect(target_option).to_be_visible(timeout=5000)
    target_option.click()
    page.locator(LOGIN_INPUT).wait_for(state="visible", timeout=10000)
    if page.url != before_url:
        raise AssertionError(f"URL changed on switch ({label}): {before_url} -> {page.url}")


def _test_sources_toggle_and_restore(page: Page, api_prefix: str, label: str) -> dict[str, Any]:
    pref_path = f"{api_prefix}/v1/admin/preferences"
    _open_section(page, SECTIONS[4][1], f"{label}-sources")
    panel = page.get_by_test_id("preference-panel-sources")
    expect(panel).to_be_visible(timeout=10000)
    sw = panel.locator("#source-toggle-jaeger")
    expect(sw).to_be_visible(timeout=5000)
    initial = sw.is_checked()
    toggled = not initial

    sw.set_checked(toggled)
    with page.expect_response(
        lambda r: urlsplit(r.url).path == pref_path and r.request.method == "PUT",
        timeout=10000,
    ) as save_info:
        panel.get_by_role("button", name=BTN_SAVE).click()
    if save_info.value.status != 200:
        raise AssertionError(f"{label} PUT {pref_path} returned HTTP {save_info.value.status}")
    saved_val = save_info.value.json().get("preferences", {}).get("sources", {}).get("jaeger")
    if saved_val is not toggled:
        raise AssertionError(f"{label} jaeger toggle did not persist: expected {toggled}, got {saved_val!r}")

    # Re-open section to confirm server-persisted value.
    _open_section(page, SECTIONS[0][1], f"{label}-sources-bounce")
    _open_section(page, SECTIONS[4][1], f"{label}-sources-recheck")
    expect(page.locator("#source-toggle-jaeger")).to_be_checked(checked=toggled, timeout=10000)

    # Restore exact initial value.
    page.locator("#source-toggle-jaeger").set_checked(initial)
    with page.expect_response(
        lambda r: urlsplit(r.url).path == pref_path and r.request.method == "PUT",
        timeout=10000,
    ) as restore_info:
        page.get_by_test_id("preference-panel-sources").get_by_role("button", name=BTN_SAVE).click()
    if restore_info.value.status != 200:
        raise AssertionError(f"{label} restore PUT {pref_path} returned HTTP {restore_info.value.status}")
    restored_val = restore_info.value.json().get("preferences", {}).get("sources", {}).get("jaeger")
    if restored_val is not initial:
        raise AssertionError(f"{label} jaeger restore mismatch: expected {initial}, got {restored_val!r}")
    return {"initial": initial, "toggled": toggled, "restored": restored_val}


def _test_audit_expand(page: Page, api_prefix: str, label: str) -> int:
    audit_path = f"{api_prefix}/v1/admin/audit"
    with page.expect_response(
        lambda r: urlsplit(r.url).path == audit_path and r.request.method == "GET",
        timeout=10000,
    ) as audit_info:
        _open_section(page, SECTIONS[7][1], f"{label}-audit")
    if audit_info.value.status != 200:
        raise AssertionError(f"{label} GET {audit_path} returned HTTP {audit_info.value.status}")
    items = audit_info.value.json().get("items", [])
    if not isinstance(items, list) or not items:
        raise AssertionError(f"{label} audit log unexpectedly empty")
    panel = page.get_by_test_id("preference-panel-audit")
    first_btn = panel.locator("button[aria-expanded]").first
    expect(first_btn).to_be_visible(timeout=5000)
    expect(first_btn).to_have_attribute("aria-expanded", "false")
    first_btn.click()
    expect(first_btn).to_have_attribute("aria-expanded", "true")
    expect(panel.locator("pre").first).to_be_visible(timeout=5000)
    return len(items)


def _test_space_rename_archive_restore(
    page: Page,
    api_prefix: str,
    child_id: str,
    original_name: str,
    label: str,
) -> dict[str, Any]:
    spaces_path = f"{api_prefix}/v1/admin/spaces/{child_id}"
    _open_section(page, SECTIONS[3][1], f"{label}-spaces-crud")
    panel = page.get_by_test_id("spaces-panel")
    row = panel.locator("li", has_text=child_id).first
    expect(row).to_be_visible(timeout=10000)

    renamed = f"{original_name} R"
    row.get_by_role("button", name=BTN_RENAME).click()
    edit_form = panel.locator("li form").first
    name_inp = edit_form.locator('input[type="text"]').first
    expect(name_inp).to_be_visible(timeout=5000)
    name_inp.fill(renamed)
    with page.expect_response(
        lambda r: urlsplit(r.url).path == spaces_path and r.request.method == "PUT",
        timeout=10000,
    ) as ren_info:
        edit_form.locator('button[type="submit"]').click()
    if ren_info.value.status != 200 or ren_info.value.json().get("name") != renamed:
        raise AssertionError(f"{label} rename space failed (HTTP {ren_info.value.status})")
    expect(panel.get_by_text(renamed, exact=True)).to_be_visible(timeout=5000)

    # Archive child space.
    row = panel.locator("li", has_text=child_id).first
    row.get_by_role("button", name=BTN_ARCHIVE).click()
    dialog = page.get_by_role("dialog")
    if dialog.count() > 0 and dialog.first.is_visible():
        with page.expect_response(
            lambda r: urlsplit(r.url).path == spaces_path and r.request.method == "PUT",
            timeout=10000,
        ) as arch_info:
            dialog.first.get_by_role("button", name=BTN_CONFIRM_ARCHIVE).click()
    else:
        with page.expect_response(
            lambda r: urlsplit(r.url).path == spaces_path and r.request.method == "PUT",
            timeout=10000,
        ) as arch_info:
            pass
    if arch_info.value.status != 200 or arch_info.value.json().get("archived") is not True:
        raise AssertionError(f"{label} archive space failed (HTTP {arch_info.value.status})")

    # Restore child space.
    row = panel.locator("li", has_text=child_id).first
    with page.expect_response(
        lambda r: urlsplit(r.url).path == spaces_path and r.request.method == "PUT",
        timeout=10000,
    ) as rest_info:
        row.get_by_role("button", name=BTN_RESTORE).click()
    if rest_info.value.status != 200 or rest_info.value.json().get("archived") is not False:
        raise AssertionError(f"{label} restore space failed (HTTP {rest_info.value.status})")

    # Restore original name.
    row = panel.locator("li", has_text=child_id).first
    row.get_by_role("button", name=BTN_RENAME).click()
    edit_form = panel.locator("li form").first
    name_inp = edit_form.locator('input[type="text"]').first
    name_inp.fill(original_name)
    with page.expect_response(
        lambda r: urlsplit(r.url).path == spaces_path and r.request.method == "PUT",
        timeout=10000,
    ) as back_info:
        edit_form.locator('button[type="submit"]').click()
    if back_info.value.status != 200 or back_info.value.json().get("name") != original_name:
        raise AssertionError(f"{label} restore space name failed (HTTP {back_info.value.status})")
    return {"space_id": child_id, "renamed": renamed, "archived_and_restored": True}


def _test_guarded_core_slo_edit_restore(page: Page, origin: str, port: int, token: str) -> dict[str, Any]:
    _assert_local_origin(origin, port)
    _open_section(page, SECTIONS[1][1], "parent-core-slo")
    ep_resp = page.request.get(
        f"{origin}/v1/admin/endpoints?limit=100",
        max_redirects=0,
        timeout=10000,
        headers={"Authorization": f"Bearer {token}"},
    )
    if ep_resp.status != 200:
        raise AssertionError(f"GET parent endpoints returned HTTP {ep_resp.status}")
    core = next(
        (i for i in ep_resp.json().get("items", []) if isinstance(i, dict) and i.get("name") == "checkout-service"),
        None,
    )
    if core is None:
        return {"skipped": "checkout-service not configured as editable endpoint"}
    orig_p95 = float(core["p95_ms"])
    temp_p95 = orig_p95 + 50
    ep_id = str(core["endpoint_id"])

    row = page.locator("table tbody tr", has_text="checkout-service").first
    row.get_by_role("button", name=BTN_EDIT).click()
    dlg = page.get_by_role("dialog")
    dlg.wait_for(state="visible", timeout=5000)
    p95_inp = dlg.get_by_label(re.compile(r"p95", re.I))
    p95_inp.fill(str(int(temp_p95) if temp_p95.is_integer() else temp_p95))
    with page.expect_response(
        lambda r: urlsplit(r.url).path == f"/v1/admin/endpoints/{ep_id}" and r.request.method == "PUT",
        timeout=10000,
    ) as upd_info:
        dlg.locator('button[type="submit"]').click()
    if upd_info.value.status != 200 or float(upd_info.value.json().get("p95_ms", -1)) != temp_p95:
        raise AssertionError(f"Core SLO edit PUT failed (HTTP {upd_info.value.status})")
    dlg.wait_for(state="hidden", timeout=10000)

    # Restore exact original p95_ms.
    row = page.locator("table tbody tr", has_text="checkout-service").first
    row.get_by_role("button", name=BTN_EDIT).click()
    dlg = page.get_by_role("dialog")
    dlg.wait_for(state="visible", timeout=5000)
    dlg.get_by_label(re.compile(r"p95", re.I)).fill(str(int(orig_p95) if orig_p95.is_integer() else orig_p95))
    with page.expect_response(
        lambda r: urlsplit(r.url).path == f"/v1/admin/endpoints/{ep_id}" and r.request.method == "PUT",
        timeout=10000,
    ) as rest_info:
        dlg.locator('button[type="submit"]').click()
    if rest_info.value.status != 200 or float(rest_info.value.json().get("p95_ms", -1)) != orig_p95:
        raise AssertionError(f"Core SLO restore PUT failed (HTTP {rest_info.value.status})")
    dlg.wait_for(state="hidden", timeout=10000)
    return {"service": "checkout-service", "original_p95_ms": orig_p95, "temp_p95_ms": temp_p95}


def _run_checks(cfg: dict[str, dict[str, Any]], secrets: set[str], out_dir: Path | None) -> dict[str, Any]:
    ecom = cfg["ecommerce"]
    origin, port, token = ecom["origin"], ecom["port"], ecom["admin"]
    slug = f"smoke-{int(time.time()) % 1000000}"
    child_name = f"Smoke Space {slug}"
    ep_name = f"smoke-api-{slug}"
    ep_route = f"/v1/smoke/{slug}"

    page_errors: list[str] = []
    console_errors: list[str] = []
    http_errors: list[str] = []
    results: dict[str, Any] = {"slug": slug, "checks": {}}
    step = ["init"]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            page.on("pageerror", lambda e: page_errors.append(_redact(str(e), secrets)))
            page.on(
                "console",
                lambda m: console_errors.append(_redact(m.text, secrets)) if m.type == "error" else None,
            )
            page.on(
                "response",
                lambda r: http_errors.append(f"{r.status} {r.request.method} {urlsplit(r.url).path}")
                if r.status >= 400
                else None,
            )

            admin_url = f"{origin}/ui/admin/?lang=vi"
            page.goto(admin_url, wait_until="networkidle")
            _login(page, token, port)
            parent_ids_before = _fetch_endpoint_ids(page, origin, port, token)

            # Navigate all unified sidebar sections.
            for section_id, pattern in SECTIONS:
                _open_section(page, pattern, f"parent-{section_id}")
            results["checks"]["all_sections_navigable"] = [sid for sid, _ in SECTIONS]

            # Core services stay protected on parent.
            _open_section(page, SECTIONS[1][1], "parent-services-core")
            for svc in CORE_SERVICES:
                row = page.locator("table tbody tr", has_text=svc).first
                expect(row).to_be_visible(timeout=10000)
                expect(row.get_by_role("button", name=BTN_ARCHIVE)).to_have_count(0)
            results["checks"]["core_guarded"] = True

            # Guarded core SLO edit + restore on parent.
            step[0] = "parent-core-slo-edit-restore"
            results["checks"]["core_slo_edit_restore"] = _test_guarded_core_slo_edit_restore(page, origin, port, token)

            # Parent source toggle + restore.
            step[0] = "parent-sources-toggle-restore"
            results["checks"]["parent_sources_toggle_restore"] = _test_sources_toggle_and_restore(page, "", "parent")

            # Parent audit log loads and expands diff.
            step[0] = "parent-audit-expand"
            results["checks"]["parent_audit_items"] = _test_audit_expand(page, "", "parent")

            # Create or reuse logical child workspace with unique slug.
            step[0] = "spaces-create-or-reuse"
            _open_section(page, SECTIONS[3][1], "parent-workspaces-create")
            existing_resp = page.request.get(
                f"{origin}/v1/admin/spaces",
                max_redirects=0,
                timeout=10000,
                headers={"Authorization": f"Bearer {token}"},
            )
            existing_items = existing_resp.json().get("items", []) if existing_resp.status == 200 else []
            reusable = next(
                (i for i in existing_items if isinstance(i, dict) and str(i.get("id", "")).startswith("ecommerce--smoke-") and not i.get("archived")),
                None,
            )
            if reusable:
                child_id = str(reusable["id"])
                child_name = str(reusable.get("name", child_id))
                results["checks"]["child_space_reused"] = child_id
            else:
                page.locator("#space-slug-input").fill(slug)
                page.locator("#space-name-input").fill(child_name)
                with page.expect_response(
                    lambda r: urlsplit(r.url).path == "/v1/admin/spaces" and r.request.method == "POST",
                    timeout=10000,
                ) as create_space_info:
                    page.get_by_test_id("spaces-panel").locator('button[type="submit"]').click()
                space_resp = create_space_info.value
                if space_resp.status not in (200, 201):
                    raise AssertionError(f"POST /v1/admin/spaces returned HTTP {space_resp.status}")
                child_space = space_resp.json()
                child_id = str(child_space.get("id", ""))
                if not child_id or child_space.get("parent_id") != "ecommerce":
                    raise AssertionError("Created child space missing id or parent_id=ecommerce")
                results["checks"]["child_space_created"] = child_id
            expect(page.get_by_test_id("spaces-panel").get_by_text(child_name, exact=True)).to_be_visible(timeout=10000)

            # Workspace CRUD: rename, archive, restore, and restore name on parent.
            step[0] = "parent-space-crud"
            results["checks"]["parent_space_crud"] = _test_space_rename_archive_restore(
                page, "", child_id, child_name, "parent"
            )

            # Verify selector keyboard focus and switch to child on the same URL.
            step[0] = "selector-switch-child"
            trigger = _visible_selector_trigger(page, "parent-switch")
            trigger.focus()
            if not trigger.evaluate("el => el === document.activeElement"):
                raise AssertionError("Workspace selector trigger is not focusable")
            results["checks"]["selector_focusable"] = True

            before_url = page.url
            trigger.click()
            dialog = page.locator("dialog[open]")
            expect(dialog).to_have_count(1, timeout=5000)
            target_option = dialog.get_by_test_id(f"workspace-option-{child_id}")
            expect(target_option).to_be_visible(timeout=5000)
            target_option.click()
            page.locator(LOGIN_INPUT).wait_for(state="visible", timeout=10000)
            if page.url != before_url:
                raise AssertionError(f"URL changed on child switch: {before_url} -> {page.url}")
            results["checks"]["same_url_child_switch"] = True

            # Log in with parent admin token inside child space.
            step[0] = "child-login"
            _login(page, token, port)
            _open_section(page, SECTIONS[3][1], "child-workspaces")
            expect(page.get_by_test_id("spaces-child-info")).to_be_visible(timeout=10000)
            expect(page.locator("#space-slug-input")).to_have_count(0)
            results["checks"]["child_no_grandchild_form"] = True

            # Add, archive, and restore a non-core endpoint inside child space.
            step[0] = "child-endpoint-add"
            _open_section(page, SECTIONS[1][1], "child-services")
            page.get_by_role("button", name=BTN_ADD_ENDPOINT).first.click()
            ep_dialog = page.get_by_role("dialog")
            ep_dialog.wait_for(state="visible", timeout=5000)
            ep_dialog.get_by_label(re.compile(r"^(tên service|service name)\b", re.I)).fill(ep_name)
            ep_dialog.get_by_label(re.compile(r"^(phương thức|method)\b", re.I)).select_option("GET")
            ep_dialog.get_by_label(re.compile(r"^(đường dẫn route|route)\b", re.I)).fill(ep_route)
            ep_dialog.get_by_label(re.compile(r"p95", re.I)).fill("300")
            ep_dialog.get_by_label(re.compile(r"(tỷ lệ lỗi|error rate)", re.I)).fill("1")
            child_ep_base = f"/v1/admin/space/{child_id}/endpoints"
            with page.expect_response(
                lambda r: r.request.method == "POST" and urlsplit(r.url).path == child_ep_base,
                timeout=10000,
            ) as add_info:
                ep_dialog.locator('button[type="submit"]').click()
            if add_info.value.status not in (200, 201):
                raise AssertionError(f"POST endpoint returned HTTP {add_info.value.status}")
            ep_dialog.wait_for(state="hidden", timeout=10000)

            step[0] = "child-endpoint-edit-toggle-history-verify"
            row = page.locator("table tbody tr", has_text=ep_name).filter(has_text=ep_route).first
            expect(row).to_be_visible(timeout=10000)
            row.get_by_role("button", name=BTN_EDIT).click()
            edit_dlg = page.get_by_role("dialog")
            edit_dlg.wait_for(state="visible", timeout=5000)
            edit_dlg.get_by_label(re.compile(r"p95", re.I)).fill("420")
            with page.expect_response(
                lambda r: r.request.method == "PUT" and urlsplit(r.url).path.startswith(f"{child_ep_base}/"),
                timeout=10000,
            ) as edit_info:
                edit_dlg.locator('button[type="submit"]').click()
            if edit_info.value.status != 200 or float(edit_info.value.json().get("p95_ms", -1)) != 420.0:
                raise AssertionError(f"Child endpoint edit PUT failed (HTTP {edit_info.value.status})")
            edit_dlg.wait_for(state="hidden", timeout=10000)

            # Disable then re-enable via edit dialog.
            for target_enabled in (False, True):
                row = page.locator("table tbody tr", has_text=ep_name).filter(has_text=ep_route).first
                row.get_by_role("button", name=BTN_EDIT).click()
                edit_dlg = page.get_by_role("dialog")
                edit_dlg.wait_for(state="visible", timeout=5000)
                toggle = edit_dlg.locator('input[type="checkbox"]').first
                toggle.set_checked(target_enabled)
                with page.expect_response(
                    lambda r: r.request.method == "PUT" and urlsplit(r.url).path.startswith(f"{child_ep_base}/"),
                    timeout=10000,
                ) as tog_info:
                    edit_dlg.locator('button[type="submit"]').click()
                if tog_info.value.status != 200 or tog_info.value.json().get("enabled") is not target_enabled:
                    raise AssertionError(f"Child endpoint enable={target_enabled} PUT failed")
                edit_dlg.wait_for(state="hidden", timeout=10000)

            # Endpoint history dialog.
            row = page.locator("table tbody tr", has_text=ep_name).filter(has_text=ep_route).first
            with page.expect_response(
                lambda r: r.request.method == "GET" and urlsplit(r.url).path.startswith(f"{child_ep_base}/") and urlsplit(r.url).path.endswith("/history"),
                timeout=10000,
            ) as hist_info:
                row.get_by_role("button", name=BTN_HISTORY).click()
            if hist_info.value.status != 200 or not hist_info.value.json().get("items"):
                raise AssertionError(f"Child endpoint history GET failed (HTTP {hist_info.value.status})")
            hist_dlg = page.get_by_role("dialog")
            hist_dlg.wait_for(state="visible", timeout=5000)
            close_btn = hist_dlg.get_by_role("button", name=BTN_CLOSE).first
            if close_btn.count() > 0:
                close_btn.click()
            else:
                page.keyboard.press("Escape")
            hist_dlg.wait_for(state="hidden", timeout=10000)

            # Verify endpoint button (accepts any valid status ready/waiting/insufficient).
            row = page.locator("table tbody tr", has_text=ep_name).filter(has_text=ep_route).first
            verify_btn = row.get_by_role("button", name=BTN_VERIFY)
            if verify_btn.count() > 0:
                with page.expect_response(
                    lambda r: r.request.method == "POST" and urlsplit(r.url).path == f"/v1/admin/space/{child_id}/verify",
                    timeout=10000,
                ) as ver_info:
                    verify_btn.first.click()
                if ver_info.value.status != 200 or ver_info.value.json().get("status") not in ("ready", "waiting", "insufficient"):
                    raise AssertionError(f"Child verify POST returned unexpected response (HTTP {ver_info.value.status})")
                results["checks"]["child_endpoint_verify_status"] = ver_info.value.json().get("status")

            results["checks"]["child_endpoint_edit_toggle_history"] = True

            step[0] = "child-endpoint-archive"
            row = page.locator("table tbody tr", has_text=ep_name).filter(has_text=ep_route).first
            expect(row).to_be_visible(timeout=10000)
            row.get_by_role("button", name=BTN_ARCHIVE).click()
            confirm_dialog = page.get_by_role("dialog")
            confirm_dialog.wait_for(state="visible", timeout=5000)
            with page.expect_response(
                lambda r: r.request.method == "DELETE" and urlsplit(r.url).path.startswith(f"{child_ep_base}/"),
                timeout=10000,
            ) as del_info:
                confirm_dialog.get_by_role("button", name=BTN_CONFIRM_ARCHIVE).click()
            if del_info.value.status != 200:
                raise AssertionError(f"DELETE endpoint returned HTTP {del_info.value.status}")
            confirm_dialog.wait_for(state="hidden", timeout=10000)

            step[0] = "child-endpoint-restore"
            page.get_by_role("tab", name=TAB_ARCHIVED).first.click()
            archived_row = page.locator("table tbody tr", has_text=ep_name).first
            expect(archived_row).to_be_visible(timeout=10000)
            with page.expect_response(
                lambda r: r.request.method == "PUT" and urlsplit(r.url).path.startswith(f"{child_ep_base}/"),
                timeout=10000,
            ) as restore_info:
                archived_row.get_by_role("button", name=BTN_RESTORE).click()
            if restore_info.value.status != 200 or restore_info.value.json().get("enabled") is not True:
                raise AssertionError("Restore PUT did not return HTTP 200 with enabled=true")

            step[0] = "verify-parent-unchanged"
            page.get_by_role("tab", name=TAB_ALL).first.click()
            expect(page.locator("table tbody tr", has_text=ep_name).first).to_be_visible(timeout=10000)
            results["checks"]["child_endpoint_add_archive_restore"] = ep_name

            # Parent endpoints remain unchanged.
            parent_ids_after = _fetch_endpoint_ids(page, origin, port, token)
            if parent_ids_after != parent_ids_before:
                raise AssertionError("Parent Ecommerce endpoints changed after child mutations")
            results["checks"]["parent_unchanged"] = True

            # Education parent management checks via the same shared origin.
            edu = cfg.get("education")
            if edu is not None:
                step[0] = "education-switch"
                _switch_workspace(page, "education", "switch-to-education")
                step[0] = "education-login"
                _login(page, edu["admin"], port)
                for section_id, pattern in SECTIONS:
                    _open_section(page, pattern, f"edu-{section_id}")
                results["checks"]["education_all_sections"] = [sid for sid, _ in SECTIONS]

                edu_prefix = "/v1/workspaces/education"
                step[0] = "education-sources"
                results["checks"]["education_sources_toggle_restore"] = _test_sources_toggle_and_restore(
                    page, edu_prefix, "education"
                )
                step[0] = "education-audit"
                results["checks"]["education_audit_items"] = _test_audit_expand(page, edu_prefix, "education")

                step[0] = "education-space-crud"
                _open_section(page, SECTIONS[3][1], "edu-workspaces-crud")
                edu_spaces_resp = page.request.get(
                    f"{origin}{edu_prefix}/v1/admin/spaces",
                    max_redirects=0,
                    timeout=10000,
                    headers={"Authorization": f"Bearer {edu['admin']}"},
                )
                edu_items = edu_spaces_resp.json().get("items", []) if edu_spaces_resp.status == 200 else []
                edu_reuse = next(
                    (i for i in edu_items if isinstance(i, dict) and str(i.get("id", "")).startswith("education--smoke-") and not i.get("archived")),
                    None,
                )
                if edu_reuse:
                    edu_child_id = str(edu_reuse["id"])
                    edu_child_name = str(edu_reuse.get("name", edu_child_id))
                else:
                    edu_slug = f"smoke-{int(time.time()) % 1000000}"
                    edu_child_name = f"Edu Smoke {edu_slug}"
                    page.locator("#space-slug-input").fill(edu_slug)
                    page.locator("#space-name-input").fill(edu_child_name)
                    with page.expect_response(
                        lambda r: urlsplit(r.url).path == f"{edu_prefix}/v1/admin/spaces" and r.request.method == "POST",
                        timeout=10000,
                    ) as edu_create_info:
                        page.get_by_test_id("spaces-panel").locator('button[type="submit"]').click()
                    if edu_create_info.value.status not in (200, 201):
                        raise AssertionError(f"Education POST spaces returned HTTP {edu_create_info.value.status}")
                    edu_created = edu_create_info.value.json()
                    edu_child_id = str(edu_created.get("id", ""))
                    if not edu_child_id or edu_created.get("parent_id") != "education":
                        raise AssertionError("Education child space missing id or parent_id=education")
                results["checks"]["education_space_crud"] = _test_space_rename_archive_restore(
                    page, edu_prefix, edu_child_id, edu_child_name, "education"
                )

                step[0] = "switch-back-ecommerce"
                _switch_workspace(page, "ecommerce", "switch-back-ecommerce")
                results["checks"]["round_trip_ecommerce"] = True

            ctx.close()
        except Exception as exc:
            raise RuntimeError(f"step={step[0]}: {exc}") from exc
        finally:
            browser.close()

    results.update(page_errors=page_errors, console_errors=console_errors, http_errors=http_errors)
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "summary.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if page_errors or console_errors or http_errors:
        raise AssertionError(
            f"Browser errors (page={len(page_errors)}, console={len(console_errors)}, http={len(http_errors)}): "
            + "; ".join(page_errors + console_errors + http_errors)
        )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-check unified Workspace Admin management locally.")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--out", required=False, type=Path, default=None)
    args = parser.parse_args()
    secrets: set[str] = set()
    try:
        cfg, secrets = _load_config(args.config)
        results = _run_checks(cfg, secrets, args.out)
    except Exception as exc:
        print(f"FAILED: {type(exc).__name__}: {_redact(str(exc), secrets)}", file=sys.stderr)
        return 1
    print(f"PASS: {len(results['checks'])} checks ({results['slug']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
