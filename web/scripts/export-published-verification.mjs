#!/usr/bin/env node
/**
 * Export offline HTML verification records for the 4 published AWS demo cases
 * using the shared pure renderer from web/src/live/verificationExport.ts.
 *
 * Requires Node 24+ (imports TypeScript directly, zero extra dependencies).
 * Usage:
 *   node web/scripts/export-published-verification.mjs --out <dir> [--case all|oom-normal|reject|abrupt-retry|gradual-reconstructed] [--locale vi|en] [--bundle docs/reports/aws-demo-20261129]
 */
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { renderVerificationHtml, sanitizeFilename } from '../src/live/verificationExport.ts';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(SCRIPT_DIR, '../..');
const DEFAULT_BUNDLE_DIR = path.join(REPO_ROOT, 'docs/reports/aws-demo-20261129');
const MANIFEST_NAME = 'evidence-manifest.json';

export const PUBLISHED_CASES = ['oom-normal', 'reject', 'abrupt-retry', 'gradual-reconstructed'];

const isFiniteNumber = (v) => typeof v === 'number' && Number.isFinite(v);
const isInt = (v) => typeof v === 'number' && Number.isSafeInteger(v);
const str = (v) => (typeof v === 'string' && v.trim() ? v.trim() : null);
const boolStr = (v) => (typeof v === 'boolean' ? String(v) : null);
const numStr = (v) => (isFiniteNumber(v) ? String(v) : null);

function addFact(out, key, value) {
  if (value !== null && value !== undefined && value !== '') {
    out.push([key, String(value)]);
  }
}

export function sha256Hex(buffer) {
  return crypto.createHash('sha256').update(buffer).digest('hex');
}

function resolveInside(baseDir, relPath) {
  const resolvedBase = path.resolve(baseDir);
  const resolvedTarget = path.resolve(resolvedBase, relPath);
  if (resolvedTarget !== resolvedBase && !resolvedTarget.startsWith(resolvedBase + path.sep)) {
    throw new Error(`Path escapes bundle directory: ${relPath}`);
  }
  return resolvedTarget;
}

export function loadVerifiedManifest(bundleDir = DEFAULT_BUNDLE_DIR) {
  const manifestPath = resolveInside(bundleDir, MANIFEST_NAME);
  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  if (!Array.isArray(manifest.files)) {
    throw new Error('evidence-manifest.json missing files array');
  }
  const byPath = new Map();
  for (const entry of manifest.files) {
    if (!entry?.published_path || !isInt(entry.source_bytes) || !str(entry.source_sha256)) {
      throw new Error(`Invalid manifest entry: ${String(entry?.published_path ?? 'unknown')}`);
    }
    byPath.set(entry.published_path, {
      publishedPath: entry.published_path,
      sourceBytes: entry.source_bytes,
      sourceSha256: entry.source_sha256,
    });
  }
  return { manifest, byPath };
}

function readVerifiedJson(bundleDir, relPath, manifestIndex) {
  const entry = manifestIndex.get(relPath);
  if (!entry) {
    throw new Error(`Receipt not listed in ${MANIFEST_NAME}: ${relPath}`);
  }
  const fullPath = resolveInside(bundleDir, relPath);
  const raw = fs.readFileSync(fullPath);
  const actualBytes = raw.length;
  const actualSha = sha256Hex(raw);
  if (actualBytes !== entry.sourceBytes) {
    throw new Error(`Byte count mismatch for ${relPath}: expected ${entry.sourceBytes}, got ${actualBytes}`);
  }
  if (actualSha !== entry.sourceSha256) {
    throw new Error(`SHA-256 mismatch for ${relPath}: expected ${entry.sourceSha256}, got ${actualSha}`);
  }
  return { data: JSON.parse(raw.toString('utf8')), bytes: actualBytes, sha256: actualSha, relPath };
}

const sourceRef = (relPath, sha256, bytes) =>
  `docs/reports/aws-demo-20261129/${relPath} (sha256:${sha256.slice(0, 12)}, ${bytes} B)`;

