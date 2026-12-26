// Pure offline HTML verification record renderer (no runtime imports: Vite & Node 24 load directly).
import type { Incident, RemediationProposal, VerificationCheck } from '../types/sentinelops';

export type VerificationSourceMode = 'live' | 'demo' | 'published-receipt';
export type VerificationLocale = 'vi' | 'en';
export type VerificationRcaStatus = 'qualified' | 'abstained' | 'unknown' | 'not_provided';
export type VerificationCompletenessState = 'complete' | 'loading' | 'unavailable' | 'partial';

export interface VerificationEvidenceItem {
  id: string;
  category: string;
  service: string;
  fact: string;
  observedAt?: string | null;
  sourceRef?: string | null;
  supportsRca?: boolean;
}

export interface VerificationProposalItem {
  proposalId: string;
  incidentId: string;
  incidentRevision: number | null;
  runbookId?: string | null;
  status?: string | null;
  decision?: string | null;
  approvalMode?: string | null;
  approvalHashMatches?: boolean | null;
  approvedBy?: string | null;
  approvedAt?: string | null;
}

export interface VerificationActionItem {
  actionId?: string | null;
  proposalId?: string | null;
  incidentId: string;
  incidentRevision: number | null;
  phase?: string | null;
  outcome?: 'success' | 'failed' | 'running' | null;
  dispatches?: number | null;
  recordedAt?: string | null;
  milestones?: { stage: string; at?: string | null; status?: string | null }[];
  verificationSummary?: string | null;
  verificationChecks?: VerificationCheck[];
  facts?: [string, string][];
}

export interface VerificationRecord {
  sourceMode: VerificationSourceMode;
  locale: VerificationLocale;
  exportedAt?: string | null;
  sourceNote?: string | null;
  completeness?: {
    detail: VerificationCompletenessState;
    proposals: VerificationCompletenessState;
    actions: VerificationCompletenessState;
  };
  incident: {
    id: string;
    revision: number | null;
    title?: string | null;
    severity?: string | null;
    status?: string | null;
    environment?: string | null;
    services?: string[];
    primaryService?: string | null;
    detectedAt?: string | null;
  };
  rca: {
    qualification: VerificationRcaStatus;
    service?: string | null;
    score?: number | null;
    coverage?: number | null;
    reasonCodes?: string[];
    resourceVerifiedOom?: boolean | null;
    resourceFacts?: string[];
  };
  evidence: VerificationEvidenceItem[];
  proposals: VerificationProposalItem[];
  actions: VerificationActionItem[];
  timings: {
    mttdMin: number | null;
    mttiMin: number | null;
    mttrMin: number | null;
    warningLeadSec?: number | null;
    warningService?: string | null;
  };
}

type Row = Record<string, any>;
type Tr = (vi: string, en: string) => string;
const ESC: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const SECRET_RE = /(?:token|secret|password|authorization|cookie|credential|api[-_]?key|dsn|bearer)/i;
const URL_SCHEME_RE = /^[a-z][a-z0-9+.-]*:\/\//i;
const ARTIFACT_REF_RE = /^artifact:\/\/raw\/[0-9a-f]{64}\.json$/;
const SAFE_REF_RE = /^[A-Za-z0-9_.:/-]{1,120}$/;
const SAFE_CODE_RE = /^[a-z0-9_.-]{1,64}$/i;
const SAFE_SYSTEM_ACTORS = new Set(['system', 'controller', 'incident-worker', 'pod-memory-demo-controller', 'remediation-controller']);
const SAFE_K8S_KEYS = [
  'deployment', 'deployment_uid', 'generation', 'memory', 'memory_limit',
  'current_memory_limit', 'target_memory_limit', 'oom', 'fresh_oom',
  'oom_finished_at', 'observed_at', 'pod_uid', 'verified_pod_uid',
  'ready', 'ready_replicas', 'restart_count', 'image_unchanged',
  'current_image', 'rollback_image', 'template_sha256',
  'healthy_since', 'last_good_probe_at', 'successful_probes',
  'stable_probe_seconds', 'updated_at', 'finalized',
] as const;

const STATUS_LABELS: Record<string, [string, string]> = {
  incident: ['đang xảy ra sự cố', 'active incident'],
  degrading: ['suy giảm hiệu năng', 'degrading'],
  recovering: ['đang phục hồi', 'recovering'],
  recovered: ['đã phục hồi', 'recovered'],
  escalated: ['đã chuyển kỹ sư', 'escalated'],
};

const PHASE_LABELS: Record<string, [string, string]> = {
  recovered: ['đã ghi nhận phục hồi', 'recovery recorded'],
  verifying: ['đang kiểm chứng', 'verifying'],
  dispatching: ['đang thực thi', 'dispatching'],
  blocked: ['bị chặn', 'blocked'],
  escalated: ['đã chuyển kỹ sư', 'escalated'],
  failed: ['thất bại', 'failed'],
  pending: ['đang chờ quyết định', 'pending decision'],
  running: ['đang thực thi', 'running'],
};

const phaseText = (phase: string | null | undefined, tr: Tr): string => {
  const key = (phase ?? '').toLowerCase();
  const hit = PHASE_LABELS[key];
  return hit ? tr(hit[0], hit[1]) : tr('đã ghi nhận thực thi', 'execution recorded');
};

function sanitizeServiceToken(raw: unknown, sourceMode: VerificationSourceMode): string | null {
  const s = txt(raw, 120);
  if (!s) return null;
  if (sourceMode === 'live') {
    return s.length <= 64 && SAFE_CODE_RE.test(s) && !SECRET_RE.test(s) ? s : null;
  }
  return s;
}

