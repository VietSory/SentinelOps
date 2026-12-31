from pathlib import Path
import re

from fastapi import APIRouter, HTTPException
from starlette.responses import FileResponse, RedirectResponse

ASSETS = Path(__file__).resolve().parent/'assets'
ASSET_NAMES = frozenset({
    'app.js','client.js','workspace.js','styles.css',
    'deeplinks.js','filters.js','summary.js','proposalwatch.js',
    'deeplinks.css','filters.css','summary.css','proposalwatch.css',
})
DIST_ASSET_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(js|css|svg|png|jpg|jpeg|webp|woff2)')
DIST_MEDIA_TYPES = {
    '.js':'text/javascript',
    '.css':'text/css',
    '.svg':'image/svg+xml',
    '.png':'image/png',
    '.jpg':'image/jpeg',
    '.jpeg':'image/jpeg',
    '.webp':'image/webp',
    '.woff2':'font/woff2',
}
HEADERS = {
    'Content-Security-Policy':"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
    'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY',
}


def asset_headers(name: str):
    # Only Vite content-addressed assets are reusable across releases.
    if re.fullmatch(r"[A-Za-z0-9_-]+-[A-Za-z0-9_-]{8}\.(?:js|css)", name):
        return {**HEADERS, "Cache-Control": "public, max-age=31536000, immutable"}
    return {**HEADERS, "Cache-Control": "no-store"}


def _serve_legacy_index():
    return FileResponse(ASSETS/'index.html',headers=HEADERS)


def _serve_legacy_asset(name: str):
    path = ASSETS/name
    if name not in ASSET_NAMES or not path.is_file():
        raise HTTPException(404,'UI asset not found')
    media_type = 'text/css' if name.endswith('.css') else 'text/javascript'
    return FileResponse(path,headers=asset_headers(name),media_type=media_type)


def build_ui_router(admin_ui_dist: str | Path | None = None):
    ui_router = APIRouter(include_in_schema=False)
    dist_root = Path(admin_ui_dist).resolve() if admin_ui_dist is not None else None

    def serve_index():
        if dist_root is None:
            return _serve_legacy_index()
        index = (dist_root/'index.html').resolve()
        if not index.is_relative_to(dist_root) or not index.is_file():
            raise HTTPException(404,'UI build index not found')
        return FileResponse(index,headers=HEADERS,media_type='text/html')

    @ui_router.get('/ui')
    async def ui_redirect():
        return RedirectResponse('/ui/',headers=HEADERS)

    @ui_router.api_route('/ui/',methods=['GET','HEAD'])
    async def index_route():
        return serve_index()

    if dist_root is not None:
        @ui_router.api_route('/ui/admin',methods=['GET','HEAD'])
        @ui_router.api_route('/ui/admin/',methods=['GET','HEAD'])
        async def admin_index_route():
            return serve_index()

    @ui_router.api_route('/ui/assets/{name}',methods=['GET','HEAD'])
    async def asset_route(name: str):
        # Always preserve legacy client/workspace/operator assets without shadowing.
        if name in ASSET_NAMES:
            return _serve_legacy_asset(name)
        if dist_root is None or '..' in name or not DIST_ASSET_RE.fullmatch(name):
            raise HTTPException(404,'UI asset not found')
        assets_dir = (dist_root/'assets').resolve()
        if not assets_dir.is_relative_to(dist_root) or not assets_dir.is_dir():
            raise HTTPException(404,'UI asset not found')
        candidate = (assets_dir/name).resolve()
        if not candidate.is_relative_to(assets_dir) or not candidate.is_file():
            raise HTTPException(404,'UI asset not found')
        media_type = DIST_MEDIA_TYPES.get(candidate.suffix.lower())
        if media_type is None:
            raise HTTPException(404,'UI asset not found')
        return FileResponse(candidate,headers=asset_headers(name),media_type=media_type)

    return ui_router, serve_index


router = build_ui_router()[0]


async def ui_index():
    return _serve_legacy_index()


async def ui_asset(name: str):
    return _serve_legacy_asset(name)


async def ui_redirect():
    return RedirectResponse('/ui/',headers=HEADERS)