function buildOomNormalRecord(bundleDir, manifestIndex, locale) {
  const isEn = locale === 'en';
  const r = readVerifiedJson(bundleDir, 'receipts/oom-normal/final-receipt.json', manifestIndex);
  const d = r.data;
  const phase = str(d.outcome?.phase) ?? str(d.state?.phase);
  const dispatches = isFiniteNumber(d.outcome?.dispatches)
    ? d.outcome.dispatches
    : isFiniteNumber(d.state?.dispatches) ? d.state.dispatches : null;
  const reason = str(d.outcome?.reason) ?? str(d.state?.reason);

  const facts = [];
  addFact(facts, 'used_before.memory', str(d.used_before?.memory));
  addFact(facts, 'kubernetes.memory_limit', str(d.kubernetes?.memory_limit));
  addFact(facts, 'used_before.oom', boolStr(d.used_before?.oom));
  addFact(facts, 'used_before.fresh_oom', boolStr(d.used_before?.fresh_oom));
  addFact(facts, 'used_before.ready', boolStr(d.used_before?.ready));
  addFact(facts, 'used_before.generation', numStr(d.used_before?.generation));
  addFact(facts, 'used_before.oom_finished_at', str(d.used_before?.oom_finished_at));
  addFact(facts, 'used_before.pod_uid', str(d.used_before?.pod_uid));
  addFact(facts, 'used_before.observed_at', str(d.used_before?.observed_at));
  addFact(facts, 'kubernetes.deployment_uid', str(d.kubernetes?.deployment_uid));
  addFact(facts, 'kubernetes.generation', numStr(d.kubernetes?.generation));
  addFact(facts, 'kubernetes.ready_replicas', numStr(d.kubernetes?.ready_replicas));
  addFact(facts, 'kubernetes.restart_count', numStr(d.kubernetes?.restart_count));
  addFact(facts, 'kubernetes.image_unchanged', boolStr(d.kubernetes?.image_unchanged));
  addFact(facts, 'kubernetes.verified_pod_uid', str(d.kubernetes?.verified_pod_uid));
  addFact(facts, 'state.healthy_since', str(d.state?.healthy_since));
  addFact(facts, 'state.successful_probes', numStr(d.state?.successful_probes));
  addFact(facts, 'state.updated_at', str(d.state?.updated_at));
  addFact(facts, 'state.finalized', boolStr(d.state?.finalized));
  addFact(facts, 'stable_probe_seconds', numStr(d.stable_probe_seconds));

  const verificationSummary = reason === 'stable-ready-pod-and-30s-http-success'
    ? (isEn
      ? `HTTP Ready verified (${reason}); memory ${str(d.used_before?.memory) ?? 'n/a'} -> ${str(d.kubernetes?.memory_limit) ?? 'n/a'}, ${numStr(d.state?.successful_probes) ?? 'n/a'} successful probes across ${numStr(d.stable_probe_seconds) ?? 'n/a'} s.`
      : `Đã xác minh HTTP Ready (${reason}); bộ nhớ ${str(d.used_before?.memory) ?? 'n/a'} -> ${str(d.kubernetes?.memory_limit) ?? 'n/a'}, ${numStr(d.state?.successful_probes) ?? 'n/a'} probe thành công trong ${numStr(d.stable_probe_seconds) ?? 'n/a'} giây.`)
    : reason;

  return {
    sourceMode: 'published-receipt',
    locale,
    exportedAt: null,
    sourceNote: isEn
      ? `Case: OOM normal (${str(d.verdict) ?? 'unknown'}). Source receipt bytes and SHA-256 verified against ${MANIFEST_NAME}. Incident revision, actor identity, MTTR, and SLO metrics are not recorded in this receipt.`
      : `Ca kiểm chứng: OOM normal (${str(d.verdict) ?? 'unknown'}). Đã đối chiếu bytes và SHA-256 với ${MANIFEST_NAME}. Revision sự cố, danh tính người duyệt, MTTR và chỉ số SLO không được ghi trong biên nhận này.`,
    incident: {
      id: str(d.incident_id) ?? '',
      revision: null,
      title: `OOM normal · ${str(d.verdict) ?? 'published receipt'}`,
      status: phase,
      services: [],
    },
    rca: {
      qualification: 'not_provided',
    },
    evidence: [
      {
        id: 'OOM-PRE',
        category: 'kubernetes',
        service: 'not_recorded',
        fact: isEn
          ? `Pre-action OOM state: memory=${str(d.used_before?.memory) ?? 'missing'}, oom=${boolStr(d.used_before?.oom) ?? 'missing'}, fresh_oom=${boolStr(d.used_before?.fresh_oom) ?? 'missing'}, ready=${boolStr(d.used_before?.ready) ?? 'missing'}.`
          : `Trạng thái OOM trước xử lý: memory=${str(d.used_before?.memory) ?? 'thiếu'}, oom=${boolStr(d.used_before?.oom) ?? 'thiếu'}, fresh_oom=${boolStr(d.used_before?.fresh_oom) ?? 'thiếu'}, ready=${boolStr(d.used_before?.ready) ?? 'thiếu'}.`,
        observedAt: str(d.used_before?.observed_at),
        sourceRef: sourceRef(r.relPath, r.sha256, r.bytes),
      },
      {
        id: 'OOM-POST',
        category: 'verification',
        service: 'not_recorded',
        fact: isEn
          ? `Post-action state: memory_limit=${str(d.kubernetes?.memory_limit) ?? 'missing'}, ready_replicas=${numStr(d.kubernetes?.ready_replicas) ?? 'missing'}, restart_count=${numStr(d.kubernetes?.restart_count) ?? 'missing'}, image_unchanged=${boolStr(d.kubernetes?.image_unchanged) ?? 'missing'}, reason=${reason ?? 'missing'}.`
          : `Trạng thái sau xử lý: memory_limit=${str(d.kubernetes?.memory_limit) ?? 'thiếu'}, ready_replicas=${numStr(d.kubernetes?.ready_replicas) ?? 'thiếu'}, restart_count=${numStr(d.kubernetes?.restart_count) ?? 'thiếu'}, image_unchanged=${boolStr(d.kubernetes?.image_unchanged) ?? 'thiếu'}, reason=${reason ?? 'thiếu'}.`,
        observedAt: str(d.state?.updated_at),
        sourceRef: sourceRef(r.relPath, r.sha256, r.bytes),
      },
    ],
    proposals: [{
      proposalId: str(d.proposal_id) ?? '',
      incidentId: str(d.incident_id) ?? '',
      incidentRevision: null,
      status: phase,
      decision: null,
      approvalMode: str(d.approval_mode),
      approvalHashMatches: typeof d.approval_hash_matches === 'boolean' ? d.approval_hash_matches : null,
      approvedBy: null,
      approvedAt: str(d.approved_at),
    }],
    actions: [{
      proposalId: str(d.proposal_id) ?? '',
      incidentId: str(d.incident_id) ?? '',
      incidentRevision: null,
      phase,
      outcome: phase === 'recovered' ? 'success' : null,
      dispatches,
      recordedAt: str(d.outcome?.recorded_at) ?? str(d.state?.updated_at),
      milestones: [
        ...(str(d.used_before?.oom_finished_at) ? [{ stage: 'oom_finished_at', at: str(d.used_before.oom_finished_at), status: 'recorded' }] : []),
        ...(str(d.approved_at) ? [{ stage: 'approved_at', at: str(d.approved_at), status: 'done' }] : []),
        ...(str(d.state?.healthy_since) ? [{ stage: 'healthy_since', at: str(d.state.healthy_since), status: 'recorded' }] : []),
        ...(str(d.state?.updated_at) ? [{ stage: 'state.updated_at', at: str(d.state.updated_at), status: 'recorded' }] : []),
      ],
      verificationSummary,
      facts,
    }],
    timings: { mttdMin: null, mttiMin: null, mttrMin: null },
  };
}

