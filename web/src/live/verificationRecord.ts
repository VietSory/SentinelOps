// Pure verification record mapper for offline HTML export (no runtime imports: Vite & Node 24 load directly).
import type { Incident, RemediationProposal, VerificationCheck } from '../types/sentinelops';
import type {
  VerificationActionItem,
  VerificationEvidenceItem,
  VerificationLocale,
  VerificationProposalItem,
  VerificationRecord,
} from './verificationExport';

export type VerificationCompletenessState = 'complete' | 'loading' | 'unavailable' | 'partial';

export interface VerificationCompleteness {
  detail: VerificationCompletenessState;
  proposals: VerificationCompletenessState;
  actions: VerificationCompletenessState;
}

export interface VerificationEvidenceItemWithRca extends VerificationEvidenceItem {
  supportsRca?: boolean;
}

export interface VerificationRecordWithMeta extends Omit<VerificationRecord, 'evidence' | 'rca'> {
  completeness?: VerificationCompleteness;
  rca: VerificationRecord['rca'] & {
    reasonCodes?: string[];
  };
  evidence: VerificationEvidenceItemWithRca[];
}

type Row = Record<string, any>;

const SECRET_RE = /(?:token|secret|password|authorization|cookie|credential|api[-_]?key|dsn)/i;
const REASON_CODE_RE = /^[a-z][a-z0-9_.:/-]{0,63}$/i;
const SAFE_K8S_KEYS = [
  'deployment', 'deployment_uid', 'generation', 'memory', 'memory_limit',
  'current_memory_limit', 'target_memory_limit', 'oom', 'fresh_oom',
  'oom_finished_at', 'observed_at', 'pod_uid', 'verified_pod_uid',
  'ready', 'ready_replicas', 'restart_count', 'image_unchanged',
  'current_image', 'rollback_image', 'template_sha256',
  'healthy_since', 'last_good_probe_at', 'successful_probes',
  'stable_probe_seconds', 'updated_at', 'finalized',
] as const;

const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const rev = (v: unknown): number | null => (typeof v === 'number' && Number.isSafeInteger(v) && v >= 1 ? v : null);
const unit = (v: unknown): number | null => {
  const n = num(v);
  return n !== null && n >= 0 && n <= 1 ? n : null;
};
const txt = (v: unknown, max = 500): string | null => {
  if (typeof v !== 'string') return null;
  const s = v.trim();
  return s ? (s.length > max ? `${s.slice(0, max - 1)}…` : s) : null;
};
const fmtNum = (n: number, d: number, locale: VerificationLocale) =>
  locale === 'en' ? n.toFixed(d) : n.toFixed(d).replace('.', ',');

function pickFacts(obj: Row | null | undefined, prefix = ''): [string, string][] {
  if (!obj || typeof obj !== 'object') return [];
  const out: [string, string][] = [];
  for (const key of SAFE_K8S_KEYS) {
    if (!(key in obj) || SECRET_RE.test(key)) continue;
    const raw = obj[key];
    const val = typeof raw === 'boolean' ? String(raw) : num(raw) !== null ? String(raw) : txt(raw, 256);
    if (val !== null) out.push([prefix ? `${prefix}.${key}` : key, val]);
  }
  return out;
}

/** Allow only bounded code-like abstain reasons; reject free-form prose or whitespace. */
export function sanitizeReasonCodes(reasons: unknown): string[] {
  if (!Array.isArray(reasons)) return [];
  const out: string[] = [];
  const seen = new Set<string>();
  for (const entry of reasons) {
    if (typeof entry !== 'string') continue;
    const code = entry.trim();
    if (!code || !REASON_CODE_RE.test(code) || SECRET_RE.test(code) || seen.has(code)) continue;
    seen.add(code);
    out.push(code);
    if (out.length >= 20) break;
  }
  return out;
}

/** Preserve canonical affected_services names outside Checkout/Payment/Inventory. */
export function canonicalServices(affected: unknown, fallback: string[] = []): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  const add = (value: unknown) => {
    const clean = txt(value, 120);
    if (!clean || seen.has(clean)) return;
    seen.add(clean);
    out.push(clean);
  };
  if (Array.isArray(affected)) affected.forEach(add);
  fallback.forEach(add);
  return out;
}

const toOutcome = (phase: unknown): 'success' | 'failed' | 'running' | null =>
  phase === 'recovered' || phase === 'success' ? 'success'
    : phase === 'blocked' || phase === 'escalated' || phase === 'failed' ? 'failed'
      : phase === 'dispatching' || phase === 'verifying' || phase === 'running' ? 'running' : null;

