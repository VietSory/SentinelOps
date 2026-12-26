import test from 'node:test';
import assert from 'node:assert/strict';
import {
  canonicalServices,
  fetchVerificationExportHistory,
  recordFromIncident,
  sanitizeReasonCodes,
} from '../src/live/verificationRecord.ts';

const baseIncident = {
  id: 'INC-100',
  revision: 3,
  title: 'OOM and recovery',
  severity: 'high',
  status: 'recovered',
  environment: 'dev',
  services: [],
  primaryService: 'Unknown',
  detectedAt: '2026-12-26T10:00:00Z',
  suspectedRootCause: 'Not yet concluded',
  rcaConfidence: Number.NaN,
  rcaCoverage: Number.NaN,
  rcaAbstained: null,
  evidence: [
    { id: 'ev-1', category: 'signals', service: 'sentinelops-oom-demo', detail: 'OOMKilled observed', observedAt: '2026-12-26T09:59:00Z', sourceRef: 'k8s://pod/1' },
    { id: 'ev-2', category: 'metrics', service: 'payment-service', detail: 'Context metric only', observedAt: '2026-12-26T09:58:00Z', sourceRef: 'prom://1' },
  ],
  hypotheses: [],
  timingsMin: { mttd: 1, mtti: 2, mttr: 5 },
};

const baseDetail = {
  incident_id: 'INC-100',
  revision: 3,
  payload: {
    affected_services: ['sentinelops-oom-demo', 'payment-service'],
    root_cause_ranking: [
      { service: 'sentinelops-oom-demo', score: 0.88, evidence_refs: ['ev-1'] },
    ],
  },
  rca_assessment: {
    abstained: true,
    reasons: [
      'insufficient_coverage',
      'margin_below_threshold',
      'Free form operator note must not leak',
      'token_leak_attempt',
      'insufficient_coverage',
    ],
    coverage: { 'sentinelops-oom-demo': 0.55 },
  },
};

