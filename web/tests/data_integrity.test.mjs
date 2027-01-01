import test from 'node:test';
import assert from 'node:assert/strict';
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
  server: {middlewareMode: true, hmr: false, watch: null}, appType: 'custom', logLevel: 'error',
});
test.after(() => server.close());

const {dataset} = await server.ssrLoadModule('/src/live/adapters.ts');
const {LocaleProvider} = await server.ssrLoadModule('/src/i18n/LocaleContext.tsx');
const {DashboardView} = await server.ssrLoadModule('/src/views/DashboardView.tsx');
const {RemediationView} = await server.ssrLoadModule('/src/views/RemediationView.tsx');
const {ReportsView} = await server.ssrLoadModule('/src/views/ReportsView.tsx');
const {EvidenceTraceView} = await server.ssrLoadModule('/src/views/EvidenceTraceView.tsx');
const {Proposal} = await server.ssrLoadModule('/src/live/LiveApp.tsx');

const at = '2026-12-24T10:00:00Z';
const now = Date.parse(at);

function render(View, props, isEn = true) {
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

test('all-null Prometheus series yield NaN instead of -Infinity/Infinity in incident snapshot', () => {
  const body = {
    schema_version: '1.0',
    incident_id: 'INC-NULL-SERIES',
    detected_at: at,
    affected_services: ['payment-service'],
    severity: 'high',
    state: 'incident',
    root_cause_ranking: [],
    service_signals: [],
    evidence: [],
  };
  const overview = {
    as_of: at,
    environment: 'prod',
    services: [],
    series: {
      p95_ms: {'payment-service': [[now / 1000 - 60, null], [now / 1000, null]], 'checkout-service': null},
      error_pct: {'payment-service': [[now / 1000, null]]},
    },
  };
  const data = dataset([{...body, revision: 1}], {}, overview, {}, [], [], true);
  const inc = data.incidents[0];
  assert.ok(Number.isNaN(inc.metricsSnapshot.p95LatencyMs));
  assert.ok(Number.isNaN(inc.metricsSnapshot.baselineLatencyMs));
  assert.ok(Number.isNaN(inc.metricsSnapshot.errorRatePct));
  assert.ok(Number.isNaN(inc.metricsSnapshot.sloHealthPct));
});

test('missing proposal score stays NaN instead of coerced 0, and dispatched blocked action is failed not running', () => {
  const baseProposal = (id, score) => ({
    proposal: {
      proposal_id: id,
      incident_id: `INC-${id}`,
      incident_revision: 1,
      executor_runbook: 'payment-rollback-known-good/v1',
      runbook_id: 'rollback-payment',
      target: {deployment: 'payment-service'},
      created_at: at,
      score,
    },
    status: 'consumed',
    approval: {decision: 'approve'},
  });
  const blockedAction = {
    incident_id: 'INC-blk',
    incident_revision: 1,
    phase: 'blocked',
    reason: 'Target deployment drifted after dispatch',
    history: [{phase: 'dispatching'}, {phase: 'blocked', reason: 'Target drifted'}],
  };
  const data = dataset([], {}, null, {}, [baseProposal('blk', null)], [blockedAction], true);
  const rem = data.remediations[0];
  assert.ok(Number.isNaN(rem.confidence));
  assert.equal(rem.executionOutcome, 'failed');
});

test('DashboardView never reports healthy green badges or broken 0-incident banner when telemetry is missing', () => {
  const overview = {
    as_of: at,
    environment: 'prod',
    services: [
      {service: 'checkout-service', p95_ms: 1800, error_pct: 8.5, success_pct: 91.5, rps: 10},
      {service: 'payment-service', p95_ms: null, error_pct: null, success_pct: null, rps: null},
      {service: 'inventory-service', p95_ms: 0, error_pct: 0, success_pct: 100, rps: 5},
    ],
    series: {},
  };
  const data = dataset([], {}, overview, {}, [], [], true);
  const html = render(DashboardView, {
    ...data,
    live: {trend: []},
    onOpenIncident() {},
    onNavigate() {},
  }, true);
  const text = html.replace(/<[^>]+>/g, '');
  // Peak latency still shows measured 1,800 ms breach even when Payment telemetry is null.
  assert.match(text, /1,800/);
  assert.match(text, /Breached/);
  // Missing telemetry banner does not print "0 high-priority incidents active across ."
  assert.doesNotMatch(text, /0 high-priority incidents active across/);
  assert.match(text, /exceed SLO thresholds \(Checkout\); telemetry is incomplete/);
  // No dangling "—%" or "— ms" on unknown metrics or unexecuted remediation rate.
  assert.doesNotMatch(text, /—%|— ms/);
  // Unknown service badge is neutral (not emerald/green success).
  assert.match(html, /bg-slate-100 text-slate-600[^>]*>.*?Unknown/);
  // Measured 0 on inventory-service stays 0 (not —).
  assert.match(text, /0 ms/);
  assert.match(text, /0%/);
});

test('RemediationView renders escalated/blocked/rejected outcome reasons without green success styling', () => {
  const rem = {
    id: 'prop-1',
    incidentId: 'INC-1',
    incidentTitle: 'INC-1',
    service: 'Payment',
    runbookId: 'rollback',
    runbookName: 'Rollback Payment',
    summaryVi: 'Proposal summary',
    riskLevel: 'unknown',
    status: 'engineer',
    executionOutcome: 'failed',
    confidence: 80,
    createdAt: at,
    steps: [],
    verificationChecks: [],
    verificationSummaryVi: 'Escalated after verification timeout',
  };
  const html = render(RemediationView, {
    live: true,
    remediations: [rem],
    onApprove() {},
    onReject() {},
    onOpenIncident() {},
  }, true);
  assert.match(html, /Escalated after verification timeout/);
  assert.match(html, /border-red-200 bg-red-50\/70/);
  assert.doesNotMatch(html, /border-emerald-200 bg-emerald-50\/60/);
  assert.match(html, /No post-remediation SLO verification recorded yet/);
});

test('ReportsView avoids green —% and dangling timing units when data is missing', () => {
  const inc = {
    source: 'live',
    id: 'INC-NO-CLOCKS',
    revision: 1,
    title: 'Missing clocks incident',
    shortSummaryVi: 'Summary',
    impactVi: 'payment-service',
    severity: 'high',
    status: 'incident',
    services: ['Payment'],
    primaryService: 'Payment',
    environment: 'prod',
    startedAt: at,
    detectedAt: at,
    suspectedRootCause: 'Not yet concluded',
    rcaConfidence: NaN,
    rcaCoverage: NaN,
    rcaAbstained: null,
    hasRemediation: false,
    metricsSnapshot: {p95LatencyMs: NaN, baselineLatencyMs: NaN, errorRatePct: NaN, sloHealthPct: NaN, affectedRequestsPct: NaN},
    metricSeries: [],
    evidence: [],
    traces: [],
    hypotheses: [],
    reasoningTimeline: [],
    updateHistory: [],
    timingsMin: {mttd: NaN, mtti: NaN, mttr: null},
    alertCount: NaN,
  };
  const html = render(ReportsView, {
    live: true,
    incidents: [inc],
    remediations: [],
    onOpenIncident() {},
  }, true);
  const text = html.replace(/<[^>]+>/g, '');
  assert.doesNotMatch(text, /—%|—m|—p/);
  assert.doesNotMatch(html, /text-emerald-700[^>]*>—</);
});

test('ReportsView renders unmeasured MTTR for recovered incidents without clocks and preserves Open, 0, and valid MTTR in EN/VI', () => {
  const mk = (id, status, mttr) => ({
    source: 'live',
    id,
    revision: 1,
    title: `Incident ${id}`,
    shortSummaryVi: 'Summary',
    impactVi: 'payment-service',
    severity: 'high',
    status,
    services: ['Payment'],
    primaryService: 'Payment',
    environment: 'prod',
    startedAt: at,
    detectedAt: at,
    suspectedRootCause: 'Not yet concluded',
    rcaConfidence: NaN,
    rcaCoverage: NaN,
    rcaAbstained: null,
    hasRemediation: false,
    metricsSnapshot: {p95LatencyMs: NaN, baselineLatencyMs: NaN, errorRatePct: NaN, sloHealthPct: NaN, affectedRequestsPct: NaN},
    metricSeries: [],
    evidence: [],
    traces: [],
    hypotheses: [],
    reasoningTimeline: [],
    updateHistory: [],
    timingsMin: {mttd: NaN, mtti: NaN, mttr},
    alertCount: NaN,
  });
  const incidents = [
    mk('INC-REC-NULL', 'recovered', null),
    mk('INC-REC-NAN', 'recovered', NaN),
    mk('INC-OPEN-NULL', 'incident', null),
    mk('INC-REC-ZERO', 'recovered', 0),
    mk('INC-REC-VALID', 'recovered', 12.5),
  ];

  const extractTimingById = (html) => {
    const out = {};
    for (const row of html.matchAll(/<tr[^>]*data-testid="live-incident-row"[^>]*>([\s\S]*?)<\/tr>/g)) {
      const id = row[1].match(/INC-[A-Z-]+/)?.[0];
      const cell = row[1].match(/data-label="MTTD \/ MTTI \/ MTTR"[^>]*>([\s\S]*?)<\/td>/)?.[1];
      if (id && cell) out[id] = cell.replace(/<[^>]+>/g, '').trim();
    }
    return out;
  };

  const en = extractTimingById(render(ReportsView, {live: true, incidents, remediations: [], onOpenIncident() {}}, true));
  assert.equal(en['INC-REC-NULL'], '— · — · Not measured');
  assert.equal(en['INC-REC-NAN'], '— · — · Not measured');
  assert.equal(en['INC-OPEN-NULL'], '— · — · Open');
  assert.equal(en['INC-REC-ZERO'], '— · — · 0m');
  assert.equal(en['INC-REC-VALID'], '— · — · 12.5m');

  const vi = extractTimingById(render(ReportsView, {live: true, incidents, remediations: [], onOpenIncident() {}}, false));
  assert.equal(vi['INC-REC-NULL'], '— · — · Chưa đo');
  assert.equal(vi['INC-REC-NAN'], '— · — · Chưa đo');
  assert.equal(vi['INC-OPEN-NULL'], '— · — · Đang mở');
  assert.equal(vi['INC-REC-ZERO'], '— · — · 0p');
  assert.equal(vi['INC-REC-VALID'], '— · — · 12,5p');
});

test('EvidenceTraceView handles empty incidents list without crashing', () => {
  const html = render(EvidenceTraceView, {
    incidents: [],
    selectedIncidentId: '',
    onSelectIncident() {},
    services: [],
    live: true,
  }, true);
  assert.equal(html, '');
});

test('Proposal recovered outcome is not styled as an error alert', () => {
  const row = {
    proposal: {
      proposal_id: 'a'.repeat(64),
      incident_id: 'INC-REC',
      incident_revision: 1,
      runbook_id: 'rollback',
      executor_runbook: 'payment-rollback-known-good/v1',
      created_at: at,
      score: 0.9,
      margin: 0.2,
    },
    status: 'recovered',
    current_revision: 1,
    proposal_sha256: 'b'.repeat(64),
    outcome: {phase: 'recovered', reason: 'Verified across 3 buckets'},
  };
  const html = render(Proposal, {
    row,
    state: {canApprove: false},
    engine: {},
    now,
    isEn: true,
    memoryReview: () => null,
    memoryRecoveryReview: () => null,
  }, true);
  assert.match(html, /role="status"[^>]*>recovered: Verified across 3 buckets/);
  assert.doesNotMatch(html, /role="alert"[^>]*>recovered:/);
});

test('RemediationView counts only dispatched execution outcomes and avoids SLO latency/error claims for live recovery', () => {
  const mk = (id, status, executionOutcome, service = 'Payment') => ({
    id,
    incidentId: `INC-${id}`,
    incidentTitle: `INC-${id}`,
    service,
    runbookId: service === 'sentinelops-oom-demo' ? 'pod-memory-limit-demo/v1' : 'rollback',
    runbookName: `Runbook ${id}`,
    summaryVi: `Summary ${id}`,
    riskLevel: 'unknown',
    status,
    executionOutcome,
    confidence: 80,
    createdAt: at,
    steps: [],
    verificationChecks: [],
  });
  const rows = [
    mk('oom-ok', 'success', 'success', 'sentinelops-oom-demo'),
    mk('blk-after', 'engineer', 'failed'),
    mk('blk-before', 'engineer', null),
    mk('esc-before', 'engineer', null),
    mk('rej', 'rejected', null),
  ];
  const html = render(RemediationView, {
    live: true,
    remediations: rows,
    focusIncidentId: 'INC-oom-ok',
    onApprove() {},
    onReject() {},
    onOpenIncident() {},
  }, true);
  const text = html.replace(/<[^>]+>/g, '');
  // Success card = 1 (oom-ok), Execution Failed card = 1 (blk-after only).
  assert.match(text, /Verified Success1/);
  assert.match(text, /Execution Failed1/);
  // All 5 proposals remain present in history.
  for (const id of ['oom-ok', 'blk-after', 'blk-before', 'esc-before', 'rej']) {
    assert.ok(text.includes(id), `missing ${id} in history`);
  }
  // Live copy does not claim Latency < 750 ms or Error Rate < 5% for OOM recovery.
  assert.doesNotMatch(text, /SLO restored: Latency < 750 ms|SLO Verified · Healthy/);
  assert.match(text, /Recovery verified/);
});

test('DashboardView distinguishes partial-known healthy from partial-known breached', () => {
  const partialHealthy = dataset([], {}, {
    as_of: at,
    environment: 'prod',
    services: [
      {service: 'checkout-service', p95_ms: 200, error_pct: 0.5, success_pct: 99.5, rps: 10},
      {service: 'payment-service', p95_ms: null, error_pct: null, success_pct: null, rps: null},
      {service: 'inventory-service', p95_ms: 150, error_pct: 0.2, success_pct: 99.8, rps: 5},
    ],
    series: {},
  }, {}, [], [], true);
  const healthyHtml = render(DashboardView, {
    ...partialHealthy,
    live: {trend: []},
    onOpenIncident() {},
    onNavigate() {},
  }, true);
  const healthyText = healthyHtml.replace(/<[^>]+>/g, '');
  assert.match(healthyText, /200/);
  assert.match(healthyText, /Incomplete data/);
  assert.doesNotMatch(healthyText, /SLO limit: 750 ms · Healthy/);

  const partialBreached = dataset([], {}, {
    as_of: at,
    environment: 'prod',
    services: [
      {service: 'checkout-service', p95_ms: 1800, error_pct: null, success_pct: null, rps: 10},
      {service: 'payment-service', p95_ms: null, error_pct: null, success_pct: null, rps: null},
      {service: 'inventory-service', p95_ms: 150, error_pct: 0.2, success_pct: 99.8, rps: 5},
    ],
    series: {},
  }, {}, [], [], true);
  const breachedHtml = render(DashboardView, {
    ...partialBreached,
    live: {trend: []},
    onOpenIncident() {},
    onNavigate() {},
  }, true);
  const breachedText = breachedHtml.replace(/<[^>]+>/g, '');
  assert.match(breachedText, /1,800/);
  assert.match(breachedText, /Breached/);
  assert.match(breachedText, /exceed SLO thresholds \(Checkout\); telemetry is incomplete/);
});

test('EvidenceTraceView hides empty chart for all-NaN metricSeries and keeps chart for valid 0 p95', () => {
  const baseInc = (series, p95Snapshot) => ({
    source: 'live',
    id: 'INC-METRIC',
    revision: 1,
    title: 'Metric series test',
    shortSummaryVi: 'Summary',
    impactVi: 'payment-service',
    severity: 'high',
    status: 'incident',
    services: ['Payment'],
    primaryService: 'Payment',
    environment: 'prod',
    startedAt: at,
    detectedAt: at,
    suspectedRootCause: 'Not yet concluded',
    rcaConfidence: NaN,
    rcaCoverage: NaN,
    rcaAbstained: null,
    hasRemediation: false,
    metricsSnapshot: {p95LatencyMs: p95Snapshot, baselineLatencyMs: NaN, errorRatePct: NaN, sloHealthPct: NaN, affectedRequestsPct: NaN},
    metricSeries: series,
    evidence: [],
    traces: [],
    hypotheses: [],
    reasoningTimeline: [],
    updateHistory: [],
    timingsMin: {mttd: NaN, mtti: NaN, mttr: null},
    alertCount: NaN,
  });

  const nullHtml = render(EvidenceTraceView, {
    incidents: [baseInc([{time: '10:00', p95Ms: NaN, baselineMs: NaN, errorRate: NaN}], NaN)],
    selectedIncidentId: 'INC-METRIC',
    onSelectIncident() {},
    services: [],
    initialTab: 'metrics',
    live: true,
  }, true);
  assert.match(nullHtml, /No latency series captured for this incident window/);
  assert.match(nullHtml, /Peak p95: Not measured/);

  const zeroHtml = render(EvidenceTraceView, {
    incidents: [baseInc([{time: '10:00', p95Ms: 0, baselineMs: 0, errorRate: 0}], 0)],
    selectedIncidentId: 'INC-METRIC',
    onSelectIncident() {},
    services: [],
    initialTab: 'metrics',
    live: true,
  }, true);
  assert.doesNotMatch(zeroHtml, /No latency series captured for this incident window/);
  assert.match(zeroHtml, /Peak p95: 0 ms/);
});

test('rollback history step status reflects real action-observation phases without marking failures or active steps done', () => {
  const mkRollback = (id) => ({
    proposal: {
      proposal_id: id,
      incident_id: `INC-${id}`,
      incident_revision: 1,
      executor_runbook: 'payment-rollback-known-good/v1',
      runbook_id: 'payment-bad-deploy-rollback',
      target: {deployment: 'payment-service'},
      created_at: at,
      score: 0.9,
    },
    status: 'consumed',
    approval: {decision: 'approve'},
  });
  const ids = ['rb-blk-pre', 'rb-blk-post', 'rb-esc', 'rb-disp', 'rb-ver', 'rb-rec'];
  const actions = [
    {incident_id: 'INC-rb-blk-pre', incident_revision: 1, phase: 'blocked', history: [{phase: 'prepared'}, {phase: 'blocked', reason: 'Drift'}]},
    {incident_id: 'INC-rb-blk-post', incident_revision: 1, phase: 'blocked', history: [{phase: 'prepared'}, {phase: 'dispatching'}, {phase: 'blocked', reason: 'Post drift'}]},
    {incident_id: 'INC-rb-esc', incident_revision: 1, phase: 'escalated', history: [{phase: 'prepared'}, {phase: 'dispatching'}, {phase: 'verifying'}, {phase: 'escalated', reason: 'Timeout'}]},
    {incident_id: 'INC-rb-disp', incident_revision: 1, phase: 'dispatching', history: [{phase: 'prepared'}, {phase: 'dispatching'}]},
    {incident_id: 'INC-rb-ver', incident_revision: 1, phase: 'verifying', history: [{phase: 'prepared'}, {phase: 'dispatching'}, {phase: 'verifying'}]},
    {incident_id: 'INC-rb-rec', incident_revision: 1, phase: 'recovered', history: [{phase: 'prepared'}, {phase: 'dispatching'}, {phase: 'verifying'}, {phase: 'recovered'}]},
  ];
  const byId = Object.fromEntries(dataset([], {}, null, {}, ids.map(mkRollback), actions, true).remediations.map((r) => [r.id, r]));
  const steps = (id) => byId[id].steps.map((s) => s.status);

  assert.deepEqual(steps('rb-blk-pre'), ['done', 'failed']);
  assert.equal(byId['rb-blk-pre'].executionOutcome, null);
  assert.deepEqual(steps('rb-blk-post'), ['done', 'done', 'failed']);
  assert.equal(byId['rb-blk-post'].executionOutcome, 'failed');
  assert.deepEqual(steps('rb-esc'), ['done', 'done', 'done', 'failed']);
  assert.equal(byId['rb-esc'].executionOutcome, 'failed');
  assert.deepEqual(steps('rb-disp'), ['done', 'running']);
  assert.equal(byId['rb-disp'].executionOutcome, 'running');
  assert.deepEqual(steps('rb-ver'), ['done', 'done', 'running']);
  assert.equal(byId['rb-ver'].executionOutcome, 'running');
  assert.deepEqual(steps('rb-rec'), ['done', 'done', 'done', 'done']);
  assert.equal(byId['rb-rec'].executionOutcome, 'success');

  const html = render(RemediationView, {
    live: true,
    remediations: [byId['rb-esc']],
    focusIncidentId: 'INC-rb-esc',
    onApprove() {},
    onReject() {},
    onOpenIncident() {},
  }, true);
  const escalatedItem = html.match(/<li\b[^>]*>(?:(?!<\/li>)[\s\S])*4\. escalated(?:(?!<\/li>)[\s\S])*<\/li>/)?.[0] ?? '';
  assert.match(escalatedItem, /border-red-200 bg-red-50\/60/);
  assert.doesNotMatch(escalatedItem, /border-emerald-200\/80 bg-emerald-50\/35|text-emerald-600/);
  assert.match(escalatedItem, /text-red-600/);
});

test('an inconclusive live RCA explains missing approval only with a loaded proposal feed', () => {
  const payload = {incident_id:'INC-REVIEW', revision:3, detected_at:at, severity:'high',
    affected_services:['payment-service'], state:'escalated', root_cause_ranking:[], evidence:[]};
  const context = {revision:3, payload, rca_assessment:{abstained:true, reasons:['insufficient-margin']}};
  const data = dataset([payload], {'INC-REVIEW':context}, null, {}, [], [], false);
  const dashboard = (ready, props = {}) => render(DashboardView, {
    ...data, live:{trend:[], proposalsReady:ready}, onOpenIncident(){}, onNavigate(){}, ...props,
  }, false);
  assert.match(data.incidents[0].rcaAbstainReasonVi, /Chưa phân biệt rõ/);
  const loaded = dashboard(true);
  assert.match(loaded, /chưa có đề xuất để duyệt hoặc từ chối/);
  assert.match(loaded, /Xem lý do và bằng chứng/);
  assert.doesNotMatch(loaded, /điểm bằng chứng có trọng số|Duyệt Remediation/);
  assert.doesNotMatch(dashboard(false), /rca-review-status/);
  const withProposal = dashboard(true, {
    incidents:[{...data.incidents[0], hasRemediation:true}],
    remediations:[{incidentId:payload.incident_id, status:'pending', createdAt:at}],
  });
  assert.doesNotMatch(withProposal, /rca-review-status/);
  assert.match(withProposal, /Duyệt Remediation/);
});
