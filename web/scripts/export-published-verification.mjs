#!/usr/bin/env node
/**
 * Export offline HTML verification records for the 4 published AWS demo cases
 * using renderVerificationHtml from web/src/live/verificationExport.ts.
 *
 * Requires Node 24+ (zero extra dependencies).
 * Usage:
 *   node web/scripts/export-published-verification.mjs --out <dir> [--case all|oom-normal|reject|abrupt-retry|gradual-reconstructed] [--locale vi|en]
 */
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { renderVerificationHtml, sanitizeFilename } from '../src/live/verificationExport.ts';

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const BUNDLE_DIR = path.join(REPO_ROOT, 'docs/reports/aws-demo-20261129');
const MANIFEST_NAME = 'evidence-manifest.json';

export const PUBLISHED_CASES = ['oom-normal', 'reject', 'abrupt-retry', 'gradual-reconstructed'];

const str = (v) => (typeof v === 'string' && v.trim() ? v.trim() : null);
const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const int = (v) => (typeof v === 'number' && Number.isSafeInteger(v) ? v : null);
const facts = (pairs) => pairs.filter(([, v]) => v !== null && v !== undefined && v !== '').map(([k, v]) => [k, String(v)]);
const ref = (r) => `docs/reports/aws-demo-20261129/${r.relPath} (sha256:${r.sha256.slice(0, 12)}, ${r.bytes} B)`;

export const sha256Hex = (buf) => crypto.createHash('sha256').update(buf).digest('hex');

function resolveInside(baseDir, relPath) {
  const base = path.resolve(baseDir);
  const target = path.resolve(base, relPath);
  if (target !== base && !target.startsWith(base + path.sep)) {
    throw new Error(`Path escapes bundle directory: ${relPath}`);
  }
  return target;
}

export function loadVerifiedManifest(bundleDir = BUNDLE_DIR) {
  const manifest = JSON.parse(fs.readFileSync(resolveInside(bundleDir, MANIFEST_NAME), 'utf8'));
  const byPath = new Map();
  for (const e of manifest.files ?? []) {
    if (!e?.published_path || !int(e.source_bytes) || !str(e.source_sha256)) {
      throw new Error(`Invalid manifest entry: ${String(e?.published_path ?? 'unknown')}`);
    }
    byPath.set(e.published_path, { bytes: e.source_bytes, sha256: e.source_sha256 });
  }
  return { manifest, byPath };
}

function readJson(bundleDir, relPath, index) {
  const entry = index.get(relPath);
  if (!entry) throw new Error(`Receipt not in ${MANIFEST_NAME}: ${relPath}`);
  const raw = fs.readFileSync(resolveInside(bundleDir, relPath));
  const sha256 = sha256Hex(raw);
  if (raw.length !== entry.bytes) {
    throw new Error(`Byte count mismatch for ${relPath}: expected ${entry.bytes}, got ${raw.length}`);
  }
  if (sha256 !== entry.sha256) {
    throw new Error(`SHA-256 mismatch for ${relPath}: expected ${entry.sha256}, got ${sha256}`);
  }
  return { data: JSON.parse(raw.toString('utf8')), bytes: raw.length, sha256, relPath };
}

function baseRecord({ locale, incident, rca, proposal, action, evidence, sourceNote, timings }) {
  return {
    sourceMode: 'published-receipt',
    locale,
    exportedAt: null,
    sourceNote: sourceNote ?? null,
    incident: { revision: null, services: [], ...incident },
    rca: { qualification: 'not_provided', ...rca },
    evidence: evidence ?? [],
    proposals: proposal ? [{
      incidentId: incident.id,
      incidentRevision: incident.revision ?? null,
      approvedBy: null,
      ...proposal,
    }] : [],
    actions: action ? [{
      proposalId: proposal?.proposalId ?? null,
      incidentId: incident.id,
      incidentRevision: incident.revision ?? null,
      ...action,
    }] : [],
    timings: { mttdMin: null, mttiMin: null, mttrMin: null, ...timings },
  };
}

