import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';

const require = createRequire(new URL('../package.json', import.meta.url));
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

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
  validateServiceDraft,
  buildServicePayload,
  isValidService,
  isValidVerifyResponse,
  AdminApiError,
} = await server.ssrLoadModule('/src/admin/types.ts');
const {
  ADMIN_PATHS,
  fetchServices,
  saveService,
  fetchServiceHistory,
  fetchDiscovery,
  verifyServiceEndpoint,
} = await server.ssrLoadModule('/src/admin/api.ts');
const { LocaleProvider } = await server.ssrLoadModule('/src/i18n/LocaleContext.tsx');
const { default: AdminApp } = await server.ssrLoadModule('/src/admin/AdminApp.tsx');

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

const SAMPLE_SERVICE = {
  name: 'payment-api',
  method: 'POST',
  route: '/api/v1/payments',
  p95_ms: 450,
  error_rate_pct: 1.5,
  enabled: true,
  revision: 3,
};

test('validateServiceDraft enforces required fields, unique names, route prefix, p95 > 0, and error_rate 0..100', () => {
  const existing = new Set(['payment-api']);

  const invalid = validateServiceDraft(
    {
      name: 'payment-api',
      method: 'TRACE',
      route: 'api/no-slash',
      p95_ms: '0',
      error_rate_pct: '101',
      enabled: true,
    },
    { isEditing: false, existingNames: existing, isEn: true },
  );
  assert.ok(invalid.name);
  assert.ok(invalid.method);
  assert.ok(invalid.route);
  assert.ok(invalid.p95_ms);
  assert.ok(invalid.error_rate_pct);

  const negativeErr = validateServiceDraft(
    {
      name: 'orders-api',
      method: 'GET',
      route: '/api/orders',
      p95_ms: '250',
      error_rate_pct: '-0.1',
      enabled: true,
    },
    { isEditing: false, existingNames: existing, isEn: false },
  );
  assert.ok(negativeErr.error_rate_pct);

  const boundaryValid = validateServiceDraft(
    {
      name: 'payment-api',
      method: 'post',
      route: '/api/v1/payments',
      p95_ms: '1',
      error_rate_pct: '0',
      enabled: false,
    },
    { isEditing: true, existingNames: existing, isEn: true },
  );
  assert.deepEqual(boundaryValid, {});

  const maxBoundaryValid = validateServiceDraft(
    {
      name: 'edge-api',
      method: 'GET',
      route: '/health-check',
      p95_ms: '1200',
      error_rate_pct: '100',
      enabled: true,
    },
    { isEditing: false, existingNames: existing, isEn: true },
  );
  assert.deepEqual(maxBoundaryValid, {});
});

test('buildServicePayload trims fields, uppercases method, and keeps expected revision', () => {
  const createPayload = buildServicePayload(
    {
      name: '  checkout-api  ',
      method: 'post',
      route: ' /checkout ',
      p95_ms: '320',
      error_rate_pct: '2.5',
      enabled: true,
    },
    0,
  );
  assert.deepEqual(createPayload, {
    name: 'checkout-api',
    method: 'POST',
    route: '/checkout',
    p95_ms: 320,
    error_rate_pct: 2.5,
    enabled: true,
    revision: 0,
  });
});

test('isValidService and isValidVerifyResponse validate contract shapes strictly', () => {
  assert.equal(isValidService(SAMPLE_SERVICE), true);
  assert.equal(isValidService({ ...SAMPLE_SERVICE, revision: 0 }), false);
  assert.equal(isValidService({ ...SAMPLE_SERVICE, error_rate_pct: 105 }), false);
  assert.equal(isValidService({ ...SAMPLE_SERVICE, p95_ms: 0 }), false);
  assert.equal(isValidService({ ...SAMPLE_SERVICE, route: 'relative' }), false);

  assert.equal(
    isValidVerifyResponse({ status: 'ready', last_seen: '2026-12-26T10:00:00Z', requests: 42 }),
    true,
  );
  assert.equal(
    isValidVerifyResponse({ status: 'waiting', last_seen: null, requests: 0 }),
    true,
  );
  assert.equal(
    isValidVerifyResponse({ status: 'insufficient', last_seen: '2026-12-26T10:00:00Z', requests: 3 }),
    true,
  );
  assert.equal(
    isValidVerifyResponse({ status: 'unknown', last_seen: null, requests: 0 }),
    false,
  );
});