test('includes earlier revision proposals/actions <= rev, excludes future revisions and other incidents, drops free-form approval reason', () => {
  const proposals = [
    {
      proposal: { proposal_id: 'p-rev1', incident_id: 'INC-100', incident_revision: 1, runbook_id: 'rb-pay', created_at: '2026-12-26T10:01:00Z' },
      status: 'consumed',
      approval: { decision: 'approve', approval_mode: 'normal', approval_hash_matches: true, approved_by: 'alice', approved_at: '2026-12-26T10:02:00Z', reason: 'SECRET FREE FORM TEXT' },
      review_images: { current_image: 'img:bad', rollback_image: 'img:good' },
    },
    {
      proposal: { proposal_id: 'p-rev3', incident_id: 'INC-100', incident_revision: 3, runbook_id: 'rb-mem', created_at: '2026-12-26T10:05:00Z' },
      status: 'recovered',
      approval: { decision: 'approve', approved_by: 'bob', approved_at: '2026-12-26T10:06:00Z', reason: 'ANOTHER FREE FORM NOTE' },
      memory_action: { action_id: 'a-mem-3', proposal_id: 'p-rev3', phase: 'recovered', dispatches: 1, reason: 'stable-ready-pod-and-30s-http-success', updated_at: '2026-12-26T10:07:00Z' },
    },
    {
      proposal: { proposal_id: 'p-future', incident_id: 'INC-100', incident_revision: 4, runbook_id: 'rb-future' },
      status: 'pending',
    },
    {
      proposal: { proposal_id: 'p-other', incident_id: 'INC-OTHER', incident_revision: 1, runbook_id: 'rb-other' },
      status: 'pending',
    },
  ];
  const actions = [
    {
      action_id: 'a-rb-1',
      action_revision: 1,
      proposal_id: 'p-rev1',
      incident_id: 'INC-100',
      incident_revision: 1,
      phase: 'dispatching',
      updated_at: '2026-12-26T10:02:30Z',
      history: [{ revision: 1, phase: 'dispatching' }],
    },
    {
      action_id: 'a-rb-1',
      action_revision: 2,
      proposal_id: 'p-rev1',
      incident_id: 'INC-100',
      incident_revision: 1,
      phase: 'recovered',
      updated_at: '2026-12-26T10:04:00Z',
      history: [{ revision: 1, phase: 'dispatching' }, { revision: 2, phase: 'recovered' }],
      verification: { status: 'telemetry_verified', p95_latency_ms: 120.5, error_rate: 0.01 },
    },
    {
      // Same proposal_id but mismatched revision must NOT inherit p-rev1 review_images
      action_id: 'a-cross-rev',
      action_revision: 1,
      proposal_id: 'p-rev1',
      incident_id: 'INC-100',
      incident_revision: 2,
      phase: 'blocked',
      updated_at: '2026-12-26T10:04:30Z',
      history: [{ revision: 1, phase: 'blocked' }],
    },
    {
      action_id: 'a-future',
      action_revision: 1,
      proposal_id: 'p-future',
      incident_id: 'INC-100',
      incident_revision: 4,
      phase: 'prepared',
      history: [{ revision: 1, phase: 'prepared' }],
    },
    {
      action_id: 'a-other',
      action_revision: 1,
      proposal_id: 'p-other',
      incident_id: 'INC-OTHER',
      incident_revision: 1,
      phase: 'recovered',
      history: [{ revision: 1, phase: 'recovered' }],
    },
  ];

  const record = recordFromIncident({
    sourceMode: 'live',
    locale: 'vi',
    incident: baseIncident,
    detail: baseDetail,
    proposals,
    actions,
    exportedAt: '2026-12-26T10:10:00Z',
  });

  assert.deepEqual(record.proposals.map((p) => [p.proposalId, p.incidentRevision]), [
    ['p-rev1', 1],
    ['p-rev3', 3],
  ]);
  for (const p of record.proposals) {
    assert.equal('reason' in p, false);
  }
  assert.equal(JSON.stringify(record).includes('SECRET FREE FORM TEXT'), false);
  assert.equal(JSON.stringify(record).includes('ANOTHER FREE FORM NOTE'), false);

  assert.deepEqual(record.actions.map((a) => [a.actionId, a.incidentRevision, a.phase]), [
    ['a-mem-3', 3, 'recovered'],
    ['a-rb-1', 1, 'recovered'],
    ['a-cross-rev', 2, 'blocked'],
  ]);
  const rb1 = record.actions.find((a) => a.actionId === 'a-rb-1');
  assert.ok(rb1.facts.some(([k, v]) => k === 'review_images.rollback_image' && v === 'img:good'));
  const cross = record.actions.find((a) => a.actionId === 'a-cross-rev');
  assert.equal(cross.facts.some(([k]) => k.startsWith('review_images.')), false);
});

test('preserves canonical service names outside Checkout/Payment/Inventory', () => {
  assert.deepEqual(
    canonicalServices(['sentinelops-oom-demo', 'payment-service', 'sentinelops-oom-demo'], ['Payment']),
    ['sentinelops-oom-demo', 'payment-service', 'Payment'],
  );
  const record = recordFromIncident({
    sourceMode: 'live',
    locale: 'vi',
    incident: baseIncident,
    detail: baseDetail,
    proposals: [],
    actions: [],
  });
  assert.deepEqual(record.incident.services, ['sentinelops-oom-demo', 'payment-service']);
  assert.equal(record.incident.primaryService, 'sentinelops-oom-demo');
});

test('grounds supportsRca in evidence_refs and filters rca.reasonCodes to bounded codes', () => {
  assert.deepEqual(
    sanitizeReasonCodes(['low_coverage', 'bad note with spaces', 'api_key_invalid', 'margin_ok', 'low_coverage']),
    ['low_coverage', 'margin_ok'],
  );
  const record = recordFromIncident({
    sourceMode: 'live',
    locale: 'en',
    incident: baseIncident,
    detail: baseDetail,
    proposals: [],
    actions: [],
  });
  assert.equal(record.rca.qualification, 'abstained');
  assert.deepEqual(record.rca.reasonCodes, ['insufficient_coverage', 'margin_below_threshold']);
  assert.equal(record.rca.coverage, 0.55);
  assert.deepEqual(record.evidence.map((e) => [e.id, e.supportsRca]), [
    ['ev-1', true],
    ['ev-2', false],
  ]);
});