function buildOomNormal(bundleDir, index, locale) {
  const r = readJson(bundleDir, 'receipts/oom-normal/final-receipt.json', index);
  const d = r.data;
  const isEn = locale === 'en';
  const phase = str(d.outcome?.phase) ?? str(d.state?.phase);
  const verdict = str(d.verdict);
  const dispatches = num(d.outcome?.dispatches) ?? num(d.state?.dispatches);
  const reason = str(d.outcome?.reason) ?? str(d.state?.reason);
  const probes = num(d.state?.successful_probes);
  const stableSec = num(d.stable_probe_seconds);
  const beforeMem = str(d.used_before?.memory);
  const afterMem = str(d.kubernetes?.memory_limit);

  const memLabel = (v) => (v && v.endsWith('Mi') ? `${v.slice(0, -2)} MiB` : v);
  const summary = beforeMem && afterMem && probes !== null && stableSec !== null
    ? (isEn
      ? `Raised memory limit from ${memLabel(beforeMem)} to ${memLabel(afterMem)}; ${probes} HTTP checks passed over about ${Math.round(stableSec)} s.`
      : `Đã nâng giới hạn bộ nhớ từ ${memLabel(beforeMem)} lên ${memLabel(afterMem)}; ${probes} lần kiểm tra HTTP ổn định trong khoảng ${Math.round(stableSec)} giây.`)
    : null;

  return baseRecord({
    locale,
    sourceNote: isEn
      ? `Published OOM receipt verified against ${MANIFEST_NAME}.`
      : `Biên nhận OOM đã công bố, đối chiếu ${MANIFEST_NAME}.`,
    incident: {
      id: str(d.incident_id) ?? '',
      title: isEn ? 'OOM memory limit hit' : 'Sự cố OOM chạm giới hạn bộ nhớ',
      status: phase,
    },
    proposal: {
      proposalId: str(d.proposal_id) ?? '',
      status: phase,
      decision: verdict === 'PASS_NORMAL_EVIDENCE_BOUND_APPROVE' ? 'approve' : null,
      approvalMode: str(d.approval_mode),
      approvalHashMatches: typeof d.approval_hash_matches === 'boolean' ? d.approval_hash_matches : null,
      approvedAt: str(d.approved_at),
    },
    action: {
      phase,
      outcome: phase === 'recovered' ? 'success' : null,
      dispatches,
      recordedAt: str(d.outcome?.recorded_at) ?? str(d.state?.updated_at),
      verificationSummary: summary,
      milestones: [
        str(d.used_before?.oom_finished_at) && { stage: 'oom_finished_at', at: d.used_before.oom_finished_at, status: 'recorded' },
        str(d.approved_at) && { stage: 'approved_at', at: d.approved_at, status: 'done' },
        str(d.state?.healthy_since) && { stage: 'healthy_since', at: d.state.healthy_since, status: 'recorded' },
      ].filter(Boolean),
      facts: facts([
        ['verdict', verdict],
        ['outcome.reason', reason],
        ['used_before.memory', beforeMem],
        ['kubernetes.memory_limit', afterMem],
        ['state.successful_probes', probes],
        ['stable_probe_seconds', stableSec],
        ['kubernetes.ready_replicas', num(d.kubernetes?.ready_replicas)],
        ['kubernetes.restart_count', num(d.kubernetes?.restart_count)],
        ['used_before.oom', typeof d.used_before?.oom === 'boolean' ? d.used_before.oom : null],
        ['used_before.fresh_oom', typeof d.used_before?.fresh_oom === 'boolean' ? d.used_before.fresh_oom : null],
        ['used_before.ready', typeof d.used_before?.ready === 'boolean' ? d.used_before.ready : null],
        ['kubernetes.image_unchanged', typeof d.kubernetes?.image_unchanged === 'boolean' ? d.kubernetes.image_unchanged : null],
        ['used_before.pod_uid', str(d.used_before?.pod_uid)],
        ['kubernetes.verified_pod_uid', str(d.kubernetes?.verified_pod_uid)],
      ]),
    },
    evidence: [{
      id: 'OOM-PROOF',
      category: 'kubernetes',
      service: 'not_recorded',
      fact: isEn
        ? `Memory ${beforeMem ?? 'missing'} -> ${afterMem ?? 'missing'}, ${probes ?? 'missing'} successful probes in ${stableSec ?? 'missing'} s.`
        : `Bộ nhớ ${beforeMem ?? 'thiếu'} -> ${afterMem ?? 'thiếu'}, ${probes ?? 'thiếu'} probe thành công trong ${stableSec ?? 'thiếu'} giây.`,
      observedAt: str(d.state?.updated_at),
      sourceRef: ref(r),
    }],
  });
}

