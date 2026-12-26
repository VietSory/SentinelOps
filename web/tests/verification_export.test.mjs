import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
import {createServer} from 'vite';
import {fileURLToPath} from 'node:url';

const require = createRequire(new URL('../package.json', import.meta.url));
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');
const {MotionConfig} = await import('framer-motion');

const server = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url)),
  optimizeDeps: {noDiscovery: true, include: []},
  server: {middlewareMode: true, hmr: false, watch: null},
  appType: 'custom',
  logLevel: 'error',
});
test.after(() => server.close());

const {
  buildVerificationInputFromDemo,
  buildVerificationInputFromLive,
  buildVerificationInputFromReceipt,
  buildVerificationRecord,
  downloadVerificationHtml,
  escapeHtml,
  renderVerificationHtml,
  sanitizeFilename,
} = await server.ssrLoadModule('/src/live/verificationExport.ts');
const {LocaleProvider} = await server.ssrLoadModule('/src/i18n/LocaleContext.tsx');
const {IncidentDetailView} = await server.ssrLoadModule('/src/views/IncidentDetailView.tsx');
const {getInitialDataset} = await server.ssrLoadModule('/src/data/index.ts');

function render(View, props, isEn = false) {
  const previous = globalThis.window;
  globalThis.window = {location: {search: isEn ? '?lang=en' : '?lang=vi'}};
  try {
    return renderToStaticMarkup(
      React.createElement(
        MotionConfig,
        {isStatic: true},
        React.createElement(LocaleProvider, null, React.createElement(View, props)),
      ),
    );
  } finally {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  }
}

test('escapeHtml neutralizes HTML and attribute injection', () => {
  assert.equal(escapeHtml(`<img src=x onerror="alert('1')">&`), '&lt;img src=x onerror=&quot;alert(&#39;1&#39;)&quot;&gt;&amp;');
});

test('renderVerificationHtml is self-contained, offline, CSP-locked, and escapes dynamic data', () => {
  const html = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'vi',
    exportedAt: '2026-12-27T00:00:00Z',
    incident: {
      id: 'INC-<script>alert(1)</script>',
      revision: 3,
      title: 'Title <img src=x onerror=alert(2)>',
      severity: 'high',
      status: 'recovered',
      environment: 'dev',
      affectedServices: ['payment-service'],
      primaryService: 'payment-service',
      detectedAt: '2026-12-26T10:00:00Z',
    },
    evidence: [{
      id: 'EV-1',
      category: 'log',
      service: 'payment-service',
      title: '<b>XSS</b>',
      fact: 'Fact with <script>evil()</script>',
      sourceRef: 'artifact://raw/abc',
      observedAt: '2026-12-26T10:00:00Z',
    }],
    proposal: {
      incidentId: 'INC-<script>alert(1)</script>',
      incidentRevision: 3,
      proposalId: 'prop-3',
      runbookId: 'rb-1',
      approvedBy: 'op@example.com',
      approvedAt: '2026-12-26T10:05:00Z',
      decisionReason: 'Approved with api_token=secret123',
    },
    execution: {
      incidentId: 'INC-<script>alert(1)</script>',
      incidentRevision: 3,
      phase: 'recovered',
      outcome: 'success',
      kubernetesFacts: [
        {label: 'deployment_uid', value: 'uid-1'},
        {label: 'api_token', value: 'MUST_NOT_APPEAR'},
      ],
    },
    timings: {mttdMin: 1.5, mttiMin: null, mttrMin: null},
  });
  assert.match(html, /<meta charset="utf-8">/i);
  assert.match(html, /<meta name="viewport" content="width=device-width, initial-scale=1">/i);
  assert.match(html, /default-src 'none'/);
  assert.doesNotMatch(html, /<script/i);
  assert.doesNotMatch(html, /https?:\/\//i);
  assert.doesNotMatch(html, /<img src=x/i);
  assert.doesNotMatch(html, /MUST_NOT_APPEAR/);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(html, /DỮ LIỆU ĐÃ GHI \(LIVE\)/);
  assert.match(html, /Chưa đo/);
});

