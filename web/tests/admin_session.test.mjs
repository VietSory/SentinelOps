import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';

const require = createRequire(new URL('../package.json', import.meta.url));
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const { MotionConfig } = await import('framer-motion');

const server = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url)),
  optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false, watch: null },
  appType: 'custom',
  logLevel: 'error',
});
test.after(() => server.close());

const {
  ADMIN_PATH,
  OPERATIONS_PATH,
  RETURN_TO_STORAGE_KEY,
  RETURN_TO_TTL_MS,
  canReuseSessionForOperations,
  clearPendingReturnPath,
  consumePendingReturnPath,
  createAdminRequester,
  getAdminScope,
  getReadScope,
  hasJwtScope,
  isAdminRoute,
  isAdminScopeConfigured,
  isExternalIncidentsEnabled,
  routeFromPathname,
  safeInternalReturnPath,
  savePendingReturnPath,
  validateAdminApiPath,
} = await server.ssrLoadModule('/src/live/adminSession.ts');
const { LocaleProvider } = await server.ssrLoadModule('/src/i18n/LocaleContext.tsx');
const { default: App } = await server.ssrLoadModule('/src/App.tsx');

function memoryStorage() {
  const data = new Map();
  return {
    getItem: (key) => (data.has(key) ? data.get(key) : null),
    setItem: (key, value) => { data.set(key, String(value)); },
    removeItem: (key) => { data.delete(key); },
    dump: () => Object.fromEntries(data),
  };
}

function fakeJwt(payload) {
  const encode = (obj) =>
    Buffer.from(JSON.stringify(obj), 'utf8').toString('base64url');
  return `${encode({ alg: 'RS256', kid: 'k1' })}.${encode(payload)}.sig`;
}

function renderApp(live, isEn = true) {
  const previous = globalThis.window;
  globalThis.window = { location: { search: isEn ? '?lang=en' : '?lang=vi', pathname: '/ui/', hash: '' } };
  try {
    return renderToStaticMarkup(
      React.createElement(
        MotionConfig,
        { isStatic: true },
        React.createElement(LocaleProvider, null, React.createElement(App, { live })),
      ),
    );
  } finally {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  }
}

test('route helpers recognize /ui/admin and reject unsafe return destinations', () => {
  assert.equal(isAdminRoute('/ui/admin'), true);
  assert.equal(isAdminRoute('/ui/admin/'), true);
  assert.equal(isAdminRoute('/ui/admin/services'), true);
  assert.equal(isAdminRoute('/ui/'), false);
  assert.equal(isAdminRoute('/ui/demo/admin/'), false);
  assert.equal(routeFromPathname('/ui/admin/'), 'admin');
  assert.equal(routeFromPathname('/ui/'), 'operations');

  assert.equal(safeInternalReturnPath('/ui/admin'), ADMIN_PATH);
  assert.equal(safeInternalReturnPath('/ui/admin/'), ADMIN_PATH);
  assert.equal(safeInternalReturnPath('/ui'), OPERATIONS_PATH);
  assert.equal(safeInternalReturnPath('/ui/'), OPERATIONS_PATH);
  // Open-redirect and traversal attempts always fall back to /ui/.
  for (const bad of [
    'https://evil.example/ui/admin/',
    '//evil.example/ui/admin/',
    '/ui/admin/../demo/',
    '/ui/admin/?next=https://evil.example',
    '/ui/admin/#frag',
    'javascript:alert(1)',
    '',
    null,
    undefined,
  ]) {
    assert.equal(safeInternalReturnPath(bad), OPERATIONS_PATH, `should reject ${String(bad)}`);
  }
});