function buildReject(bundleDir, index, locale) {
  const r = readJson(bundleDir, 'receipts/reject/final-receipt.json', index);
  const d = r.data;
  const isEn = locale === 'en';
  const decision = str(d.decision);
  const mutationCount = num(d.mutation_count);
  const dispatchDelta = num(d.dispatch_delta);
  const obsSec = num(d.observation_after_outcome_seconds);
  const show = (v) => (v !== null ? String(v) : (isEn ? 'missing' : 'thiếu'));

  const summary = isEn
    ? `Decision rejected; ${dispatchDelta !== null ? `${dispatchDelta} execution(s)` : 'execution count missing'}, ${mutationCount !== null ? `${mutationCount} mutation(s)` : 'mutation count missing'}${obsSec !== null ? `; observed ~${Math.round(obsSec)} s after decision` : ''}.`
    : `Quyết định từ chối khắc phục; ${dispatchDelta !== null ? `${dispatchDelta} lượt thực thi` : 'chưa ghi số lượt thực thi'}, ${mutationCount !== null ? `${mutationCount} thay đổi` : 'chưa ghi số thay đổi'}${obsSec !== null ? `; theo dõi khoảng ${Math.round(obsSec)} giây sau quyết định` : ''}.`;

  return baseRecord({
    locale,
    sourceNote: isEn
      ? `Published rejection receipt verified against ${MANIFEST_NAME}.`
      : `Biên nhận từ chối đã công bố, đối chiếu ${MANIFEST_NAME}.`,
    incident: {
      id: str(d.incident_id) ?? '',
      title: isEn ? 'Remediation rejected' : 'Từ chối khắc phục',
      status: null,
    },
    proposal: {
      proposalId: str(d.proposal_id) ?? '',
      status: decision === 'reject' ? 'rejected' : null,
      decision,
      approvedAt: str(d.reject_at),
    },
    action: {
      phase: 'no_remediation_dispatched',
      outcome: null,
      dispatches: dispatchDelta,
      recordedAt: str(d.completed_at),
      verificationSummary: summary,
      milestones: [
        str(d.reject_at) && { stage: 'reject_at', at: d.reject_at, status: 'recorded' },
        str(d.completed_at) && { stage: 'completed_at', at: d.completed_at, status: 'recorded' },
      ].filter(Boolean),
      facts: facts([
        ['verdict', str(d.verdict)],
        ['decision', decision],
        ['mutation_count', mutationCount],
        ['dispatch_delta', dispatchDelta],
        ['observation_after_outcome_seconds', obsSec],
        ['original_receipt_sha256', str(d.original_receipt_sha256)],
      ]),
    },
    evidence: [{
      id: 'REJ-WINDOW',
      category: 'governance',
      service: 'not_recorded',
      fact: isEn
        ? `decision=${decision ?? 'missing'}, mutation_count=${show(mutationCount)}, dispatch_delta=${show(dispatchDelta)}, observation_after_outcome_seconds=${show(obsSec)}.`
        : `decision=${decision ?? 'thiếu'}, mutation_count=${show(mutationCount)}, dispatch_delta=${show(dispatchDelta)}, observation_after_outcome_seconds=${show(obsSec)}.`,
      observedAt: str(d.completed_at),
      sourceRef: ref(r),
    }],
  });
}

