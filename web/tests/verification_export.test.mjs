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
  renderVerificationHtml,
  sanitizeFilename,
} = await server.ssrLoadModule('/src/live/verificationExport.ts');
const {recordFromIncident} = await server.ssrLoadModule('/src/live/verificationRecord.ts');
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
  revision: 3,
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

test('issue #0101/#0107: live export never leaks secrets in title, e.fact, sourceRef URLs, or personal actors and maps hyphen reason codes', () => {
  assert.equal(escapeHtml(`<img src=x onerror="alert('1')">&`), '&lt;img src=x onerror=&quot;alert(&#39;1&#39;)&quot;&gt;&amp;');
  const html = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'vi',
    exportedAt: '2026-12-27T00:00:00Z',
    incident: {id: 'INC-<script>1</script>', revision: 2, title: 'Authorization: Bearer SYNTHETIC_TITLE_SENTINEL', severity: 'high', status: 'incident', services: ['payment-service']},
    rca: {qualification: 'abstained', service: 'Authorization: Bearer SYNTH_RCA_SVC_666', reasonCodes: ['missing-deployment-change', 'insufficient-coverage'], resourceVerifiedOom: false, resourceFacts: ['RAW_K8S_SECRET_TOKEN_XYZ']},
    evidence: [
      {
        id: 'EV-1',
        category: 'logs',
        service: 'payment-service',
        fact: 'Bearer SYNTH_FACT_TOKEN_999 failed',
        observedAt: '2026-12-26T10:00:00Z',
        sourceRef: 'https://user:pass@internal.example/logs?api_key=SYNTH_URL_SECRET_888#frag',
        supportsRca: true,
      },
      {
        id: 'EV-2',
        category: 'metrics',
        service: 'payment-service',
        fact: 'SYNTH_METRIC_LEAK_777',
        sourceRef: `artifact://raw/${'a'.repeat(64)}.json`,
        supportsRca: false,
      },
    ],
    proposals: [{
      proposalId: 'PROP-SEC',
      incidentId: 'INC-<script>1</script>',
      incidentRevision: 2,
      runbookId: 'rb-1',
      status: 'approved',
      decision: 'approve',
      approvedBy: 'alice.smith@secret.corp',
      approvedAt: '2026-12-26T10:05:00Z',
    }],
    actions: [],
    timings: {mttdMin: null, mttiMin: null, mttrMin: null},
  });
  assert.match(html, /<html lang="vi">/);
  assert.match(html, /default-src 'none'/);
  assert.doesNotMatch(html, /<script/i);
  assert.doesNotMatch(html, /https?:\/\//i);
  assert.doesNotMatch(html, /SYNTHETIC_TITLE_SENTINEL|SYNTH_RCA_SVC_666|Authorization:\s*Bearer|SYNTH_FACT_TOKEN_999|SYNTH_URL_SECRET_888|SYNTH_METRIC_LEAK_777|RAW_K8S_SECRET_TOKEN_XYZ|alice\.smith@secret\.corp|user:pass/i);
  assert.match(html, /<h1>Sự cố payment-service · đang xảy ra sự cố<\/h1>/);
  assert.match(html, /Độ phủ bằng chứng chưa đạt ngưỡng tối thiểu\./);
  assert.match(html, /Người trực \(đã ẩn danh\)/);
  assert.match(html, /Tham chiếu ngoài\/nhạy cảm đã ẩn/);
  assert.match(html, /Tín hiệu log đã ghi nhận/);
  assert.match(html, /artifact:\/\/raw\/a{64}\.json/);
  assert.match(html, /Thiếu biên nhận thay đổi bản triển khai/);
  assert.match(html, /Chưa đo/);
  assert.match(html, /Chưa ghi nhận/);
  assert.match(html, /<td>Có<\/td>/);
  assert.match(html, /<td>Không<\/td>/);
  assert.doesNotMatch(html, /<h2>[0-9]+\./);
});

