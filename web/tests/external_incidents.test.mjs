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

test('createExternalIncidentsRequester passes 401 vs 403 insufficient_scope status', async () => {
  const origin = 'https://ops.example.test';
  const statuses = [];
  const replies = [
    new Response(JSON.stringify({ code: 'unauthorized' }), { status: 401 }),
    new Response(JSON.stringify({ code: 'insufficient_scope' }), { status: 403 }),
    new Response(JSON.stringify({ code: 'forbidden' }), { status: 403 }),
    new Response(JSON.stringify({ detail: 'insufficient_scope' }), { status: 403 }),
  ];
  let idx = 0;
  const requester = createExternalIncidentsRequester({
    origin,
    getToken: () => 'live-token-123',
    onUnauthorized: (status) => { statuses.push(status); },
    fetcher: async () => replies[idx++],
  });
  await requester('/v1/operations/external-incidents');
  await requester('/v1/operations/external-incidents');
  await requester('/v1/operations/external-incidents');
  await requester('/v1/operations/external-incidents');
  assert.deepEqual(statuses, [401, 403, 403]);

  // An older response must not revoke the next session or overwrite a 403.
  for (const status of [401, 403]) {
    let token = 'earlier-session';
    const stale = createExternalIncidentsRequester({
      origin,
      getToken: () => token,
      onUnauthorized: () => assert.fail('stale response changed current session'),
      fetcher: async () => {
        token = 'new-session';
        return new Response(JSON.stringify({ code: 'insufficient_scope' }), { status });
      },
    });
    await stale('/v1/operations/external-incidents');
  }

  const missingStatuses = [];
  const noToken = createExternalIncidentsRequester({
    origin,
    getToken: () => null,
    onUnauthorized: (status) => { missingStatuses.push(status); },
    fetcher: async () => new Response('nope', { status: 200 }),
  });
  await assert.rejects(() => noToken('/v1/operations/external-incidents'), /Authentication required/);
  assert.deepEqual(missingStatuses, [401]);
});

const { parseInvestigation, investigationHtml } = await server.ssrLoadModule('/src/live/ExternalInvestigation.tsx');
const endpoint_id = 'ep-' + 'a'.repeat(32);
const detail = {...SAMPLE_DETAIL, endpoint_id};
const investigation = {
  incident_id:detail.incident_id, endpoint_id, revision:detail.opened_revision,
  service:detail.service, method:detail.method, route:detail.route,
  source:'jaeger', policy:'external-trace-rca/v1', actions_allowed:false,
  window_start:detail.started_at, window_end:detail.confirmed_at, received_at:detail.last_bucket_end,
  trace_count:5, violating_count:3, votes:3, status:'ranked', qualified_root:'tax-api',
  abstention_reasons:[], edges:[{caller:detail.service,callee:'tax-api',calls:3,errors:3,max_ms:910}],
  evidence:[{trace_id:'a'.repeat(32),span_id:'b'.repeat(16),kind:'server',service:'tax-api',duration_ms:910,http_status:503}],
  evidence_truncated:false,
};
test('investigation scope, read-only guard and offline VI/EN report', () => {
  const url = EXTERNAL_INCIDENTS_PATHS.detail(detail.incident_id) + '/investigation';
  assert.equal(validateExternalIncidentsPath(url,'https://example.test'),url);
  assert.throws(()=>validateExternalIncidentsPath(url+'/other','https://example.test'));
  for (const bad of [{revision:3},{incident_id:'other'},{endpoint_id:'ep-0'},{route:'/other'},
    {evidence:[]},{edges:[]},{edges:[{...investigation.edges[0],caller:'unrelated-api'}]},{abstention_reasons:Array(17).fill('timeout')},
    {edges:Array(201).fill(investigation.edges[0])},{window_start:detail.confirmed_at},
    {qualified_root:'<script>'},{actions_allowed:true},{votes:6},{status:'abstained'},{received_at:null}]) {
    assert.throws(()=>parseInvestigation({...investigation,...bad},detail));
  }
  const injected = {...detail, evidence:[
    {...detail.evidence[0],payload:{secret:'hidden123'},outcome:'<script>test</script>'},
    {...detail.evidence[0],config_revision:4,kind:'future_evidence'},
  ]};
  const html = investigationHtml(injected,{...investigation,evidence_truncated:true},false);
  assert.match(html,/Nghi phạm chính · tax-api/);
  assert.match(html,/Chỉ trích dẫn một phần span/);
  assert.match(html,/HTTP 503/);
  assert.match(html,/default-src 'none'/);
  assert.doesNotMatch(html,/hidden123|future_evidence|<script>|<img|<iframe/);
  const noData = {...investigation,qualified_root:null,status:'abstained',abstention_reasons:['missing-parent']};
  assert.match(investigationHtml(detail,noData,true),/Missing parent span/);
});

test('paged evidence accepts only sequential rows and matching cursor', () => {
  const first = {...detail,evidence_count:2,next_after_seq:1};
  assert.equal(parseExternalIncidentDetail(first,detail.incident_id).next_after_seq,1);
  assert.throws(()=>parseExternalIncidentDetail({...first,next_after_seq:2},detail.incident_id));
  const second = {...first,evidence:[{...detail.evidence[0],seq:2}],next_after_seq:null};
  assert.equal(parseExternalIncidentDetail(second,detail.incident_id,1).evidence[0].seq,2);
  assert.throws(()=>parseExternalIncidentDetail(second,detail.incident_id,0));
});

test('offline handoff shows measured impact before spans and distinguishes recovery from an open incident', () => {
  const vi = investigationHtml({...detail, status:'recovered', recovery_source:'natural',
    recovered_at:'2026-12-27T04:04:33Z'}, investigation, false);
  assert.match(vi,/Đã hồi phục/);
  assert.ok(vi.indexOf('Đã hồi phục') < vi.indexOf('Span đối chiếu'));
  assert.match(vi,/273 s/);
  assert.match(vi,/920,5 ms/);
  assert.match(vi,/5,2%/);
  assert.match(vi,/4 \/ 80/);
  assert.match(vi,/không phải xác suất/);
  const en = investigationHtml(detail, investigation, true);
  assert.match(en,/Open/);
  assert.match(en,/Peak p95 920.5 ms/);
  assert.match(en,/Exported/);
  assert.doesNotMatch(en,/Natural recovery/);
});

test('operator tokens only reach exact latency list or endpoint paths', () => {
  const root = '/v1/operations/latency-signals';
  const path = root + '/ep-' + 'a'.repeat(32);
  const origin = 'https://example.test';
  assert.equal(validateExternalIncidentsPath(root, origin), root);
  assert.equal(validateExternalIncidentsPath(path, origin), path);
  for (const invalid of [root + '/', root + '/other', path + '/history', path + '?url=x',
    path + '#x', path + '%2f', 'https://elsewhere.example' + path, path + '/..']) {
    assert.throws(() => validateExternalIncidentsPath(invalid, origin));
  }
});

test('workspace health and trace samples only use exact scoped paths', () => {
  const root = '/v1/operations/endpoint-health';
  const traces = root + '/ep-' + '1'.repeat(32) + '/traces';
  const origin = 'https://example.test';
  for (const path of [root, root + '?offset=100', traces + '?revision=2']) {
    assert.equal(validateExternalIncidentsPath(path, origin), path);
  }
  for (const path of [root + '?offset=-1', root + '/..', root + '?url=x', traces,
    traces + '?revision=0', traces + '?revision=1&url=x', traces + '?revision=1#x']) {
    assert.throws(() => validateExternalIncidentsPath(path, origin));
  }
});