function buildAbruptRetry(bundleDir, index, locale) {
  const audit = readJson(bundleDir, 'receipts/abrupt-retry/1.json', index);
  const acc = readJson(bundleDir, 'receipts/abrupt-retry/acceptance.json', index);
  const round = readJson(bundleDir, 'receipts/abrupt-retry/round-1.json', index);
  const d = audit.data;
  const a = acc.data;
  const rd = round.data;
  const p = d.decision ?? rd.proposal ?? {};
  const isEn = locale === 'en';
  const phase = str(d.phase) ?? str(rd.action?.phase);
  const rootService = str(rd.rca_top1) ?? str(p.symptoms?.root_service);
  const buckets = Array.isArray(d.telemetry?.support) ? d.telemetry.support : [];
  const bucketEnds = buckets.map((b) => str(b?.bucket_end)).filter(Boolean);
  const requiredBuckets = num(d.telemetry?.required_buckets) ?? num(a.required_buckets);
  const dispatches = num(a.dispatch_delta) ?? num(rd.dispatch_count);
  const telemetryStatus = str(d.telemetry?.status) ?? str(a.telemetry_status);
  const plainSummary = telemetryStatus === 'telemetry_verified' && requiredBuckets === 3 && buckets.length === 3
    ? (isEn
      ? 'Three measurement windows confirmed SLO recovery after the single rollback execution.'
      : 'Ba khoảng đo sau đó xác nhận đạt SLO sau một lần thực thi khắc phục.')
    : (isEn
      ? 'SLO verification windows recorded in the technical appendix.'
      : 'Chi tiết khoảng đo xác nhận SLO được ghi trong phụ lục kỹ thuật.');
  const appendixSummary = isEn
    ? `${telemetryStatus ?? 'missing'}; required_buckets=${requiredBuckets ?? 'missing'}, recorded_buckets=${buckets.length}${bucketEnds.length ? ` (${bucketEnds.join(', ')})` : ''}.`
    : `${telemetryStatus ?? 'thiếu'}; required_buckets=${requiredBuckets ?? 'thiếu'}, bucket ghi nhận=${buckets.length}${bucketEnds.length ? ` (${bucketEnds.join(', ')})` : ''}.`;

  return baseRecord({
    locale,
    sourceNote: isEn
      ? `Published abrupt deployment retry receipt verified against ${MANIFEST_NAME}. Earlier abrupt run failure preserved.`
      : `Biên nhận lần chạy lại lỗi triển khai đột ngột, đối chiếu ${MANIFEST_NAME}. Giữ nguyên lần chạy trước thất bại.`,
    incident: {
      id: str(p.incident_id) ?? '',
      revision: int(p.incident_revision),
      title: isEn ? 'Abrupt deployment regression' : 'Sự cố lỗi triển khai đột ngột',
      severity: str(p.symptoms?.severity),
      status: phase,
      environment: str(d.telemetry?.environment),
      services: Array.isArray(p.symptoms?.affected_services) ? p.symptoms.affected_services.map(str).filter(Boolean) : [],
      primaryService: rootService,
      detectedAt: str(rd.incident_created_at),
    },
    rca: {
      qualification: p.symptoms?.rca_abstained === false ? 'qualified' : p.symptoms?.rca_abstained === true ? 'abstained' : 'unknown',
      service: rootService,
    },
    proposal: {
      proposalId: str(p.proposal_id) ?? str(a.proposal_id) ?? '',
      runbookId: str(p.runbook_id),
      status: phase,
      decision: null,
      approvedAt: str(rd.approved_at),
    },
    action: {
      actionId: str(d.action_id),
      phase,
      outcome: phase === 'recovered' ? 'success' : null,
      dispatches,
      recordedAt: str(d.completed_at) ?? str(a.recovered_at),
      verificationSummary: plainSummary,
      milestones: [
        str(rd.first_breach_at) && { stage: 'first_breach_at', at: rd.first_breach_at, status: 'recorded' },
        str(rd.approved_at) && { stage: 'approved_at', at: rd.approved_at, status: 'done' },
        str(a.recovered_at) && { stage: 'recovered_at', at: a.recovered_at, status: 'recorded' },
      ].filter(Boolean),
      facts: facts([
        ['result', str(a.result)],
        ['dispatch_delta', dispatches],
        ['telemetry.status', telemetryStatus],
        ['telemetry.required_buckets', requiredBuckets],
        ['telemetry.support_bucket_count', buckets.length],
        ['telemetry.bucket_ends', bucketEnds.length ? bucketEnds.join(', ') : null],
        ['telemetry.service', str(d.telemetry?.service)],
        ['target.deployment', str(d.target?.deployment)],
      ]),
    },
    evidence: [
      { id: 'ABRUPT-TELEM', category: 'telemetry', service: str(d.telemetry?.service) ?? 'not_recorded', fact: appendixSummary, observedAt: str(d.telemetry?.as_of), sourceRef: ref(audit) },
      { id: 'ABRUPT-ACCEPT', category: 'acceptance', service: rootService ?? 'not_recorded', fact: `result=${str(a.result) ?? 'missing'}, dispatch_delta=${dispatches ?? 'missing'}, required_buckets=${requiredBuckets ?? 'missing'}.`, observedAt: str(a.recovered_at), sourceRef: ref(acc) },
    ],
    timings: { warningLeadSec: null },
  });
}