test('API client uses full /v1/admin paths and handles create, update, history sort, discovery, verify', async () => {
  const calls = [];
  const request = async (path, init = {}) => {
    calls.push({ path, method: init.method ?? 'GET', body: init.body ? JSON.parse(init.body) : null });
    if (path === ADMIN_PATHS.services) return jsonResponse({ items: [SAMPLE_SERVICE] });
    if (path === '/v1/admin/services/payment-api' && init.method === 'PUT') {
      const body = JSON.parse(init.body);
      return jsonResponse({ ...body, revision: body.revision + 1 });
    }
    if (path === '/v1/admin/services/payment-api/history') {
      return jsonResponse({
        items: [
          { config: { ...SAMPLE_SERVICE, revision: 1, p95_ms: 800 }, actor: 'alice@ops', at: '2026-12-25T10:00:00Z' },
          { config: { ...SAMPLE_SERVICE, revision: 3, p95_ms: 450 }, actor: 'bob@ops', at: '2026-12-26T10:00:00Z' },
          { config: { ...SAMPLE_SERVICE, revision: 2, p95_ms: 600 }, actor: 'alice@ops', at: '2026-12-26T08:00:00Z' },
        ],
      });
    }
    if (path === ADMIN_PATHS.discovery) {
      return jsonResponse({
        items: [
          { name: 'inventory-api', method: 'GET', route: '/api/inventory', last_seen: '2026-12-26T11:00:00Z' },
        ],
      });
    }
    if (path === ADMIN_PATHS.verify && init.method === 'POST') {
      return jsonResponse({ status: 'ready', last_seen: '2026-12-26T11:01:00Z', requests: 120 });
    }
    return jsonResponse({ detail: 'Not found' }, 404);
  };

  const services = await fetchServices(request);
  assert.equal(services.length, 1);
  assert.equal(services[0].name, 'payment-api');

  const updated = await saveService(request, { ...SAMPLE_SERVICE, enabled: false });
  assert.equal(updated.enabled, false);
  assert.equal(updated.revision, 4);

  const history = await fetchServiceHistory(request, 'payment-api');
  assert.deepEqual(
    history.map((h) => h.config.revision),
    [3, 2, 1],
  );

  const discovered = await fetchDiscovery(request);
  assert.equal(discovered[0].name, 'inventory-api');

  const verified = await verifyServiceEndpoint(request, {
    name: 'inventory-api',
    method: 'get',
    route: '/api/inventory',
  });
  assert.equal(verified.status, 'ready');
  assert.equal(verified.requests, 120);

  assert.equal(calls[0].path, '/v1/admin/services');
  assert.equal(calls[1].path, '/v1/admin/services/payment-api');
  assert.equal(calls[1].body.revision, 3);
  assert.equal(calls[2].path, '/v1/admin/services/payment-api/history');
  assert.equal(calls[3].path, '/v1/admin/discovery');
  assert.equal(calls[4].path, '/v1/admin/verify');
  assert.equal(calls[4].body.method, 'GET');
});

test('API client classifies 403, 409, 503, network, and invalid payload errors', async () => {
  const cases = [
    [403, 'forbidden'],
    [409, 'conflict'],
    [503, 'unavailable'],
    [500, 'http'],
  ];

  for (const [status, expectedKind] of cases) {
    await assert.rejects(
      () =>
        fetchServices(async () => jsonResponse({ detail: `Error ${status}` }, status)),
      (err) => err instanceof AdminApiError && err.kind === expectedKind && err.status === status,
    );
  }

  await assert.rejects(
    () =>
      fetchServices(async () => {
        throw new TypeError('Failed to fetch');
      }),
    (err) => err instanceof AdminApiError && err.kind === 'network',
  );

  await assert.rejects(
    () => fetchServices(async () => jsonResponse({ items: [{ name: '' }] })),
    (err) => err instanceof AdminApiError && err.kind === 'validation',
  );
});

test('AdminApp renders Operations-aligned VI shell without mock runtime data', () => {
  const html = renderToStaticMarkup(
    React.createElement(
      LocaleProvider,
      null,
      React.createElement(AdminApp, {
        request: async () => jsonResponse({ items: [] }),
        onExit: () => {},
      }),
    ),
  );

  assert.match(html, /SentinelOps/);
  assert.match(html, /Cấu hình dịch vụ/);
  assert.match(html, /Khám phá/);
  assert.match(html, /Quay lại Operations/);
  assert.match(html, /Chỉ cấu hình/);
  assert.match(html, /Thêm dịch vụ/);
});