const REASON_CODE_LABELS: Record<string, [string, string]> = {
  insufficient_coverage: ['Độ phủ bằng chứng chưa đạt ngưỡng tối thiểu.', 'Evidence coverage is below the required threshold.'],
  low_margin: ['Khoảng cách giữa giả thuyết đầu và kế tiếp quá hẹp.', 'Margin between top hypotheses is too narrow.'],
  missing_deployment_change: ['Thiếu biên nhận thay đổi bản triển khai.', 'Missing deployment-change receipt.'],
  missing_model_evidence: ['Thiếu tín hiệu chấm điểm từ mô hình.', 'Missing model-signal evidence.'],
  missing_receipt: ['Thiếu biên nhận xác thực cần thiết.', 'Missing required verification receipt.'],
  stale_evidence: ['Bằng chứng đã quá hạn hiệu lực.', 'Evidence exceeded its freshness window.'],
  evidence_stale: ['Bằng chứng đã quá hạn hiệu lực.', 'Evidence exceeded its freshness window.'],
  no_candidates: ['Chưa có ứng viên nguyên nhân hợp lệ.', 'No valid root-cause candidates recorded.'],
  unqualified_revision: ['Revision này chưa có kết luận thẩm định RCA.', 'This revision lacks qualified RCA verification.'],
  clock_skew: ['Lệch đồng hồ giữa các nguồn bằng chứng.', 'Clock skew detected across evidence sources.'],
  oom_not_verified: ['Chưa xác lập bằng chứng OOMKilled từ Kubernetes.', 'Kubernetes OOMKilled evidence not established.'],
  oncall_approval_required: ['Yêu cầu người trực phê duyệt trước khi thực thi.', 'On-call approval required before execution.'],
  abstained: ['Hệ thống chủ động chưa kết luận RCA để tránh đoán sai.', 'System abstained from RCA to avoid guessing.'],
};

const CATEGORY_LABELS: Record<string, [string, string]> = {
  logs: ['Tín hiệu log đã ghi nhận', 'Recorded log signal'],
  metrics: ['Tín hiệu metric đã ghi nhận', 'Recorded metric signal'],
  traces: ['Tín hiệu trace đã ghi nhận', 'Recorded trace signal'],
  deployments: ['Tín hiệu thay đổi triển khai', 'Recorded deployment-change signal'],
  signals: ['Tín hiệu thời gian/mô hình đã ghi nhận', 'Recorded timeline/model signal'],
};

export const escapeHtml = (value: unknown): string =>
  String(value ?? '').replace(/[&<>"']/g, (ch) => ESC[ch]);

const txt = (v: unknown, max = 500): string | null => {
  if (typeof v !== 'string') return null;
  const s = v.trim();
  return s ? (s.length > max ? `${s.slice(0, max - 1)}…` : s) : null;
};
const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const rev = (v: unknown): number | null => (typeof v === 'number' && Number.isSafeInteger(v) ? v : null);
const unit = (v: unknown): number | null => {
  const n = num(v);
  return n !== null && n >= 0 && n <= 1 ? n : null;
};
const fmtNum = (n: number, d: number, locale: VerificationLocale) =>
  locale === 'en' ? n.toFixed(d) : n.toFixed(d).replace('.', ',');
const fmtLead = (sec: number) => `${Math.floor(Math.max(0, Math.round(sec)) / 60)}m ${String(Math.max(0, Math.round(sec)) % 60).padStart(2, '0')}s`;
const inRevisionWindow = (id: string, targetRev: number | null, itemId: string, itemRev: number | null) => {
  if (!id || itemId !== id) return false;
  if (targetRev === null) return itemRev === null;
  return itemRev !== null && itemRev <= targetRev;
};
const pairKey = (proposalId: string, revision: number | null) => `${proposalId}\0${revision ?? 'none'}`;

function sanitizeSourceRef(raw: unknown, tr: Tr): string | null {
  const s = txt(raw, 400);
  if (!s) return null;
  if (ARTIFACT_REF_RE.test(s)) return s;
  if (URL_SCHEME_RE.test(s) || /[?#@=]/.test(s) || SECRET_RE.test(s)) {
    return tr('[Tham chiếu ngoài/nhạy cảm đã ẩn]', '[External/sensitive reference redacted]');
  }
  return SAFE_REF_RE.test(s) ? s : tr('[Tham chiếu đã lược bỏ]', '[Reference redacted]');
}

function sanitizeDemoText(raw: unknown, tr: Tr): string | null {
  const s = txt(raw, 400);
  if (!s) return null;
  if (URL_SCHEME_RE.test(s) || SECRET_RE.test(s)) return tr('[Nội dung đã ẩn]', '[Redacted content]');
  return s;
}

function formatActor(raw: unknown, sourceMode: VerificationSourceMode, tr: Tr): string | null {
  const s = txt(raw, 160);
  if (!s) return null;
  if (sourceMode === 'live' && !SAFE_SYSTEM_ACTORS.has(s.toLowerCase())) {
    return tr('Người trực (đã ẩn danh)', 'Operator (redacted)');
  }
  return s;
}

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

export function sanitizeFilename(
  incidentId: string,
  revision: number | null,
  sourceMode: VerificationSourceMode,
): string {
  const id = (incidentId || 'incident').replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 80) || 'incident';
  const r = revision !== null ? `rev${revision}` : 'rev-unknown';
  const tag = sourceMode === 'demo' ? '-demo' : sourceMode === 'published-receipt' ? '-receipt' : '';
  return `sentinelops-${id}-${r}${tag}.html`;
}

const section = (title: string, body: string) =>
  `<section class="card"><h2>${escapeHtml(title)}</h2>${body}</section>`;

const fieldGrid = (pairs: [string, string | null | undefined][], fallback: string) =>
  `<dl class="grid">${pairs.map(([k, v]) =>
    `<div class="field"><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v ?? fallback)}</dd></div>`).join('')}</dl>`;

const table = (headers: string[], rows: string[][]) =>
  `<div class="table-wrap"><table><thead><tr>${headers.map((h) =>
    `<th>${escapeHtml(h)}</th>`).join('')}</tr></thead><tbody>${rows.map((r) =>
    `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;

function completenessLabel(state: VerificationCompletenessState, empty: boolean, tr: Tr): string {
  if (state === 'loading') return tr('Đang tải', 'Loading');
  if (state === 'unavailable') return tr('Không tải được', 'Unavailable');
  if (state === 'partial') return tr('Một phần', 'Partial');
  return empty ? tr('Đã tải (rỗng)', 'Loaded (empty)') : tr('Đã tải', 'Loaded');
}