function buildRejectRecord(bundleDir, manifestIndex, locale) {
  const isEn = locale === 'en';
  const r = readVerifiedJson(bundleDir, 'receipts/reject/final-receipt.json', manifestIndex);
  const d = r.data;
  const decision = str(d.decision);
  const mutationCount = isFiniteNumber(d.mutation_count) ? d.mutation_count : null;
  const dispatchDelta = isFiniteNumber(d.dispatch_delta) ? d.dispatch_delta : null;

  const facts = [];
  addFact(facts, 'verdict', str(d.verdict));
  addFact(facts, 'decision', decision);
  if (mutationCount !== null) addFact(facts, 'mutation_count', mutationCount);
  if (dispatchDelta !== null) addFact(facts, 'dispatch_delta', dispatchDelta);
  addFact(facts, 'observation_after_outcome_seconds', numStr(d.observation_after_outcome_seconds));
  addFact(facts, 'reject_at', str(d.reject_at));
  addFact(facts, 'completed_at', str(d.completed_at));
  addFact(facts, 'original_receipt_sha256', str(d.original_receipt_sha256));
  addFact(facts, 'source_runner_binding.source', str(d.source_runner_binding?.source));
  addFact(facts, 'source_runner_binding.fault_started', boolStr(d.source_runner_binding?.fault_started));
  addFact(facts, 'source_runner_binding.automatic_approval', boolStr(d.source_runner_binding?.automatic_approval));

  const countLabel = (val) => (val !== null ? String(val) : (isEn ? 'missing' : 'thiếu'));

  return {
    sourceMode: 'published-receipt',
    locale,
    exportedAt: null,
    sourceNote: isEn
      ? `Case: Reject (${str(d.verdict) ?? 'unknown'}). Source receipt bytes and SHA-256 verified against ${MANIFEST_NAME}. Recorded counts distinguish 0 from missing values. Incident revision, actor identity, MTTR, and SLO metrics are not recorded.`
      : `Ca kiểm chứng: Reject (${str(d.verdict) ?? 'unknown'}). Đã đối chiếu bytes và SHA-256 với ${MANIFEST_NAME}. Số đếm phân biệt rõ giá trị 0 với trường thiếu. Revision sự cố, danh tính người quyết định, MTTR và chỉ số SLO không được ghi trong biên nhận này.`,
    incident: {
      id: str(d.incident_id) ?? '',
      revision: null,
      title: `Reject · ${str(d.verdict) ?? 'published receipt'}`,
      status: decision === 'reject' ? 'rejected' : null,
      services: [],
    },
    rca: {
      qualification: 'not_provided',
    },
    evidence: [
      {
        id: 'REJ-WINDOW',
        category: 'governance',
        service: 'not_recorded',
        fact: isEn
          ? `Decision=${decision ?? 'missing'}; mutation_count=${countLabel(mutationCount)}; dispatch_delta=${countLabel(dispatchDelta)}; observation_after_outcome_seconds=${numStr(d.observation_after_outcome_seconds) ?? 'missing'}.`
          : `Quyết định=${decision ?? 'thiếu'}; mutation_count=${countLabel(mutationCount)}; dispatch_delta=${countLabel(dispatchDelta)}; observation_after_outcome_seconds=${numStr(d.observation_after_outcome_seconds) ?? 'thiếu'}.`,
        observedAt: str(d.completed_at),
        sourceRef: sourceRef(r.relPath, r.sha256, r.bytes),
      },
    ],
    proposals: [{
      proposalId: str(d.proposal_id) ?? '',
      incidentId: str(d.incident_id) ?? '',
      incidentRevision: null,
      status: decision === 'reject' ? 'rejected' : null,
      decision,
      approvedBy: null,
      approvedAt: str(d.reject_at),
    }],
    actions: [{
      proposalId: str(d.proposal_id) ?? '',
      incidentId: str(d.incident_id) ?? '',
      incidentRevision: null,
      phase: 'no_remediation_dispatched',
      outcome: null,
      dispatches: dispatchDelta,
      recordedAt: str(d.completed_at),
      milestones: [
        ...(str(d.reject_at) ? [{ stage: 'reject_at', at: str(d.reject_at), status: 'recorded' }] : []),
        ...(str(d.completed_at) ? [{ stage: 'completed_at', at: str(d.completed_at), status: 'recorded' }] : []),
      ],
      verificationSummary: isEn
        ? `Observation window completed with mutation_count=${countLabel(mutationCount)} and dispatch_delta=${countLabel(dispatchDelta)}.`
        : `Hoàn tất cửa sổ quan sát với mutation_count=${countLabel(mutationCount)} và dispatch_delta=${countLabel(dispatchDelta)}.`,
      facts,
    }],
    timings: { mttdMin: null, mttiMin: null, mttrMin: null },
  };
}