test('pending return destination survives one-use OIDC callback and enforces TTL', () => {
  const storage = memoryStorage();
  let now = 1_000_000;

  assert.equal(savePendingReturnPath('/ui/admin/', storage, () => now), ADMIN_PATH);
  assert.ok(storage.getItem(RETURN_TO_STORAGE_KEY));
  // First consume returns /ui/admin/ and deletes the entry.
  assert.equal(consumePendingReturnPath(storage, () => now + 1000), ADMIN_PATH);
  assert.equal(storage.getItem(RETURN_TO_STORAGE_KEY), null);
  // Second consume falls back to /ui/.
  assert.equal(consumePendingReturnPath(storage, () => now + 2000), OPERATIONS_PATH);

  // Operations login clears any stale Admin return target.
  savePendingReturnPath('/ui/admin/', storage, () => now);
  savePendingReturnPath('/ui/', storage, () => now);
  assert.equal(consumePendingReturnPath(storage, () => now), OPERATIONS_PATH);

  // Explicit clear removes pending return target.
  savePendingReturnPath('/ui/admin/', storage, () => now);
  clearPendingReturnPath(storage);
  assert.equal(storage.getItem(RETURN_TO_STORAGE_KEY), null);

  // Expired transaction falls back to /ui/.
  savePendingReturnPath('/ui/admin/', storage, () => now);
  assert.equal(consumePendingReturnPath(storage, () => now + RETURN_TO_TTL_MS + 1), OPERATIONS_PATH);

  // Corrupt or evil payload in storage falls back safely to /ui/.
  storage.setItem(RETURN_TO_STORAGE_KEY, JSON.stringify({ path: 'https://evil.example', created_at: now }));
  assert.equal(consumePendingReturnPath(storage, () => now), OPERATIONS_PATH);
  storage.setItem(RETURN_TO_STORAGE_KEY, '{not-json');
  assert.equal(consumePendingReturnPath(storage, () => now), OPERATIONS_PATH);
});

test('auth-config admin_scope detection and JWT scope UI hint', () => {
  assert.equal(getAdminScope(null), null);
  assert.equal(getAdminScope({ mode: 'oidc' }), null);
  assert.equal(getAdminScope({ mode: 'oidc', admin_scope: '' }), null);
  assert.equal(getAdminScope({ mode: 'oidc', admin_scope: 'bad scope' }), null);
  assert.equal(getAdminScope({ mode: 'oidc', admin_scope: 'sentinelops/admin.write' }), 'sentinelops/admin.write');
  assert.equal(isAdminScopeConfigured({ admin_scope: 'sentinelops/admin.write' }), true);
  assert.equal(isAdminScopeConfigured({ mode: 'manual' }), false);

  assert.equal(isExternalIncidentsEnabled({ mode: 'manual', external_incidents_enabled: true }), true);
  assert.equal(isExternalIncidentsEnabled({ mode: 'oidc', external_incidents_enabled: true }), true);
  for (const cfg of [
    null,
    undefined,
    [],
    { mode: 'manual' },
    { mode: 'manual', admin_scope: 'sentinelops/admin.write' },
    { mode: 'manual', external_incidents_enabled: false },
    { mode: 'manual', external_incidents_enabled: 'true' },
    { mode: 'manual', external_incidents_enabled: 1 },
  ]) {
    assert.equal(isExternalIncidentsEnabled(cfg), false);
  }

  const withScope = fakeJwt({ scope: 'openid sentinelops/incidents.read sentinelops/admin.write' });
  const withScp = fakeJwt({ scp: ['sentinelops/incidents.read', 'sentinelops/admin.write'] });
  const readOnly = fakeJwt({ scope: 'openid sentinelops/incidents.read' });
  const noScope = fakeJwt({ sub: 'alice' });

  assert.equal(hasJwtScope(withScope, 'sentinelops/admin.write'), true);
  assert.equal(hasJwtScope(withScp, 'sentinelops/admin.write'), true);
  assert.equal(hasJwtScope(readOnly, 'sentinelops/admin.write'), false);
  assert.equal(hasJwtScope(noScope, 'sentinelops/admin.write'), false);
  // Non-JWT manual token defers authorization check to the backend API.
  assert.equal(hasJwtScope('opaque-local-token-32-chars-long', 'sentinelops/admin.write'), null);

  // Read scope & reuse guard: prevent mixing local Admin-only tokens into Operations (#0112).
  const oidcCfg = { mode: 'oidc', read_scope: 'sentinelops/incidents.read', admin_scope: 'sentinelops/admin.write' };
  const manualCfg = { mode: 'manual', admin_scope: 'sentinelops/admin.write' };
  assert.equal(getReadScope(oidcCfg), 'sentinelops/incidents.read');
  assert.equal(getReadScope(manualCfg), null);
  assert.equal(canReuseSessionForOperations('oidc', withScope, oidcCfg), true);
  assert.equal(canReuseSessionForOperations('oidc', readOnly, oidcCfg), true);
  assert.equal(canReuseSessionForOperations('oidc', fakeJwt({ scope: 'openid sentinelops/admin.write' }), oidcCfg), false);
  assert.equal(canReuseSessionForOperations('oidc', 'opaque-local-admin-token-32-chars-00', oidcCfg), false);
  assert.equal(canReuseSessionForOperations('manual', 'opaque-local-admin-token-32-chars-00', manualCfg), false);
  assert.equal(canReuseSessionForOperations('manual', withScope, manualCfg), false);
  assert.equal(canReuseSessionForOperations('manual', withScope, { ...manualCfg, read_scope: 'sentinelops/incidents.read' }), false);
  assert.equal(canReuseSessionForOperations('manual', 'opaque-local-admin-token-32-chars-00', { ...manualCfg, read_scope: 'sentinelops/incidents.read' }), false);
});

