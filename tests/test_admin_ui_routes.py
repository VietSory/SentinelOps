from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from sentinelops.api import create_app
from sentinelops.api_settings import Settings
from sentinelops.oidc import OidcConfig
from sentinelops.ui.routes import ASSETS

REAL_DIST = Path(__file__).resolve().parents[1] / "web" / "dist"
ISSUER = "https://idp.example/pool"


def _make_fake_dist(root: Path) -> Path:
    dist = root / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<!doctype html><html><head>'
        '<script type="module" src="/ui/assets/index-abc123.js"></script>'
        '<link rel="stylesheet" href="/ui/assets/index-def456.css">'
        '</head><body><div id="root">REACT_ADMIN_DIST</div></body></html>',
        encoding="utf-8",
    )
    (assets / "index-abc123.js").write_text("console.log('react');", encoding="utf-8")
    (assets / "index-def456.css").write_text("body{color:#111}", encoding="utf-8")
    # Attempted shadowing of legacy client.js and workspace.js must never succeed.
    (assets / "client.js").write_text("EVIL_CLIENT_SHADOW", encoding="utf-8")
    (assets / "workspace.js").write_text("EVIL_WORKSPACE_SHADOW", encoding="utf-8")
    # Disallowed extensions and dotfiles.
    (assets / "source.js.map").write_text("{}", encoding="utf-8")
    (assets / "secret.json").write_text('{"k":"v"}', encoding="utf-8")
    (assets / ".env").write_text("SECRET=1", encoding="utf-8")
    (assets / "page.html").write_text("<html></html>", encoding="utf-8")
    # Symlink escape outside dist/assets.
    outside = root / "outside.js"
    outside.write_text("OUTSIDE_SECRET", encoding="utf-8")
    (assets / "escape.js").symlink_to(outside)
    return dist


def test_admin_ui_dist_settings_validation(monkeypatch):
    for bad in ("", "   ", "http://example.invalid/dist", "/tmp/a\x00b"):
        with pytest.raises(ValueError, match="SENTINELOPS_ADMIN_UI_DIST"):
            Settings(admin_ui_dist=bad)
    monkeypatch.setenv("SENTINELOPS_ADMIN_UI_DIST", str(REAL_DIST))
    assert Settings.from_env().admin_ui_dist == str(REAL_DIST)


def test_legacy_default_and_feature_off_return_404_for_admin_ui(tmp_path):
    dist = _make_fake_dist(tmp_path)
    for settings in (
        Settings(),
        Settings(admin_enabled=False, admin_ui_dist=str(dist)),
        Settings(admin_enabled=True, admin_ui_dist=None),
    ):
        with TestClient(create_app(settings)) as api:
            legacy = api.get("/ui/")
            assert legacy.status_code == 200 and "Connect to your workspace" in legacy.text
            assert "REACT_ADMIN_DIST" not in legacy.text
            assert api.get("/ui/admin").status_code == 404
            assert api.head("/ui/admin").status_code == 404
            assert api.get("/ui/admin/").status_code == 404
            assert api.head("/ui/admin/").status_code == 404
            assert api.get("/ui/assets/index-abc123.js").status_code == 404
            assert api.get("/ui/assets/client.js").text == (ASSETS / "client.js").read_text(encoding="utf-8")


def test_admin_react_routes_reload_legacy_preservation_mime_csp_and_traversal(tmp_path):
    dist = _make_fake_dist(tmp_path)
    oidc = OidcConfig(
        ISSUER,
        "sentinelops-client",
        ISSUER + "/.well-known/jwks.json",
        audience_claim="client_id",
        login_domain="https://login.example",
    )
    settings = Settings(environment="aws-dev", oidc=oidc, admin_enabled=True, admin_ui_dist=str(dist))
    with TestClient(create_app(settings)) as api:
        # GET/HEAD reload across all React entry points.
        for path in ("/ui/admin/", "/ui/admin", "/ui/", "/ui/callback"):
            get_res = api.get(path)
            head_res = api.head(path)
            assert get_res.status_code == 200 and head_res.status_code == 200
            assert "text/html" in get_res.headers["content-type"]
            assert "REACT_ADMIN_DIST" in get_res.text
            csp = get_res.headers["content-security-policy"]
            assert "default-src 'none'" in csp
            assert "script-src 'self'" in csp
            assert "unsafe-inline" not in csp
            assert "connect-src 'self' https://login.example https://idp.example" in csp
            assert get_res.headers["x-content-type-options"] == "nosniff"
            assert get_res.headers["x-frame-options"] == "DENY"
            assert get_res.headers["referrer-policy"] == "no-referrer"
            assert get_res.headers["cache-control"] == "no-store"

        # Dist JS/CSS served with exact MIME types and strict headers.
        js = api.get("/ui/assets/index-abc123.js")
        assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
        assert api.head("/ui/assets/index-abc123.js").status_code == 200
        css = api.get("/ui/assets/index-def456.css")
        assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")

        # Legacy client.js and workspace.js are never shadowed by dist/assets/.
        for name in ("client.js", "workspace.js"):
            res = api.get(f"/ui/assets/{name}")
            assert res.status_code == 200
            assert "EVIL_" not in res.text
            assert res.text == (ASSETS / name).read_text(encoding="utf-8")

        # Traversal, symlink escape, dotfiles, and disallowed extensions are blocked.
        for bad in (
            "..%2Findex.html",
            "..%2F..%2Fapi_settings.py",
            "foo..bar.js",
            "escape.js",
            "source.js.map",
            "secret.json",
            ".env",
            "page.html",
            "missing.js",
        ):
            assert api.get(f"/ui/assets/{bad}").status_code == 404, bad

        assert "/ui/admin/" not in api.get("/openapi.json").json()["paths"]
        assert "/ui/admin" not in api.get("/openapi.json").json()["paths"]


def test_real_web_dist_build_serves_all_assets_and_routes():
    if not (REAL_DIST / "index.html").is_file():
        pytest.skip(f"{REAL_DIST} not present")
    settings = Settings(admin_enabled=True, admin_ui_dist=str(REAL_DIST))
    with TestClient(create_app(settings)) as api:
        index_html = (REAL_DIST / "index.html").read_text(encoding="utf-8")
        for path in ("/ui/admin/", "/ui/admin", "/ui/", "/ui/callback"):
            res = api.get(path)
            assert res.status_code == 200 and res.text == index_html
            assert api.head(path).status_code == 200
            assert "connect-src 'self'" in res.headers["content-security-policy"]
        for asset in sorted((REAL_DIST / "assets").iterdir()):
            res = api.get(f"/ui/assets/{asset.name}")
            assert res.status_code == 200, asset.name
            expected_mime = "text/css" if asset.suffix == ".css" else "text/javascript"
            assert res.headers["content-type"].startswith(expected_mime)
        for name in ("client.js", "workspace.js"):
            res = api.get(f"/ui/assets/{name}")
            assert res.status_code == 200
            assert res.text == (ASSETS / name).read_text(encoding="utf-8")
        assert api.get("/ui/assets/..%2Findex.html").status_code == 404


def test_missing_admin_ui_dist_fails_closed_without_breaking_health(tmp_path):
    settings = Settings(admin_enabled=True, admin_ui_dist=str(tmp_path / "missing"))
    with TestClient(create_app(settings)) as api:
        assert api.get("/health").status_code == 200
        assert api.get("/ui/admin/").status_code == 404
        assert api.get("/ui/").status_code == 404
        assert api.get("/ui/assets/client.js").status_code == 200