test('prior revisions are shown labeled while future/foreign items are excluded and pairing checks proposalId+revision', () => {
  const html = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'vi',
    incident: {id: 'INC-A', revision: 3, title: 'Payment latency', status: 'recovered'},
    rca: {qualification: 'qualified', service: 'payment-service', score: 0.81, coverage: 0.8},
    evidence: [{id: 'EV-1', category: 'metrics', service: 'payment-service', fact: 'ignored', supportsRca: true}],
    proposals: [
      {proposalId: 'PROP-SAME', incidentId: 'INC-A', incidentRevision: 3, runbookId: 'rb-cur', status: 'pending'},
      {proposalId: 'PROP-SAME', incidentId: 'INC-A', incidentRevision: 1, runbookId: 'rb-old', status: 'rejected', decision: 'reject'},
      {proposalId: 'PROP-FUTURE', incidentId: 'INC-A', incidentRevision: 4, runbookId: 'rb-fut'},
      {proposalId: 'PROP-FOREIGN', incidentId: 'INC-B', incidentRevision: 3, runbookId: 'rb-for'},
    ],
    actions: [
      {actionId: 'ACT-REV1', proposalId: 'PROP-SAME', incidentId: 'INC-A', incidentRevision: 1, phase: 'blocked', outcome: 'failed'},
      {actionId: 'ACT-UNBOUND', incidentId: 'INC-A', incidentRevision: 3, phase: 'verifying', outcome: 'running'},
      {actionId: 'ACT-FUTURE', proposalId: 'PROP-FUTURE', incidentId: 'INC-A', incidentRevision: 4, phase: 'recovered'},
    ],
    timings: {mttdMin: 1.5, mttiMin: null, mttrMin: null},
  });
  assert.match(html, /Đã loại 3 bản ghi khác sự cố hoặc thuộc revision tương lai\./);
  assert.doesNotMatch(html, /PROP-FUTURE|PROP-FOREIGN|ACT-FUTURE|rb-fut|rb-for/);
  const groups = html.split('<div class="group">').slice(1);
  assert.equal(groups.length, 2);
  // rev 3 proposal MUST NOT get rev 1 action even with same proposalId
  assert.match(groups[0], /rev 3/);
  assert.match(groups[0], /Chưa có thực thi khớp cặp proposal ID và revision này\./);
  assert.doesNotMatch(groups[0], /blocked|ACT-REV1/);
  // rev 1 prior proposal clearly labeled and gets rev 1 action
  assert.match(groups[1], /rev 1 · Revision trước/);
  assert.match(groups[1], /blocked/);
  // standalone unbound action renders separately
  const standalone = html.split('Thực thi độc lập')[1] ?? '';
  assert.match(standalone, /verifying/);
  assert.match(html.split('Phụ lục kỹ thuật')[1] ?? '', /ACT-UNBOUND/);
  assert.match(html.split('Phụ lục kỹ thuật')[1] ?? '', /PROP-SAME/);
});

test('executive summary covers completeness states, glossary, OOM, reject, natural recovery in VI/EN', () => {
  const partialHtml = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'en',
    completeness: {detail: 'complete', proposals: 'partial', actions: 'unavailable'},
    incident: {id: 'INC-P', revision: 1, title: 'Inventory delay', status: 'recovered'},
    rca: {qualification: 'unknown'},
    evidence: [],
    proposals: [],
    actions: [],
    timings: {mttdMin: null, mttiMin: null, mttrMin: null},
  });
  assert.match(partialHtml, /<html lang="en">/);
  assert.match(partialHtml, /Executive Summary/);
  assert.match(partialHtml, /Partial/);
  assert.match(partialHtml, /Unavailable/);
  assert.match(partialHtml, /Loaded/);
  assert.match(partialHtml, /<dt>Suspected service<\/dt><dd>Not recorded<\/dd>/);
  assert.match(partialHtml, /<dt>RCA score \(0–1\)<\/dt><dd>Not measured<\/dd>/);
  assert.match(partialHtml, /RCA/);
  assert.match(partialHtml, /SLO/);
  assert.match(partialHtml, /MTTD/);
  assert.match(partialHtml, /MTTI/);
  assert.match(partialHtml, /MTTR/);
  assert.match(partialHtml, /Decision status incomplete at rev 1 \(proposals partial; actions unavailable\)\./);
  assert.match(partialHtml, /Execution\/verification feed unavailable\./);
  assert.doesNotMatch(partialHtml, /no recorded automated action/i);
  assert.match(partialHtml, /Missing evidence/);

  const naturalRecoveryHtml = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'en',
    completeness: {detail: 'complete', proposals: 'complete', actions: 'complete'},
    incident: {id: 'INC-NAT', revision: 1, status: 'recovered', services: ['inventory-service']},
    rca: {qualification: 'unknown'},
    evidence: [],
    proposals: [],
    actions: [],
    timings: {mttdMin: null, mttiMin: null, mttrMin: null},
  });
  assert.match(naturalRecoveryHtml, /recovered with no recorded automated action/i);

  const emptyCompleteHtml = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'en',
    completeness: {detail: 'loading', proposals: 'complete', actions: 'complete'},
    incident: {id: 'INC-E', revision: 1, title: 'Empty feeds', status: 'incident'},
    rca: {qualification: 'unknown'},
    evidence: [],
    proposals: [],
    actions: [],
    timings: {mttdMin: null, mttiMin: null, mttrMin: null},
  });
  assert.match(emptyCompleteHtml, /<dd>Loading<\/dd>/);
  assert.match(emptyCompleteHtml, /Loaded \(empty\)/);

  const oomRecord = recordFromIncident({
    sourceMode: 'live',
    locale: 'vi',
    incident: baseIncident(),
    proposals: [
      {
        proposal: {incident_id: 'INC-A', incident_revision: 3, proposal_id: 'PROP-REJ', runbook_id: 'rb-1'},
        status: 'rejected',
        approval: {decision: 'reject', approved_by: 'oncall@example.com', approved_at: '2026-12-26T10:05:00Z'},
      },
      {
        proposal: {incident_id: 'INC-A', incident_revision: 3, proposal_id: 'PROP-OOM', runbook_id: 'pod-memory-limit-demo/v1'},
        status: 'recovered',
        approval: {decision: 'approve', approved_by: 'sre@example.com', approved_at: '2026-12-26T10:06:00Z'},
        memory_action: {proposal_id: 'PROP-OOM', phase: 'recovered', dispatches: 1, reason: 'stable-ready-pod-and-30s-http-success'},
      },
    ],
  });
  const oomHtml = renderVerificationHtml(oomRecord);
  assert.match(oomHtml, /Tóm tắt nhanh/);
  assert.match(oomHtml, /Bằng chứng phục hồi gồm Pod Ready và HTTP ổn định 30 giây\./);
  assert.match(oomHtml, /Người ra quyết định/);
  assert.match(oomHtml, /Thời điểm quyết định/);
  assert.match(oomHtml, /<dt>Quyết định<\/dt><dd>reject<\/dd>/);
});