test('validateAdminApiPath restricts bearer token strictly to same-origin /v1/admin/', () => {
  const origin = 'https://ops.sentinelops.example';
  assert.equal(validateAdminApiPath('/v1/admin/services', origin), '/v1/admin/services');
  assert.equal(
    validateAdminApiPath('/v1/admin/services/billing-api/history?limit=10', origin),
    '/v1/admin/services/billing-api/history?limit=10',
  );
  assert.equal(validateAdminApiPath('/v1/admin/verify', origin), '/v1/admin/verify');
  assert.equal(
    validateAdminApiPath('/v1/admin/space/ecommerce--foo/endpoints?limit=100&offset=0', origin),
    '/v1/admin/space/ecommerce--foo/endpoints?limit=100&offset=0',
  );
  assert.equal(
    validateAdminApiPath('/v1/admin/space/education--xyz/preferences', origin),
    '/v1/admin/space/education--xyz/preferences',
  );

  for (const bad of [
    'https://evil.example/v1/admin/services',
    'https://ops.sentinelops.example/v1/admin/services',
    '//evil.example/v1/admin/services',
    '/v1/incidents',
    '/v1/admin',
    '/v1/admin/../incidents',
    '/v1/admin/services/../../incidents',
    '/v1/admin/%2e%2e/incidents',
    '/v1/admin/%2F..%2Fincidents',
    '/v1/admin/services\\evil',
    '/v1/admin/services\r\nX-Injected: 1',
    '/v1/admin/services with space',
    '/v1/admin/space/',
    '/v1/admin/space/ecommerce/',
    '/v1/admin/space/ecommerce--foo',
    '/v1/admin/space/ecommerce--foo/',
    '/v1/admin/space/ecommerce--foo--bar/endpoints',
    '/v1/admin/space/ecommerce--foo/space/ecommerce--bar/endpoints',
    '',
  ]) {
    assert.throws(() => validateAdminApiPath(bad, origin), `should reject ${bad}`);
  }
});