const inRevisionRange = (itemRev: number | null, maxRev: number | null): boolean =>
  itemRev !== null && maxRev !== null && itemRev >= 1 && itemRev <= maxRev;

const proposalKey = (proposalId: unknown, revision: unknown): string =>
  `${String(proposalId ?? '')}::${String(revision ?? '')}`;

export const MAX_EXPORT_ACTION_PAGES = 10;

export interface ExportHistoryResult {
  proposals: Row[] | null;
  proposalsStatus: VerificationCompletenessState;
  actions: Row[] | null;
  actionsStatus: VerificationCompletenessState;
}

const isAuthFatal = (error: unknown): boolean => {
  const err = error as { status?: number; code?: string } | null;
  return err?.status === 401 || (err?.status === 403 && err?.code === 'insufficient_scope');
};

/**
 * Fetch fresh read-only proposal and action history for one click of Export.
 * Returns null when aborted, superseded (isCurrent() false), or auth expired.
 * Non-fatal 403 (without insufficient_scope) marks only that source unavailable.
 */
export async function fetchVerificationExportHistory(params: {
  client: {
    get: (path: string, signal?: AbortSignal) => Promise<any>;
    actions: (id: string, revision: number, cursor: string | null, signal?: AbortSignal) => Promise<any>;
  };
  incidentId: string;
  revision: number;
  validProposal: (row: Row) => boolean;
  signal: AbortSignal;
  isCurrent: () => boolean;
  onAuthExpired?: () => void;
  maxActionPages?: number;
}): Promise<ExportHistoryResult | null> {
  const { client, incidentId, revision, validProposal, signal, isCurrent, onAuthExpired } = params;
  const maxActionPages = params.maxActionPages ?? MAX_EXPORT_ACTION_PAGES;
  let authExpired = false;
  const handleAuth = (error: unknown): boolean => {
    if (!isAuthFatal(error)) return false;
    if (!authExpired && isCurrent()) {
      authExpired = true;
      onAuthExpired?.();
    }
    return true;
  };

  const readProposals = async (): Promise<{ rows: Row[] | null; status: VerificationCompletenessState }> => {
    try {
      const body: Row = await client.get(
        `/v1/runbook-proposals?incident_id=${encodeURIComponent(incidentId)}&limit=100`,
        signal,
      );
      if (signal.aborted || !isCurrent()) return { rows: null, status: 'unavailable' };
      if (
        !Array.isArray(body?.items)
        || typeof body.has_more !== 'boolean'
        || body.items.some((row: Row) => !validProposal(row) || row.proposal.incident_id !== incidentId)
      ) {
        return { rows: null, status: 'unavailable' };
      }
      const scoped = body.items.filter((row: Row) => inRevisionRange(rev(row.proposal.incident_revision), revision));
      return { rows: scoped, status: body.has_more ? 'partial' : 'complete' };
    } catch (error: any) {
      if (signal.aborted || error?.name === 'AbortError' || !isCurrent()) {
        return { rows: null, status: 'unavailable' };
      }
      handleAuth(error);
      return { rows: null, status: 'unavailable' };
    }
  };

  const readActions = async (): Promise<{ rows: Row[] | null; status: VerificationCompletenessState }> => {
    const byId = new Map<string, Row>();
    const seenCursors = new Set<string>();
    let cursor: string | null = null;
    let pages = 0;
    try {
      do {
        if (cursor) {
          if (seenCursors.has(cursor)) break;
          seenCursors.add(cursor);
        }
        const body: Row = await client.actions(incidentId, revision, cursor, signal);
        if (signal.aborted || !isCurrent()) return { rows: null, status: 'unavailable' };
        if (!Array.isArray(body?.items) || !(body.next_cursor === null || typeof body.next_cursor === 'string')) {
          return { rows: byId.size ? [...byId.values()] : null, status: byId.size ? 'partial' : 'unavailable' };
        }
        for (const item of body.items) {
          if (item?.incident_id !== incidentId) continue;
          const aRev = rev(item.incident_revision);
          if (!inRevisionRange(aRev, revision)) continue;
          const key = typeof item.action_id === 'string' && item.action_id
            ? item.action_id
            : proposalKey(item.proposal_id, aRev);
          const existing = byId.get(key);
          if (!existing || (num(item.action_revision) ?? -1) >= (num(existing.action_revision) ?? -1)) {
            byId.set(key, item);
          }
        }
        cursor = body.next_cursor;
        pages += 1;
      } while (cursor && pages < maxActionPages && !seenCursors.has(cursor));
      if (signal.aborted || !isCurrent()) return { rows: null, status: 'unavailable' };
      return { rows: [...byId.values()], status: cursor ? 'partial' : 'complete' };
    } catch (error: any) {
      if (signal.aborted || error?.name === 'AbortError' || !isCurrent()) {
        return { rows: null, status: 'unavailable' };
      }
      handleAuth(error);
      return {
        rows: byId.size ? [...byId.values()] : null,
        status: byId.size ? 'partial' : 'unavailable',
      };
    }
  };

  const [proposalsResult, actionsResult] = await Promise.all([readProposals(), readActions()]);
  if (signal.aborted || !isCurrent() || authExpired) return null;
  return {
    proposals: proposalsResult.rows,
    proposalsStatus: proposalsResult.status,
    actions: actionsResult.rows,
    actionsStatus: actionsResult.status,
  };
}

