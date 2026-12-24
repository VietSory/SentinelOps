import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {createServer} from 'vite';
import {fileURLToPath} from 'node:url';

const require = createRequire(new URL('../package.json', import.meta.url));
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');
const server = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url)),
  optimizeDeps: {noDiscovery: true, include: []},
  server: {middlewareMode: true, hmr: false, watch: null}, appType: 'custom', logLevel: 'error',
});
test.after(() => server.close());
const {dataset} = await server.ssrLoadModule('/src/live/adapters.ts');
const logic = await server.ssrLoadModule('/src/live/demoLogic.ts');
const {incidentConfidence} = await server.ssrLoadModule('/src/components/ai/ConfidenceBadge.tsx');
const {RiskBanner} = await server.ssrLoadModule('/src/live/LiveApp.tsx');
const {DashboardView} = await server.ssrLoadModule('/src/views/DashboardView.tsx');
const {ReportsView} = await server.ssrLoadModule('/src/views/ReportsView.tsx');
const {LocaleProvider} = await server.ssrLoadModule('/src/i18n/LocaleContext.tsx');

const at = '2026-12-24T10:00:00Z';
const now = Date.parse(at);
const payload = {schema_version: '1.0', incident_id: 'INC-REVIEW', detected_at: at,
  affected_services: ['payment-service'], severity: 'high', state: 'incident',
  root_cause_ranking: [], service_signals: [], evidence: []};
const overview = {as_of: at, environment: 'test', services: [], series: {
  p95_ms: {'payment-service': [[now / 1000, 950]]},
  error_pct: {'payment-service': [[now / 1000, 10]]},
}};
function record(body = payload, extra = {}) {
  const row = {...body, revision: 2};
  return dataset([row], {[body.incident_id]: {revision: 2, payload: body,
    context: {}, timeline: {events: []}, ...extra}}, overview, {}, [], [], true).incidents[0];
}
function render(View, props) {
  const previous = globalThis.window;
  globalThis.window = {location: {search: '?lang=en'}};
  try {
    return renderToStaticMarkup(React.createElement(LocaleProvider, null, React.createElement(View, props)));
  } finally {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  }
}

test('affected HTTP metrics stay visible without a ranked cause and identify their service', () => {
  const value = record();
  assert.equal(value.metricService, 'Payment');
  assert.equal(value.metricsSnapshot.p95LatencyMs, 950);
  assert.equal(value.metricsSnapshot.errorRatePct, 10);
  assert.equal(value.metricSeries.length, 1);
  assert.equal(value.primaryService, 'Unknown');
  assert.equal(record({...payload, affected_services: ['sentinelops-oom-demo']}).metricSeries.length, 0);
  assert.equal(record({...payload, detected_at: '2026-12-20T10:00:00Z'}).metricSeries.length, 0);
});

test('verified abstention survives a nonempty ranking; absent qualification stays unknown', () => {
  const body = {...payload, root_cause_ranking: [{service: 'payment-service', score: .8, evidence_refs: ['fact']}]};
  const assessment = {abstained: true, reasons: ['insufficient-margin'], coverage: {'payment-service': .8}};
  const value = record(body, {rca_assessment: assessment});
  assert.equal(value.rcaAbstained, true);
  assert.notEqual(value.suspectedRootCause, 'payment-service');
  assert.match(value.rcaAbstainReasonVi, /margin|separation/i);
  assert.equal(record(body).rcaAbstained, null);
  assert.equal(record(body, {rca_assessment: {...assessment, abstained: false, reasons: []}}).rcaAbstained, false);
  const stale = dataset([{...body, revision: 3}], {[body.incident_id]: {revision: 2,
    payload: body, rca_assessment: assessment}}, overview, {}, [], [], true).incidents[0];
  assert.equal(stale.rcaAbstained, null);
  assert.deepEqual(incidentConfidence({...value, aiExplanation: {score: .8, state: 'ai'}}),
    {value: null, source: 'abstained'});
  assert.deepEqual(incidentConfidence(record(body)), {value: null, source: 'unavailable'});
});