test('rev3 pending + rev2 recovered separates current decision from prior history, never infers approval, and handles unavailable feeds', () => {
  const splitHtml = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'vi',
    completeness: {detail: 'complete', proposals: 'complete', actions: 'complete'},
    incident: {id: 'INC-SPLIT', revision: 3, status: 'incident', services: ['payment-service']},
    rca: {qualification: 'unknown'},
    evidence: [],
    proposals: [{proposalId: 'PROP-R3', incidentId: 'INC-SPLIT', incidentRevision: 3, status: 'pending'}],
    actions: [{actionId: 'ACT-R2', proposalId: 'PROP-R2', incidentId: 'INC-SPLIT', incidentRevision: 2, phase: 'recovered', outcome: 'success'}],
    timings: {mttdMin: null, mttiMin: null, mttrMin: null},
  });
  assert.match(splitHtml, /Đang chờ quyết định ở rev 3\./);
  assert.match(splitHtml, /Lịch sử revision trước<\/dt><dd>rev 2: đã ghi nhận phục hồi/);
  assert.doesNotMatch(splitHtml, /có quyết định duyệt khớp cùng đề xuất|đã thực thi khắc phục/i);

  // Case: current approval with NO action recorded yet
  const approvedNoActionHtml = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'vi',
    completeness: {detail: 'complete', proposals: 'complete', actions: 'complete'},
    incident: {id: 'INC-APP', revision: 2, status: 'incident', services: ['payment-service']},
    rca: {qualification: 'unknown'},
    evidence: [],
    proposals: [{proposalId: 'PROP-1', incidentId: 'INC-APP', incidentRevision: 2, status: 'approved', decision: 'approve'}],
    actions: [],
    timings: {mttdMin: null, mttiMin: null, mttrMin: null},
  });
  assert.match(approvedNoActionHtml, /rev 2: đã ghi quyết định duyệt đề xuất; chưa ghi nhận thực thi\./);

  // Case: p1 approved while recovered action belongs to p2 on same revision
  const mismatchPairHtml = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'vi',
    completeness: {detail: 'complete', proposals: 'complete', actions: 'complete'},
    incident: {id: 'INC-P1P2', revision: 2, status: 'recovered', services: ['payment-service']},
    rca: {qualification: 'unknown'},
    evidence: [],
    proposals: [
      {proposalId: 'P1', incidentId: 'INC-P1P2', incidentRevision: 2, status: 'approved', decision: 'approve'},
      {proposalId: 'P2', incidentId: 'INC-P1P2', incidentRevision: 2, status: 'consumed'},
    ],
    actions: [{actionId: 'ACT-P2', proposalId: 'P2', incidentId: 'INC-P1P2', incidentRevision: 2, phase: 'recovered', outcome: 'success'}],
    timings: {mttdMin: null, mttiMin: null, mttrMin: null},
  });
  assert.match(mismatchPairHtml, /rev 2: đã ghi nhận phục hồi \(chưa ghi nhận quyết định duyệt khớp cùng đề xuất\)\./);
  assert.match(mismatchPairHtml, /có đề xuất khác đã ghi quyết định duyệt\./);
  assert.doesNotMatch(mismatchPairHtml, /có quyết định duyệt khớp cùng đề xuất/);

  const unavailHtml = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'vi',
    completeness: {detail: 'complete', proposals: 'unavailable', actions: 'unavailable'},
    incident: {id: 'INC-U', revision: 3, status: 'recovered', services: ['payment-service']},
    rca: {qualification: 'unknown'},
    evidence: [],
    proposals: [],
    actions: [],
    timings: {mttdMin: null, mttiMin: null, mttrMin: null},
  });
  assert.match(unavailHtml, /Chưa thể kết luận quyết định ở rev 3/);
  assert.match(unavailHtml, /danh sách đề xuất không tải được/);
  assert.match(unavailHtml, /lịch sử thực thi không tải được/);
  assert.doesNotMatch(unavailHtml, /chưa ghi nhận hành động tự động/i);

  const noApprovalHtml = renderVerificationHtml({
    sourceMode: 'live',
    locale: 'vi',
    completeness: {detail: 'complete', proposals: 'complete', actions: 'complete'},
    incident: {id: 'INC-NOAPP', revision: 1, status: 'recovered', services: ['payment-service']},
    rca: {qualification: 'unknown'},
    evidence: [],
    proposals: [],
    actions: [{actionId: 'ACT-1', incidentId: 'INC-NOAPP', incidentRevision: 1, phase: 'recovered', outcome: 'success', verificationSummary: 'Pod Ready'}],
    timings: {mttdMin: null, mttiMin: null, mttrMin: null},
  });
  assert.match(noApprovalHtml, /chưa ghi nhận quyết định duyệt khớp cùng đề xuất/);
  assert.doesNotMatch(noApprovalHtml, /có quyết định duyệt khớp cùng đề xuất/);
});

