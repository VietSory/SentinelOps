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

const { LocaleProvider } = await server.ssrLoadModule('/src/i18n/LocaleContext.tsx');
const {
  default: ExternalIncidents,
  EXTERNAL_INCIDENTS_PATHS,
  createExternalIncidentsRequester,
loadExternalIncidents,
  parseExternalIncidentList,
  parseExternalIncidentDetail,
  validateExternalIncidentsPath,
} = await server.ssrLoadModule('/src/live/ExternalIncidents.tsx');

const SAMPLE_SUMMARY = {
  incident_id: 'dslo-0123456789abcdef',
  source: 'dynamic-slo',
  service: 'billing-api',
  method: 'POST',
  route: '/v1/invoices',
  status: 'open',
  state: 'incident',
  started_at: '2026-12-27T04:00:00Z',
  confirmed_at: '2026-12-27T04:02:00Z',
  recovered_at: null,
  last_bucket_end: '2026-12-27T04:02:00Z',
  opened_revision: 2,
  last_revision: 2,
  recovered_revision: null,
  thresholds: { p95_ms: 400, error_rate_pct: 2.0 },
  peak_p95_ms: 920.5,
  peak_error_rate_pct: 5.2,
  breach_buckets: 2,
  recovery_buckets: 0,
  evidence_count: 3,
  recovery_source: null,
  updated_at: '2026-12-27T04:02:00Z',
};

const SAMPLE_DETAIL = {
  ...SAMPLE_SUMMARY,
  evidence_count: 1,
  config_snapshot: {
    name: 'billing-api',
    method: 'POST',
    route: '/v1/invoices',
    p95_ms: 400,
    error_rate_pct: 2.0,
    enabled: true,
    revision: 2,
  },
  evidence: [
    {
      seq: 1,
      kind: 'bucket',
      event_at: '2026-12-27T04:01:00Z',
      bucket_end: '2026-12-27T04:01:00Z',
      config_revision: 2,
      outcome: 'breach',
      payload: {
        requests: 80,
        errors: 4,
        p95_ms: 850,
        error_rate_pct: 5.0,
        threshold_p95_ms: 400,
        threshold_error_rate_pct: 2.0,
        reasons: ['p95_ms', 'error_rate_pct'],
      },
    },
  ],
};

test('EXTERNAL_INCIDENTS_PATHS encodes incident IDs safely', () => {
  assert.equal(EXTERNAL_INCIDENTS_PATHS.list, '/v1/operations/external-incidents');
  assert.equal(
    EXTERNAL_INCIDENTS_PATHS.detail('dslo/with space'),
    '/v1/operations/external-incidents/dslo%2Fwith%20space',
  );
});

test('open incidents beyond the default page remain visible and partial counts are rejected', async () => {
  const first = Array.from({ length: 100 }, (_, i) => ({
    ...SAMPLE_SUMMARY, incident_id: `old-${i}`, status: 'recovered',
  }));
  const load = (last) => loadExternalIncidents(async (path) => {
    if (path === EXTERNAL_INCIDENTS_PATHS.list) {
      return Response.json({ items: first, offset: 0, limit: 100, total: 101 });
    }
    assert.equal(path, EXTERNAL_INCIDENTS_PATHS.list + '?offset=100&limit=500');
    return Response.json({ items: last, offset: 100, limit: 500, total: 101 });
  }, new AbortController().signal, true);
  const items = await load([SAMPLE_SUMMARY]);
  assert.equal(items.length, 101);
  assert.deepEqual(items.filter(item => item.status === 'open'), [SAMPLE_SUMMARY]);
  await assert.rejects(load([]), /incomplete/);
  await assert.rejects(load([first[0]]), /incomplete/);
});

test('parseExternalIncidentList validates list_incidents contract strictly', () => {
  const parsed = parseExternalIncidentList({
    items: [SAMPLE_SUMMARY],
    total: 1,
    limit: 100,
    offset: 0,
  });
  assert.equal(parsed.items.length, 1);
  assert.equal(parsed.items[0].incident_id, 'dslo-0123456789abcdef');

  assert.throws(() => parseExternalIncidentList({ items: [] }));
  assert.throws(() =>
    parseExternalIncidentList({
      items: [{ ...SAMPLE_SUMMARY, status: 'escalated' }],
      total: 1,
      limit: 100,
      offset: 0,
    }),
  );
  assert.throws(() =>
    parseExternalIncidentList({
      items: [{ ...SAMPLE_SUMMARY, thresholds: { p95_ms: 'bad' } }],
      total: 1,
      limit: 100,
      offset: 0,
    }),
  );
});