function buildAbruptRetryRecord(bundleDir, manifestIndex, locale) {
  const isEn = locale === 'en';
  const audit = readVerifiedJson(bundleDir, 'receipts/abrupt-retry/1.json', manifestIndex);
  const acc = readVerifiedJson(bundleDir, 'receipts/abrupt-retry/acceptance.json', manifestIndex);
  const round = readVerifiedJson(bundleDir, 'receipts/abrupt-retry/round-1.json', manifestIndex);

  const d = audit.data;
  const a = acc.data;
  const rd = round.data;
  const proposal = d.decision ?? rd.proposal ?? {};
  const incidentId = str(proposal.incident_id) ?? '';
  const incidentRevision = isInt(proposal.incident_revision) ? proposal.incident_revision : null;
  const proposalId = str(proposal.proposal_id) ?? str(a.proposal_id) ?? '';
  const phase = str(d.phase) ?? str(rd.action?.phase);
  const dispatches = isFiniteNumber(a.dispatch_delta)
    ? a.dispatch_delta
    : isFiniteNumber(rd.dispatch_count) ? rd.dispatch_count : null;
  const telemetryStatus = str(d.telemetry?.status) ?? str(a.telemetry_status);
  const requiredBuckets = isFiniteNumber(d.telemetry?.required_buckets)
    ? d.telemetry.required_buckets
    : isFiniteNumber(a.required_buckets) ? a.required_buckets : null;
  const supportBuckets = Array.isArray(d.telemetry?.support) ? d.telemetry.support : [];
  const supportBucketEnds = supportBuckets.map((b) => str(b?.bucket_end)).filter(Boolean);
  const rootService = str(rd.rca_top1) ?? str(proposal.symptoms?.root_service);
  const affected = Array.isArray(proposal.symptoms?.affected_services)
    ? proposal.symptoms.affected_services.map(str).filter(Boolean)
    : [];

  const facts = [];
  addFact(facts, 'scenario', str(a.scenario) ?? str(rd.scenario));
  addFact(facts, 'acceptance.result', str(a.result));
  addFact(facts, 'target.deployment', str(d.target?.deployment));
  addFact(facts, 'target.deployment_uid', str(d.target?.deployment_uid));
  addFact(facts, 'target.namespace', str(d.target?.namespace));
  addFact(facts, 'decision.current_image', str(d.decision?.current_image));
  addFact(facts, 'decision.rollback_image', str(d.decision?.rollback_image));
  addFact(facts, 'dispatches_before', numStr(d.dispatches_before));
  addFact(facts, 'dispatches_after', numStr(d.dispatches_after));
  if (isFiniteNumber(a.dispatch_delta)) addFact(facts, 'dispatch_delta', a.dispatch_delta);
  addFact(facts, 'telemetry.status', telemetryStatus);
  addFact(facts, 'telemetry.reason', str(d.telemetry?.reason));
  addFact(facts, 'telemetry.service', str(d.telemetry?.service));
  addFact(facts, 'telemetry.required_buckets', numStr(requiredBuckets));
  addFact(facts, 'telemetry.support_bucket_count', supportBuckets.length);
  addFact(facts, 'telemetry.recovery_accepted', boolStr(d.telemetry?.recovery_accepted));
  addFact(facts, 'telemetry.deployment_identity_verified', boolStr(d.telemetry?.deployment_identity_verified));
  addFact(facts, 'notifications.early_warning', numStr(a.notifications?.early_warning ?? rd.notifications?.early_warning));
  addFact(facts, 'notifications.proposal_pending', numStr(a.notifications?.proposal_pending ?? rd.notifications?.proposal_pending));
  addFact(facts, 'notifications.outcome', numStr(a.notifications?.outcome ?? rd.notifications?.outcome));
  addFact(facts, 'deploy_to_breach_seconds', numStr(rd.deploy_to_breach_seconds));

  const limitsText = Array.isArray(a.limits) ? a.limits.map(str).filter(Boolean).join('; ') : '';
  const verificationSummary = isEn
    ? `Post-rollback telemetry status: ${telemetryStatus ?? 'missing'}; required_buckets=${numStr(requiredBuckets) ?? 'missing'}; recorded support buckets=${supportBuckets.length}${supportBucketEnds.length ? ` (${supportBucketEnds.join(', ')})` : ''}.`
    : `Telemetry sau rollback: ${telemetryStatus ?? 'thiếu'}; required_buckets=${numStr(requiredBuckets) ?? 'thiếu'}; số bucket hỗ trợ ghi nhận=${supportBuckets.length}${supportBucketEnds.length ? ` (${supportBucketEnds.join(', ')})` : ''}.`;

  return {
    sourceMode: 'published-receipt',
    locale,
    exportedAt: null,
    sourceNote: isEn
      ? `Case: Abrupt retry (${str(a.scenario) ?? 'abrupt-regression'}, ${str(a.result) ?? 'unknown'}). Bytes and SHA-256 verified against ${MANIFEST_NAME}. ${limitsText ? `Limits: ${limitsText}. ` : ''}MTTR, SLO targets, and actor identity are not recorded.`
      : `Ca kiểm chứng: Abrupt retry (${str(a.scenario) ?? 'abrupt-regression'}, ${str(a.result) ?? 'unknown'}). Đã đối chiếu bytes và SHA-256 với ${MANIFEST_NAME}. ${limitsText ? `Giới hạn: ${limitsText}. ` : ''}MTTR, ngưỡng SLO và danh tính người duyệt không được ghi trong biên nhận.`,
    incident: {
      id: incidentId,
      revision: incidentRevision,
      title: `Abrupt retry · ${str(a.result) ?? 'published receipt'}`,
      severity: str(proposal.symptoms?.severity),
      status: phase,
      environment: str(d.telemetry?.environment),
      services: affected,
      primaryService: rootService,
      detectedAt: str(rd.incident_created_at),
    },
    rca: {
      qualification: proposal.symptoms?.rca_abstained === false
        ? 'qualified'
        : proposal.symptoms?.rca_abstained === true ? 'abstained' : 'unknown',
      service: rootService,
      score: null,
      coverage: null,
    },
    evidence: [
      {
        id: 'ABRUPT-TELEM',
        category: 'telemetry',
        service: str(d.telemetry?.service) ?? 'not_recorded',
        fact: verificationSummary,
        observedAt: str(d.telemetry?.as_of),
        sourceRef: sourceRef(audit.relPath, audit.sha256, audit.bytes),
      },
      {
        id: 'ABRUPT-ACCEPT',
        category: 'acceptance',
        service: rootService ?? 'not_recorded',
        fact: isEn
          ? `Acceptance=${str(a.result) ?? 'missing'}, dispatch_delta=${numStr(a.dispatch_delta) ?? 'missing'}, required_buckets=${numStr(a.required_buckets) ?? 'missing'}. Earlier abrupt FAIL is retained in manifest.`
          : `Chấp nhận=${str(a.result) ?? 'thiếu'}, dispatch_delta=${numStr(a.dispatch_delta) ?? 'thiếu'}, required_buckets=${numStr(a.required_buckets) ?? 'thiếu'}. Lần chạy abrupt đầu tiên FAIL vẫn giữ trong manifest.`,
        observedAt: str(a.recovered_at),
        sourceRef: sourceRef(acc.relPath, acc.sha256, acc.bytes),
      },
      {
        id: 'ABRUPT-ROUND',
        category: 'round',
        service: rootService ?? 'not_recorded',
        fact: isEn
          ? `Round v2: deploy_to_breach_seconds=${numStr(rd.deploy_to_breach_seconds) ?? 'missing'}, early_warning=${numStr(rd.notifications?.early_warning) ?? 'missing'}, lead_seconds=${numStr(rd.lead_seconds) ?? 'not recorded'}.`
          : `Round v2: deploy_to_breach_seconds=${numStr(rd.deploy_to_breach_seconds) ?? 'thiếu'}, early_warning=${numStr(rd.notifications?.early_warning) ?? 'thiếu'}, lead_seconds=${numStr(rd.lead_seconds) ?? 'chưa ghi'}.`,
        observedAt: str(rd.recovered_at),
        sourceRef: sourceRef(round.relPath, round.sha256, round.bytes),
      },
    ],
    proposals: [{
      proposalId,
      incidentId,
      incidentRevision,
      runbookId: str(proposal.runbook_id),
      status: phase,
      decision: str(proposal.decision),
      approvedBy: null,
      approvedAt: str(rd.approved_at),
    }],
    actions: [{
      actionId: str(d.action_id),
      proposalId,
      incidentId,
      incidentRevision,
      phase,
      outcome: phase === 'recovered' ? 'success' : null,
      dispatches,
      recordedAt: str(d.completed_at) ?? str(a.recovered_at),
      milestones: [
        ...(str(rd.deploy_started_at) ? [{ stage: 'deploy_started_at', at: str(rd.deploy_started_at), status: 'recorded' }] : []),
        ...(str(rd.first_breach_at) ? [{ stage: 'first_breach_at', at: str(rd.first_breach_at), status: 'recorded' }] : []),
        ...(str(rd.incident_created_at) ? [{ stage: 'incident_created_at', at: str(rd.incident_created_at), status: 'recorded' }] : []),
        ...(str(rd.approved_at) ? [{ stage: 'approved_at', at: str(rd.approved_at), status: 'done' }] : []),
        ...(str(d.telemetry?.effective_at) ? [{ stage: 'telemetry.effective_at', at: str(d.telemetry.effective_at), status: 'recorded' }] : []),
        ...(str(a.recovered_at) ? [{ stage: 'recovered_at', at: str(a.recovered_at), status: 'recorded' }] : []),
      ],
      verificationSummary,
      facts,
    }],
    timings: { mttdMin: null, mttiMin: null, mttrMin: null, warningLeadSec: null },
  };
}

