#!/usr/bin/env python3
"""Automated Chromium acceptance harness for /ui/admin/ service management.

Based on web/scripts/check-live-ui.py OIDC fixture patterns. Uses route
interception only (no EKS calls, no external network requests).

Fixtures (AdminFixtureStore, OIDC helpers) are kept strictly separate from the
Playwright runtime runner. Use --self-test to validate fixture contracts before
a built --dist bundle is available.

Usage:
  python web/scripts/check-admin-ui.py --self-test
  python web/scripts/check-admin-ui.py --dist <web/dist> [--repo <repo-root>] [--out <artifact-dir>]
"""
from __future__ import annotations

import argparse
import base64
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

ORIGIN = "https://live-ui.test"
ADMIN_PATH = "/ui/admin/"
ADMIN_SCOPE = "sentinelops/admin.write"
READ_SCOPE = "sentinelops/incidents.read"
APPROVAL_SCOPE = "sentinelops/remediation.approve"
ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
SERVICE_KEYS = frozenset({"name", "method", "route", "p95_ms", "error_rate_pct", "enabled", "revision"})
VERIFY_STATUSES = frozenset({"ready", "waiting", "insufficient"})


# ---------------------------------------------------------------------------
# Isolated OIDC & Admin API fixtures (no browser / runtime dependency)
# ---------------------------------------------------------------------------

def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def build_oidc_config() -> dict[str, Any]:
    return {
        "mode": "oidc",
        "issuer": "https://issuer.test/pool",
        "client_id": "test-client",
        "domain": "https://login.test",
        "jwks_url": "https://issuer.test/pool/.well-known/jwks.json",
        "scopes": ["openid", READ_SCOPE, APPROVAL_SCOPE, ADMIN_SCOPE],
        "read_scope": READ_SCOPE,
        "approval_scope": APPROVAL_SCOPE,
        "admin_scope": ADMIN_SCOPE,
        "callback_path": "/ui/callback",
    }


