#!/usr/bin/env python3
"""Local end-to-end acceptance script for /ui/admin/ against real FastAPI + SQLite.

Runs an ephemeral FastAPI server serving the built React bundle (base /ui/) and
live /v1/admin/* endpoints with a temporary SQLite registry and stub telemetry
provider. Generates random admin/operator bearer tokens in memory and never
prints them.

Usage:
  python web/scripts/check-admin-local.py [--dist web/dist]
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

import uvicorn
from playwright.sync_api import sync_playwright

from sentinelops.admin.registry import AdminServiceRegistry
from sentinelops.api import create_app
from sentinelops.api_settings import Settings


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class _StubTelemetryProvider:
    """Deterministic local telemetry stub for discovery/verify without Prometheus."""

    def __init__(self) -> None:
        self._seen_at = _utc_now()

    async def buckets(self, name: str, method: str, route: str) -> list[dict[str, Any]]:
        return []

    async def discover(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "student-api",
                "method": "GET",
                "route": "/v1/student/grades",
                "last_seen": self._seen_at,
            }
        ]

    async def verify(self, name: str, method: str, route: str) -> dict[str, Any]:
        return {"status": "ready", "last_seen": self._seen_at, "requests": 42}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_ready(url: str, timeout: float = 10.0) -> None:
    from urllib.request import urlopen

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urlopen(f"{url}/ui/auth-config", timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("Local FastAPI server did not become ready in time")


def _read_sqlite_state(db_path: Path, service_name: str, endpoints: bool) -> tuple[dict[str, Any] | None, int]:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        if endpoints:
            row = conn.execute(
                "SELECT h.config_json, (SELECT COUNT(*) FROM admin_endpoint_history x "
                "WHERE x.endpoint_id=e.endpoint_id) AS revisions FROM admin_endpoints e "
                "JOIN admin_endpoint_history h USING(endpoint_id, revision) "
                "WHERE e.name=? AND e.route='/v1/student/grades'", (service_name,),
            ).fetchone()
            return (json.loads(row["config_json"]), row["revisions"]) if row else (None, 0)
        row = conn.execute(
            "SELECT name, method, route, p95_ms, error_rate_pct, enabled, revision "
            "FROM admin_services WHERE name = ?",
            (service_name,),
        ).fetchone()
        hist_count = conn.execute(
            "SELECT COUNT(*) FROM admin_service_history WHERE service_name = ?",
            (service_name,),
        ).fetchone()[0]
    return (dict(row) if row is not None else None), int(hist_count)


def _manual_login(page: Any, token: str) -> None:
    token_input = page.locator('input[aria-label="API access token"]')
    token_input.wait_for(state="visible", timeout=10000)
    token_input.fill(token)
    page.locator('button[type="submit"]').click()


def run_check(dist_dir: Path, endpoints: bool) -> None:
    if not (dist_dir / "index.html").is_file():
        raise FileNotFoundError(f"Built UI index.html not found at {dist_dir}")

    # Ephemeral tokens kept strictly in memory (never printed).
    admin_token = secrets.token_urlsafe(32)
    operator_token = secrets.token_urlsafe(32)

    with tempfile.TemporaryDirectory(prefix="sentinelops-admin-e2e-") as tmp:
        db_path = Path(tmp) / "admin.db"
        settings = Settings(
            environment="local",
            admin_enabled=True,
            admin_endpoints_enabled=endpoints,
            admin_database_path=str(db_path),
            admin_token=admin_token,
            operator_token=operator_token,
            admin_ui_dist=str(dist_dir),
        )
        if endpoints:
            from sentinelops.admin.migration import prepare_pair
            prepare_pair(db_path)
        registry = AdminServiceRegistry(db_path, endpoints_enabled=endpoints)
        app = create_app(
            settings,
            admin_registry=registry,
            admin_provider=_StubTelemetryProvider(),
        )

        port = _find_free_port()
        base_url = f"http://127.0.0.1:{port}"
        admin_url = f"{base_url}/ui/admin/"

        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        incident_requests: list[str] = []
        console_errors: list[str] = []
        page_errors: list[str] = []
        external_requests: list[str] = []

        try:
            _wait_ready(base_url)

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)

                # 1. Admin manual login, create service, edit service, SQLite check, reload check.
                admin_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                page = admin_ctx.new_page()
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error" and "403" not in msg.text
                    else None,
                )

                def track_request(req: Any) -> None:
                    url = req.url
                    if not url.startswith(base_url):
                        external_requests.append(url)
                    if "/v1/incidents" in url:
                        incident_requests.append(url)

                page.on("request", track_request)
                page.goto(admin_url, wait_until="networkidle")
                _manual_login(page, admin_token)

                add_btn = page.get_by_role("button", name=re.compile(r"^(Thêm dịch vụ|Add service|Thêm endpoint|Add endpoint)$"))
                add_btn.first.wait_for(state="visible", timeout=10000)
                add_btn.first.click()

                dialog = page.get_by_role("dialog")
                dialog.wait_for(state="visible", timeout=5000)
                dialog.get_by_label(re.compile(r"^(Tên service|Service name)\b", re.I)).fill("student-api")
                dialog.get_by_label(re.compile(r"^(Phương thức|Method)\b", re.I)).select_option("GET")
                dialog.get_by_label(re.compile(r"^(Đường dẫn route|Route)\b", re.I)).fill("/v1/student/grades")
                dialog.get_by_label(re.compile(r"p95", re.I)).fill("350")
                dialog.get_by_label(re.compile(r"(tỷ lệ lỗi|error rate)", re.I)).fill("1.5")

                submit_create = dialog.get_by_role("button", name=re.compile(r"^(Tạo endpoint|Create endpoint)$" if endpoints else r"^(Tạo service|Create service)$"))
                submit_create.first.click()

                page.wait_for_selector("text=student-api", timeout=10000)
                dialog.wait_for(state="hidden", timeout=5000)

                row_v1, hist_v1 = _read_sqlite_state(db_path, "student-api", endpoints)
                assert row_v1 is not None, "Expected student-api row in SQLite after create"
                assert row_v1["method"] == "GET"
                assert row_v1["route"] == "/v1/student/grades"
                assert row_v1["p95_ms"] == 350.0
                assert row_v1["error_rate_pct"] == 1.5
                assert row_v1["enabled"] == 1
                assert row_v1["revision"] == 1
                assert hist_v1 == 1, f"Expected 1 history row after create, got {hist_v1}"

                if endpoints:
                    other = browser.new_page()
                    other.goto(admin_url, wait_until="networkidle")
                    _manual_login(other, admin_token)
                    other.locator("tr", has_text="student-api").get_by_role(
                        "button", name=re.compile(r"^(Sửa|Edit)$")
                    ).click()
                    stale = other.get_by_role("dialog")
                    stale.get_by_label(re.compile("p95", re.I)).fill("650")

                # Edit student-api -> revision 2
                edit_btn = page.locator("tr", has_text="student-api").get_by_role(
                    "button", name=re.compile(r"^(Sửa|Edit)$")
                )
                edit_btn.click()
                dialog.wait_for(state="visible", timeout=5000)
                dialog.get_by_label(re.compile(r"p95", re.I)).fill("500")
                dialog.get_by_label(re.compile(r"(tỷ lệ lỗi|error rate)", re.I)).fill("2.5")

                save_btn = dialog.get_by_role("button", name=re.compile(r"^(Lưu thay đổi|Save changes) \(r1\)$"))
                save_btn.first.click()
                dialog.wait_for(state="hidden", timeout=5000)

                if endpoints:
                    stale.locator('button[type="submit"]').click()
                    conflict = stale.get_by_test_id("admin-error-conflict")
                    conflict.get_by_text(re.compile(r"\(412\)")).wait_for(timeout=5000)
                    conflict.get_by_role("button", name=re.compile("Tải bản mới nhất|Reload latest")).click()
                    conflict.wait_for(state="hidden", timeout=5000)
                    assert stale.get_by_label(re.compile("p95", re.I)).input_value() == "500"
                    stale.get_by_role("button", name=re.compile(r"^(Hủy|Cancel)$")).click()
                    other.get_by_role("button", name=re.compile(r"^(Thêm endpoint|Add endpoint)$")).first.click()
                    stale.get_by_label(re.compile(r"^(Tên service|Service name)", re.I)).fill("student-api")
                    stale.get_by_label(re.compile(r"^(Phương thức|Method)", re.I)).select_option("GET")
                    stale.get_by_label(re.compile(r"^(Đường dẫn route|Route)", re.I)).fill("/v1/student/grades")
                    stale.locator('button[type="submit"]').click()
                    conflict.get_by_text(re.compile(r"\(409\)")).wait_for(timeout=5000)
                    conflict.get_by_role("button", name=re.compile("Tải bản mới nhất|Reload latest")).click()
                    stale.wait_for(state="hidden", timeout=5000)
                    assert other.locator("tr", has_text="student-api").count() == 1
                    other.close()

                # Wait briefly for SQLite commit to complete.
                deadline = time.monotonic() + 5.0
                row_v2, hist_v2 = None, 0
                while time.monotonic() < deadline:
                    row_v2, hist_v2 = _read_sqlite_state(db_path, "student-api", endpoints)
                    if row_v2 and row_v2["revision"] == 2:
                        break
                    time.sleep(0.05)

                assert row_v2 is not None and row_v2["revision"] == 2, f"Expected rev 2, got {row_v2}"
                assert row_v2["p95_ms"] == 500.0
                assert row_v2["error_rate_pct"] == 2.5
                assert hist_v2 == 2, f"Expected 2 history rows after edit, got {hist_v2}"

                # Reload page, re-authenticate (in-memory manual token), verify persisted state.
                page.reload(wait_until="networkidle")
                _manual_login(page, admin_token)
                page.wait_for_selector("text=student-api", timeout=10000)
                row_text = page.locator("tr", has_text="student-api").inner_text()
                assert "500" in row_text and ("r2" in row_text or "2" in row_text), (
                    f"Reloaded row missing updated state: {row_text!r}"
                )
                if endpoints:
                    add_btn.first.click()
                    dialog.get_by_label(re.compile(r"^(Tên service|Service name)\b", re.I)).fill("student-api")
                    dialog.get_by_label(re.compile(r"^(Phương thức|Method)\b", re.I)).select_option("POST")
                    dialog.get_by_label(re.compile(r"^(Đường dẫn route|Route)\b", re.I)).fill("/v1/student/enroll")
                    submit_create.first.click()
                    dialog.wait_for(state="hidden", timeout=5000)
                    sibling = page.locator("tr", has_text="/v1/student/enroll")
                    sibling.wait_for()
                    assert page.locator("tr", has_text="student-api").count() == 2
                    sibling.get_by_role("button", name=re.compile(r"^(Sửa|Edit)$")).click()
                    assert dialog.locator("#svc-method").is_disabled()
                    assert not dialog.locator("#svc-route").is_editable()
                    dialog.get_by_label(re.compile(r"p95", re.I)).fill("750")
                    save_btn.first.click()
                    dialog.wait_for(state="hidden", timeout=5000)
                    assert "750" in sibling.inner_text()
                    assert _read_sqlite_state(db_path, "student-api", True) == (row_v2, hist_v2)
                    for width in (1440, 768, 390):
                        page.set_viewport_size({"width": width, "height": 900})
                        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                admin_ctx.close()

                # 2. Operator token must be blocked (403 forbidden screen, no write access).
                op_statuses: list[tuple[int, str]] = []
                op_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                op_page = op_ctx.new_page()
                op_page.on("pageerror", lambda err: page_errors.append(str(err)))
                op_page.on("request", track_request)
                op_page.on(
                    "response",
                    lambda resp: op_statuses.append((resp.status, resp.url))
                    if "/v1/admin/" in resp.url
                    else None,
                )
                op_page.goto(admin_url, wait_until="networkidle")
                _manual_login(op_page, operator_token)
                op_page.wait_for_selector("text=/403/", timeout=10000)
                body_text = op_page.locator("body").inner_text()
                assert "403" in body_text, f"Expected 403 forbidden message, got: {body_text!r}"
                assert any(st == 403 and ("/v1/admin/endpoints" if endpoints else "/v1/admin/services") in u for st, u in op_statuses), (
                    f"Expected 403 from /v1/admin/services, got: {op_statuses}"
                )
                op_add_btn = op_page.get_by_role("button", name=re.compile(r"^(Thêm dịch vụ|Add service|Thêm endpoint|Add endpoint)$"))
                assert op_add_btn.count() == 0 or op_add_btn.first.is_disabled(), (
                    "Operator must not be allowed to add services"
                )
                if endpoints:
                    # Standalone Operations reads the real external feed, never unconfigured internal APIs.
                    internal = []
                    op_page.on("request", lambda req: internal.append(req.url) if any(
                        path in req.url for path in ("/ready/incidents", "/v1/runbook-proposals", "/v1/observability/")
                    ) else None)
                    op_page.goto(f"{base_url}/ui/?lang=vi", wait_until="networkidle")
                    with op_page.expect_response("**/v1/operations/external-incidents*") as feed:
                        _manual_login(op_page, operator_token)
                    assert feed.value.status == 200
                    op_page.get_by_test_id("external-incidents-section").wait_for()
                    assert "Chỉ có dịch vụ ngoài" in op_page.locator("body").inner_text()
                    assert not internal, internal
                op_ctx.close()

                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=5.0)

        assert not incident_requests, f"Unexpected incident API requests on /ui/admin/: {incident_requests}"
        assert not external_requests, f"Unexpected external requests: {external_requests}"
        assert not page_errors, f"Browser page errors: {page_errors}"
        assert not console_errors, f"Browser console errors: {console_errors}"

    print(
        "ADMIN_LOCAL_E2E=PASSED "
        "sqlite_rev=2 history_rows=2 operator_blocked=403 "
        "incident_requests=0 external_requests=0 page_errors=0 console_errors=0"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run local Chromium E2E check for /ui/admin/")
    parser.add_argument("--dist", type=Path, default=REPO_ROOT / "web" / "dist")
    parser.add_argument("--endpoints", action="store_true", help="Exercise multi-endpoint mode")
    args = parser.parse_args()
    run_check(args.dist.resolve(), args.endpoints)


if __name__ == "__main__":
    main()
