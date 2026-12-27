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
  validateEndpointDraft,
  CORE_SERVICES,
  EXCLUDED_ROUTES,
  buildServicePayload,
  isValidService,
  isValidVerifyResponse,
  AdminApiError,
} = await server.ssrLoadModule('/src/admin/types.ts');
const {
  ADMIN_PATHS,
  createRequestGuard,
  fetchServices,
  saveService,
  fetchServiceHistory,
  fetchDiscovery,
  isAbortError,
  verifyEndpointKey,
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
    [412, 'conflict'],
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

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

test('createRequestGuard aborts superseded requests, isolates keys, and drops stale finishes', () => {
  const guard = createRequestGuard();

  const first = guard.start('editor');
  const other = guard.start('row-b');
  assert.equal(guard.isCurrent('editor', first.id), true);
  assert.equal(guard.isCurrent('row-b', other.id), true);
  assert.equal(first.signal.aborted, false);
  assert.equal(other.signal.aborted, false);

  // Starting a new request on the same key aborts the first without touching other keys.
  const second = guard.start('editor');
  assert.equal(first.signal.aborted, true);
  assert.equal(guard.isCurrent('editor', first.id), false);
  assert.equal(guard.finish('editor', first.id), false);
  assert.equal(guard.isCurrent('editor', second.id), true);
  assert.equal(guard.isCurrent('row-b', other.id), true);

  // Canceling editor clears only editor.
  guard.cancel('editor');
  assert.equal(second.signal.aborted, true);
  assert.equal(guard.isCurrent('editor', second.id), false);
  assert.equal(guard.isCurrent('row-b', other.id), true);

  guard.cancelAll();
  assert.equal(other.signal.aborted, true);
  assert.equal(guard.isCurrent('row-b', other.id), false);
});

test('verifyEndpointKey normalizes whitespace and HTTP method case, and isAbortError detects aborts', () => {
  assert.equal(
    verifyEndpointKey(' payment-api ', 'post', ' /api/payments '),
    'payment-api::POST::/api/payments',
  );
  const abortErr = new DOMException('aborted', 'AbortError');
  assert.equal(isAbortError(abortErr), true);
  assert.equal(isAbortError(new Error('network down')), false);
});

test('late verify response and late verify error are ignored after endpoint change or editor close', async () => {
  const guard = createRequestGuard();
  const d1 = deferred();
  const d2 = deferred();
  const applied = [];
  const errors = [];

  // Transport intentionally ignores AbortSignal to verify token+endpoint gating.
  const runEditorVerify = async (name, method, route, promise) => {
    const key = verifyEndpointKey(name, method, route);
    const token = guard.start('editor');
    try {
      const result = await verifyServiceEndpoint(async () => promise, { name, method, route }, token.signal);
      if (!guard.isCurrent('editor', token.id)) return;
      applied.push({ key, status: result.status, requests: result.requests });
    } catch (err) {
      if (isAbortError(err) || !guard.isCurrent('editor', token.id)) return;
      errors.push({ key, status: err.status ?? null });
    } finally {
      guard.finish('editor', token.id);
    }
  };

  const p1 = runEditorVerify('alpha', 'POST', '/alpha', d1.promise);
  const p2 = runEditorVerify('beta', 'GET', '/beta', d2.promise);

  // Newer endpoint responds first.
  d2.resolve(jsonResponse({ status: 'ready', last_seen: '2026-12-27T00:00:00Z', requests: 25 }));
  await p2;

  // Older endpoint responds late with 503 error.
  d1.resolve(jsonResponse({ detail: 'stale error' }, 503));
  await p1;

  assert.deepEqual(applied, [{ key: 'beta::GET::/beta', status: 'ready', requests: 25 }]);
  assert.deepEqual(errors, []);

  // Closing the editor cancels in-flight verify and ignores its late result.
  const d3 = deferred();
  const p3 = runEditorVerify('gamma', 'GET', '/gamma', d3.promise);
  guard.cancel('editor');
  d3.resolve(jsonResponse({ status: 'waiting', last_seen: null, requests: 0 }));
  await p3;

  assert.equal(applied.length, 1);
  assert.equal(errors.length, 0);
});

test('late history response from previous service cannot overwrite current service history', async () => {
  const guard = createRequestGuard();
  let currentService = null;
  let historyState = [];
  let errorState = null;

  const svcA = deferred();
  const svcB = deferred();

  const loadHistory = async (name, promise) => {
    currentService = name;
    const token = guard.start('history');
    try {
      const items = await fetchServiceHistory(async () => promise, name, token.signal);
      if (!guard.isCurrent('history', token.id) || currentService !== name) return;
      historyState = items.filter((entry) => entry.config.name === name);
    } catch (err) {
      if (isAbortError(err) || !guard.isCurrent('history', token.id) || currentService !== name) return;
      errorState = err;
    } finally {
      guard.finish('history', token.id);
    }
  };

  const pA = loadHistory('service-a', svcA.promise);
  const pB = loadHistory('service-b', svcB.promise);

  svcB.resolve(
    jsonResponse({
      items: [
        {
          config: { ...SAMPLE_SERVICE, name: 'service-b', revision: 2, route: '/b' },
          actor: 'bob@ops',
          at: '2026-12-27T01:00:00Z',
        },
      ],
    }),
  );
  await pB;

  svcA.resolve(
    jsonResponse({
      items: [
        {
          config: { ...SAMPLE_SERVICE, name: 'service-a', revision: 9, route: '/a' },
          actor: 'alice@ops',
          at: '2026-12-27T02:00:00Z',
        },
      ],
    }),
  );
  await pA;

  assert.equal(errorState, null);
  assert.equal(
    historyState.map((entry) => entry.config.name).join(','),
    'service-b',
  );
});

test('#0113 enforces lowercase slug 1..63, excludes 3 core services, and rejects probe/internal/invalid routes', () => {
  const existing = new Set();

  // Bad slugs: uppercase, dot, underscore, trailing/double hyphen, leading digit, >63 chars
  for (const badName of ['PaymentAPI', 'billing.api', 'billing_api', 'billing-', 'billing--api', '1service', 'a'.repeat(64)]) {
    const errsVi = validateEndpointDraft({ name: badName, method: 'GET', route: '/v1/items' }, { isEditing: false, existingNames: existing, isEn: false });
    const errsEn = validateEndpointDraft({ name: badName, method: 'GET', route: '/v1/items' }, { isEditing: false, existingNames: existing, isEn: true });
    assert.ok(errsVi.name, `expected VI error for ${badName}`);
    assert.ok(errsEn.name, `expected EN error for ${badName}`);
  }

  // Valid boundary slugs: 1 char and 63 chars
  assert.deepEqual(validateEndpointDraft({ name: 'a', method: 'GET', route: '/v1/items' }, { isEditing: false, existingNames: existing, isEn: true }), {});
  assert.deepEqual(validateEndpointDraft({ name: 'a'.repeat(63), method: 'GET', route: '/v1/items' }, { isEditing: false, existingNames: existing, isEn: true }), {});

  // Core 3 services rejected in both create and edit
  assert.equal(CORE_SERVICES.size, 3);
  for (const core of CORE_SERVICES) {
    assert.ok(validateEndpointDraft({ name: core, method: 'POST', route: '/v1/custom' }, { isEditing: false, existingNames: existing, isEn: true }).name);
    assert.ok(validateEndpointDraft({ name: core, method: 'POST', route: '/v1/custom' }, { isEditing: true, existingNames: existing, isEn: false }).name);
  }

  // Probe, internal, invalid chars, query, fragment, //, .., >256 chars rejected
  for (const badRoute of [
    ...EXCLUDED_ROUTES,
    '/internal/debug',
    '/v1//items',
    '/v1/../secret',
    '/v1/items?foo=1',
    '/v1/items#frag',
    '/v1/my items',
    '/' + 'a'.repeat(256),
  ]) {
    const errs = validateEndpointDraft({ name: 'billing-api', method: 'GET', route: badRoute }, { isEditing: false, existingNames: existing, isEn: true });
    assert.ok(errs.route, `expected route error for ${badRoute}`);
  }

  // Valid route templates including {id} and 256-char boundary
  assert.deepEqual(
    validateEndpointDraft({ name: 'billing-api', method: 'PATCH', route: '/v1/invoices/{id}' }, { isEditing: false, existingNames: existing, isEn: true }),
    {},
  );
  assert.deepEqual(
    validateEndpointDraft({ name: 'billing-api', method: 'OPTIONS', route: '/' + 'a'.repeat(255) }, { isEditing: false, existingNames: existing, isEn: true }),
    {},
  );
});

test('endpoint API separates sibling routes, sends optimistic If-Match, rejects mixed history', async () => {
  const { fetchEndpointHistory, sameEndpoint } = await server.ssrLoadModule('/src/admin/api.ts');
  const first = {...SAMPLE_SERVICE, endpoint_id: 'ep-' + '1'.repeat(32), revision: 1};
  const second = {...first, endpoint_id: 'ep-' + '2'.repeat(32), route:'/sibling'};
  const get = async (path) => jsonResponse({total:2, items:[path.endsWith('offset=0') ? first : second]});
  assert.deepEqual(await fetchServices(get, undefined, true), [first, second]);
  assert.equal(sameEndpoint(first, second), false);
  const post = async (path, init) => {
    assert.equal(path, '/v1/admin/endpoints');
    assert.equal(init.method, 'POST');
    assert.equal('revision' in JSON.parse(init.body), false);
    assert.equal('endpoint_id' in JSON.parse(init.body), false);
    return jsonResponse(first,201);
  };
  await saveService(post, {...SAMPLE_SERVICE,revision:0}, undefined,true);
  const put = async (path,init) => {
    assert.equal(path, '/v1/admin/endpoints/' + first.endpoint_id);
    assert.equal(init.method, 'PUT');
    assert.equal(init.headers['If-Match'], '"1"');
    assert.equal(JSON.parse(init.body).endpoint_id, first.endpoint_id);
    return jsonResponse({...first,revision:2});
  };
  await saveService(put,first,undefined,true);
  await assert.rejects(saveService(async()=>jsonResponse({},412),first,undefined,true), e=>e.kind==='conflict');
  const history = (config) => async () => jsonResponse({items:[{config,actor:'system',at:'2026-12-24T12:00:00Z'}], next_after_revision:null});
  assert.equal((await fetchEndpointHistory(history(first),first)).items[0].config.endpoint_id,first.endpoint_id);
  await assert.rejects(fetchEndpointHistory(history(second),first), /Invalid endpoint history/);
});