def make_signer():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    def encoded(obj: dict[str, Any]) -> str:
        return b64(json.dumps(obj, separators=(",", ":")).encode())

    def sign(claims: dict[str, Any]) -> str:
        data = encoded({"alg": "RS256", "kid": "fixture"}) + "." + encoded(claims)
        sig = key.sign(data.encode(), padding.PKCS1v15(), hashes.SHA256())
        return data + "." + b64(sig)

    numbers = key.public_key().public_numbers()
    jwk = {
        "kty": "RSA",
        "kid": "fixture",
        "alg": "RS256",
        "use": "sig",
        "n": b64(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
        "e": b64(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")),
    }
    return sign, jwk


def validate_service_payload(payload: dict[str, Any], *, allow_zero_rev: bool = False) -> None:
    if not isinstance(payload, dict) or set(payload.keys()) != SERVICE_KEYS:
        raise ValueError(f"Service payload keys must equal {sorted(SERVICE_KEYS)}")
    if not isinstance(payload["name"], str) or not payload["name"].strip():
        raise ValueError("Service.name must be a non-empty string")
    if not isinstance(payload["method"], str) or payload["method"].upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        raise ValueError("Service.method must be a valid HTTP method")
    if not isinstance(payload["route"], str) or not payload["route"].startswith("/"):
        raise ValueError("Service.route must start with '/'")
    if isinstance(payload["p95_ms"], bool) or not isinstance(payload["p95_ms"], (int, float)) or payload["p95_ms"] <= 0:
        raise ValueError("Service.p95_ms must be > 0")
    err = payload["error_rate_pct"]
    if isinstance(err, bool) or not isinstance(err, (int, float)) or not (0 <= err <= 100):
        raise ValueError("Service.error_rate_pct must be within 0..100")
    if not isinstance(payload["enabled"], bool):
        raise ValueError("Service.enabled must be boolean")
    rev = payload["revision"]
    min_rev = 0 if allow_zero_rev else 1
    if type(rev) is not int or rev < min_rev:
        raise ValueError(f"Service.revision must be int >= {min_rev}")


class AdminFixtureStore:
    """In-memory implementation of the /v1/admin contract for tests."""

    def __init__(self, now: datetime | None = None) -> None:
        self.now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        self.services: dict[str, dict[str, Any]] = {}
        self.history: dict[str, list[dict[str, Any]]] = {}
        self.discovery: list[dict[str, Any]] = [
            {
                "name": "shipping-service",
                "method": "POST",
                "route": "/api/v1/shipments",
                "last_seen": iso_utc(self.now - timedelta(seconds=25)),
            },
            {
                "name": "notifications-service",
                "method": "POST",
                "route": "/api/v1/notify",
                "last_seen": iso_utc(self.now - timedelta(minutes=3)),
            },
            {
                "name": "cold-service",
                "method": "GET",
                "route": "/api/v1/cold",
                "last_seen": iso_utc(self.now - timedelta(hours=2)),
            },
        ]
        self.verify_map: dict[tuple[str, str, str], dict[str, Any]] = {
            ("shipping-service", "POST", "/api/v1/shipments"): {
                "status": "ready",
                "last_seen": iso_utc(self.now - timedelta(seconds=25)),
                "requests": 142,
            },
            ("notifications-service", "POST", "/api/v1/notify"): {
                "status": "insufficient",
                "last_seen": iso_utc(self.now - timedelta(minutes=3)),
                "requests": 4,
            },
        }
        # Seed one configured service to exercise edit/disable/enable/history.
        self.put_service(
            "checkout-worker",
            {
                "name": "checkout-worker",
                "method": "POST",
                "route": "/api/v1/checkout/jobs",
                "p95_ms": 500,
                "error_rate_pct": 1.5,
                "enabled": True,
                "revision": 0,
            },
            actor="oidc-admin:seed-owner",
        )

    def _tick(self) -> str:
        self.now += timedelta(seconds=1)
        return iso_utc(self.now)

    def list_services(self) -> dict[str, Any]:
        items = [copy.deepcopy(self.services[k]) for k in sorted(self.services)]
        return {"items": items}

    def list_discovery(self) -> dict[str, Any]:
        return {"items": copy.deepcopy(self.discovery)}

    def get_history(self, name: str) -> dict[str, Any] | None:
        if name not in self.history:
            return None
        return {"items": copy.deepcopy(self.history[name])}

    def verify(self, body: dict[str, Any]) -> dict[str, Any]:
        key = (str(body.get("name", "")), str(body.get("method", "")).upper(), str(body.get("route", "")))
        result = self.verify_map.get(key)
        if result is None:
            return {"status": "waiting", "last_seen": None, "requests": 0}
        assert result["status"] in VERIFY_STATUSES
        return copy.deepcopy(result)

    def put_service(self, path_name: str, body: dict[str, Any], *, actor: str) -> tuple[int, dict[str, Any]]:
        validate_service_payload(body, allow_zero_rev=True)
        if body["name"] != path_name:
            return 422, {"code": "name_mismatch", "message": "Body name must match path name"}
        expected_rev = body["revision"]
        current = self.services.get(path_name)
        current_rev = 0 if current is None else current["revision"]
        if expected_rev != current_rev:
            return 409, {"code": "stale_revision", "message": f"Expected revision {current_rev}, got {expected_rev}"}
        saved = {
            "name": path_name,
            "method": body["method"].upper(),
            "route": body["route"],
            "p95_ms": body["p95_ms"],
            "error_rate_pct": body["error_rate_pct"],
            "enabled": body["enabled"],
            "revision": current_rev + 1,
        }
        validate_service_payload(saved, allow_zero_rev=False)
        self.services[path_name] = saved
        # Newest entry first.
        self.history.setdefault(path_name, []).insert(0, {
            "config": copy.deepcopy(saved),
            "actor": actor,
            "at": self._tick(),
        })
        return 200, copy.deepcopy(saved)


# ---------------------------------------------------------------------------
# Offline fixture contract self-test (runs without built dist or Chromium)
# ---------------------------------------------------------------------------

def run_self_test() -> dict[str, Any]:
    store = AdminFixtureStore(now=datetime(2026, 12, 27, 2, 0, 0, tzinfo=timezone.utc))
    cfg = build_oidc_config()
    assert cfg["admin_scope"] == ADMIN_SCOPE
    assert cfg["callback_path"] == "/ui/callback"

    sign, jwk = make_signer()
    tok = sign({"iss": cfg["issuer"], "sub": "fixture-admin", "scope": f"{READ_SCOPE} {ADMIN_SCOPE}"})
    assert len(tok.split(".")) == 3 and jwk["kty"] == "RSA"

    # Discovery & verify states (ready / insufficient / waiting)
    disc = store.list_discovery()["items"]
    assert len(disc) == 3 and all(ISO_UTC_RE.match(d["last_seen"]) for d in disc)
    assert store.verify({"name": "shipping-service", "method": "POST", "route": "/api/v1/shipments"})["status"] == "ready"
    assert store.verify({"name": "notifications-service", "method": "POST", "route": "/api/v1/notify"})["status"] == "insufficient"
    assert store.verify({"name": "unknown-svc", "method": "GET", "route": "/missing"}) == {
        "status": "waiting", "last_seen": None, "requests": 0
    }

    # Create (rev 0 -> 1)
    status, created = store.put_service("shipping-service", {
        "name": "shipping-service", "method": "POST", "route": "/api/v1/shipments",
        "p95_ms": 600, "error_rate_pct": 2.0, "enabled": True, "revision": 0,
    }, actor="oidc-admin:op")
    assert status == 200 and created["revision"] == 1

    # Stale create (rev 0 again -> 409)
    status_stale, _ = store.put_service("shipping-service", {**created, "revision": 0}, actor="oidc-admin:op")
    assert status_stale == 409

    # Edit (rev 1 -> 2) and Disable (rev 2 -> 3) and Enable (rev 3 -> 4)
    status, edited = store.put_service("shipping-service", {**created, "p95_ms": 400, "error_rate_pct": 0.5}, actor="oidc-admin:op")
    assert status == 200 and edited["revision"] == 2
    status, disabled = store.put_service("shipping-service", {**edited, "enabled": False}, actor="oidc-admin:op")
    assert status == 200 and disabled["revision"] == 3 and disabled["enabled"] is False
    status, enabled = store.put_service("shipping-service", {**disabled, "enabled": True}, actor="oidc-admin:op")
    assert status == 200 and enabled["revision"] == 4 and enabled["enabled"] is True

    # History newest first + restore old config using current revision (4 -> 5)
    hist = store.get_history("shipping-service")["items"]
    assert [h["config"]["revision"] for h in hist] == [4, 3, 2, 1]
    assert all(ISO_UTC_RE.match(h["at"]) for h in hist)
    old_cfg = hist[-1]["config"]
    status, restored = store.put_service("shipping-service", {**old_cfg, "revision": enabled["revision"]}, actor="oidc-admin:op")
    assert status == 200 and restored["revision"] == 5 and restored["p95_ms"] == 600

    # Validation guard: error_rate_pct out of 0..100 must fail
    try:
        store.put_service("bad", {
            "name": "bad", "method": "GET", "route": "/bad",
            "p95_ms": 100, "error_rate_pct": 101, "enabled": True, "revision": 0,
        }, actor="oidc-admin:op")
        raise AssertionError("error_rate_pct=101 should have failed validation")
    except ValueError:
        pass

    return {"ok": True, "self_test": "passed", "checks": [
        "oidc_config_admin_scope", "rs256_jwt_signer", "discovery_iso_utc",
        "verify_ready_insufficient_waiting", "create_rev0", "stale_409",
        "edit_disable_enable", "history_newest_first_restore", "error_rate_bounds",
    ]}


# ---------------------------------------------------------------------------
# Playwright Chromium acceptance runner (requires --dist from t1x/t1v build)
# ---------------------------------------------------------------------------

def run_browser_check(dist_dir: Path, repo_root: Path, out_dir: Path) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    if not (dist_dir / "index.html").is_file():
        raise FileNotFoundError(f"Missing dist index.html: {dist_dir / 'index.html'}")

    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = build_oidc_config()
    sign, jwk = make_signer()
    ui_assets_dir = repo_root / "src" / "sentinelops" / "ui" / "assets"
    dist_assets_dir = dist_dir / "assets"

    def run_session(browser, *, has_admin_scope: bool, label: str, force_backend_403: bool = False, interactive: bool = False) -> dict[str, Any]:
        store = AdminFixtureStore()
        state: dict[str, Any] = {
            "authorize": None,
            "incident_calls": [],
            "external_calls": [],
            "page_errors": [],
            "api_calls": [],
            "admin_403_count": 0,
            "admin_auth_headers": [],
            "completed_flows": [],
        }
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block", timezone_id="UTC")
        page = ctx.new_page()
        page.set_default_timeout(10000)
        page.on("pageerror", lambda err: state["page_errors"].append(str(err)))

        def handler(route):
            req = route.request
            url = urlsplit(req.url)
            query = parse_qs(url.query)

            if req.url.startswith(cfg["domain"] + "/oauth2/authorize?"):
                state["authorize"] = query
                route.fulfill(content_type="text/html", body="<p>Fixture OAuth authorize</p>")
                return
            if req.url == cfg["domain"] + "/oauth2/token":
                ts = int(time.time())
                nonce = state["authorize"]["nonce"][0]
                scope = ADMIN_SCOPE if has_admin_scope else READ_SCOPE
                access = sign({"iss": cfg["issuer"], "client_id": cfg["client_id"], "sub": "fixture-user", "token_use": "access", "exp": ts + 300, "scope": scope})
                identity = sign({"iss": cfg["issuer"], "aud": cfg["client_id"], "sub": "fixture-user", "token_use": "id", "iat": ts, "exp": ts + 300, "nonce": nonce})
                route.fulfill(json={"token_type": "Bearer", "access_token": access, "id_token": identity, "expires_in": 300})
                return
            if req.url == cfg["jwks_url"]:
                route.fulfill(json={"keys": [jwk]})
                return
            if not req.url.startswith(ORIGIN):
                state["external_calls"].append(req.url)
                route.abort()
                return

            p = url.path
            if p in (ADMIN_PATH, "/ui/admin", "/ui/", "/ui/callback"):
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
            if p.startswith("/v1/incidents"):
                state["incident_calls"].append(f"{req.method} {p}")
                route.fulfill(status=403, json={"code": "admin_must_not_call_incidents"})
                return
            if p.startswith("/v1/admin/"):
                state["api_calls"].append(f"{req.method} {p}")
                state["admin_auth_headers"].append(bool(req.headers.get("authorization", "").startswith("Bearer ")))
                if not has_admin_scope or force_backend_403:
                    state["admin_403_count"] += 1
                    route.fulfill(status=403, json={"code": "insufficient_scope", "message": "admin_scope required"})
                    return
                if p == "/v1/admin/services" and req.method == "GET":
                    route.fulfill(json=store.list_services())
                    return
                if p == "/v1/admin/discovery" and req.method == "GET":
                    route.fulfill(json=store.list_discovery())
                    return
                if p == "/v1/admin/verify" and req.method == "POST":
                    route.fulfill(json=store.verify(req.post_data_json or {}))
                    return
                m_hist = re.fullmatch(r"/v1/admin/services/([^/]+)/history", p)
                if m_hist and req.method == "GET":
                    hist = store.get_history(m_hist.group(1))
                    route.fulfill(status=200 if hist is not None else 404, json=hist or {"code": "not_found"})
                    return
                m_svc = re.fullmatch(r"/v1/admin/services/([^/]+)", p)
                if m_svc and req.method == "PUT":
                    code, payload = store.put_service(m_svc.group(1), req.post_data_json or {}, actor="oidc-admin:fixture-user")
                    route.fulfill(status=code, json=payload)
                    return
            route.fulfill(status=404, json={"code": "not_found"})

        ctx.route("**/*", handler)
        page.goto(ORIGIN + ADMIN_PATH + "?lang=vi", wait_until="networkidle")
        page.get_by_role("button", name=re.compile(r"Cognito|Đăng nhập|Sign in", re.I)).click()
        page.wait_for_url(cfg["domain"] + "/oauth2/authorize?*")
        page.goto(ORIGIN + "/ui/callback?code=fixture-code&state=" + state["authorize"]["state"][0], wait_until="networkidle")

        # Deep link must land back on /ui/admin/ after OIDC callback.
        landed_admin = urlsplit(page.url).path.startswith("/ui/admin")
        assert_403_visible = False
        if not has_admin_scope or force_backend_403:
            page.get_by_role("alert").filter(has_text=re.compile(r"403")).wait_for()
            if force_backend_403:
                page.get_by_role("button", name=re.compile(r"Cognito|Đăng nhập|Sign in", re.I)).wait_for()
            assert_403_visible = True
            state["completed_flows"].append("forbidden_403_ui")
        elif interactive:
            # 1) Services loaded (seeded checkout-worker r1)
            page.get_by_role("rowheader", name=re.compile(r"checkout-worker")).wait_for()
            state["completed_flows"].append("services_loaded")

            # 2) Discovery + Verify (ready & insufficient)
            page.get_by_role("navigation", name="Điều hướng quản trị").get_by_role("button", name=re.compile(r"Khám phá")).click()
            ship_row = page.locator("tr", has=page.get_by_role("rowheader", name="shipping-service"))
            notify_row = page.locator("tr", has=page.get_by_role("rowheader", name="notifications-service"))
            ship_row.wait_for()
            ship_row.get_by_role("button", name="Kiểm").click()
            ship_row.get_by_text("Sẵn sàng").wait_for()
            notify_row.get_by_role("button", name="Kiểm").click()
            notify_row.get_by_text("Chưa đủ dữ liệu").wait_for()
            state["completed_flows"].append("discovery_and_verify")

            # Overflow check on Discovery across 1440 / 768 / 390
            disc_overflow = {}
            for width in (1440, 768, 390):
                page.set_viewport_size({"width": width, "height": 900})
                disc_overflow[str(width)] = page.evaluate(
                    "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
                )
            page.set_viewport_size({"width": 1440, "height": 900})
            assert not any(disc_overflow.values()), f"Discovery overflow: {disc_overflow}"

            # 3) Create from Discovery (rev 0 -> r1)
            ship_row.get_by_role("button", name="Thêm").click()
            dialog = page.get_by_role("dialog")
            dialog.get_by_label(re.compile(r"p95")).fill("600")
            dialog.get_by_label(re.compile(r"tỷ lệ lỗi")).fill("2")
            dialog.get_by_role("button", name="Tạo service").click()
            dialog.wait_for(state="hidden")
            page.get_by_role("navigation", name="Điều hướng quản trị").get_by_role("button", name=re.compile(r"Dịch vụ")).click()
            svc_row = page.locator("tr", has=page.get_by_role("rowheader", name=re.compile(r"shipping-service")))
            svc_row.get_by_text("r1").wait_for()
            assert store.services["shipping-service"]["revision"] == 1
            assert store.services["shipping-service"]["p95_ms"] == 600
            state["completed_flows"].append("create_rev1")

            # 4) Edit (r1 -> r2)
            svc_row.get_by_role("button", name="Sửa").click()
            dialog = page.get_by_role("dialog")
            dialog.get_by_label(re.compile(r"p95")).fill("400")
            dialog.get_by_label(re.compile(r"tỷ lệ lỗi")).fill("0.5")
            dialog.get_by_role("button", name=re.compile(r"Lưu thay đổi")).click()
            dialog.wait_for(state="hidden")
            svc_row.get_by_text("r2").wait_for()
            assert store.services["shipping-service"]["revision"] == 2
            assert store.services["shipping-service"]["p95_ms"] == 400
            assert store.services["shipping-service"]["error_rate_pct"] == 0.5
            state["completed_flows"].append("edit_rev2")

            # 5) Disable (r2 -> r3) & Enable (r3 -> r4)
            svc_row.get_by_role("button", name="Đang bật").click()
            svc_row.get_by_text("r3").wait_for()
            assert store.services["shipping-service"]["enabled"] is False
            svc_row.get_by_role("button", name="Tạm tắt").click()
            svc_row.get_by_text("r4").wait_for()
            assert store.services["shipping-service"]["enabled"] is True
            state["completed_flows"].append("toggle_disable_enable")

            # 6) History newest-first + Restore r1 using current r4 -> r5
            svc_row.get_by_role("button", name="Lịch sử").click()
            hist_dialog = page.get_by_role("dialog")
            hist_dialog.get_by_text("r1", exact=True).wait_for()
            hist_cards = hist_dialog.locator("div.rounded-xl")
            hist_revs = [
                m.group(0)
                for txt in hist_cards.all_inner_texts()
                if (m := re.search(r"\br\d+\b", txt))
            ]
            assert hist_revs == ["r4", "r3", "r2", "r1"], f"Expected newest-first history, got {hist_revs}"
            hist_cards.nth(3).get_by_role("button", name="Khôi phục").click()
            hist_dialog.get_by_role("button", name="Xác nhận khôi phục").click()
            hist_dialog.get_by_text("r5", exact=True).wait_for()
            updated_revs = [
                m.group(0)
                for txt in hist_dialog.locator("div.rounded-xl").all_inner_texts()
                if (m := re.search(r"\br\d+\b", txt))
            ]
            assert updated_revs == ["r5", "r4", "r3", "r2", "r1"], f"Expected refreshed history with r5 first, got {updated_revs}"
            hist_dialog.get_by_role("button", name="Đóng", exact=True).click()
            hist_dialog.wait_for(state="hidden")
            svc_row.get_by_text("r5").wait_for()
            assert store.services["shipping-service"]["revision"] == 5
            assert store.services["shipping-service"]["p95_ms"] == 600
            assert store.services["shipping-service"]["error_rate_pct"] == 2
            state["completed_flows"].append("history_and_restore_rev5")

            # Hold a decoded 409 reload until the operator opens a different form.
            svc_row.get_by_role("button", name="Sửa").click()
            latest = store.services["shipping-service"]
            status, _ = store.put_service("shipping-service", {**latest, "p95_ms": 900}, actor="other-admin")
            assert status == 200
            dialog.get_by_label(re.compile(r"p95")).fill("450")
            dialog.get_by_role("button", name=re.compile(r"Lưu thay đổi")).click()
            dialog.get_by_test_id("admin-error-conflict").wait_for()
            page.evaluate("""() => {
              const original = Response.prototype.json;
              Response.prototype.json = async function () {
                const body = await original.call(this);
                if (this.url.endsWith('/v1/admin/services')) {
                  Response.prototype.json = original;
                  await new Promise(resolve => { window.resumeReload = resolve; });
                }
                return body;
              };
            }""")
            dialog.get_by_role("button", name="Tải bản mới nhất").click()
            page.wait_for_function("() => typeof window.resumeReload === 'function'")
            page.keyboard.press("Escape")
            page.get_by_role("button", name="Thêm dịch vụ").first.click()
            create = dialog.get_by_role("button", name="Tạo service")
            create.wait_for()
            page.evaluate("() => { window.resumeReload(); }")
            page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
            assert create.is_visible(), "A late conflict reload replaced the new service form"
            page.keyboard.press("Escape")
            state["completed_flows"].append("ignore_closed_editor_reload")

            # Verify no /v1/incidents call fired during entire interactive Admin workflow
            assert not state["incident_calls"], f"Incident calls during Admin: {state['incident_calls']}"

        overflow: dict[str, bool] = {}
        for width in (1440, 768, 390):
            page.set_viewport_size({"width": width, "height": 900})
            overflow[str(width)] = page.evaluate(
                "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
            )
        page.set_viewport_size({"width": 1440, "height": 900})
        page.screenshot(path=str(out_dir / f"admin-{label}-1440.png"), full_page=True)
        ctx.close()
        return {
            "label": label,
            "landed_admin": landed_admin,
            "assert_403_visible": assert_403_visible,
            "overflow": overflow,
            "incident_calls": state["incident_calls"],
            "external_calls": state["external_calls"],
            "page_errors": state["page_errors"],
            "api_calls": state["api_calls"],
            "all_admin_calls_carried_bearer": all(state["admin_auth_headers"]) if state["admin_auth_headers"] else None,
            "admin_403_count": state["admin_403_count"],
            "completed_flows": state["completed_flows"],
        }

    def run_manual_session(browser) -> dict[str, Any]:
        store = AdminFixtureStore()
        manual_cfg = {"mode": "manual", "admin_scope": ADMIN_SCOPE}
        admin_token = "local-admin-only-token-32-characters-01"
        operator_token = "local-operator-only-token-32-chars-0002"
        state: dict[str, Any] = {
            "incident_auth": [],
            "admin_auth": [],
            "external_calls": [],
            "page_errors": [],
            "api_calls": [],
        }
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block", timezone_id="UTC")
        page = ctx.new_page()
        page.set_default_timeout(10000)
        page.on("pageerror", lambda err: state["page_errors"].append(str(err)))

        def handler(route):
            req = route.request
            url = urlsplit(req.url)
            if not req.url.startswith(ORIGIN):
                state["external_calls"].append(req.url)
                route.abort()
                return
            p = url.path
            if p in (ADMIN_PATH, "/ui/admin", "/ui/", "/ui/callback"):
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
                route.fulfill(json=manual_cfg)
                return
            if p.startswith("/v1/incidents"):
                state["incident_auth"].append(req.headers.get("authorization", ""))
                route.fulfill(json={"schema_version": "1.0", "items": [], "next_cursor": None})
                return
            if p == "/ready":
                route.fulfill(json={"status": "ready", "dependencies": {"incident_store": True, "authentication": True, "model": True}})
                return
            if p == "/ready/incidents":
                route.fulfill(json={"status": "ready", "component": "incident-store"})
                return
            if p.startswith("/v1/runbook-proposals"):
                route.fulfill(json={"items": [], "has_more": False})
                return
            if p.startswith("/v1/observability/overview"):
                route.fulfill(json={"schema_version": "live-observability/v1", "services": [], "series": {}})
                return
            if p.startswith("/v1/observability/risk"):
                route.fulfill(json={"schema_version": "live-risk/v1", "services": {}})
                return
            if p.startswith("/v1/admin/"):
                state["api_calls"].append(f"{req.method} {p}")
                state["admin_auth"].append(req.headers.get("authorization", ""))
                if p == "/v1/admin/services" and req.method == "GET":
                    route.fulfill(json=store.list_services())
                    return
                if p == "/v1/admin/discovery" and req.method == "GET":
                    route.fulfill(json=store.list_discovery())
                    return
            route.fulfill(status=404, json={"code": "not_found"})

        ctx.route("**/*", handler)
        page.goto(ORIGIN + ADMIN_PATH + "?lang=vi", wait_until="networkidle")
        page.get_by_text("Token local chỉ dùng cho Admin").wait_for()
        page.get_by_label("API access token").fill(admin_token)
        page.get_by_role("button", name="Kết nối").click()
        page.get_by_role("rowheader", name=re.compile(r"checkout-worker")).wait_for()
        assert state["incident_auth"] == [], f"Manual Admin login must not call /v1/incidents: {state['incident_auth']}"
        assert all(auth == f"Bearer {admin_token}" for auth in state["admin_auth"])

        # Returning to Operations must discard the local Admin token and require re-login.
        page.get_by_role("button", name="Quay lại Operations").first.click()
        page.get_by_text(re.compile(r"token Operations")).wait_for()
        page.get_by_label("API access token").wait_for()
        assert urlsplit(page.url).path == "/ui/"
        assert state["incident_auth"] == [], f"Returning from local Admin must not leak Admin token to /v1/incidents: {state['incident_auth']}"

        # Explicit re-login with operator token uses ONLY the operator token on /v1/incidents.
        page.get_by_label("API access token").fill(operator_token)
        page.get_by_role("button", name="Kết nối").click()
        page.get_by_text("Dữ liệu trực tiếp").wait_for()
        assert state["incident_auth"] and all(auth == f"Bearer {operator_token}" for auth in state["incident_auth"])

        # Reverse direction: Operations -> Admin in manual mode clears Operator token and requires Admin token.
        admin_calls_before_switch = len(state["admin_auth"])
        page.locator('a[href="/ui/admin/"]').click()
        page.get_by_text(re.compile(r"token Admin")).wait_for()
        page.get_by_label("API access token").wait_for()
        assert urlsplit(page.url).path == ADMIN_PATH
        assert len(state["admin_auth"]) == admin_calls_before_switch, "Operator token must not call /v1/admin/*"

        # Sign in directly on Admin again, then test browser Back (popstate) clears Admin session too.
        incidents_before_back = len(state["incident_auth"])
        page.get_by_label("API access token").fill(admin_token)
        page.get_by_role("button", name="Kết nối").click()
        page.get_by_role("rowheader", name=re.compile(r"checkout-worker")).wait_for()
        page.go_back()
        page.get_by_text(re.compile(r"token Operations")).wait_for()
        page.get_by_label("API access token").wait_for()
        assert urlsplit(page.url).path == "/ui/"
        assert len(state["incident_auth"]) == incidents_before_back, "popstate Back from manual Admin must not leak Admin token to /v1/incidents"

        # Forward (popstate) from Ops back to Admin with a live Ops token also clears the Ops session.
        page.get_by_label("API access token").fill(operator_token)
        page.get_by_role("button", name="Kết nối").click()
        page.get_by_text("Dữ liệu trực tiếp").wait_for()
        admin_calls_before_fwd = len(state["admin_auth"])
        page.go_forward()
        page.get_by_text(re.compile(r"token Admin")).wait_for()
        page.get_by_label("API access token").wait_for()
        assert urlsplit(page.url).path == ADMIN_PATH
        assert len(state["admin_auth"]) == admin_calls_before_fwd, "popstate Forward from manual Ops must not leak Operator token to /v1/admin/*"

        # Check on-demand investigation and the standalone report with a synthetic opening window.
        manual_cfg.update(endpoints_enabled=True, external_incidents_enabled=True)
        incident_id = "dslo-0123456789abcdef"
        path = "/v1/operations/external-incidents"
        start, end = "2026-12-27T04:00:00Z", "2026-12-27T04:02:00Z"
        identity = dict(incident_id=incident_id, endpoint_id="ep-" + "a"*32,
                        service="student-api", method="POST", route="/v1/student/enroll")
        summary = dict(**identity, source="dynamic-slo", state="incident", status="open",
                       started_at=start, confirmed_at=end, updated_at=end, last_bucket_end=end,
                       opened_revision=2, last_revision=2, recovered_at=None, recovered_revision=None,
                       thresholds={"p95_ms": 400, "error_rate_pct": 2}, peak_p95_ms=910,
                       peak_error_rate_pct=100, breach_buckets=2, recovery_buckets=0,
                       evidence_count=1, recovery_source=None)
        queries = []

        def investigation_handler(route):
            req = route.request
            assert req.method == "GET" and req.headers.get("authorization") == f"Bearer {operator_token}"
            target = urlsplit(req.url).path
            if target == path:
                route.fulfill(json=dict(items=[summary], total=1, limit=100, offset=0))
            elif target == f"{path}/{incident_id}":
                route.fulfill(json=dict(**summary, config_snapshot={"revision": 2}, evidence=[
                    dict(seq=1, kind="bucket", event_at=end, bucket_end=end, config_revision=2,
                         outcome="breach", payload={"hidden": "PRIVATE_MARKER"})]))
            else:
                assert target == f"{path}/{incident_id}/investigation"
                queries.append(target)
                route.fulfill(json=dict(**identity, revision=2, window_start=start, window_end=end,
                    received_at=end, source="jaeger", policy="external-trace-rca/v1", status="ranked",
                    qualified_root="course-service", actions_allowed=False, trace_count=3, violating_count=3,
                    votes=3, abstention_reasons=[], evidence_truncated=False,
                    edges=[dict(caller="student-api", callee="course-service", calls=3, errors=3, max_ms=910)],
                    evidence=[dict(trace_id="a"*32, span_id="b"*16, service="course-service", kind="server",
                                   duration_ms=910, http_status=503)]))

        page.route(ORIGIN + path + "**", investigation_handler)
        # Internal outages must not turn into a zero-incident or zero-approval claim.
        def unavailable(route):
            route.fulfill(status=503, json={"code": "incident_store_unavailable"})

        page.route(ORIGIN + "/v1/incidents*", unavailable, times=1)
        page.route(ORIGIN + "/v1/runbook-proposals*", unavailable)
        page.goto(ORIGIN + "/ui/?lang=en", wait_until="networkidle")
        page.get_by_label("API access token").fill(operator_token)
        page.locator('button[type="submit"]').click()
        page.get_by_text("Internal incident feed unavailable", exact=False).wait_for()
        assert not page.get_by_text("Remediation Success", exact=True).count()
        page.get_by_role("button", name="Refresh live data").click()
        page.get_by_text("Proposal data unavailable", exact=True).wait_for()
        assert "No pending approvals" not in page.locator("body").inner_text()
        page.unroute(ORIGIN + "/v1/runbook-proposals*", unavailable)
        page.get_by_role("button", name=re.compile(r"^Incidents")).first.click()
        page.get_by_role("button", name="Evidence (1)").click()
        investigate = page.get_by_role("button", name="Investigate", exact=True)
        investigate.wait_for()
        assert not queries
        investigate.click()
        page.get_by_text("Leading suspect · course-service").wait_for()
        page.get_by_role("button", name=re.compile(r"^vi$", re.I)).click()
        page.get_by_text("Nghi phạm chính · course-service").wait_for()
        page.get_by_role("button", name=re.compile(r"^en$", re.I)).click()
        page.get_by_text("Leading suspect · course-service").wait_for()
        assert len(queries) == 1
        for width in (1440, 768, 390):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        with page.expect_download() as download:
            page.get_by_role("button", name="Export HTML", exact=True).click()
        html = download.value.path().read_text(encoding="utf-8")
        assert "PRIVATE_MARKER" not in html and "HTTP 503" in html and "default-src 'none'" in html
        offline = ctx.new_page()
        requests = []
        offline.on("request", lambda request: requests.append(request.url))
        offline.set_content(html)
        offline.get_by_text("Leading suspect · course-service").wait_for()
        assert not requests

        panel = page.get_by_test_id("external-incidents-section")
        page.route(ORIGIN + path + "**", lambda route: route.fulfill(status=503, json={}), times=1)
        panel.get_by_role("button", name="Refresh external incidents").click()
        panel.get_by_test_id("external-incidents-error").wait_for()
        assert all(not re.search(r"\d", label) for label in panel.get_by_role("tab").all_inner_texts())
        recovered = "2026-12-27T04:05:00Z"
        summary.update(status="recovered", state="recovered", recovered_at=recovered,
                       updated_at=recovered, recovery_buckets=2, recovery_source="natural", recovered_revision=2)
        panel.get_by_role("button", name="Retry", exact=True).click()
        for stamp in (end, recovered):
            panel.locator(f'time[datetime="{stamp}"]').wait_for()
        ctx.close()
        return {
            "label": "manual-local-direct-admin",
            "api_calls": state["api_calls"],
            "admin_token_never_hit_incidents": all(auth != f"Bearer {admin_token}" for auth in state["incident_auth"]),
            "operator_token_never_hit_admin": all(auth != f"Bearer {operator_token}" for auth in state["admin_auth"]),
            "operator_token_hit_incidents": bool(state["incident_auth"]) and all(auth == f"Bearer {operator_token}" for auth in state["incident_auth"]),
            "popstate_both_directions_cleared": True,
            "investigation_offline_export": True,
            "external_calls": state["external_calls"],
            "page_errors": state["page_errors"],
        }

    def run_oidc_exit_reuse(browser) -> dict[str, Any]:
        store = AdminFixtureStore()
        state: dict[str, Any] = {
            "authorize": None,
            "incident_auth_during_admin": [],
            "incident_auth_after_exit": [],
            "ops_poll_during_admin": [],
            "phase": "admin",
            "access_token": None,
            "external_calls": [],
            "page_errors": [],
        }
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block", timezone_id="UTC")
        page = ctx.new_page()
        page.set_default_timeout(10000)
        page.on("pageerror", lambda err: state["page_errors"].append(str(err)))

        def handler(route):
            req = route.request
            url = urlsplit(req.url)
            query = parse_qs(url.query)
            if req.url.startswith(cfg["domain"] + "/oauth2/authorize?"):
                state["authorize"] = query
                route.fulfill(content_type="text/html", body="<p>Fixture OAuth authorize</p>")
                return
            if req.url == cfg["domain"] + "/oauth2/token":
                ts = int(time.time())
                nonce = state["authorize"]["nonce"][0]
                access = sign({"iss": cfg["issuer"], "client_id": cfg["client_id"], "sub": "fixture-user", "token_use": "access", "exp": ts + 300, "scope": f"{READ_SCOPE} {ADMIN_SCOPE}"})
                identity = sign({"iss": cfg["issuer"], "aud": cfg["client_id"], "sub": "fixture-user", "token_use": "id", "iat": ts, "exp": ts + 300, "nonce": nonce})
                state["access_token"] = access
                route.fulfill(json={"token_type": "Bearer", "access_token": access, "id_token": identity, "expires_in": 300})
                return
            if req.url == cfg["jwks_url"]:
                route.fulfill(json={"keys": [jwk]})
                return
            if not req.url.startswith(ORIGIN):
                state["external_calls"].append(req.url)
                route.abort()
                return
            p = url.path
            if p in (ADMIN_PATH, "/ui/admin", "/ui/", "/ui/callback"):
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
            if p.startswith("/v1/incidents"):
                auth = req.headers.get("authorization", "")
                if state["phase"] == "admin":
                    state["incident_auth_during_admin"].append(auth)
                else:
                    state["incident_auth_after_exit"].append(auth)
                route.fulfill(json={"schema_version": "1.0", "items": [], "next_cursor": None})
                return
            if p == "/ready":
                route.fulfill(json={"status": "ready", "dependencies": {"incident_store": True, "authentication": True, "model": True}})
                return
            if p == "/ready/incidents":
                route.fulfill(json={"status": "ready", "component": "incident-store"})
                return
            if p.startswith("/v1/runbook-proposals") or p.startswith("/v1/observability/"):
                if state["phase"] == "admin":
                    state["ops_poll_during_admin"].append(p)
                if p.startswith("/v1/runbook-proposals"):
                    route.fulfill(json={"items": [], "has_more": False})
                elif p.startswith("/v1/observability/overview"):
                    route.fulfill(json={"schema_version": "live-observability/v1", "services": [], "series": {}})
                else:
                    route.fulfill(json={"schema_version": "live-risk/v1", "services": {}})
                return
            if p == "/v1/admin/services":
                route.fulfill(json=store.list_services())
                return
            if p == "/v1/admin/discovery":
                route.fulfill(json=store.list_discovery())
                return
            route.fulfill(status=404, json={"code": "not_found"})

        ctx.route("**/*", handler)
        # Step A: Direct OIDC login on /ui/admin/ -> 0 incident calls -> exit to /ui/ reuses exact token.
        page.goto(ORIGIN + ADMIN_PATH + "?lang=vi", wait_until="networkidle")
        page.get_by_role("button", name=re.compile(r"Cognito|Đăng nhập|Sign in", re.I)).click()
        page.wait_for_url(cfg["domain"] + "/oauth2/authorize?*")
        page.goto(ORIGIN + "/ui/callback?code=fixture-code&state=" + state["authorize"]["state"][0], wait_until="networkidle")
        page.get_by_role("rowheader", name=re.compile(r"checkout-worker")).wait_for()
        assert state["incident_auth_during_admin"] == []

        state["phase"] = "ops"
        page.get_by_role("button", name="Quay lại Operations").first.click()
        page.get_by_text("Dữ liệu trực tiếp").wait_for()
        assert urlsplit(page.url).path == "/ui/"

        # Step B: Switch Operations -> Admin in OIDC mode: reuses session and halts periodic Ops polling.
        state["phase"] = "admin"
        state["incident_auth_during_admin"].clear()
        state["ops_poll_during_admin"].clear()
        page.clock.install()
        page.locator('a[href="/ui/admin/"]').click()
        page.get_by_role("rowheader", name=re.compile(r"checkout-worker")).wait_for()
        assert urlsplit(page.url).path == ADMIN_PATH
        page.clock.fast_forward(35_000)
        page.wait_for_timeout(150)

        expected = f"Bearer {state['access_token']}"
        ctx.close()
        return {
            "label": "oidc-exit-reuses-session",
            "zero_incident_calls_during_admin": not state["incident_auth_during_admin"],
            "zero_ops_polls_during_admin": not state["ops_poll_during_admin"],
            "reused_same_oidc_token_in_ops": bool(state["incident_auth_after_exit"]) and all(a == expected for a in state["incident_auth_after_exit"]),
            "external_calls": state["external_calls"],
            "page_errors": state["page_errors"],
        }

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            admin_res = run_session(browser, has_admin_scope=True, label="authorized", interactive=True)
            denied_scope_res = run_session(browser, has_admin_scope=False, label="forbidden-missing-scope")
            denied_backend_res = run_session(browser, has_admin_scope=True, force_backend_403=True, label="forbidden-backend-403")
            manual_res = run_manual_session(browser)
            oidc_exit_res = run_oidc_exit_reuse(browser)
        finally:
            browser.close()

    ok = (
        admin_res["landed_admin"]
        and not any(admin_res["overflow"].values())
        and not admin_res["incident_calls"]
        and not admin_res["external_calls"]
        and not admin_res["page_errors"]
        and admin_res["all_admin_calls_carried_bearer"] is True
        and set(admin_res["completed_flows"]) == {
            "services_loaded", "discovery_and_verify", "create_rev1",
            "edit_rev2", "toggle_disable_enable", "history_and_restore_rev5",
            "ignore_closed_editor_reload",
        }
        and denied_scope_res["landed_admin"]
        and denied_scope_res["assert_403_visible"]
        and not any(denied_scope_res["overflow"].values())
        and not denied_scope_res["incident_calls"]
        and not denied_scope_res["external_calls"]
        and not denied_scope_res["page_errors"]
        and denied_backend_res["landed_admin"]
        and denied_backend_res["assert_403_visible"]
        and denied_backend_res["admin_403_count"] >= 1
        and not any(denied_backend_res["overflow"].values())
        and not denied_backend_res["incident_calls"]
        and not denied_backend_res["external_calls"]
        and not denied_backend_res["page_errors"]
        and manual_res["admin_token_never_hit_incidents"]
        and manual_res["operator_token_never_hit_admin"]
        and manual_res["operator_token_hit_incidents"]
        and manual_res["popstate_both_directions_cleared"]
        and not manual_res["external_calls"]
        and not manual_res["page_errors"]
        and oidc_exit_res["zero_incident_calls_during_admin"]
        and oidc_exit_res["zero_ops_polls_during_admin"]
        and oidc_exit_res["reused_same_oidc_token_in_ops"]
        and not oidc_exit_res["external_calls"]
        and not oidc_exit_res["page_errors"]
    )
    return {
        "ok": ok,
        "authorized": admin_res,
        "forbidden_missing_scope": denied_scope_res,
        "forbidden_backend_403": denied_backend_res,
        "manual_local_direct_admin": manual_res,
        "oidc_exit_reuses_session": oidc_exit_res,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="Validate fixtures and contract without dist")
    parser.add_argument("--dist", type=Path, help="Built web/dist directory (--base=/ui/)")
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--out", type=Path, default=Path("/tmp/admin-ui-check-out"))
    args = parser.parse_args()

    if args.self_test:
        print(json.dumps(run_self_test(), indent=2))
        return 0
    if not args.dist:
        parser.error("Provide --dist <web/dist> or --self-test")
    result = run_browser_check(args.dist, args.repo, args.out)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