export function recordFromIncident(params: {
  sourceMode: 'live' | 'demo';
  locale: VerificationLocale;
  incident: Incident;
  remediation?: RemediationProposal;
  detail?: Row | null;
  proposals?: Row[] | null;
  actions?: Row[] | null;
  completeness?: Partial<VerificationCompleteness>;
  environment?: string | null;
  warningLeadSec?: number | null;
  warningService?: string | null;
  exportedAt?: string | null;
}): VerificationRecordWithMeta {
  const { sourceMode, locale, incident } = params;
  const incRev = rev(incident.revision);
  const exactDetail = params.detail?.incident_id === incident.id && rev(params.detail?.revision) === incRev
    ? params.detail
    : null;

  const completeness: VerificationCompleteness = {
    detail: params.completeness?.detail
      ?? (sourceMode === 'demo' ? 'complete' : exactDetail ? 'complete' : 'unavailable'),
    proposals: params.completeness?.proposals
      ?? (sourceMode === 'demo' ? 'complete' : Array.isArray(params.proposals) ? 'complete' : 'unavailable'),
    actions: params.completeness?.actions
      ?? (sourceMode === 'demo' ? 'complete' : Array.isArray(params.actions) ? 'complete' : 'unavailable'),
  };

  // Deduplicate and retain same-incident proposals from earlier revisions up through exported revision.
  // Never include other incidents, future revisions, or free-form approval reasons.
  const matchedProposalRowsMap = new Map<string, Row>();
  if (sourceMode === 'live' && Array.isArray(params.proposals) && incRev !== null) {
    for (const row of params.proposals) {
      const p = row?.proposal;
      if (!p || p.incident_id !== incident.id || typeof p.proposal_id !== 'string' || !p.proposal_id) continue;
      const pRev = rev(p.incident_revision);
      if (!inRevisionRange(pRev, incRev)) continue;
      if (!matchedProposalRowsMap.has(p.proposal_id)) {
        matchedProposalRowsMap.set(p.proposal_id, row);
      }
    }
  }
  const matchedProposalRows = [...matchedProposalRowsMap.values()].sort((a, b) => {
    const revDiff = (rev(a.proposal.incident_revision) ?? 0) - (rev(b.proposal.incident_revision) ?? 0);
    if (revDiff !== 0) return revDiff;
    return String(a.proposal.created_at ?? '').localeCompare(String(b.proposal.created_at ?? ''))
      || String(a.proposal.proposal_id).localeCompare(String(b.proposal.proposal_id));
  });
  const proposalByIdRev = new Map<string, Row>();
  for (const row of matchedProposalRows) {
    proposalByIdRev.set(proposalKey(row.proposal.proposal_id, row.proposal.incident_revision), row);
  }

  const proposals: VerificationProposalItem[] = sourceMode === 'live'
    ? matchedProposalRows.map((r) => ({
        proposalId: String(r.proposal.proposal_id),
        incidentId: r.proposal.incident_id,
        incidentRevision: rev(r.proposal.incident_revision),
        runbookId: txt(r.proposal.runbook_id, 128),
        status: txt(r.status, 64),
        decision: txt(r.approval?.decision, 64),
        approvalMode: txt(r.approval?.approval_mode, 64),
        approvalHashMatches: typeof r.approval?.approval_hash_matches === 'boolean' ? r.approval.approval_hash_matches : null,
        approvedBy: txt(r.approval?.approved_by, 128),
        approvedAt: txt(r.approval?.approved_at, 128),
      }))
    : params.remediation && params.remediation.incidentId === incident.id
      ? [{
          proposalId: params.remediation.id,
          incidentId: params.remediation.incidentId,
          incidentRevision: incRev,
          runbookId: params.remediation.runbookId,
          status: params.remediation.status,
          decision: params.remediation.status === 'rejected'
            ? 'reject'
            : params.remediation.approvedBy || params.remediation.approvedAt ? 'approve' : null,
          approvedBy: params.remediation.approvedBy ?? null,
          approvedAt: params.remediation.approvedAt ?? null,
        }]
      : [];

  // Build actions across earlier revisions <= exported revision, deduplicated by action_id (latest action_revision).
  let actions: VerificationActionItem[] = [];
  if (sourceMode === 'live' && incRev !== null) {
    const memoryActions: VerificationActionItem[] = [];
    for (const r of matchedProposalRows) {
      if (!r.memory_action) continue;
      const pRev = rev(r.proposal.incident_revision);
      const phase = txt(r.memory_action.phase, 64);
      const reason = r.memory_action.reason;
      memoryActions.push({
        actionId: txt(r.memory_action.action_id, 128),
        proposalId: txt(r.memory_action.proposal_id ?? r.proposal.proposal_id, 128),
        incidentId: r.proposal.incident_id,
        incidentRevision: pRev,
        phase,
        outcome: toOutcome(phase),
        dispatches: num(r.memory_action.dispatches),
        recordedAt: txt(r.memory_action.updated_at ?? r.outcome?.recorded_at, 128),
        verificationSummary: phase === 'recovered' && reason === 'stable-ready-pod-and-30s-http-success'
          ? (locale === 'en'
            ? 'Recovery evidence includes Pod Ready and HTTP healthy for 30 seconds.'
            : 'Bằng chứng phục hồi gồm Pod Ready và HTTP ổn định 30 giây.')
          : null,
        facts: [...pickFacts(r.review_change, 'review_change'), ...pickFacts(r.memory_action, 'action')],
      });
    }

    const rollbackById = new Map<string, Row>();
    for (const a of params.actions ?? []) {
      if (!a || a.incident_id !== incident.id) continue;
      const aRev = rev(a.incident_revision);
      if (!inRevisionRange(aRev, incRev)) continue;
      const key = typeof a.action_id === 'string' && a.action_id
        ? a.action_id
        : proposalKey(a.proposal_id, aRev);
      const existing = rollbackById.get(key);
      if (!existing || (num(a.action_revision) ?? -1) >= (num(existing.action_revision) ?? -1)) {
        rollbackById.set(key, a);
      }
    }
    const rollbackActions: VerificationActionItem[] = [...rollbackById.values()]
      .sort((a, b) => (rev(a.incident_revision) ?? 0) - (rev(b.incident_revision) ?? 0)
        || String(a.updated_at ?? '').localeCompare(String(b.updated_at ?? ''))
        || String(a.action_id ?? '').localeCompare(String(b.action_id ?? '')))
      .map((a) => {
        const aRev = rev(a.incident_revision);
        const v = a.verification;
        const ok = a.phase === 'recovered' && v?.status === 'telemetry_verified';
        const linkedProposal = a.proposal_id ? proposalByIdRev.get(proposalKey(a.proposal_id, aRev)) : undefined;
        const checks: VerificationCheck[] = ok && num(v?.p95_latency_ms) !== null && num(v?.error_rate) !== null
          ? [
              { metric: 'Payment p95', before: '—', after: `${fmtNum(v.p95_latency_ms, 2, locale)} ms`, target: 'SLO', passed: true },
              { metric: 'Payment error', before: '—', after: `${fmtNum(v.error_rate * 100, 2, locale)}%`, target: 'SLO', passed: true },
            ]
          : [];
        return {
          actionId: txt(a.action_id, 128),
          proposalId: txt(a.proposal_id, 128),
          incidentId: a.incident_id,
          incidentRevision: aRev,
          phase: txt(a.phase, 64),
          outcome: toOutcome(a.phase),
          dispatches: num(a.dispatches),
          recordedAt: txt(a.updated_at, 128),
          milestones: Array.isArray(a.history) ? a.history.map((h: Row, i: number) => ({
            stage: String(h?.phase ?? 'unknown'),
            at: txt(h?.recorded_at ?? h?.at, 128),
            status: h?.phase === 'blocked' || h?.phase === 'escalated' ? 'failed'
              : (h?.phase === 'dispatching' || h?.phase === 'verifying') && i === a.history.length - 1 && h?.phase === a.phase ? 'running' : 'done',
          })) : [],
          verificationSummary: ok
            ? (locale === 'en' ? 'Verified across 3 post-rollback buckets.' : 'Đã xác minh 3 bucket sau rollback.')
            : null,
          verificationChecks: checks,
          facts: [...pickFacts(linkedProposal?.review_images, 'review_images'), ...pickFacts(a, 'action')],
        };
      });

    actions = [...memoryActions, ...rollbackActions];
  } else if (sourceMode === 'demo' && params.remediation && params.remediation.incidentId === incident.id) {
    actions = [{
      proposalId: params.remediation.id,
      incidentId: params.remediation.incidentId,
      incidentRevision: incRev,
      phase: params.remediation.status,
      outcome: toOutcome(params.remediation.status),
      milestones: params.remediation.steps.map((s) => ({ stage: `${s.order}. ${s.title}`, status: s.status })),
      verificationChecks: params.remediation.verificationChecks,
    }];
  }

  // Ground RCA evidence links and abstain reason codes in the verified revision detail.
  const ranking = exactDetail && Array.isArray(exactDetail.payload?.root_cause_ranking)
    ? exactDetail.payload.root_cause_ranking
    : null;
  let rcaEvidenceIds: Set<string> | null = null;
  if (ranking !== null) {
    rcaEvidenceIds = new Set<string>();
    for (const candidate of ranking) {
      if (!Array.isArray(candidate?.evidence_refs)) continue;
      for (const ref of candidate.evidence_refs) {
        if (typeof ref === 'string' && ref) rcaEvidenceIds.add(ref);
      }
    }
  } else if (sourceMode === 'demo' && Array.isArray(incident.hypotheses)) {
    rcaEvidenceIds = new Set<string>();
    for (const hypothesis of incident.hypotheses) {
      if (!Array.isArray(hypothesis?.supportingEvidenceIds)) continue;
      for (const ref of hypothesis.supportingEvidenceIds) {
        if (typeof ref === 'string' && ref) rcaEvidenceIds.add(ref);
      }
    }
  }

  const assessment = exactDetail?.rca_assessment;
  const reasonCodes = exactDetail ? sanitizeReasonCodes(assessment?.reasons) : [];
  const rawTopService = ranking?.[0]?.service;
  const rcaAbstained = typeof assessment?.abstained === 'boolean'
    ? assessment.abstained
    : incident.rcaAbstained;
  const rcaQualification = rcaAbstained === false
    ? 'qualified'
    : rcaAbstained === true
      ? 'abstained'
      : 'unknown';
  const rcaScore = ranking?.[0]?.score !== undefined
    ? unit(ranking[0].score)
    : num(incident.rcaConfidence) !== null
      ? unit(incident.rcaConfidence / 100)
      : null;
  const rawCoverage = rawTopService && assessment?.coverage && rawTopService in assessment.coverage
    ? assessment.coverage[rawTopService]
    : undefined;
  const rcaCoverage = rawCoverage !== undefined
    ? unit(rawCoverage)
    : num(incident.rcaCoverage) !== null
      ? unit(incident.rcaCoverage / 100)
      : null;

  const services = canonicalServices(exactDetail?.payload?.affected_services, incident.services);
  const primaryService = txt(rawTopService, 120)
    ?? (incident.primaryService && incident.primaryService !== 'Unknown' ? incident.primaryService : null)
    ?? services[0]
    ?? null;

  const evidence: VerificationEvidenceItemWithRca[] = (incident.evidence || []).map((e) => ({
    id: e.id,
    category: e.category,
    service: e.service,
    fact: e.detail || e.annotationVi,
    observedAt: e.observedAt,
    sourceRef: e.sourceRef,
    ...(rcaEvidenceIds !== null ? { supportsRca: Boolean(e.id && rcaEvidenceIds.has(e.id)) } : {}),
  }));

  return {
    sourceMode,
    locale,
    exportedAt: params.exportedAt ?? new Date().toISOString(),
    completeness,
    incident: {
      id: incident.id,
      revision: incRev,
      title: incident.title,
      severity: incident.severity,
      status: incident.status,
      environment: params.environment ?? incident.environment,
      services,
      primaryService,
      detectedAt: incident.detectedAt,
    },
    rca: {
      qualification: rcaQualification,
      service: rcaQualification === 'qualified' ? (txt(rawTopService, 120) ?? incident.suspectedRootCause) : null,
      score: rcaScore,
      coverage: rcaCoverage,
      ...(reasonCodes.length ? { reasonCodes } : {}),
      resourceVerifiedOom: incident.resourceEvidence?.verifiedOOM ?? null,
      resourceFacts: incident.resourceEvidence?.facts ?? [],
    },
    evidence,
    proposals,
    actions,
    timings: {
      mttdMin: num(incident.timingsMin.mttd),
      mttiMin: num(incident.timingsMin.mtti),
      mttrMin: num(incident.timingsMin.mttr),
      warningLeadSec: exactDetail ? params.warningLeadSec ?? null : null,
      warningService: exactDetail ? params.warningService ?? null : null,
    },
  };
}
