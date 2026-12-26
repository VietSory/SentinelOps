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
  downloadVerificationHtml,
  escapeHtml,
  recordFromIncident,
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

/** Tiny standalone mapper kept outside the live bundle for published OOM receipt artifacts. */
function receiptToRecord(receipt, locale = 'vi') {
  const phase = receipt?.outcome?.phase ?? receipt?.state?.phase ?? null;
  const facts = [
    ...Object.entries(receipt?.used_before ?? {}).map(([k, v]) => [`used_before.${k}`, String(v)]),
    ...Object.entries(receipt?.kubernetes ?? {}).map(([k, v]) => [`kubernetes.${k}`, String(v)]),
    ...Object.entries(receipt?.state ?? {}).filter(([k]) => ['healthy_since', 'last_good_probe_at', 'successful_probes', 'updated_at', 'finalized'].includes(k)).map(([k, v]) => [`state.${k}`, String(v)]),
    ...(typeof receipt?.stable_probe_seconds === 'number' ? [['stable_probe_seconds', String(receipt.stable_probe_seconds)]] : []),
  ];
  return {
    sourceMode: 'published-receipt',
    locale,
    exportedAt: '2026-12-27T00:00:00Z',
    incident: {id: receipt.incident_id, revision: null, title: receipt.verdict ? `OOM receipt · ${receipt.verdict}` : 'OOM receipt', status: phase},
    rca: {qualification: 'not_provided'},
    evidence: [],
    proposals: [{
      proposalId: receipt.proposal_id,
      incidentId: receipt.incident_id,
      incidentRevision: null,
      approvedAt: receipt.approved_at ?? null,
      approvalMode: receipt.approval_mode ?? null,
      approvalHashMatches: receipt.approval_hash_matches ?? null,
    }],
    actions: [{
      proposalId: receipt.proposal_id,
      incidentId: receipt.incident_id,
      incidentRevision: null,
      phase,
      outcome: phase === 'recovered' ? 'success' : null,
      dispatches: receipt.outcome?.dispatches ?? receipt.state?.dispatches ?? null,
      recordedAt: receipt.outcome?.recorded_at ?? receipt.state?.updated_at ?? null,
      milestones: [
        ...(receipt.used_before?.oom_finished_at ? [{stage: 'oom_finished_at', at: receipt.used_before.oom_finished_at, status: 'recorded'}] : []),
        ...(receipt.approved_at ? [{stage: 'approved', at: receipt.approved_at, status: 'done'}] : []),
        ...(receipt.state?.healthy_since ? [{stage: 'healthy_since', at: receipt.state.healthy_since, status: 'recorded'}] : []),
      ],
      verificationSummary: receipt.outcome?.reason ?? receipt.state?.reason ?? null,
      facts,
    }],
    timings: {mttdMin: null, mttiMin: null, mttrMin: null},
  };
}

const baseIncident = (overrides = {}) => ({
  id: 'INC-A',
  revision: 2,
  title: 'Payment latency',
  shortSummaryVi: 'summary',
  impactVi: 'payment-service',
  severity: 'high',
  status: 'incident',
  services: ['Payment'],
  primaryService: 'Payment',
  environment: 'dev',
  startedAt: '2026-12-26T10:00:00Z',
  detectedAt: '2026-12-26T10:00:00Z',
  suspectedRootCause: 'payment-service',
  rcaConfidence: 80,
  rcaCoverage: 80,
  rcaAbstained: false,
  hasRemediation: false,
  metricsSnapshot: {p95LatencyMs: NaN, baselineLatencyMs: NaN, errorRatePct: NaN, sloHealthPct: NaN, affectedRequestsPct: NaN},
  metricSeries: [],
  evidence: [],
  traces: [],
  hypotheses: [],
  reasoningTimeline: [],
  updateHistory: [],
  timingsMin: {mttd: NaN, mtti: NaN, mttr: null},
  ...overrides,
});