function buildGradualReconstructedRecord(bundleDir, manifestIndex, locale) {
  const isEn = locale === 'en';
  const recRound = readVerifiedJson(bundleDir, 'receipts/gradual/reconstructed-round-1.json', manifestIndex);
  const recFacts = readVerifiedJson(bundleDir, 'receipts/gradual/reconstructed-facts.json', manifestIndex);
  const prov = readVerifiedJson(bundleDir, 'receipts/gradual/reconstruction-provenance.json', manifestIndex);
  const origRound = readVerifiedJson(bundleDir, 'receipts/gradual/original-round-1.json', manifestIndex);

  const rd = recRound.data;
  const pv = prov.data;
  const og = origRound.data;
  const proposal = rd.proposal ?? {};
  const incidentId = str(proposal.incident_id) ?? '';
  const incidentRevision = isInt(proposal.incident_revision) ? proposal.incident_revision : null;
  const proposalId = str(proposal.proposal_id) ?? '';
  const phase = str(rd.action?.phase);
  const affected = Array.isArray(proposal.symptoms?.affected_services)
    ? proposal.symptoms.affected_services.map(str).filter(Boolean)
    : [];
  const rootService = str(rd.rca_top1) ?? str(proposal.symptoms?.root_service);

  const facts = [];
  addFact(facts, 'acceptance_scope', 'PASS_RECONSTRUCTED_REVALIDATION_ONLY');
  addFact(facts, 'fresh_native_producer', 'false');
  addFact(facts, 'original_receipt_verdict', str(pv.original_receipt_verdict));
  addFact(facts, 'original_producer_source', str(pv.original_producer_source));
  addFact(facts, 'original_round_sha256', str(pv.original_round_sha256));
  addFact(facts, 'original_audit_sha256', str(pv.original_audit_sha256));
  addFact(facts, 'action.telemetry_verified', boolStr(rd.action?.telemetry_verified));
  addFact(facts, 'dispatch_count', numStr(rd.dispatch_count));
  addFact(facts, 'deploy_to_breach_seconds', numStr(rd.deploy_to_breach_seconds));
  addFact(facts, 'lead_seconds', numStr(rd.lead_seconds));
  addFact(facts, 'warning.service', str(rd.warning?.service));
  addFact(facts, 'warning.episode_started_at', str(rd.warning?.episode_started_at));
  addFact(facts, 'notifications.early_warning', numStr(rd.notifications?.early_warning));
  addFact(facts, 'notifications.proposal_pending', numStr(rd.notifications?.proposal_pending));
  addFact(facts, 'notifications.outcome', numStr(rd.notifications?.outcome));

  return {
    sourceMode: 'published-receipt',
    locale,
    exportedAt: null,
    sourceNote: isEn
      ? `RECONSTRUCTION WARNING — NOT A FRESH NATIVE RUN: Reconstructed read-only from original immutable decision and accepted SLO opening ledger (${str(pv.original_producer_source) ?? 'unknown'}). Original round FAILED (${str(pv.original_receipt_verdict) ?? 'FAIL'}). Do not count as a fresh native invocation or L3 acceptance. Bytes and SHA-256 verified against ${MANIFEST_NAME}. MTTR, SLO targets, and actor identity are not recorded.`
      : `CẢNH BÁO TÁI DỰNG — KHÔNG PHẢI LẦN CHẠY MỚI (NOT FRESH NATIVE): Tái dựng chỉ đọc từ quyết định bất biến gốc và sổ SLO đã chấp nhận (${str(pv.original_producer_source) ?? 'unknown'}). Biên nhận gốc FAIL (${str(pv.original_receipt_verdict) ?? 'FAIL'}). Không tính là lần chạy native mới hoặc chấp nhận L3. Đã đối chiếu bytes và SHA-256 với ${MANIFEST_NAME}. MTTR, ngưỡng SLO và danh tính người duyệt không được ghi.`,
    incident: {
      id: incidentId,
      revision: incidentRevision,
      title: isEn
        ? '[RECONSTRUCTED — NOT FRESH NATIVE] Gradual regression · reconstructed round 1'
        : '[TÁI DỰNG — KHÔNG PHẢI LẦN CHẠY MỚI] Gradual regression · reconstructed round 1',
      severity: str(proposal.symptoms?.severity),
      status: phase,
      services: affected,
      primaryService: rootService,
      detectedAt: str(rd.incident_created_at),
    },
    rca: {
      qualification: proposal.symptoms?.rca_abstained === false
        ? 'qualified'
        : proposal.symptoms?.rca_abstained === true ? 'abstained' : 'unknown',
      service: rootService,
      score: null,
      coverage: null,
    },
    evidence: [
      {
        id: 'GRAD-RECON',
        category: 'reconstructed',
        service: str(rd.warning?.service) ?? 'not_recorded',
        fact: isEn
          ? `Reconstructed round: warning.episode_started_at=${str(rd.warning?.episode_started_at) ?? 'missing'}, lead_seconds=${numStr(rd.lead_seconds) ?? 'missing'}, deploy_to_breach_seconds=${numStr(rd.deploy_to_breach_seconds) ?? 'missing'}, early_warning=${numStr(rd.notifications?.early_warning) ?? 'missing'}.`
          : `Biên nhận tái dựng: warning.episode_started_at=${str(rd.warning?.episode_started_at) ?? 'thiếu'}, lead_seconds=${numStr(rd.lead_seconds) ?? 'thiếu'}, deploy_to_breach_seconds=${numStr(rd.deploy_to_breach_seconds) ?? 'thiếu'}, early_warning=${numStr(rd.notifications?.early_warning) ?? 'thiếu'}.`,
        observedAt: str(rd.first_breach_at),
        sourceRef: sourceRef(recRound.relPath, recRound.sha256, recRound.bytes),
      },
      {
        id: 'GRAD-FACTS',
        category: 'reconstructed',
        service: str(recFacts.data?.rca_top1) ?? 'not_recorded',
        fact: isEn
          ? `Reconstructed facts: rca_top1=${str(recFacts.data?.rca_top1) ?? 'missing'}, first_breach_at=${str(recFacts.data?.clocks?.first_breach_at) ?? 'missing'}, early_warning=${numStr(recFacts.data?.notifications?.early_warning) ?? 'missing'}.`
          : `Dữ kiện tái dựng: rca_top1=${str(recFacts.data?.rca_top1) ?? 'thiếu'}, first_breach_at=${str(recFacts.data?.clocks?.first_breach_at) ?? 'thiếu'}, early_warning=${numStr(recFacts.data?.notifications?.early_warning) ?? 'thiếu'}.`,
        observedAt: str(recFacts.data?.clocks?.recovered_at),
        sourceRef: sourceRef(recFacts.relPath, recFacts.sha256, recFacts.bytes),
      },
      {
        id: 'GRAD-PROV',
        category: 'provenance',
        service: 'not_recorded',
        fact: isEn
          ? `Provenance: original_receipt_verdict="${str(pv.original_receipt_verdict) ?? 'missing'}"; method="${str(pv.method) ?? 'missing'}".`
          : `Nguồn gốc tái dựng: original_receipt_verdict="${str(pv.original_receipt_verdict) ?? 'thiếu'}"; method="${str(pv.method) ?? 'thiếu'}".`,
        observedAt: null,
        sourceRef: sourceRef(prov.relPath, prov.sha256, prov.bytes),
      },
      {
        id: 'GRAD-ORIG',
        category: 'original-fail',
        service: str(og.warning?.service) ?? 'not_recorded',
        fact: isEn
          ? `Original round retained unchanged: lead_seconds=${numStr(og.lead_seconds) ?? 'null'}, first_breach_at=${str(og.first_breach_at) ?? 'null'}, early_warning=${numStr(og.notifications?.early_warning) ?? 'null'}.`
          : `Biên nhận gốc giữ nguyên không sửa: lead_seconds=${numStr(og.lead_seconds) ?? 'null'}, first_breach_at=${str(og.first_breach_at) ?? 'null'}, early_warning=${numStr(og.notifications?.early_warning) ?? 'null'}.`,
        observedAt: str(og.recovered_at),
        sourceRef: sourceRef(origRound.relPath, origRound.sha256, origRound.bytes),
      },
    ],
    proposals: [{
      proposalId,
      incidentId,
      incidentRevision,
      runbookId: str(proposal.runbook_id),
      status: phase,
      decision: str(proposal.decision),
      approvedBy: null,
      approvedAt: str(rd.approved_at),
    }],
    actions: [{
      proposalId,
      incidentId,
      incidentRevision,
      phase,
      outcome: phase === 'recovered' ? 'success' : null,
      dispatches: isFiniteNumber(rd.dispatch_count) ? rd.dispatch_count : null,
      recordedAt: str(rd.recovered_at),
      milestones: [
        ...(str(rd.deploy_started_at) ? [{ stage: 'deploy_started_at', at: str(rd.deploy_started_at), status: 'recorded' }] : []),
        ...(str(rd.warning?.episode_started_at) ? [{ stage: 'warning.episode_started_at', at: str(rd.warning.episode_started_at), status: 'recorded' }] : []),
        ...(str(rd.first_breach_at) ? [{ stage: 'first_breach_at', at: str(rd.first_breach_at), status: 'recorded' }] : []),
        ...(str(rd.incident_created_at) ? [{ stage: 'incident_created_at', at: str(rd.incident_created_at), status: 'recorded' }] : []),
        ...(str(rd.proposal_created_at) ? [{ stage: 'proposal_created_at', at: str(rd.proposal_created_at), status: 'recorded' }] : []),
        ...(str(rd.approved_at) ? [{ stage: 'approved_at', at: str(rd.approved_at), status: 'done' }] : []),
        ...(str(rd.recovered_at) ? [{ stage: 'recovered_at', at: str(rd.recovered_at), status: 'recorded' }] : []),
      ],
      verificationSummary: isEn
        ? 'Reconstructed revalidation PASS only (not a fresh native producer run). Original receipt failed checker.'
        : 'Chỉ tái xác minh PASS từ dữ liệu tái dựng (không phải lần chạy native mới). Biên nhận gốc không đạt checker.',
      facts,
    }],
    timings: {
      mttdMin: null,
      mttiMin: null,
      mttrMin: null,
      warningLeadSec: isFiniteNumber(rd.lead_seconds) ? rd.lead_seconds : null,
      warningService: str(rd.warning?.service),
    },
  };
}

