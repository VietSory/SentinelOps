import hashlib
import secrets

from fastapi import FastAPI
from fastapi.testclient import TestClient

from scripts.public_sites import COOKIE, ROOT, install_sites, HostedShop
from sentinelops.ui.routes import asset_headers


def test_hashed_assets_only():
    for name in ['client.js', 'workspace.js', 'index.html', 'index.css', 'plain.js']:
        assert asset_headers(name)['Cache-Control'] == 'no-store'
    assert 'immutable' in asset_headers('App-1111az_-.js')['Cache-Control']


def test_shared_login_restart_scope_and_revocation(monkeypatch, tmp_path):
    origin = 'https://portal.example'
    user, password, salt = 'guest', secrets.token_hex(16), secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3, dklen=32, maxmem=64 * 1024**2)
    monkeypatch.setenv('SITE_CREDENTIAL', f'{user}:{salt.hex()}:{digest.hex()}')
    monkeypatch.setenv('SITE_STUDENT_KEY', secrets.token_urlsafe(32))
    monkeypatch.setattr(HostedShop, 'get_catalog', lambda self: {'items': []})
    def start():
        app = FastAPI()
        install_sites(app, tmp_path, origin)
        return TestClient(app, base_url=origin, follow_redirects=False)
    client = start()
    for target in ['', 'student/', 'shop/']:
        response = client.get(ROOT + target)
        assert 'Đăng nhập' in response.text and 'no-store' in response.headers['cache-control']
    for target in ['shop/api/catalog', 'student/api/grades', 'shop/static/app.js', 'student/student.js']:
        assert client.get(ROOT + target).status_code == 401
    assert '<meta name="referrer" content="same-origin">' in client.get(ROOT).text
    login = {'username': user, 'password': password, 'next': 'student/'}
    headers = {'Origin': origin}
    assert client.post(ROOT + 'login', data=login).status_code == 403
    assert client.post(ROOT + 'login', headers=headers, data={**login, 'next': '//elsewhere'}).status_code == 400
    assert client.post(ROOT + 'login', headers=headers, data={**login, 'password': 'bad'}).status_code == 401
    response = client.post(ROOT + 'login', data=login, headers=headers)
    assert response.status_code == 303 and response.headers['location'] == ROOT + 'student/'
    assert all(v in response.headers['set-cookie'] for v in ('HttpOnly', 'Secure', 'SameSite=lax', 'Path=/ui/sites/', 'Max-Age='))
    before = client.cookies[COOKIE]
    assert 'Bảng điểm học phần' in client.get(ROOT + 'student/').text
    assert 'shop' in client.get(ROOT).text
    assert 'static/app.js' in client.get(ROOT + 'shop/').text
    assert client.get(ROOT + 'shop/api/catalog').json() == {'items': []}
    assert client.post(ROOT + 'student/api/enroll', json={}).status_code == 403
    assert client.post(ROOT + 'student/api/enroll', json={'code': '../bad'}, headers=headers).status_code == 400
    assert client.get(ROOT + 'student/api/_demo/fault').status_code == 404
    assert client.post(ROOT + 'shop/api/checkout', headers=headers, json={'client_request_id':'0123456789','amount':1}).status_code == 422
    assert client.post(ROOT + 'logout').status_code == 403
    restored = start()
    restored.cookies.update(client.cookies)
    assert 'Bảng điểm học phần' in restored.get(ROOT + 'student/').text
    assert restored.post(ROOT + 'logout', headers=headers).status_code == 303
    assert client.cookies[COOKIE] == before
    assert client.get(ROOT + 'shop/api/catalog').status_code == 401