test('escapeHtml neutralizes HTML, offline CSP blocks scripts/assets, and secrets are never emitted', () => {
  assert.equal(escapeHtml(`<img src=x onerror="alert('1')">&`), '&lt;img src=x onerror=&quot;alert(&#39;1&#39;)&quot;&gt;&amp;');
  const record = recordFromIncident({
    sourceMode: 'live',
    locale: 'vi',
    incident: baseIncident({
      id: 'INC-<script>alert(1)</script>',
      title: 'Title <img src=x onerror=alert(2)>',
      evidence: [{id: 'EV-1', category: 'logs', service: 'Payment', title: 't', detail: 'Fact <script>evil()</script>', sourceRef: 'artifact://raw/abc', observedAt: '2026-12-26T10:00:00Z', annotationVi: '', severity: 'normal'}],
    }),
    proposals: [{
      proposal: {incident_id: 'INC-<script>alert(1)</script>', incident_revision: 2, proposal_id: 'prop-2', runbook_id: 'rb-1'},
      status: 'approved',
      approval: {approved_by: 'op@example.com', approved_at: '2026-12-26T10:05:00Z', reason: 'api_token=secret123'},
    }],
    actions: [{
      action_id: 'act-2',
      proposal_id: 'prop-2',
      incident_id: 'INC-<script>alert(1)</script>',
      incident_revision: 2,
      phase: 'recovered',
      verification: {status: 'telemetry_verified', p95_latency_ms: 120, error_rate: 0.01},
    }],
  });
  const html = renderVerificationHtml(record);
  assert.match(html, /default-src 'none'/);
  assert.doesNotMatch(html, /<script/i);
  assert.doesNotMatch(html, /https?:\/\//i);
  assert.doesNotMatch(html, /<img src=x/i);
  assert.doesNotMatch(html, /api_token|secret123/i);
  assert.doesNotMatch(html, /loại bỏ mọi|guaranteed/i);
  assert.match(html, /<html lang="vi">/);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(html, /Trích xuất các trường đã chọn theo đúng incident ID và revision\./);
  assert.doesNotMatch(html, /<h2>[0-9]+\./);
  assert.match(html, /DỮ LIỆU ĐÃ GHI \(LIVE\)/);
  assert.match(html, /Chưa đo/);
});

test('reject decision keeps reject label and memory_action recovered avoids SLO claim and free-form reason', () => {
  const record = recordFromIncident({
    sourceMode: 'live',
    locale: 'vi',
    incident: baseIncident(),
    proposals: [
      {
        proposal: {incident_id: 'INC-A', incident_revision: 2, proposal_id: 'PROP-REJ', runbook_id: 'rb-1'},
        status: 'rejected',
        approval: {decision: 'reject', approved_by: 'oncall@example.com', approved_at: '2026-12-26T10:05:00Z'},
      },
      {
        proposal: {incident_id: 'INC-A', incident_revision: 2, proposal_id: 'PROP-OOM', runbook_id: 'pod-memory-limit-demo/v1'},
        status: 'recovered',
        approval: {decision: 'approve', approved_by: 'sre@example.com', approved_at: '2026-12-26T10:06:00Z'},
        memory_action: {proposal_id: 'PROP-OOM', phase: 'recovered', dispatches: 1, reason: 'stable-ready-pod-and-30s-http-success'},
      },
      {
        proposal: {incident_id: 'INC-A', incident_revision: 2, proposal_id: 'PROP-OOM-FREE', runbook_id: 'pod-memory-limit-demo/v1'},
        status: 'recovered',
        memory_action: {proposal_id: 'PROP-OOM-FREE', phase: 'recovered', dispatches: 1, reason: 'FREE_FORM_UNTRUSTED_TEXT'},
      },
    ],
  });
  const html = renderVerificationHtml(record);
  assert.match(html, /Người ra quyết định/);
  assert.match(html, /Thời điểm quyết định/);
  assert.doesNotMatch(html, /Người duyệt|Thời điểm duyệt/);
  const rejChunk = html.split('<div class="group">')[1] ?? '';
  assert.match(rejChunk, /<dt>Quyết định<\/dt><dd>reject<\/dd>/);
  assert.match(rejChunk, /oncall@example\.com/);
  assert.match(html, /Bằng chứng phục hồi gồm Pod Ready và HTTP ổn định 30 giây\./);
  assert.doesNotMatch(html, /không phải xác minh SLO|FREE_FORM_UNTRUSTED_TEXT/);
});

test('multiple proposals on same revision bind action strictly by proposal_id and exclude stale/foreign items', () => {
  const record = recordFromIncident({
    sourceMode: 'live',
    locale: 'en',
    incident: baseIncident(),
    detail: {incident_id: 'INC-A', revision: 1},
    proposals: [
      {proposal: {incident_id: 'INC-A', incident_revision: 2, proposal_id: 'PROP-1', runbook_id: 'rb-1'}, status: 'rejected'},
      {proposal: {incident_id: 'INC-A', incident_revision: 2, proposal_id: 'PROP-2', runbook_id: 'rb-2'}, status: 'approved'},
      {proposal: {incident_id: 'INC-A', incident_revision: 1, proposal_id: 'STALE-REV', runbook_id: 'rb-old'}, status: 'pending'},
      {proposal: {incident_id: 'INC-B', incident_revision: 2, proposal_id: 'OTHER-INC', runbook_id: 'rb-other'}, status: 'pending'},
    ],
    actions: [
      {action_id: 'ACT-FOR-PROP-2', proposal_id: 'PROP-2', incident_id: 'INC-A', incident_revision: 2, phase: 'recovered'},
      {action_id: 'ACT-NO-PROPOSAL', incident_id: 'INC-A', incident_revision: 2, phase: 'verifying'},
      {action_id: 'ACT-STALE', proposal_id: 'STALE-REV', incident_id: 'INC-A', incident_revision: 1, phase: 'recovered'},
    ],
    warningLeadSec: 180,
    warningService: 'payment-service',
  });
  assert.equal(record.timings.warningLeadSec, null);
  const html = renderVerificationHtml(record);
  assert.doesNotMatch(html, /STALE-REV|OTHER-INC|ACT-STALE/);
  const groupParts = html.split('<div class="group">').slice(1);
  assert.equal(groupParts.length, 2);
  const prop1Chunk = groupParts[0];
  assert.match(prop1Chunk, /PROP-1/);
  assert.match(prop1Chunk, /No execution bound to this proposal ID/);
  assert.doesNotMatch(prop1Chunk, /ACT-FOR-PROP-2|ACT-NO-PROPOSAL/);
  const prop2Chunk = groupParts[1].split('<h3>Standalone execution')[0] ?? '';
  assert.match(prop2Chunk, /PROP-2/);
  assert.match(prop2Chunk, /ACT-FOR-PROP-2/);
  assert.doesNotMatch(prop2Chunk, /ACT-NO-PROPOSAL/);
  const standaloneChunk = html.split('<h3>Standalone execution')[1] ?? '';
  assert.match(standaloneChunk, /ACT-NO-PROPOSAL/);

  // Direct render filter also flags mismatched items passed directly
  const directHtml = renderVerificationHtml({
    ...record,
    proposals: [...record.proposals, {proposalId: 'DIRECT-STALE', incidentId: 'INC-A', incidentRevision: 1}],
  });
  assert.match(directHtml, /Excluded 1 mismatched/);
  assert.doesNotMatch(directHtml, /DIRECT-STALE/);
});

test('published OOM final-receipt.json oracle stays published-receipt without fake revision or RCA', () => {
  const receiptPath = fileURLToPath(
    new URL('../../docs/reports/aws-demo-20261129/receipts/oom-normal/final-receipt.json', import.meta.url),
  );
  const receipt = JSON.parse(fs.readFileSync(receiptPath, 'utf8'));
  const record = receiptToRecord(receipt, 'vi');
  const html = renderVerificationHtml(record);
  assert.match(html, /<html lang="vi">/);
  assert.match(html, /BIÊN NHẬN ĐÃ CÔNG BỐ/);
  assert.doesNotMatch(html, /DỮ LIỆU MÔ PHỎNG|DỮ LIỆU ĐÃ GHI \(LIVE\)/);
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
  assert.match(sanitizeFilename(record.incident.id, record.incident.revision, record.sourceMode), /rev-unknown-receipt\.html$/);
});

test('demo export is labeled simulated demo data, IncidentDetailView renders button VI/EN, and download error throws', () => {
  const demo = getInitialDataset('vi');
  const incident = demo.incidents[0];
  const remediation = demo.remediations.find((r) => r.incidentId === incident.id);
  const html = renderVerificationHtml(recordFromIncident({sourceMode: 'demo', locale: 'vi', incident, remediation}));
  assert.match(html, /DỮ LIỆU MÔ PHỎNG \(DEMO\)/);

  const viView = render(IncidentDetailView, {incident, remediation, onBack() {}, onNavigate() {}}, false);
  assert.match(viView, /data-testid="export-verification-button"/);
  assert.match(viView, /Xuất hồ sơ kiểm chứng/);
  assert.match(viView, /focus-visible:ring-2/);

  const enView = render(IncidentDetailView, {incident, remediation, onBack() {}, onNavigate() {}}, true);
  assert.match(enView, /Export verification record/);
  assert.throws(() => downloadVerificationHtml('<html></html>', 'test.html'), /unavailable/i);
});