function safeLiveHeading(record: VerificationRecord, tr: Tr, isEn: boolean): string {
  const services = (record.incident.services ?? []).map((s) => sanitizeServiceToken(s, 'live')).filter((s): s is string => Boolean(s));
  const statusKey = (record.incident.status ?? '').toLowerCase();
  const statusLabel = STATUS_LABELS[statusKey]?.[isEn ? 1 : 0] ?? null;
  const svcText = services.length ? services.join(', ') : null;
  if (svcText && statusLabel) return tr(`Sự cố ${svcText} · ${statusLabel}`, `Incident ${svcText} · ${statusLabel}`);
  if (svcText) return tr(`Sự cố ${svcText}`, `Incident ${svcText}`);
  if (statusLabel) return tr(`Sự cố · ${statusLabel}`, `Incident · ${statusLabel}`);
  return tr('Hồ sơ sự cố', 'Incident Record');
}

function summarizeDecision(
  incRev: number | null,
  incidentStatus: string | null | undefined,
  currentProposals: VerificationProposalItem[],
  currentActions: VerificationActionItem[],
  comp: VerificationRecord['completeness'],
  tr: Tr,
): string {
  const revTag = incRev !== null ? `rev ${incRev}` : tr('revision hiện tại', 'current revision');
  const feedWarnings: string[] = [];
  if (comp?.proposals === 'unavailable') feedWarnings.push(tr('danh sách đề xuất không tải được', 'proposals unavailable'));
  else if (comp?.proposals === 'loading') feedWarnings.push(tr('danh sách đề xuất đang tải', 'proposals loading'));
  else if (comp?.proposals === 'partial') feedWarnings.push(tr('danh sách đề xuất mới tải một phần', 'proposals partial'));
  if (comp?.actions === 'unavailable') feedWarnings.push(tr('lịch sử thực thi không tải được', 'actions unavailable'));
  else if (comp?.actions === 'loading') feedWarnings.push(tr('lịch sử thực thi đang tải', 'actions loading'));
  else if (comp?.actions === 'partial') feedWarnings.push(tr('lịch sử thực thi mới tải một phần', 'actions partial'));

  const incomplete = (comp?.proposals && comp.proposals !== 'complete') || (comp?.actions && comp.actions !== 'complete');
  const suffix = feedWarnings.length ? ` (${feedWarnings.join('; ')})` : '';

  const approvedProposals = currentProposals.filter((p) => p.decision === 'approve');
  const rejectedProposals = currentProposals.filter((p) => p.decision === 'reject' || p.status === 'rejected');
  const pendingProposals = currentProposals.filter((p) => p.status === 'pending');
  const activeAction = currentActions.find((a) => a.phase === 'recovered')
    ?? currentActions.find((a) => a.phase === 'blocked' || a.phase === 'escalated' || a.outcome === 'failed')
    ?? currentActions.find((a) => a.phase === 'dispatching' || a.phase === 'verifying' || a.outcome === 'running')
    ?? currentActions[0];

  const isMatchedApprove = (action: VerificationActionItem) => Boolean(
    action.proposalId && approvedProposals.some(
      (p) => p.proposalId === action.proposalId && rev(p.incidentRevision) === rev(action.incidentRevision),
    ),
  );

  if (activeAction) {
    const state = phaseText(activeAction.phase ?? activeAction.outcome, tr);
    const matched = isMatchedApprove(activeAction);
    const execPart = matched
      ? tr(`${revTag}: ${state} (có quyết định duyệt khớp cùng đề xuất).`, `${revTag}: ${state} (matched approval decision for same proposal).`)
      : tr(`${revTag}: ${state} (chưa ghi nhận quyết định duyệt khớp cùng đề xuất).`, `${revTag}: ${state} (no approval decision matched to same proposal).`);
    const extraDecisions: string[] = [];
    if (pendingProposals.length) extraDecisions.push(tr('đang chờ quyết định ở đề xuất khác', 'another proposal awaiting decision'));
    if (approvedProposals.length && !matched) extraDecisions.push(tr('có đề xuất khác đã ghi quyết định duyệt', 'another proposal recorded approval'));
    if (rejectedProposals.length) extraDecisions.push(tr('có đề xuất đã bị từ chối', 'a proposal was rejected'));
    const extra = extraDecisions.length ? ` ${extraDecisions.join('; ')}.` : '';
    return `${execPart}${extra}${suffix}`;
  }
  if (pendingProposals.length) {
    return tr(`Đang chờ quyết định ở ${revTag}.${suffix}`, `Waiting for decision at ${revTag}.${suffix}`);
  }
  if (approvedProposals.length) {
    return tr(`${revTag}: đã ghi quyết định duyệt đề xuất; chưa ghi nhận thực thi.${suffix}`, `${revTag}: approval decision recorded; no execution recorded.${suffix}`);
  }
  if (rejectedProposals.length) {
    return tr(`${revTag}: đã ghi quyết định từ chối đề xuất.${suffix}`, `${revTag}: proposal rejection recorded.${suffix}`);
  }
  if (incomplete) {
    return tr(`Chưa thể kết luận quyết định ở ${revTag}${suffix}.`, `Decision status incomplete at ${revTag}${suffix}.`);
  }
  if (incidentStatus === 'recovered') {
    return tr(`${revTag}: trạng thái đã phục hồi, chưa ghi nhận hành động tự động.`, `${revTag}: status recovered with no recorded automated action.`);
  }
  return tr(`${revTag}: chưa ghi nhận quyết định hay hành động khắc phục.`, `${revTag}: no decision or remediation action recorded.`);
}

function summarizePriorHistory(
  incRev: number | null,
  proposals: VerificationProposalItem[],
  actions: VerificationActionItem[],
  tr: Tr,
): string | null {
  const priorItems: string[] = [];
  for (const p of proposals) {
    if (incRev !== null && rev(p.incidentRevision) !== null && rev(p.incidentRevision)! < incRev) {
      const label = p.decision === 'reject'
        ? tr('từ chối đề xuất', 'proposal rejected')
        : p.decision === 'approve'
          ? tr('duyệt đề xuất', 'proposal approved')
          : phaseText(p.status, tr);
      priorItems.push(`rev ${p.incidentRevision}: ${label}`);
    }
  }
  for (const a of actions) {
    if (incRev !== null && rev(a.incidentRevision) !== null && rev(a.incidentRevision)! < incRev) {
      priorItems.push(`rev ${a.incidentRevision}: ${phaseText(a.phase ?? a.outcome, tr)}`);
    }
  }
  return priorItems.length ? priorItems.join(' · ') : null;
}