export function buildPublishedRecord(caseName, options = {}) {
  const bundleDir = options.bundleDir ?? DEFAULT_BUNDLE_DIR;
  const locale = options.locale === 'en' ? 'en' : 'vi';
  const manifestIndex = options.manifestIndex ?? loadVerifiedManifest(bundleDir).byPath;
  switch (caseName) {
    case 'oom-normal':
      return buildOomNormalRecord(bundleDir, manifestIndex, locale);
    case 'reject':
      return buildRejectRecord(bundleDir, manifestIndex, locale);
    case 'abrupt-retry':
      return buildAbruptRetryRecord(bundleDir, manifestIndex, locale);
    case 'gradual-reconstructed':
      return buildGradualReconstructedRecord(bundleDir, manifestIndex, locale);
    default:
      throw new Error(`Unknown published case: ${caseName}`);
  }
}

export function exportPublishedVerification({
  bundleDir = DEFAULT_BUNDLE_DIR,
  outDir,
  caseName = 'all',
  locale = 'vi',
}) {
  if (!outDir) {
    throw new Error('--out <dir> is required');
  }
  const cases = caseName === 'all' ? PUBLISHED_CASES : [caseName];
  const { byPath: manifestIndex } = loadVerifiedManifest(bundleDir);
  fs.mkdirSync(outDir, { recursive: true });
  const results = [];
  for (const name of cases) {
    const record = buildPublishedRecord(name, { bundleDir, locale, manifestIndex });
    const html = renderVerificationHtml(record);
    const filename = `${name}-${sanitizeFilename(record.incident.id, record.incident.revision, record.sourceMode)}`;
    const outPath = path.join(outDir, filename);
    fs.writeFileSync(outPath, html, 'utf8');
    const buf = Buffer.from(html, 'utf8');
    results.push({
      case: name,
      filename,
      outPath,
      bytes: buf.length,
      sha256: sha256Hex(buf),
      incidentId: record.incident.id,
      incidentRevision: record.incident.revision,
    });
  }
  return results;
}

function parseArgs(argv) {
  const args = { bundleDir: DEFAULT_BUNDLE_DIR, outDir: null, caseName: 'all', locale: 'vi' };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--out') args.outDir = argv[++i];
    else if (arg === '--case') args.caseName = argv[++i];
    else if (arg === '--locale') args.locale = argv[++i];
    else if (arg === '--bundle') args.bundleDir = path.resolve(argv[++i]);
    else throw new Error(`Unknown argument: ${arg}`);
  }
  return args;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  const args = parseArgs(process.argv.slice(2));
  const results = exportPublishedVerification(args);
  console.log(JSON.stringify({ ok: true, count: results.length, files: results }, null, 2));
}