function buildGradualReconstructed(bundleDir, index, locale) {
  const rec = readJson(bundleDir, 'receipts/gradual/reconstructed-round-1.json', index);
  const prov = readJson(bundleDir, 'receipts/gradual/reconstruction-provenance.json', index);
  const orig = readJson(bundleDir, 'receipts/gradual/original-round-1.json', index);
  const rd = rec.data;
  const pv = prov.data;
  const p = rd.proposal ?? {};
  const isEn = locale === 'en';
  const phase = str(rd.action?.phase);
  const rootService = str(rd.rca_top1) ?? str(p.symptoms?.root_service);
  const leadSec = num(rd.lead_seconds);

  const leadMin = leadSec !== null ? Math.round(leadSec / 60) : null;
  const plainSummary = leadMin !== null
    ? (isEn
      ? `Reconstructed warning arrived ${leadMin} min before breach (separate milestone); recovery reflects reconstructed data only, original receipt remains FAIL.`
      : `Cảnh báo tái dựng trước vi phạm ${leadMin} phút (mốc riêng); chỉ ghi nhận phục hồi theo dữ liệu tái dựng có ghi, biên nhận gốc vẫn thất bại.`)
    : (isEn
      ? 'Recovery reflects reconstructed data only; original receipt remains FAIL.'
      : 'Chỉ ghi nhận phục hồi theo dữ liệu tái dựng có ghi; biên nhận gốc vẫn thất bại.');

  return baseRecord({
    locale,
    sourceNote: isEn
      ? 'Read-only reconstruction from immutable ledger; original receipt remains failed.'
      : 'Bản tái dựng chỉ đọc từ sổ bất biến gốc; biên nhận gốc vẫn thất bại.',
    incident: {
      id: str(p.incident_id) ?? '',
      revision: int(p.incident_revision),
      title: isEn
        ? 'Reconstructed gradual degradation'
        : 'Bản tái dựng sự cố suy giảm từ từ',
      severity: str(p.symptoms?.severity),
      status: phase,
      services: Array.isArray(p.symptoms?.affected_services) ? p.symptoms.affected_services.map(str).filter(Boolean) : [],
      primaryService: rootService,
      detectedAt: str(rd.incident_created_at),
    },
    rca: {
      qualification: p.symptoms?.rca_abstained === false ? 'qualified' : p.symptoms?.rca_abstained === true ? 'abstained' : 'unknown',
      service: rootService,
    },
    proposal: {
      proposalId: str(p.proposal_id) ?? '',
      runbookId: str(p.runbook_id),
      status: phase,
      decision: null,
      approvedAt: str(rd.approved_at),
    },
    action: {
      phase,
      outcome: phase === 'recovered' ? 'success' : null,
      dispatches: num(rd.dispatch_count),
      recordedAt: str(rd.recovered_at),
      verificationSummary: plainSummary,
      milestones: [
        str(rd.warning?.episode_started_at) && { stage: 'warning.episode_started_at', at: rd.warning.episode_started_at, status: 'recorded' },
        str(rd.first_breach_at) && { stage: 'first_breach_at', at: rd.first_breach_at, status: 'recorded' },
        str(rd.approved_at) && { stage: 'approved_at', at: rd.approved_at, status: 'done' },
        str(rd.recovered_at) && { stage: 'recovered_at', at: rd.recovered_at, status: 'recorded' },
      ].filter(Boolean),
      facts: facts([
        ['acceptance_scope', 'PASS_RECONSTRUCTED_REVALIDATION_ONLY'],
        ['fresh_native_producer', 'false'],
        ['lead_seconds', leadSec],
        ['original_receipt_verdict', str(pv.original_receipt_verdict)],
      ]),
    },
    evidence: [
      { id: 'GRAD-RECON', category: 'reconstructed', service: str(rd.warning?.service) ?? 'not_recorded', fact: `lead_seconds=${leadSec ?? 'missing'}, warning.episode_started_at=${str(rd.warning?.episode_started_at) ?? 'missing'}.`, observedAt: str(rd.first_breach_at), sourceRef: ref(rec) },
      { id: 'GRAD-PROV', category: 'provenance', service: 'not_recorded', fact: `original_receipt_verdict="${str(pv.original_receipt_verdict) ?? 'missing'}"`, observedAt: null, sourceRef: ref(prov) },
      { id: 'GRAD-ORIG', category: 'original-fail', service: str(orig.data?.warning?.service) ?? 'not_recorded', fact: `lead_seconds=${num(orig.data?.lead_seconds) ?? 'null'}, first_breach_at=${str(orig.data?.first_breach_at) ?? 'null'}.`, observedAt: str(orig.data?.recovered_at), sourceRef: ref(orig) },
    ],
    timings: { warningLeadSec: leadSec, warningService: str(rd.warning?.service) },
  });
}