test('published OOM final-receipt.json oracle stays published-receipt without fake revision or RCA and surfaces figures on screen 1', () => {
  const receiptPath = fileURLToPath(
    new URL('../../docs/reports/aws-demo-20261129/receipts/oom-normal/final-receipt.json', import.meta.url),
  );
  const receipt = JSON.parse(fs.readFileSync(receiptPath, 'utf8'));
  const html = renderVerificationHtml(receiptToRecord(receipt, 'vi'));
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
  assert.match(html, /Bộ nhớ: 256Mi/);
  assert.match(html, /Số lần kiểm tra: 16/);
  assert.match(html, /Thời gian ổn định: 31\.07104 giây/);
  assert.match(html, /Chưa ghi nhận revision/);
  assert.match(html, /Thiếu bằng chứng/);
  assert.match(html, /Chưa đo/);
  assert.match(sanitizeFilename(receipt.incident_id, null, 'published-receipt'), /rev-unknown-receipt\.html$/);
});

test('demo export renders IncidentDetailView export button VI/EN and download error throws', () => {
  const demo = getInitialDataset('vi');
  const incident = demo.incidents[0];
  const remediation = demo.remediations.find((r) => r.incidentId === incident.id);
  const html = renderVerificationHtml(recordFromIncident({sourceMode: 'demo', locale: 'vi', incident, remediation}));
  assert.match(html, /DỮ LIỆU MÔ PHỎNG \(DEMO\)/);
  assert.match(html, /Phụ lục kỹ thuật/);

  const viView = render(IncidentDetailView, {incident, remediation, onBack() {}, onNavigate() {}}, false);
  assert.match(viView, /data-testid="export-verification-button"/);
  assert.match(viView, /Xuất hồ sơ kiểm chứng/);
  const enView = render(IncidentDetailView, {incident, remediation, onBack() {}, onNavigate() {}}, true);
  assert.match(enView, /Export verification record/);
  assert.throws(() => downloadVerificationHtml('<html></html>', 'test.html'), /unavailable/i);
});

test('HTML renderer suppresses embedded credentials in otherwise allowed fields', () => {
  const record = receiptToRecord({incident_id:'INC-1'});
  const markers = ['Basic ZmFrZQ==', '-----BEGIN PRIVATE KEY-----', 'custom://test:example@local',
    ...['X-Amz-Security-Token','X-Amz-Credential','access_token','refresh_token','client_secret','password']
      .map(key => 'https://example.invalid/?' + key + '=marker'), 'Bearer fake_key_x', 'AKIAIOSFODNN7EXAMPLE', 'eyJhbGci.eyJzdWIi.fake', 'postgresql://test:sample@localhost/db', 'https://example.invalid/test?sig=value'];
  for (const marker of markers) {
    record.incident.title = 'Before ' + marker;
    record.actions[0].verificationSummary = 'Test ' + marker;
    record.actions[0].facts = [['deployment',marker]];
    const html = renderVerificationHtml(record);
    assert.ok(!html.includes(marker));
    assert.match(html, /REDACTED/);
  }
});