test('records explicit loading, unavailable, and partial completeness and withholds warningLead on mismatched detail', () => {
  const missing = recordFromIncident({
    sourceMode: 'live',
    locale: 'vi',
    incident: baseIncident,
    detail: { ...baseDetail, revision: 2 },
    warningLeadSec: 180,
    warningService: 'sentinelops-oom-demo',
  });
  assert.deepEqual(missing.completeness, {
    detail: 'unavailable',
    proposals: 'unavailable',
    actions: 'unavailable',
  });
  assert.equal(missing.timings.warningLeadSec, null);
  assert.equal(missing.timings.warningService, null);
  assert.equal(missing.rca.reasonCodes, undefined);
  assert.equal(missing.evidence[0].supportsRca, undefined);

  const partial = recordFromIncident({
    sourceMode: 'live',
    locale: 'vi',
    incident: baseIncident,
    detail: baseDetail,
    proposals: [],
    actions: [],
    completeness: { detail: 'complete', proposals: 'partial', actions: 'loading' },
  });
  assert.deepEqual(partial.completeness, {
    detail: 'complete',
    proposals: 'partial',
    actions: 'loading',
  });
});

test('demo mode marks sections complete and maps hypothesis supportingEvidenceIds', () => {
  const record = recordFromIncident({
    sourceMode: 'demo',
    locale: 'vi',
    incident: {
      ...baseIncident,
      services: ['Payment'],
      hypotheses: [{ id: 'h1', supportingEvidenceIds: ['ev-2'] }],
    },
    remediation: {
      id: 'rem-1',
      incidentId: 'INC-100',
      runbookId: 'rb-demo',
      status: 'pending',
      steps: [{ order: 1, title: 'Inspect', status: 'pending' }],
      verificationChecks: [],
    },
  });
  assert.deepEqual(record.completeness, {
    detail: 'complete',
    proposals: 'complete',
    actions: 'complete',
  });
  assert.deepEqual(record.evidence.map((e) => [e.id, e.supportsRca]), [
    ['ev-1', false],
    ['ev-2', true],
  ]);
});

test('on-demand export fetch reflects pending -> approve/recovered on the same revision (#0106)', async () => {
  let step = 0;
  const client = {
    async get() {
      step += 1;
      if (step === 1) {
        return {
          items: [{ proposal: { proposal_id: 'p-1', incident_id: 'INC-100', incident_revision: 3 }, status: 'pending' }],
          has_more: false,
        };
      }
      return {
        items: [{
          proposal: { proposal_id: 'p-1', incident_id: 'INC-100', incident_revision: 3 },
          status: 'recovered',
          approval: { decision: 'approve', approved_by: 'alice', approved_at: '2026-12-26T10:02:00Z' },
          memory_action: { action_id: 'a-1', proposal_id: 'p-1', phase: 'recovered', dispatches: 1 },
        }],
        has_more: false,
      };
    },
    async actions() {
      return { items: [], next_cursor: null };
    },
  };
  const validProposal = () => true;
  const controller = new AbortController();

  const first = await fetchVerificationExportHistory({
    client, incidentId: 'INC-100', revision: 3, validProposal, signal: controller.signal, isCurrent: () => true,
  });
  const second = await fetchVerificationExportHistory({
    client, incidentId: 'INC-100', revision: 3, validProposal, signal: controller.signal, isCurrent: () => true,
  });

  assert.equal(step, 2);
  assert.equal(first.proposals[0].status, 'pending');
  assert.equal(first.proposalsStatus, 'complete');
  assert.equal(second.proposals[0].status, 'recovered');
  assert.equal(second.proposals[0].approval.decision, 'approve');
  assert.equal(second.actionsStatus, 'complete');
});