function summarizeReceiptFacts(actions: VerificationActionItem[], tr: Tr): string | null {
  const labels: Record<string, [string, string, string?]> = {
    'kubernetes.memory_limit': ['Bộ nhớ', 'Memory'],
    'kubernetes.ready_replicas': ['Pod sẵn sàng', 'Ready pods'],
    'kubernetes.restart_count': ['Số lần restart', 'Restarts'],
    'state.successful_probes': ['Số lần kiểm tra', 'Checks passed'],
    'stable_probe_seconds': ['Thời gian ổn định', 'Stable duration', 's'],
  };
  const picked: string[] = [];
  for (const a of actions) {
    for (const [k, v] of a.facts ?? []) {
      const spec = labels[k];
      if (!spec || SECRET_RE.test(k)) continue;
      const unitSuffix = spec[2] ? tr(' giây', ' s') : '';
      picked.push(`${tr(spec[0], spec[1])}: ${v}${unitSuffix}`);
    }
  }
  return picked.length ? `${picked.join(' · ')}.` : null;
}

export function renderVerificationHtml(record: VerificationRecord): string {
  const isEn = record.locale === 'en';
  const lang = isEn ? 'en' : 'vi';
  const tr: Tr = (vi, en) => (isEn ? en : vi);
  const unmeasured = tr('Chưa đo', 'Not measured');
  const unrecorded = tr('Chưa ghi nhận', 'Not recorded');
  const missingEv = tr('Thiếu bằng chứng', 'Missing evidence');
  const incId = txt(record.incident.id, 256) ?? '';
  const incRev = rev(record.incident.revision);

  const byRevDesc = (a: { incidentRevision: number | null }, b: { incidentRevision: number | null }) =>
    (rev(b.incidentRevision) ?? -1) - (rev(a.incidentRevision) ?? -1);

  const proposals = record.proposals
    .filter((p) => inRevisionWindow(incId, incRev, p.incidentId, rev(p.incidentRevision)))
    .sort(byRevDesc);
  const actions = record.actions
    .filter((a) => inRevisionWindow(incId, incRev, a.incidentId, rev(a.incidentRevision)))
    .sort(byRevDesc);
  const dropped = (record.proposals.length - proposals.length) + (record.actions.length - actions.length);

  const pairedKeys = new Set(proposals.map((p) => pairKey(p.proposalId, rev(p.incidentRevision))));
  const actionsByPair = new Map<string, VerificationActionItem[]>();
  const standaloneActions: VerificationActionItem[] = [];
  for (const a of actions) {
    const key = a.proposalId ? pairKey(a.proposalId, rev(a.incidentRevision)) : '';
    if (key && pairedKeys.has(key)) {
      const list = actionsByPair.get(key) ?? [];
      list.push(a);
      actionsByPair.set(key, list);
    } else {
      standaloneActions.push(a);
    }
  }

  const banners: Record<VerificationSourceMode, [string, string, string]> = {
    live: ['live', tr('DỮ LIỆU ĐÃ GHI (LIVE)', 'RECORDED LIVE DATA'), tr('Trích xuất các trường đã chọn theo đúng incident ID và revision.', 'Selected fields bound to incident ID and revision.')],
    demo: ['demo', tr('DỮ LIỆU MÔ PHỎNG (DEMO)', 'SIMULATED DEMO DATA'), tr('Xuất từ dữ liệu mô phỏng trên trình duyệt.', 'Generated from in-browser simulation data.')],
    'published-receipt': ['receipt', tr('BIÊN NHẬN ĐÃ CÔNG BỐ', 'PUBLISHED RECEIPT'), tr('Trích xuất từ tệp biên nhận đã công bố; trường thiếu được giữ chưa đo.', 'Extracted from a published receipt artifact; missing fields stay unmeasured.')],
  };
  const [tone, badge, note] = banners[record.sourceMode];
  const rcaLabels: Record<VerificationRcaStatus, string> = {
    qualified: tr('Đã xác minh điều kiện RCA', 'RCA qualification recorded'),
    abstained: tr('RCA chưa kết luận (abstained)', 'RCA abstained'),
    unknown: tr('Chưa xác minh điều kiện RCA', 'RCA qualification unknown'),
    not_provided: unrecorded,
  };
  const mttrText = num(record.timings.mttrMin) !== null
    ? `${fmtNum(record.timings.mttrMin!, 1, lang)} ${tr('phút', 'min')}`
    : record.incident.status && record.incident.status !== 'recovered'
      ? tr('Đang mở', 'Open')
      : unmeasured;

  const comp = record.completeness;
  const compHtml = comp
    ? `<div class="comp">${fieldGrid([
        [tr('Hồ sơ chi tiết', 'Detail record'), completenessLabel(comp.detail, !incId, tr)],
        [tr('Danh sách đề xuất', 'Proposals feed'), completenessLabel(comp.proposals, proposals.length === 0, tr)],
        [tr('Lịch sử thực thi', 'Actions feed'), completenessLabel(comp.actions, actions.length === 0, tr)],
      ], unrecorded)}</div>`
    : '';

  const currentProposals = proposals.filter((p) => rev(p.incidentRevision) === incRev);
  const currentActions = actions.filter((a) => rev(a.incidentRevision) === incRev);
  const priorHistory = summarizePriorHistory(incRev, proposals, actions, tr);
  const safeRcaService = sanitizeServiceToken(record.rca.service, record.sourceMode);
  const receiptFigures = record.sourceMode === 'published-receipt' ? summarizeReceiptFacts(actions, tr) : null;
  const heading = record.sourceMode === 'live'
    ? safeLiveHeading(record, tr, isEn)
    : (txt(record.incident.title, 240) ?? tr('Hồ sơ sự cố', 'Incident Record'));
  const rcaSupportCount = record.evidence.filter((e) => e.supportsRca === true).length;
  const hasChecks = currentActions.some((a) => (a.verificationChecks?.length ?? 0) > 0);
  const currentVerifiedSummary = currentActions.find((a) => a.verificationSummary)?.verificationSummary ?? null;
  const recoveryText = receiptFigures
    ? `${currentVerifiedSummary ? `${currentVerifiedSummary} ` : ''}${receiptFigures}`
    : hasChecks
      ? tr('Có bảng kiểm chứng sau khắc phục ở revision hiện tại.', 'Recorded post-remediation verification table at current revision.')
      : currentVerifiedSummary
        ? currentVerifiedSummary
        : comp?.actions === 'unavailable'
          ? tr('Không tải được dữ liệu thực thi/xác minh.', 'Execution/verification feed unavailable.')
          : comp?.actions === 'loading'
            ? tr('Đang tải dữ liệu thực thi/xác minh.', 'Execution/verification feed loading.')
            : record.incident.status === 'recovered'
              ? tr('Chưa ghi nhận kiểm chứng SLO chi tiết.', 'No detailed SLO verification checks recorded.')
              : tr('Chưa có bằng chứng phục hồi hoàn tất.', 'Recovery verification not yet recorded.');

  const summaryPairs: [string, string | null | undefined][] = [
    [tr('Chuyện gì xảy ra', 'What happened'), `${heading} · ${rcaLabels[record.rca.qualification]}${safeRcaService ? ` (${safeRcaService})` : ''}`],
    [tr('Quyết định hiện tại', 'Current decision'), summarizeDecision(incRev, record.incident.status, currentProposals, currentActions, comp, tr)],
    ...(priorHistory ? [[tr('Lịch sử revision trước', 'Prior revision history'), priorHistory] as [string, string]] : []),
    [tr('Bằng chứng phục hồi', 'Recovery evidence'), recoveryText],
    [tr('Phần còn thiếu / độ đầy đủ', 'Missing / completeness'), `${record.evidence.length} ${tr('bằng chứng', 'evidence')} (${rcaSupportCount} ${tr('hỗ trợ RCA', 'supporting RCA')}) · ${mttrText === unmeasured ? tr('MTTR chưa đo', 'MTTR unmeasured') : `MTTR: ${mttrText}`}`],
  ];

  const summaryHtml = `${fieldGrid(summaryPairs, unrecorded)}
  <p class="glossary"><strong>${escapeHtml(tr('Chú giải & đơn vị', 'Glossary & units'))}:</strong>
  RCA (${escapeHtml(tr('Phân tích nguyên nhân gốc, điểm 0–1', 'Root Cause Analysis, score 0–1'))}) ·
  SLO (${escapeHtml(tr('Mục tiêu chất lượng dịch vụ', 'Service Level Objective'))}) ·
  MTTD (${escapeHtml(tr('Thời gian phát hiện, phút', 'Time to Detect, min'))}) ·
  MTTI (${escapeHtml(tr('Thời gian điều tra, phút', 'Time to Investigate, min'))}) ·
  MTTR (${escapeHtml(tr('Thời gian phục hồi, phút', 'Time to Resolve, min'))}) ·
  ${escapeHtml(tr('Múi giờ: giữ nguyên dấu thời gian gốc (UTC nếu hậu tố Z).', 'Timezone: original timestamps preserved (UTC when suffixed Z).'))}</p>`;

  const reasonCodes = (record.rca.reasonCodes ?? []).filter((c) => typeof c === 'string' && SAFE_CODE_RE.test(c));
  const reasonsHtml = reasonCodes.length
    ? `<h3>${escapeHtml(tr('Lý do trạng thái RCA', 'RCA status reasons'))}</h3><ul>${reasonCodes.map((code) => {
        const normalized = code.toLowerCase().replace(/-/g, '_');
        const mapped = REASON_CODE_LABELS[normalized];
        return `<li>${escapeHtml(mapped ? mapped[isEn ? 1 : 0] : `${tr('Mã lý do', 'Reason code')}: ${code}`)}</li>`;
      }).join('')}</ul>`
    : record.rca.qualification === 'abstained'
      ? `<p class="muted">${escapeHtml(tr('Chưa ghi nhận mã lý do abstain.', 'No abstain reason code recorded.'))}</p>`
      : '';

  const rcaHtml = fieldGrid([
    [tr('Trạng thái RCA', 'RCA status'), rcaLabels[record.rca.qualification]],
    [tr('Dịch vụ nghi ngờ', 'Suspected service'), safeRcaService],
  ], unrecorded) + '<div style="height:8px"></div>' + fieldGrid([
    [tr('Điểm RCA (0–1)', 'RCA score (0–1)'), unit(record.rca.score) !== null ? fmtNum(record.rca.score!, 2, lang) : null],
    [tr('Độ phủ (0–1)', 'Coverage (0–1)'), unit(record.rca.coverage) !== null ? fmtNum(record.rca.coverage!, 2, lang) : null],
  ], unmeasured) + reasonsHtml + (record.rca.resourceVerifiedOom != null
    ? `<h3>${escapeHtml(tr('Bằng chứng tài nguyên Kubernetes', 'Kubernetes resource evidence'))}</h3><p>${escapeHtml(record.rca.resourceVerifiedOom
      ? tr('OOM có bằng chứng termination từ Kubernetes.', 'OOM supported by Kubernetes termination evidence.')
      : tr('Chưa xác lập RCA OOM từ bằng chứng termination.', 'OOM RCA not established from termination evidence.'))}</p>`
    : '') + (record.sourceMode !== 'live' && record.rca.resourceFacts?.length
      ? `<ul>${record.rca.resourceFacts.map((f) => sanitizeDemoText(f, tr)).filter((f): f is string => Boolean(f)).map((f) => `<li>${escapeHtml(f)}</li>`).join('')}</ul>`
      : '');

  const evidenceSummary = (e: VerificationEvidenceItem): string => {
    if (record.sourceMode === 'live') {
      const cat = CATEGORY_LABELS[e.category.toLowerCase()];
      return cat ? cat[isEn ? 1 : 0] : tr('Tín hiệu bằng chứng đã ghi nhận', 'Recorded evidence signal');
    }
    if (record.sourceMode === 'published-receipt') return unrecorded;
    return sanitizeDemoText(e.fact, tr) ?? unrecorded;
  };

  const evidenceHtml = record.evidence.length
    ? table(
        [tr('Loại', 'Type'), tr('Dịch vụ', 'Service'), tr('Tóm tắt có cấu trúc', 'Structured summary'), tr('Hỗ trợ RCA', 'Supports RCA'), tr('Thời điểm', 'Observed')],
        record.evidence.map((e) => [
          `<span class="chip">${escapeHtml(e.category)}</span>`,
          escapeHtml(e.service),
          escapeHtml(evidenceSummary(e)),
          escapeHtml(e.supportsRca === true ? tr('Có', 'Yes') : e.supportsRca === false ? tr('Không', 'No') : unrecorded),
          `<span class="mono">${escapeHtml(txt(e.observedAt, 128) ?? unrecorded)}</span>`,
        ]),
      )
    : `<p class="muted">${escapeHtml(missingEv)}</p>`;

  const renderRevBadge = (itemRev: number | null) => {
    const label = itemRev !== null ? `rev ${itemRev}` : tr('Chưa ghi nhận rev', 'Rev not recorded');
    const prior = incRev !== null && itemRev !== null && itemRev < incRev;
    return `<span class="chip${prior ? ' prior' : ''}">${escapeHtml(prior ? `${label} · ${tr('Revision trước', 'Prior revision')}` : label)}</span>`;
  };

  const renderAction = (a: VerificationActionItem) => {
    const steps = a.milestones?.length
      ? `<ol class="tl">${a.milestones.map((m) =>
        `<li><strong>${escapeHtml(m.stage)}</strong>${m.status ? ` · <span class="chip">${escapeHtml(m.status)}</span>` : ''}${m.at ? ` · <span class="mono">${escapeHtml(m.at)}</span>` : ''}</li>`).join('')}</ol>`
      : '';
    const checks = a.verificationChecks?.length
      ? table(
          [tr('Chỉ số', 'Metric'), tr('Trước', 'Before'), tr('Sau', 'After'), tr('Ngưỡng', 'Target'), tr('Đạt', 'Pass')],
          a.verificationChecks.map((c) => [
            escapeHtml(c.metric),
            escapeHtml(c.before ?? unmeasured),
            escapeHtml(c.after ?? unmeasured),
            escapeHtml(c.target ?? unmeasured),
            escapeHtml(c.passed === true ? tr('Đạt', 'Pass') : c.passed === false ? tr('Không đạt', 'Fail') : unmeasured),
          ]),
        )
      : '';
    return `<div class="sub">${renderRevBadge(rev(a.incidentRevision))}${fieldGrid([
      ['Phase', a.phase ?? null],
      [tr('Kết quả', 'Outcome'), a.outcome ?? null],
      ['Dispatches', num(a.dispatches) !== null ? String(a.dispatches) : null],
      [tr('Thời điểm ghi', 'Recorded at'), txt(a.recordedAt, 128)],
    ], unrecorded)}${steps}${a.verificationSummary ? `<p>${escapeHtml(a.verificationSummary)}</p>` : ''}${checks}</div>`;
  };

  const decisionHtml = (proposals.length
    ? proposals.map((p) => {
        const pRev = rev(p.incidentRevision);
        const linked = actionsByPair.get(pairKey(p.proposalId, pRev)) ?? [];
        const pBlock = `${renderRevBadge(pRev)}${fieldGrid([
          ['Runbook', p.runbookId ?? null],
          [tr('Trạng thái', 'Status'), p.status ?? null],
          [tr('Quyết định', 'Decision'), p.decision ?? null],
          [tr('Người ra quyết định', 'Decision by'), formatActor(p.approvedBy, record.sourceMode, tr)],
          [tr('Thời điểm quyết định', 'Decision at'), txt(p.approvedAt, 128)],
          [tr('Chế độ duyệt', 'Approval mode'), p.approvalMode ?? null],
          [tr('Khớp hash duyệt', 'Approval hash match'), p.approvalHashMatches == null ? null : String(p.approvalHashMatches)],
        ], unrecorded)}`;
        const aBlock = linked.length
          ? linked.map(renderAction).join('')
          : `<p class="muted">${escapeHtml(tr('Chưa có thực thi khớp cặp proposal ID và revision này.', 'No execution bound to this proposal ID and revision.'))}</p>`;
        return `<div class="group">${pBlock}${aBlock}</div>`;
      }).join('')
    : `<p class="muted">${escapeHtml(comp?.proposals === 'loading' ? tr('Đang tải danh sách đề xuất.', 'Proposals feed loading.') : comp?.proposals === 'unavailable' ? tr('Không tải được danh sách đề xuất.', 'Proposals feed unavailable.') : tr('Chưa ghi nhận đề xuất nào trong phạm vi revision này.', 'No proposal recorded within this revision scope.'))}</p>`)
    + (standaloneActions.length
      ? `<h3>${escapeHtml(tr('Thực thi độc lập (chưa gắn cùng cặp proposal ID + revision)', 'Standalone execution (not bound to matching proposal ID + revision)'))}</h3>${standaloneActions.map(renderAction).join('')}`
      : '');

  const timingHtml = fieldGrid([
    ['MTTD', num(record.timings.mttdMin) !== null ? `${fmtNum(record.timings.mttdMin!, 1, lang)} ${tr('phút', 'min')}` : null],
    ['MTTI', num(record.timings.mttiMin) !== null ? `${fmtNum(record.timings.mttiMin!, 1, lang)} ${tr('phút', 'min')}` : null],
    ['MTTR', mttrText],
    [tr('Cảnh báo sớm', 'Warning lead'), num(record.timings.warningLeadSec) !== null
      ? `${fmtLead(record.timings.warningLeadSec!)}${record.timings.warningService ? ` (${record.timings.warningService})` : ''}`
      : null],
  ], unmeasured);

  const appendixRows: [string, string][] = [
    [tr('Mã sự cố', 'Incident ID'), incId || unrecorded],
    ['Revision', incRev !== null ? `rev ${incRev}` : unrecorded],
    ...proposals.map((p): [string, string] => [`Proposal (${p.incidentRevision !== null ? `rev ${p.incidentRevision}` : 'rev?'})`, p.proposalId]),
    ...actions.map((a): [string, string] => [`Action (${a.incidentRevision !== null ? `rev ${a.incidentRevision}` : 'rev?'})`, a.actionId ?? a.proposalId ?? unrecorded]),
    ...record.evidence.map((e): [string, string] => [`Evidence ${e.id}`, sanitizeSourceRef(e.sourceRef, tr) ?? unrecorded]),
    ...actions.flatMap((a) => (a.facts ?? []).filter(([k]) => !SECRET_RE.test(k))),
  ];
  const appendixHtml = appendixRows.length ? fieldGrid(appendixRows, unrecorded) : `<p class="muted">${escapeHtml(unrecorded)}</p>`;

  const revText = incRev !== null ? `rev ${incRev}` : tr('Chưa ghi nhận revision', 'Revision not recorded');
  return `<!doctype html>
<html lang="${lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none';">
<title>${escapeHtml(`${tr('Hồ sơ kiểm chứng', 'Verification Record')} · ${heading}`)}</title>
<style>
:root{color-scheme:light;--bg:#f8fafc;--card:#fff;--ink:#0f172a;--muted:#475569;--line:#cbd5e1}
*{box-sizing:border-box}body{margin:0;font:14px/1.55 system-ui,-apple-system,sans-serif;color:var(--ink);background:var(--bg)}
main{max-width:960px;margin:0 auto;padding:18px 14px 36px}
.banner,.card,.warn,.comp{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 16px;margin-bottom:12px;overflow-wrap:anywhere}
.banner.live{background:#f0fdf4;border-color:#86efac;color:#14532d}.banner.demo{background:#fff7ed;border-color:#fdba74;color:#7c2d12}.banner.receipt{background:#eff6ff;border-color:#93c5fd;color:#1e3a8a}
.warn{background:#fffbeb;border-color:#fcd34d;color:#78350f}
h1{margin:6px 0;font-size:20px;line-height:1.3;overflow-wrap:anywhere}h2{margin:0 0 10px;font-size:15px;border-bottom:1px solid #e2e8f0;padding-bottom:6px}h3{margin:12px 0 6px;font-size:13px}
p{margin:6px 0;overflow-wrap:anywhere}.glossary{margin-top:10px;font-size:12px;color:var(--muted)}
.chip{display:inline-block;padding:2px 7px;border-radius:6px;font-size:11px;font-weight:700;background:#f1f5f9;border:1px solid var(--line);overflow-wrap:anywhere;margin-bottom:6px}
.chip.prior{background:#fffbeb;border-color:#fcd34d;color:#78350f}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px;margin:0}.field{min-width:0;padding:8px 10px;border:1px solid #e2e8f0;border-radius:8px;background:#f8fafc}
dt{font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase}dd{margin:3px 0 0;font-size:13px;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
.table-wrap{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;vertical-align:top;padding:7px 8px;border-bottom:1px solid #e2e8f0;overflow-wrap:anywhere}
th{font-size:11px;text-transform:uppercase;color:var(--muted);background:#f8fafc}.mono{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;overflow-wrap:anywhere}
.muted{color:var(--muted);font-style:italic}.group{border-top:1px dashed var(--line);padding-top:10px;margin-top:10px}.group:first-child{border-top:0;padding-top:0;margin-top:0}
.sub{margin-top:10px;padding-left:10px;border-left:3px solid #e2e8f0}.tl{margin:4px 0;padding-left:18px}footer{font-size:12px;color:var(--muted);text-align:center}
@media(max-width:600px){.grid{grid-template-columns:1fr}}@media print{body{background:#fff}main{max-width:none;padding:0}.card{break-inside:avoid}}
</style></head><body><main>
<aside class="banner ${tone}" role="note"><strong>${escapeHtml(badge)}</strong> · ${escapeHtml(note)}${record.sourceNote ? `<p>${escapeHtml(record.sourceNote)}</p>` : ''}</aside>
${compHtml}
${dropped ? `<aside class="warn" role="note">${escapeHtml(tr(`Đã loại ${dropped} bản ghi khác sự cố hoặc thuộc revision tương lai.`, `Excluded ${dropped} foreign-incident or future-revision item(s).`))}</aside>` : ''}
<header class="card"><div class="chip mono">${escapeHtml(revText)}</div>
<h1>${escapeHtml(heading)}</h1>
${fieldGrid([
  [tr('Mức độ', 'Severity'), record.incident.severity ?? null],
  [tr('Trạng thái', 'Status'), record.incident.status ?? null],
  [tr('Môi trường', 'Environment'), record.incident.environment ?? null],
  [tr('Dịch vụ', 'Services'), record.incident.services?.length ? record.incident.services.join(', ') : null],
  [tr('Phát hiện lúc', 'Detected at'), txt(record.incident.detectedAt, 128)],
  [tr('Xuất lúc', 'Exported at'), txt(record.exportedAt, 128)],
], unrecorded)}</header>
${section(tr('Tóm tắt nhanh', 'Executive Summary'), summaryHtml)}
${section(tr('RCA & Bằng chứng Kubernetes', 'RCA & Kubernetes Evidence'), rcaHtml)}
${section(tr('Bằng chứng đã ghi', 'Recorded Evidence'), evidenceHtml)}
${section(tr('Phê duyệt, Thực thi & Xác minh', 'Approval, Execution & Verification'), decisionHtml)}
${section(tr('Thời gian (Timing)', 'Timings'), timingHtml)}
${section(tr('Phụ lục kỹ thuật', 'Technical Appendix'), appendixHtml)}
<footer>${escapeHtml(tr('SentinelOps · Hồ sơ HTML UTF-8 tự chứa, mở ngoại tuyến.', 'SentinelOps · Self-contained offline UTF-8 HTML record.'))}</footer>
</main></body></html>`;
}