test('createAdminRequester attaches forced Bearer token, omits credentials, handles 401 vs 403', async () => {
  const origin = 'https://ops.sentinelops.example';
  const calls = [];
  let unauthorizedCount = 0;
  let forbiddenPaths = [];
  let currentToken = 'session-secret-token-value-123456';

  const fetcher = async (url, init) => {
    calls.push({ url, init });
    if (url.endsWith('/401')) return new Response(JSON.stringify({ code: 'unauthorized' }), { status: 401 });
    if (url.endsWith('/403')) return new Response(JSON.stringify({ code: 'admin_scope_required' }), { status: 403 });
    if (url.endsWith('/expired')) return new Response(JSON.stringify({ code: 'insufficient_scope' }), { status: 403 });
    return new Response(JSON.stringify({ items: [] }), { status: 200 });
  };

  const request = createAdminRequester({
    getToken: () => currentToken,
    fetcher,
    origin,
    onUnauthorized: () => { unauthorizedCount += 1; },
    onForbidden: (path) => { forbiddenPaths.push(path); },
  });

  // Rejects unsafe targets and unsupported HTTP methods before calling fetch.
  await assert.rejects(() => request('https://evil.example/v1/admin/services'));
  await assert.rejects(() => request('/v1/incidents'));
  await assert.rejects(() => request('/v1/admin/endpoints', { method: 'PATCH' }));
  await assert.rejects(() => request('/v1/admin/endpoints', { method: 'TRACE' }));
  assert.equal(calls.length, 0);

  // DELETE is allowed for reversible endpoint archiving.
  const archived = await request('/v1/admin/space/ecommerce--foo/endpoints/ep-0123456789abcdef0123456789abcdef', {
    method: 'delete',
    headers: { 'If-Match': '"1"' },
  });
  assert.equal(archived.status, 200);
  assert.equal(calls[0].init.method, 'DELETE');
  assert.equal(calls[0].url, '/v1/admin/space/ecommerce--foo/endpoints/ep-0123456789abcdef0123456789abcdef');
  calls.length = 0;

  // Forces Authorization header even if caller tries to spoof it.
  const ok = await request('/v1/admin/services', {
    method: 'PUT',
    headers: { Authorization: 'Bearer spoofed', 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: 'orders', method: 'GET', route: '/v1/orders', p95_ms: 500, error_rate_pct: 1, enabled: true, revision: 0 }),
  });
  assert.equal(ok.status, 200);
  assert.equal(calls[0].url, '/v1/admin/services');
  assert.equal(calls[0].init.credentials, 'omit');
  assert.equal(calls[0].init.cache, 'no-store');
  assert.equal(calls[0].init.redirect, 'error');
  assert.equal(calls[0].init.headers.get('Authorization'), `Bearer ${currentToken}`);
  assert.equal(calls[0].init.headers.get('Content-Type'), 'application/json');

  // 403 flags Admin forbidden without firing unauthorized disconnect.
  const denied = await request('/v1/admin/403');
  assert.equal(denied.status, 403);
  assert.deepEqual(forbiddenPaths, ['/v1/admin/403']);
  assert.equal(unauthorizedCount, 0);

  // 401 triggers session disconnect handler.
  const unauth = await request('/v1/admin/401');
  assert.equal(unauth.status, 401);
  assert.equal(unauthorizedCount, 1);

  await request('/v1/admin/expired');
  assert.equal(unauthorizedCount, 2);
  // Missing token rejects without invoking fetch.
  const beforeMissing = calls.length;
  currentToken = null;
  await assert.rejects(() => request('/v1/admin/services'), (err) => err.status === 401);
  assert.equal(calls.length, beforeMissing);
  assert.equal(unauthorizedCount, 3);
});

test('App renders Admin link only when live.adminHref is configured and outside Primary navigation', () => {
  const baseLive = {
    incidents: [],
    remediations: [],
    services: [],
    connected: true,
    selectedId: '',
    linkedIncidentId: null,
    onSelect() {},
    gate: null,
    header: null,
    notice: null,
    reviewPanel: null,
    journal: null,
    trend: [],
    onRefresh() {},
    onRecentTraces() {},
  };

  const withoutAdmin = renderApp(baseLive, true);
  assert.doesNotMatch(withoutAdmin, /href="\/ui\/admin\/"/);

  const withAdminEn = renderApp({ ...baseLive, adminHref: ADMIN_PATH, onOpenAdmin() {} }, true);
  assert.match(withAdminEn, /href="\/ui\/admin\/"/);
  assert.match(withAdminEn, /Admin Settings/);
  // Keep Admin link outside <nav aria-label="Primary navigation">.
  const primaryNav = withAdminEn.match(/<nav[^>]*aria-label="Primary navigation"[\s\S]*?<\/nav>/)?.[0] ?? '';
  assert.doesNotMatch(primaryNav, /\/ui\/admin\//);

  const withAdminVi = renderApp({ ...baseLive, adminHref: ADMIN_PATH, onOpenAdmin() {} }, false);
  assert.match(withAdminVi, /Cấu hình Admin/);
});