const BUILDERS = {
  'oom-normal': buildOomNormal,
  reject: buildReject,
  'abrupt-retry': buildAbruptRetry,
  'gradual-reconstructed': buildGradualReconstructed,
};

export function buildPublishedRecord(caseName, { bundleDir = BUNDLE_DIR, locale = 'vi', manifestIndex } = {}) {
  const build = BUILDERS[caseName];
  if (!build) throw new Error(`Unknown published case: ${caseName}`);
  const index = manifestIndex ?? loadVerifiedManifest(bundleDir).byPath;
  return build(bundleDir, index, locale === 'en' ? 'en' : 'vi');
}

export function exportPublishedVerification({ outDir, caseName = 'all', locale = 'vi', bundleDir = BUNDLE_DIR }) {
  if (!outDir) throw new Error('--out <dir> is required');
  const cases = caseName === 'all' ? PUBLISHED_CASES : [caseName];
  const { byPath: manifestIndex } = loadVerifiedManifest(bundleDir);
  // Build and verify every requested record before touching the output directory.
  const prepared = cases.map((name) => {
    const record = buildPublishedRecord(name, { bundleDir, locale, manifestIndex });
    const html = renderVerificationHtml(record);
    const filename = `${name}-${sanitizeFilename(record.incident.id, record.incident.revision, record.sourceMode)}`;
    return { name, record, html, filename, buf: Buffer.from(html, 'utf8') };
  });
  fs.mkdirSync(outDir, { recursive: true });
  return prepared.map((item) => {
    const outPath = path.join(outDir, item.filename);
    fs.writeFileSync(outPath, item.buf);
    return {
      case: item.name,
      filename: item.filename,
      outPath,
      bytes: item.buf.length,
      sha256: sha256Hex(item.buf),
      incidentId: item.record.incident.id,
      incidentRevision: item.record.incident.revision,
    };
  });
}

function parseArgs(argv) {
  const args = { outDir: null, caseName: 'all', locale: 'vi' };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--out') args.outDir = argv[++i];
    else if (arg === '--case') args.caseName = argv[++i];
    else if (arg === '--locale') args.locale = argv[++i];
    else throw new Error(`Unknown argument: ${arg}`);
  }
  return args;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  const files = exportPublishedVerification(parseArgs(process.argv.slice(2)));
  console.log(JSON.stringify({ ok: true, count: files.length, files }, null, 2));
}