export function recordFromIncident(params: {
  sourceMode: 'live' | 'demo';
  locale: VerificationLocale;
  incident: Incident;
  remediation?: RemediationProposal;
  detail?: Row | null;
  proposals?: Row[] | null;
  actions?: Row[] | null;
  environment?: string | null;
  warningLeadSec?: number | null;
  warningService?: string | null;
}): VerificationRecord {
  const { sourceMode, locale, incident } = params;
  const incRev = rev(incident.revision);
  const exactDetail = params.detail?.incident_id === incident.id && params.detail?.revision === incRev ? params.detail : null;
  const rawProposals = (params.proposals ?? []).filter((r) => r?.proposal?.incident_id === incident.id && r?.proposal?.incident_revision === incRev);
  const proposals: VerificationProposalItem[] = sourceMode === 'live'
    ? rawProposals.map((r) => ({
        proposalId: String(r.proposal.proposal_id),
        incidentId: r.proposal.incident_id,
        incidentRevision: r.proposal.incident_revision,
        runbookId: r.proposal.runbook_id ?? null,
        status: r.status ?? null,
        decision: r.approval?.decision ?? null,
        approvalMode: r.approval?.approval_mode ?? null,
        approvedBy: r.approval?.approved_by ?? null,
        approvedAt: r.approval?.approved_at ?? null,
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

  const toOutcome = (phase: unknown): 'success' | 'failed' | 'running' | null =>
    phase === 'recovered' || phase === 'success' ? 'success'
      : phase === 'blocked' || phase === 'escalated' || phase === 'failed' ? 'failed'
        : phase === 'dispatching' || phase === 'verifying' || phase === 'running' ? 'running' : null;

  const actions: VerificationActionItem[] = sourceMode === 'live'
    ? [
        ...rawProposals.filter((r) => r.memory_action).map((r) => ({
          actionId: r.memory_action.action_id ?? null,
          proposalId: r.memory_action.proposal_id ?? r.proposal.proposal_id,
          incidentId: r.proposal.incident_id,
          incidentRevision: r.proposal.incident_revision,
          phase: r.memory_action.phase ?? null,
          outcome: toOutcome(r.memory_action.phase),
          dispatches: num(r.memory_action.dispatches),
          recordedAt: r.memory_action.updated_at ?? r.outcome?.recorded_at ?? null,
          verificationSummary: r.memory_action.phase === 'recovered' && r.memory_action.reason === 'stable-ready-pod-and-30s-http-success'
            ? (locale === 'en'
              ? 'Recovery evidence includes Pod Ready and HTTP healthy for 30 seconds.'
              : 'Bằng chứng phục hồi gồm Pod Ready và HTTP ổn định 30 giây.')
            : null,
          facts: [...pickFacts(r.review_change, 'review_change'), ...pickFacts(r.memory_action, 'action')],
        })),
        ...(params.actions ?? []).filter((a) => a?.incident_id === incident.id && a?.incident_revision === incRev).map((a) => {
          const v = a.verification;
          const ok = a.phase === 'recovered' && v?.status === 'telemetry_verified';
          const linked = rawProposals.find((r) => r.proposal.proposal_id === a.proposal_id);
          return {
            actionId: a.action_id ?? null,
            proposalId: a.proposal_id ?? null,
            incidentId: a.incident_id,
            incidentRevision: a.incident_revision,
            phase: a.phase ?? null,
            outcome: toOutcome(a.phase),
            recordedAt: a.updated_at ?? null,
            milestones: Array.isArray(a.history) ? a.history.map((h: Row, i: number) => ({
              stage: String(h?.phase ?? 'unknown'),
              at: txt(h?.recorded_at ?? h?.at, 128),
              status: h?.phase === 'blocked' || h?.phase === 'escalated' ? 'failed'
                : (h?.phase === 'dispatching' || h?.phase === 'verifying') && i === a.history.length - 1 && h?.phase === a.phase ? 'running' : 'done',
            })) : [],
            verificationSummary: ok ? (locale === 'en' ? 'Verified across 3 post-rollback buckets.' : 'Đã xác minh 3 bucket sau rollback.') : null,
            verificationChecks: ok && num(v?.p95_latency_ms) !== null && num(v?.error_rate) !== null ? [
              { metric: 'Payment p95', before: '—', after: `${fmtNum(v.p95_latency_ms, 2, locale)} ms`, target: 'SLO', passed: true },
              { metric: 'Payment error', before: '—', after: `${fmtNum(v.error_rate * 100, 2, locale)}%`, target: 'SLO', passed: true },
            ] : [],
            facts: [...pickFacts(linked?.review_images, 'review_images'), ...pickFacts(a, 'action')],
          };
        }),
      ]
    : params.remediation && params.remediation.incidentId === incident.id
      ? [{
          proposalId: params.remediation.id,
          incidentId: params.remediation.incidentId,
          incidentRevision: incRev,
          phase: params.remediation.status,
          outcome: toOutcome(params.remediation.status),
          milestones: params.remediation.steps.map((s) => ({ stage: `${s.order}. ${s.title}`, status: s.status })),
          verificationChecks: params.remediation.verificationChecks,
        }]
      : [];

  return {
    sourceMode,
    locale,
    exportedAt: new Date().toISOString(),
    incident: {
      id: incident.id,
      revision: incRev,
      title: incident.title,
      severity: incident.severity,
      status: incident.status,
      environment: params.environment ?? incident.environment,
      services: incident.services,
      primaryService: incident.primaryService,
      detectedAt: incident.detectedAt,
    },
    rca: {
      qualification: incident.rcaAbstained === false ? 'qualified' : incident.rcaAbstained === true ? 'abstained' : 'unknown',
      service: incident.rcaAbstained === false ? incident.suspectedRootCause : null,
      score: num(incident.rcaConfidence) !== null ? incident.rcaConfidence / 100 : null,
      coverage: num(incident.rcaCoverage) !== null ? incident.rcaCoverage / 100 : null,
      resourceVerifiedOom: incident.resourceEvidence?.verifiedOOM ?? null,
      resourceFacts: incident.resourceEvidence?.facts ?? [],
    },
    evidence: incident.evidence.map((e) => ({
      id: e.id,
      category: e.category,
      service: e.service,
      fact: e.detail || e.annotationVi,
      observedAt: e.observedAt,
      sourceRef: e.sourceRef,
      supportsRca: Boolean(e.highlight),
    })),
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

export function downloadVerificationHtml(html: string, filename: string): void {
  if (typeof Blob === 'undefined' || typeof URL?.createObjectURL !== 'function' || typeof document === 'undefined') {
    throw new Error('Browser download API is unavailable');
  }
  const url = URL.createObjectURL(new Blob([html], { type: 'text/html;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.rel = 'noopener';
  link.style.display = 'none';
  document.body.appendChild(link);
  try { link.click(); } finally { link.remove(); window.setTimeout(() => URL.revokeObjectURL(url), 1000); }
}
