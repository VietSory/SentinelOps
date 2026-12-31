"""One independent, persistent sign-in for the two hosted example applications."""
from __future__ import annotations

from collections import deque
from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import parse_qs

import httpx
from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from scripts.admin_demo.student_api import PORTAL_HTML
from scripts.commerce_demo.storefront import STATIC_DIR, STATIC_FILES, StorefrontBackend

ROOT = "/ui/sites/"
COOKIE = "__Secure-sites"
LIFETIME = 400 * 86400
HEADERS = {
    "Cache-Control": "private, no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self'; "
                               "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                               "form-action 'self'; base-uri 'none'",
}


class HostedShop(StorefrontBackend):
    def inventory_url(self, sku: str) -> str:
        return f"http://inventory-service:8000/v1/inventory/{sku}"

    def checkout_url(self) -> str:
        return "http://checkout-service:8000/v1/checkout"


class Access:
    """Only salted credential verifiers and digests of random cookies are persisted."""

    def __init__(self, root: Path, credential: str):
        self.username, salt, verifier = credential.split(":")
        self.salt = bytes.fromhex(salt)
        self.verifier = bytes.fromhex(verifier)
        if not self.username or len(self.salt) != 16 or len(self.verifier) != 32:
            raise ValueError("Invalid site credential")
        self.db = root / "site-access.sqlite3"
        self.lock = threading.Lock()
        self.failures = deque()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS logins (digest BLOB PRIMARY KEY, expiry INTEGER NOT NULL)")

    def digest(self, cookie):
        return hmac.digest(self.verifier, cookie.encode(), "sha256")

    def login(self, username, password):
        with self.lock:
            now = int(time.time())
            while self.failures and self.failures[0] < now - 60:
                self.failures.popleft()
            if len(self.failures) >= 10:
                return 429, None
            actual = hashlib.scrypt(password.encode(), salt=self.salt, n=32768, r=8, p=3,
                                    maxmem=64 * 1024**2, dklen=32)
            if not hmac.compare_digest(actual, self.verifier) or username != self.username:
                self.failures.append(now)
                return 401, None
            cookie = secrets.token_urlsafe(32)
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("DELETE FROM logins WHERE expiry<=?", (now,))
                db.execute("INSERT INTO logins VALUES (?,?)", (self.digest(cookie), now + LIFETIME))
            return 303, cookie

    def valid(self, cookie, *, renew=False, logout=False):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", cookie):
            return False
        digest = self.digest(cookie)
        now = int(time.time())
        with closing(sqlite3.connect(self.db)) as db, db:
            if logout:
                db.execute("DELETE FROM logins WHERE digest=?", (digest,))
                return False
            if renew:
                return db.execute("UPDATE logins SET expiry=? WHERE digest=? AND expiry>?",
                                  (now + LIFETIME, digest, now)).rowcount == 1
            return bool(db.execute("SELECT 1 FROM logins WHERE digest=? AND expiry>?", (digest, now)).fetchone())


def remember(response, cookie):
    response.set_cookie(COOKIE, cookie, max_age=LIFETIME, secure=True, httponly=True, samesite="lax", path=ROOT)
    return response


async def read_body(request, expected):
    if request.headers.get("content-type", "").split(";")[0].lower() != expected:
        raise ValueError
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 2048:
            raise ValueError
        data.extend(chunk)
    return data.decode("utf-8")