test('on-demand export fetch returns null when aborted or superseded by revision/session change', async () => {
  const controller = new AbortController();
  let current = true;
  const client = {
    async get() {
      controller.abort();
      return { items: [], has_more: false };
    },
    async actions() {
      return { items: [], next_cursor: null };
    },
  };
  const aborted = await fetchVerificationExportHistory({
    client, incidentId: 'INC-100', revision: 3, validProposal: () => true, signal: controller.signal, isCurrent: () => true,
  });
  assert.equal(aborted, null);

  const c2 = new AbortController();
  const superseded = await fetchVerificationExportHistory({
    client: {
      async get() { current = false; return { items: [], has_more: false }; },
      async actions() { return { items: [], next_cursor: null }; },
    },
    incidentId: 'INC-100', revision: 3, validProposal: () => true, signal: c2.signal, isCurrent: () => current,
  });
  assert.equal(superseded, null);
});

test('on-demand export fetch marks partial on has_more/cursor cap/page-2 error and isolates non-fatal 403', async () => {
  let authExpired = 0;
  let calls = 0;
  const res = await fetchVerificationExportHistory({
    client: {
      async get() {
        return {
          items: [{ proposal: { proposal_id: 'p-1', incident_id: 'INC-100', incident_revision: 1 }, status: 'pending' }],
          has_more: true,
        };
      },
      async actions(_id, _rev, cursor) {
        calls += 1;
        if (!cursor) {
          return {
            items: [{ action_id: 'a-1', action_revision: 1, incident_id: 'INC-100', incident_revision: 1, phase: 'dispatching' }],
            next_cursor: 'cur-2',
          };
        }
        throw Object.assign(new Error('boom'), { status: 500 });
      },
    },
    incidentId: 'INC-100',
    revision: 3,
    validProposal: () => true,
    signal: new AbortController().signal,
    isCurrent: () => true,
    onAuthExpired: () => { authExpired += 1; },
  });
  assert.equal(authExpired, 0);
  assert.equal(calls, 2);
  assert.equal(res.proposalsStatus, 'partial');
  assert.equal(res.actionsStatus, 'partial');
  assert.equal(res.actions.length, 1);

  const forbidden = await fetchVerificationExportHistory({
    client: {
      async get() { throw Object.assign(new Error('forbidden'), { status: 403, code: 'forbidden' }); },
      async actions() { return { items: [], next_cursor: null }; },
    },
    incidentId: 'INC-100',
    revision: 3,
    validProposal: () => true,
    signal: new AbortController().signal,
    isCurrent: () => true,
    onAuthExpired: () => { authExpired += 1; },
  });
  assert.equal(authExpired, 0);
  assert.equal(forbidden.proposalsStatus, 'unavailable');
  assert.equal(forbidden.proposals, null);
  assert.equal(forbidden.actionsStatus, 'complete');

  const repeated = await fetchVerificationExportHistory({
    client: {
      async get() { return { items: [], has_more: false }; },
      async actions() { return { items: [], next_cursor: 'same' }; },
    },
    incidentId: 'INC-100',
    revision: 3,
    validProposal: () => true,
    signal: new AbortController().signal,
    isCurrent: () => true,
    maxActionPages: 5,
  });
  assert.equal(repeated.actionsStatus, 'partial');

  const expired = await fetchVerificationExportHistory({
    client: {
      async get() { throw Object.assign(new Error('unauth'), { status: 401 }); },
      async actions() { throw Object.assign(new Error('scope'), { status: 403, code: 'insufficient_scope' }); },
    },
    incidentId: 'INC-100',
    revision: 3,
    validProposal: () => true,
    signal: new AbortController().signal,
    isCurrent: () => true,
    onAuthExpired: () => { authExpired += 1; },
  });
  assert.equal(expired, null);
  assert.equal(authExpired, 1);
});