test('strict same incident_id and revision binding excludes stale or foreign proposals and actions', () => {
  const input = buildVerificationInputFromLive({
    locale: 'en',
    incident: {
      id: 'INC-A',
      revision: 2,
      title: 'Payment latency',
      shortSummaryVi: 'summary',
      severity: 'high',
      status: 'incident',
      services: ['Payment'],
      primaryService: 'Payment',
      detectedAt: '2026-12-26T10:00:00Z',
      rcaAbstained: null,
      rcaConfidence: NaN,
      rcaCoverage: NaN,
      evidence: [],
      timingsMin: {mttd: NaN, mtti: NaN, mttr: null},
    },
    detail: {incident_id: 'INC-A', revision: 1, payload: {root_cause_ranking: [{service: 'payment-service'}]}},
    proposals: [
      {proposal: {incident_id: 'INC-A', incident_revision: 1, proposal_id: 'STALE-REV', runbook_id: 'rb-old'}, status: 'pending'},
      {proposal: {incident_id: 'INC-B', incident_revision: 2, proposal_id: 'OTHER-INC', runbook_id: 'rb-other'}, status: 'pending'},
    ],
    actions: [
      {incident_id: 'INC-A', incident_revision: 1, phase: 'recovered', reason: 'stale-action'},
      {incident_id: 'INC-B', incident_revision: 2, phase: 'recovered', reason: 'foreign-action'},
    ],
    warningLeadSeconds: 180,
    warningService: 'payment-service',
  });
  assert.equal(input.proposal, null);
  assert.equal(input.execution, null);
  assert.equal(input.warningLeadSeconds, null);

  const built = buildVerificationRecord({
    sourceMode: 'live',
    locale: 'en',
    incident: {id: 'INC-A', revision: 2, status: 'incident'},
    proposal: {incidentId: 'INC-A', incidentRevision: 1, proposalId: 'STALE'},
    execution: {incidentId: 'INC-B', incidentRevision: 2, phase: 'recovered'},
  });
  assert.equal(built.proposal, null);
  assert.equal(built.execution, null);
  assert.deepEqual(built.excludedMismatches, ['proposal', 'execution']);

  const html = renderVerificationHtml(input);
  assert.doesNotMatch(html, /STALE-REV|OTHER-INC|stale-action|foreign-action/);
  assert.match(html, /Missing evidence/);
  assert.match(html, /Not measured/);
  assert.match(html, /Open/);
});

test('public OOM final-receipt.json oracle stays offline fixture without fake revision or RCA', () => {
  const receiptPath = fileURLToPath(
    new URL('../../docs/reports/aws-demo-20261129/receipts/oom-normal/final-receipt.json', import.meta.url),
  );
  const receipt = JSON.parse(fs.readFileSync(receiptPath, 'utf8'));
  const input = buildVerificationInputFromReceipt(receipt, 'vi');
  assert.equal(input.sourceMode, 'offline-receipt');
  assert.equal(input.incident.revision, null);
  assert.equal(input.rca.qualification, 'not_provided');
  assert.equal(input.timings.mttdMin, null);
  assert.equal(input.timings.mttiMin, null);
  assert.equal(input.timings.mttrMin, null);

  const html = renderVerificationHtml(input);
  assert.match(html, /HỒ SƠ BIÊN NHẬN NGOẠI TUYẾN \(FIXTURE\)/);
  assert.doesNotMatch(html, /DỮ LIỆU ĐÃ GHI \(LIVE\)/);
  assert.match(html, /INC-OOM-27e16081f7843be27f62c8e50cf5f8ffc739a053c662868f936f0908a08f956b/);
  assert.match(html, /2026-11-29T11:50:17\.624272Z/);
  assert.match(html, /stable-ready-pod-and-30s-http-success/);
  assert.match(html, /31\.07104/);
  assert.match(html, /64Mi/);
  assert.match(html, /256Mi/);
  assert.match(html, /8ab6a2e5-9d91-407c-80af-7379145adb66/);
  assert.match(html, /d59777fa-7a81-4038-a432-200788af25c5/);
  assert.match(html, /Chưa có revision/);
  assert.match(html, /Thiếu bằng chứng/);
  assert.match(html, /Chưa đo/);
  assert.match(sanitizeFilename(input.incident.id, input.incident.revision, input.sourceMode), /rev-unknown-receipt\.html$/);
});

test('demo export is labeled simulated demo data and renders IncidentDetailView export button VI/EN', () => {
  const demo = getInitialDataset('vi');
  const incident = demo.incidents[0];
  const remediation = demo.remediations.find((r) => r.incidentId === incident.id);
  const input = buildVerificationInputFromDemo(incident, remediation, 'vi');
  const html = renderVerificationHtml(input);
  assert.match(html, /DỮ LIỆU MÔ PHỎNG \(DEMO\)/);
  assert.match(sanitizeFilename(incident.id, incident.revision, 'demo'), /-demo\.html$/);

  const viView = render(IncidentDetailView, {incident, remediation, onBack() {}, onNavigate() {}}, false);
  assert.match(viView, /data-testid="export-verification-button"/);
  assert.match(viView, /Xuất hồ sơ kiểm chứng/);
  assert.match(viView, /focus-visible:ring-2/);

  const enView = render(IncidentDetailView, {incident, remediation, onBack() {}, onNavigate() {}}, true);
  assert.match(enView, /Export verification record/);
});

test('downloadVerificationHtml throws a clear error when browser download API is unavailable', () => {
  assert.throws(() => downloadVerificationHtml('<html></html>', 'test.html'), /unavailable/i);
});