const proposal = (id, target = 'payment-service') => ({proposal: {
  proposal_id: id, incident_id: `INC-${id}`, incident_revision: 1,
  executor_runbook: target === 'payment-service' ? 'payment-rollback-known-good/v1' : 'pod-memory-limit-demo/v1',
  runbook_id: target, target: {deployment: target}, created_at: at, score: .9,
}, status: 'consumed', approval: {decision: 'approve'}});
const action = (id, phase, dispatched = true) => ({incident_id: `INC-${id}`, incident_revision: 1,
  phase, history: [...(dispatched ? [{phase: 'dispatching'}] : []), {phase}]});

test('completed execution counts include dispatched failures and exclude unexecuted decisions', () => {
  const proposals = ['ok', 'timeout', 'blocked', 'reject'].map(id => proposal(id));
  proposals[3].approval.decision = 'reject';
  const data = dataset([], {}, null, {}, proposals,
    [action('ok', 'recovered'), action('timeout', 'escalated'), action('blocked', 'blocked', false)], true);
  assert.equal(data.remediations[1].executionOutcome, 'failed');
  const running = dataset([], {}, null, {}, [proposal('running')], [action('running', 'verifying')], true).remediations[0];
  assert.equal(running.executionOutcome, 'running');
  assert.deepEqual(logic.remediationSummary([running]), {completed: 0, successful: 0, rate: NaN});
  assert.deepEqual(logic.remediationSummary(data.remediations), {completed: 2, successful: 1, rate: 50});
  for (const View of [DashboardView, ReportsView]) {
    const html = render(View, {...data, live: View === ReportsView ? true : {trend: []},
      onOpenIncident() {}, onNavigate() {}}).replace(/<[^>]+>/g, '');
    assert.match(html, /50%/);
    assert.doesNotMatch(html, /100%/);
  }
});

test('OOM target and execution outcome come from its memory action, never a Payment action', () => {
  const row = proposal('oom', 'sentinelops-oom-demo');
  row.memory_action = {phase: 'recovered', dispatches: 1};
  const value = dataset([], {}, null, {}, [row], [], true).remediations[0];
  assert.equal(value.service, 'sentinelops-oom-demo');
  assert.equal(value.status, 'success');
  assert.equal(value.executionOutcome, 'success');
  assert.deepEqual(logic.remediationSummary([value]), {completed: 1, successful: 1, rate: 100});
  const html = render(ReportsView, {incidents: [], remediations: [value], live: true,
    onOpenIncident() {}}).replace(/<[^>]+>/g, '');
  assert.doesNotMatch(html, /executions passed SLO verification/);
  const legacy = proposal('legacy');
  delete legacy.proposal.target;
  assert.equal(dataset([], {}, null, {}, [legacy], [], true).remediations[0].service, 'Payment');
  legacy.proposal.executor_runbook = 'unknown/v1';
  assert.equal(dataset([], {}, null, {}, [legacy], [], true).remediations[0].service, 'Unknown');
});

test('source failure, missing states, old and future forecasts are explicitly unavailable', () => {
  const body = {schema_version: 'live-risk/v1', services: {
    'payment-service': {state: 'degrading', score: .8, last_scored_at: at},
    'checkout-service': {state: 'normal', score: .1, last_scored_at: at},
    'inventory-service': {state: 'normal', score: .1, last_scored_at: at},
  }};
  assert.equal(logic.riskCards(body, now)[0].state, 'degrading');
  assert.ok(logic.riskCards({...body, unavailable: true}, now).every(card => card.muted && card.score === null));
  const missing = {...body, services: {'payment-service': {state: null, score: null}}};
  assert.equal(logic.riskCards(missing, now).find(card => card.service === 'payment-service').state, 'unavailable');
  assert.ok(logic.riskCards(body, now + 180000).every(card => card.muted));
  assert.ok(logic.riskCards(body, now - 120000).every(card => card.muted));
  for (const score of [null, NaN, Infinity, -1, 2]) {
    const invalid = {...body, services: {'payment-service': {state: 'normal', score, last_scored_at: at}}};
    assert.ok(logic.riskCards(invalid, now).every(card => card.muted && card.score === null));
  }
  const error = render(RiskBanner, {cards: [], isEn: true, unavailable: true});
  assert.match(error, /Forecast unavailable/);
  const normal = render(RiskBanner, {cards: [], isEn: true});
  assert.match(normal, /Forecast normal/);
  assert.notEqual(error, normal);
});