test('parseExternalIncidentDetail validates get_incident contract strictly', () => {
  const id = SAMPLE_DETAIL.incident_id;
  const parsed = parseExternalIncidentDetail(SAMPLE_DETAIL, id);
  assert.equal(parsed.evidence.length, 1);
  assert.equal(parsed.config_snapshot.revision, 2);

  assert.throws(() => parseExternalIncidentDetail(SAMPLE_SUMMARY, id));
  assert.throws(() => parseExternalIncidentDetail(SAMPLE_DETAIL, 'wrong-id'));
  assert.throws(() => parseExternalIncidentDetail({ ...SAMPLE_DETAIL, evidence_count: 2 }, id));
  assert.throws(() =>
    parseExternalIncidentDetail({
      ...SAMPLE_DETAIL,
      evidence: [{ seq: 'bad' }],
    }, id),
  );
});

test('ExternalIncidents SSR renders collapsible Operations-aligned shell without fake AI or remediation', () => {
  const html = renderToStaticMarkup(
    React.createElement(
      LocaleProvider,
      null,
      React.createElement(ExternalIncidents, {
        request: async () =>
          new Response(JSON.stringify({ items: [], total: 0, limit: 100, offset: 0 }), {
            status: 200,
            headers: { 'content-type': 'application/json' },
          }),
      }),
    ),
  );

  assert.match(html, /Sự cố dịch vụ ngoài/);
  assert.match(html, /SLO động · Chỉ đọc/);
  assert.match(html, /Thu gọn/);
  assert.match(html, /Không có AI RCA hoặc tự động khắc phục/);
  assert.doesNotMatch(html, /Approve|Phê duyệt|Runbook/);
});

test('validateExternalIncidentsPath allows only same-origin Operations external-incidents paths', () => {
  const origin = 'https://ops.example.test';
  assert.equal(
    validateExternalIncidentsPath('/v1/operations/external-incidents', origin),
    '/v1/operations/external-incidents',
  );
  assert.equal(
    validateExternalIncidentsPath('/v1/operations/external-incidents?status=open', origin),
    '/v1/operations/external-incidents?status=open',
  );
  assert.equal(
    validateExternalIncidentsPath('/v1/operations/external-incidents/dslo-0123', origin),
    '/v1/operations/external-incidents/dslo-0123',
  );

  for (const bad of [
    'https://evil.example/v1/operations/external-incidents',
    '//evil.example/v1/operations/external-incidents',
    '/v1/admin/services',
    '/v1/operations/external-incidents/',
    '/v1/operations/external-incidents/a/b',
    '/v1/operations/external-incidents/../admin/services',
    '/v1/operations/external-incidents/%2e%2e/x',
    '/v1/operations/external-incidents/a%2fb',
    '/v1/operations/external-incidents\\bad',
  ]) {
    assert.throws(() => validateExternalIncidentsPath(bad, origin), `expected rejection for ${bad}`);
  }
});

test('createExternalIncidentsRequester enforces GET, Bearer token, safe options, and 401 callback', async () => {
  const origin = 'https://ops.example.test';
  const calls = [];
  let unauthorized = 0;

  const requester = createExternalIncidentsRequester({
    origin,
    getToken: () => 'live-token-123',
    onUnauthorized: () => {
      unauthorized += 1;
    },
    fetcher: async (url, init) => {
      calls.push({ url, init });
      return new Response(JSON.stringify({ items: [], total: 0, limit: 100, offset: 0 }), {
        status: calls.length === 2 ? 401 : 200,
        headers: { 'content-type': 'application/json' },
      });
    },
  });

  await assert.rejects(
    () => requester('/v1/operations/external-incidents', { method: 'POST' }),
    /only allow GET/,
  );
  await assert.rejects(
    () => requester('https://evil.example/v1/operations/external-incidents'),
  );
  assert.equal(calls.length, 0);

  await requester('/v1/operations/external-incidents', {
    headers: { Authorization: 'Bearer spoofed' },
  });
  assert.equal(calls[0].url, '/v1/operations/external-incidents');
  assert.equal(calls[0].init.method, 'GET');
  assert.equal(calls[0].init.credentials, 'omit');
  assert.equal(calls[0].init.cache, 'no-store');
  assert.equal(calls[0].init.redirect, 'error');
  assert.equal(calls[0].init.headers.get('Authorization'), 'Bearer live-token-123');
  assert.equal(unauthorized, 0);

  await requester('/v1/operations/external-incidents/dslo-1');
  assert.equal(unauthorized, 1);

  const noTokenReq = createExternalIncidentsRequester({
    origin,
    getToken: () => null,
    onUnauthorized: () => {
      unauthorized += 1;
    },
    fetcher: async () => new Response('nope', { status: 200 }),
  });
  await assert.rejects(() => noTokenReq('/v1/operations/external-incidents'), /Authentication required/);
  assert.equal(unauthorized, 2);
});