def site_pages():
    template = Path(__file__).with_name("sites.html").read_text(encoding="utf-8")
    shop = (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace('href="/"', 'href="./"')
    shop = shop.replace('"/static/', '"static/').replace(
        "<!-- account-nav -->", '<a class="nav-link" href="../">Ứng dụng</a>')
    student = PORTAL_HTML.replace('"/v1/student/', '"api/').replace(
        "<!-- account-nav -->", '<a href="../" class="nav-item" style="color:white">← Chọn ứng dụng</a>')
    # Keep inline code out of the CSP allowlist. Serve the existing fixed script separately.
    before, rest = student.split("<script>", 1)
    script, after = rest.split("</script>", 1)
    student = before + '<script src="student.js"></script>' + after
    return template, shop, student, script


def install_sites(app, root: Path, origin: str):
    access = Access(root, os.environ["SITE_CREDENTIAL"])
    student_key = os.environ["SITE_STUDENT_KEY"]
    if len(student_key) < 32:
        raise ValueError("Missing student gateway key")
    router = APIRouter(prefix=ROOT.rstrip("/"), include_in_schema=False)
    store = HostedShop(checkout_port=8000, inventory_port=8000)
    template, shop, student, script = site_pages()

    def page(target, status=200, logged_in=False):
        error = {401: "Tên đăng nhập hoặc mật khẩu chưa đúng.",
                 429: "Quá nhiều lần đăng nhập. Vui lòng thử lại sau một phút."}.get(status, "")
        html = (template.replace("{{target}}", target).replace("{{error}}", error)
                .replace("{{mode}}", "home" if logged_in else "login"))
        return HTMLResponse(html, status, headers=HEADERS)

    def denied(status=401):
        return JSONResponse({"error": "access_denied"}, status, headers=HEADERS)

    def same_origin(request):
        return request.headers.getlist("origin") == [origin]

    @router.get("/")
    @router.get("/shop/")
    @router.get("/student/")
    async def entry(request: Request):
        target = request.url.path.removeprefix(ROOT)
        cookie = request.cookies.get(COOKIE, "")
        if not await run_in_threadpool(access.valid, cookie, renew=True):
            return page(target)
        if not target:
            return remember(page("", logged_in=True), cookie)
        return remember(HTMLResponse(shop if target == "shop/" else student, headers=HEADERS), cookie)

    @router.post("/login")
    async def login(request: Request):
        if not same_origin(request):
            return denied(403)
        try:
            fields = parse_qs(await read_body(request, "application/x-www-form-urlencoded"),
                              max_num_fields=3, keep_blank_values=True, strict_parsing=True)
            target = fields.get("next", [""])[0]
            if target not in ("", "shop/", "student/"):
                raise ValueError
            status, cookie = await run_in_threadpool(access.login, fields["username"][0], fields["password"][0])
        except (KeyError, ValueError):
            return denied(400)
        if not cookie:
            return page(target, status)
        return remember(RedirectResponse(ROOT + target, 303, headers=HEADERS), cookie)

    @router.post("/logout")
    async def logout(request: Request):
        if not same_origin(request):
            return denied(403)
        await run_in_threadpool(access.valid, request.cookies.get(COOKIE, ""), logout=True)
        result = RedirectResponse(ROOT, 303, headers=HEADERS)
        result.delete_cookie(COOKIE, path=ROOT, secure=True, httponly=True, samesite="lax")
        return result

    @router.get("/shop/static/{filename}")
    @router.get("/student/student.js")
    def asset(request: Request, filename: str = ""):
        if not access.valid(request.cookies.get(COOKIE, "")):
            return denied()
        if request.url.path == ROOT + "student/student.js":
            return Response(script, media_type="application/javascript", headers=HEADERS)
        item = STATIC_FILES.get("/static/" + filename)
        if not item:
            return denied(404)
        data = (STATIC_DIR / item[0]).read_bytes()
        if filename == "app.js":
            data = data.replace(b'"/static/', b'"static/').replace(b'"/api/', b'"api/')
        return Response(data, media_type=item[1], headers=HEADERS)

    @router.get("/shop/api/catalog")
    @router.post("/shop/api/checkout")
    @router.get("/student/api/grades")
    @router.get("/student/api/courses")
    @router.post("/student/api/enroll")
    async def data(request: Request):
        if not await run_in_threadpool(access.valid, request.cookies.get(COOKIE, "")):
            return denied()
        path = request.url.path.removeprefix(ROOT)
        payload = None
        if request.method == "POST":
            if not same_origin(request):
                return denied(403)
            try:
                payload = json.loads(await read_body(request, "application/json"))
                if not isinstance(payload, dict):
                    raise ValueError
            except (ValueError, RecursionError):
                return denied(400)
        if path == "shop/api/catalog":
            return JSONResponse(await run_in_threadpool(store.get_catalog), headers=HEADERS)
        if path == "shop/api/checkout":
            if not payload.get("client_request_id"):
                return denied(400)
            status, result = await run_in_threadpool(store.checkout, payload)
            return JSONResponse(result, status, headers=HEADERS)
        if payload is not None and (set(payload) != {"action", "code"} or
                                    payload["action"] not in ("enroll", "drop") or
                                    not isinstance(payload["code"], str) or
                                    not re.fullmatch(r"[A-Z]{3}[0-9]{3}", payload["code"])):
            return denied(400)
        url = "http://student-portal.sentinelops-education.svc.cluster.local:8105/v1/student/" + path.split("/")[-1]
        try:
            async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
                result = await client.request(request.method, url, json=payload,
                                              headers={"Authorization": "Bearer " + student_key})
            return JSONResponse(result.json(), result.status_code, headers=HEADERS)
        except (httpx.HTTPError, ValueError):
            return JSONResponse({"error": "service_unavailable"}, 502, headers=HEADERS)

    app.include_router(router)
