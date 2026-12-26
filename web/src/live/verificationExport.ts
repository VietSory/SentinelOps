// Pure offline HTML verification record renderer (no runtime imports: Vite & Node 24 load directly).
import type { Incident, RemediationProposal, VerificationCheck } from '../types/sentinelops';

export type VerificationSourceMode = 'live' | 'demo' | 'published-receipt';
export type VerificationLocale = 'vi' | 'en';
export type VerificationRcaStatus = 'qualified' | 'abstained' | 'unknown' | 'not_provided';

export interface VerificationEvidenceItem {
  id: string;
  category: string;
  service: string;
  fact: string;
  observedAt?: string | null;
  sourceRef?: string | null;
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
const ESC: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const SECRET_RE = /(?:token|secret|password|authorization|cookie|credential|api[-_]?key|dsn)/i;
const SAFE_K8S_KEYS = [
  'deployment', 'deployment_uid', 'generation', 'memory', 'memory_limit',
  'current_memory_limit', 'target_memory_limit', 'oom', 'fresh_oom',
  'oom_finished_at', 'observed_at', 'pod_uid', 'verified_pod_uid',
  'ready', 'ready_replicas', 'restart_count', 'image_unchanged',
  'current_image', 'rollback_image', 'template_sha256',
  'healthy_since', 'last_good_probe_at', 'successful_probes',
  'stable_probe_seconds', 'updated_at', 'finalized',
] as const;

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
const sameScope = (id: string, revision: number | null, itemId: string, itemRev: number | null) =>
  Boolean(id) && itemId === id && revision === itemRev;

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

function section(title: string, body: string): string {
  return `<section class="card"><h2>${escapeHtml(title)}</h2>${body}</section>`;
}

function fieldGrid(pairs: [string, string | null | undefined][], fallback: string): string {
  return `<dl class="grid">${pairs.map(([k, v]) =>
    `<div class="field"><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v ?? fallback)}</dd></div>`).join('')}</dl>`;
}

function table(headers: string[], rows: string[][]): string {
  return `<div class="table-wrap"><table><thead><tr>${headers.map((h) =>
    `<th>${escapeHtml(h)}</th>`).join('')}</tr></thead><tbody>${rows.map((r) =>
    `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}

function renderActionBlock(
  action: VerificationActionItem,
  tr: (vi: string, en: string) => string,
  missing: string,
): string {
  const head: [string, string | null | undefined][] = [
    [tr('Mã thực thi', 'Action ID'), action.actionId ?? null],
    [tr('Mã đề xuất liên kết', 'Linked proposal ID'), action.proposalId ?? null],
    ['Phase', action.phase ?? null],
    [tr('Kết quả', 'Outcome'), action.outcome ?? null],
    ['Dispatches', action.dispatches !== null && action.dispatches !== undefined ? String(action.dispatches) : null],
    [tr('Thời điểm ghi', 'Recorded at'), action.recordedAt ?? null],
  ];
  const steps = action.milestones?.length
    ? `<h3>${escapeHtml(tr('Mốc thực thi', 'Execution milestones'))}</h3><ol class="tl">${action.milestones.map((m) =>
      `<li><strong>${escapeHtml(m.stage)}</strong>${m.status ? ` · <span class="chip">${escapeHtml(m.status)}</span>` : ''}${m.at ? ` · <span class="mono">${escapeHtml(m.at)}</span>` : ''}</li>`).join('')}</ol>`
    : '';
  const facts = action.facts?.filter(([k]) => !SECRET_RE.test(k));
  const factsHtml = facts?.length
    ? `<h3>${escapeHtml(tr('Dữ kiện Kubernetes đã chọn', 'Selected Kubernetes facts'))}</h3>${fieldGrid(facts, missing)}`
    : '';
  const checks = action.verificationChecks?.length
    ? table(
        [tr('Chỉ số', 'Metric'), tr('Trước', 'Before'), tr('Sau', 'After'), tr('Ngưỡng', 'Target'), tr('Đạt', 'Pass')],
        action.verificationChecks.map((c) => [
          escapeHtml(c.metric),
          escapeHtml(c.before ?? missing),
          escapeHtml(c.after ?? missing),
          escapeHtml(c.target ?? missing),
          escapeHtml(c.passed === true ? tr('Đạt', 'Pass') : c.passed === false ? tr('Không đạt', 'Fail') : missing),
        ]),
      )
    : '';
  const verify = action.verificationSummary || checks
    ? `<h3>${escapeHtml(tr('Xác minh sau khắc phục', 'Post-action verification'))}</h3>${action.verificationSummary ? `<p>${escapeHtml(action.verificationSummary)}</p>` : ''}${checks}`
    : '';
  return `<div class="sub">${fieldGrid(head, missing)}${steps}${factsHtml}${verify}</div>`;
}

export function renderVerificationHtml(record: VerificationRecord): string {
  const isEn = record.locale === 'en';
  const lang = isEn ? 'en' : 'vi';
  const tr = (vi: string, en: string) => (isEn ? en : vi);
  const unmeasured = tr('Chưa đo', 'Not measured');
  const missingEv = tr('Thiếu bằng chứng', 'Missing evidence');
  const incId = txt(record.incident.id, 256) ?? '';
  const incRev = rev(record.incident.revision);

  const proposals = record.proposals.filter((p) => sameScope(incId, incRev, p.incidentId, rev(p.incidentRevision)));
  const actions = record.actions.filter((a) => sameScope(incId, incRev, a.incidentId, rev(a.incidentRevision)));
  const dropped = (record.proposals.length - proposals.length) + (record.actions.length - actions.length);

  const pairedIds = new Set(proposals.map((p) => p.proposalId));
  const actionsByProposal = new Map<string, VerificationActionItem[]>();
  const standaloneActions: VerificationActionItem[] = [];
  for (const a of actions) {
    if (a.proposalId && pairedIds.has(a.proposalId)) {
      const list = actionsByProposal.get(a.proposalId) ?? [];
      list.push(a);
      actionsByProposal.set(a.proposalId, list);
    } else {
      standaloneActions.push(a);
    }
  }

  const banners: Record<VerificationSourceMode, [string, string, string]> = {
    live: ['live', tr('DỮ LIỆU ĐÃ GHI (LIVE)', 'RECORDED LIVE DATA'), tr('Trích xuất các trường đã chọn theo đúng incident ID và revision. Không xuất raw logs, AI narrative hoặc lý do phê duyệt tự do.', 'Exports selected fields bound to incident ID and revision. Does not export raw logs, AI narrative, or free-form approval reasons.')],
    demo: ['demo', tr('DỮ LIỆU MÔ PHỎNG (DEMO)', 'SIMULATED DEMO DATA'), tr('Xuất từ mô phỏng trình duyệt. Không phải bằng chứng sự cố thật.', 'Generated from in-browser simulation data. Not evidence of a real incident.')],
    'published-receipt': ['receipt', tr('BIÊN NHẬN ĐÃ CÔNG BỐ', 'PUBLISHED RECEIPT'), tr('Trích xuất từ tệp biên nhận đã công bố. Trường thiếu (revision, RCA, timing) được giữ chưa đo.', 'Extracted from a published receipt artifact. Missing fields (revision, RCA, timings) remain unmeasured.')],
  };
  const [tone, badge, note] = banners[record.sourceMode];
  const rcaLabels: Record<VerificationRcaStatus, string> = {
    qualified: tr('Đã xác minh điều kiện RCA', 'RCA qualification recorded'),
    abstained: tr('RCA chưa kết luận (abstained)', 'RCA abstained'),
    unknown: tr('Chưa xác minh điều kiện RCA', 'RCA qualification unknown'),
    not_provided: missingEv,
  };
  const mttrText = num(record.timings.mttrMin) !== null
    ? `${fmtNum(record.timings.mttrMin!, 1, record.locale)} ${tr('phút', 'min')}`
    : record.incident.status && record.incident.status !== 'recovered'
      ? tr('Đang mở', 'Open')
      : unmeasured;

  const rcaHtml = fieldGrid([
    [tr('Trạng thái RCA', 'RCA status'), rcaLabels[record.rca.qualification]],
    [tr('Dịch vụ nghi ngờ', 'Suspected service'), txt(record.rca.service, 120)],
    [tr('Điểm RCA (0–1)', 'RCA score (0–1)'), unit(record.rca.score) !== null ? fmtNum(record.rca.score!, 2, record.locale) : null],
    [tr('Độ phủ (0–1)', 'Coverage (0–1)'), unit(record.rca.coverage) !== null ? fmtNum(record.rca.coverage!, 2, record.locale) : null],
  ], missingEv) + (record.rca.resourceVerifiedOom != null || record.rca.resourceFacts?.length
    ? `<h3>${escapeHtml(tr('Bằng chứng Kubernetes OOM', 'Kubernetes OOM evidence'))}</h3><p>${escapeHtml(record.rca.resourceVerifiedOom
      ? tr('OOM có bằng chứng termination từ Kubernetes.', 'OOM supported by Kubernetes termination evidence.')
      : tr('Chưa xác lập RCA OOM từ bằng chứng termination.', 'OOM RCA not established from termination evidence.'))}</p>${record.rca.resourceFacts?.length
      ? `<ul>${record.rca.resourceFacts.map((f) => `<li>${escapeHtml(f)}</li>`).join('')}</ul>`
      : `<p class="muted">${escapeHtml(missingEv)}</p>`}`
    : '');

  const evidenceHtml = record.evidence.length
    ? table(
        [tr('Mã / Loại', 'ID / Type'), tr('Dịch vụ', 'Service'), tr('Nội dung', 'Fact'), tr('Thời điểm', 'Observed'), tr('Nguồn', 'Source')],
        record.evidence.map((e) => [
          `<span class="mono">${escapeHtml(e.id)}</span><br><span class="chip">${escapeHtml(e.category)}</span>`,
          escapeHtml(e.service),
          escapeHtml(txt(e.fact, 500) ?? missingEv),
          `<span class="mono">${escapeHtml(txt(e.observedAt, 128) ?? unmeasured)}</span>`,
          `<span class="mono">${escapeHtml(txt(e.sourceRef, 300) ?? tr('Thiếu nguồn', 'Source missing'))}</span>`,
        ]),
      )
    : `<p class="muted">${escapeHtml(missingEv)}</p>`;

  const decisionHtml = (proposals.length
    ? proposals.map((p) => {
        const linked = actionsByProposal.get(p.proposalId) ?? [];
        const pBlock = fieldGrid([
          [tr('Mã đề xuất', 'Proposal ID'), p.proposalId],
          ['Runbook', p.runbookId ?? null],
          [tr('Trạng thái', 'Status'), p.status ?? null],
          [tr('Quyết định', 'Decision'), p.decision ?? null],
          [tr('Người ra quyết định', 'Decision by'), p.approvedBy ?? null],
          [tr('Thời điểm quyết định', 'Decision at'), p.approvedAt ?? null],
          [tr('Chế độ duyệt', 'Approval mode'), p.approvalMode ?? null],
          [tr('Khớp hash duyệt', 'Approval hash match'), p.approvalHashMatches == null ? null : String(p.approvalHashMatches)],
        ], unmeasured);
        const aBlock = linked.length
          ? linked.map((a) => renderActionBlock(a, tr, unmeasured)).join('')
          : `<p class="muted">${escapeHtml(tr('Chưa có thực thi khớp mã đề xuất này.', 'No execution bound to this proposal ID.'))}</p>`;
        return `<div class="group">${pBlock}${aBlock}</div>`;
      }).join('')
    : `<p class="muted">${escapeHtml(tr('Không có đề xuất khớp incident/revision này.', 'No proposal matches this incident/revision.'))}</p>`)
    + (standaloneActions.length
      ? `<h3>${escapeHtml(tr('Thực thi độc lập (không gắn cùng proposal_id)', 'Standalone execution (no matching proposal_id)'))}</h3>${standaloneActions.map((a) => renderActionBlock(a, tr, unmeasured)).join('')}`
      : '');

  const timingHtml = fieldGrid([
    ['MTTD', num(record.timings.mttdMin) !== null ? `${fmtNum(record.timings.mttdMin!, 1, record.locale)} ${tr('phút', 'min')}` : null],
    ['MTTI', num(record.timings.mttiMin) !== null ? `${fmtNum(record.timings.mttiMin!, 1, record.locale)} ${tr('phút', 'min')}` : null],
    ['MTTR', mttrText],
    [tr('Cảnh báo sớm', 'Warning lead'), num(record.timings.warningLeadSec) !== null
      ? `${fmtLead(record.timings.warningLeadSec!)}${record.timings.warningService ? ` (${record.timings.warningService})` : ''}`
      : null],
  ], unmeasured);

  const revText = incRev !== null ? `rev ${incRev}` : tr('Chưa có revision', 'Revision not recorded');
  return `<!doctype html>
<html lang="${lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none';">
<title>${escapeHtml(`${tr('Hồ sơ kiểm chứng', 'Verification Record')} · ${incId}`)}</title>
<style>
:root{color-scheme:light;--bg:#f8fafc;--card:#fff;--ink:#0f172a;--muted:#475569;--line:#cbd5e1}
*{box-sizing:border-box}body{margin:0;font:14px/1.55 system-ui,-apple-system,sans-serif;color:var(--ink);background:var(--bg)}
main{max-width:960px;margin:0 auto;padding:20px 14px 36px}
.banner,.card,.warn{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:14px;overflow-wrap:anywhere}
.banner.live{background:#f0fdf4;border-color:#86efac;color:#14532d}.banner.demo{background:#fff7ed;border-color:#fdba74;color:#7c2d12}.banner.receipt{background:#eff6ff;border-color:#93c5fd;color:#1e3a8a}
.warn{background:#fffbeb;border-color:#fcd34d;color:#78350f}
h1{margin:6px 0;font-size:20px;line-height:1.3;overflow-wrap:anywhere}h2{margin:0 0 10px;font-size:15px;border-bottom:1px solid #e2e8f0;padding-bottom:6px}h3{margin:12px 0 6px;font-size:13px}
p{margin:6px 0;overflow-wrap:anywhere}.chip{display:inline-block;padding:2px 7px;border-radius:6px;font-size:11px;font-weight:700;background:#f1f5f9;border:1px solid var(--line);overflow-wrap:anywhere}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:8px;margin:0}.field{min-width:0;padding:8px 10px;border:1px solid #e2e8f0;border-radius:8px;background:#f8fafc}
dt{font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase}dd{margin:3px 0 0;font-size:13px;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
.table-wrap{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;vertical-align:top;padding:7px 8px;border-bottom:1px solid #e2e8f0;overflow-wrap:anywhere}
th{font-size:11px;text-transform:uppercase;color:var(--muted);background:#f8fafc}.mono{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;overflow-wrap:anywhere}
.muted{color:var(--muted);font-style:italic}.group{border-top:1px dashed var(--line);padding-top:10px;margin-top:10px}.group:first-child{border-top:0;padding-top:0;margin-top:0}
.sub{margin-top:10px;padding-left:10px;border-left:3px solid #e2e8f0}.tl{margin:4px 0;padding-left:18px}footer{font-size:12px;color:var(--muted);text-align:center}
@media(max-width:600px){.grid{grid-template-columns:1fr}}@media print{body{background:#fff}main{max-width:none;padding:0}.card{break-inside:avoid}}
</style></head><body><main>
<aside class="banner ${tone}" role="note"><strong>${escapeHtml(badge)}</strong> · ${escapeHtml(note)}${record.sourceNote ? `<p>${escapeHtml(record.sourceNote)}</p>` : ''}</aside>
${dropped ? `<aside class="warn" role="note">${escapeHtml(tr(`Đã loại ${dropped} bản ghi lệch incident/revision.`, `Excluded ${dropped} mismatched incident/revision item(s).`))}</aside>` : ''}
<header class="card"><div class="chip mono">${escapeHtml(`${incId} · ${revText}`)}</div>
<h1>${escapeHtml(txt(record.incident.title, 240) ?? incId)}</h1>
${fieldGrid([
  [tr('Mức độ', 'Severity'), record.incident.severity ?? null],
  [tr('Trạng thái', 'Status'), record.incident.status ?? null],
  [tr('Môi trường', 'Environment'), record.incident.environment ?? null],
  [tr('Dịch vụ', 'Services'), record.incident.services?.length ? record.incident.services.join(', ') : null],
  [tr('Phát hiện lúc', 'Detected at'), txt(record.incident.detectedAt, 128)],
  [tr('Xuất lúc', 'Exported at'), txt(record.exportedAt, 128)],
], unmeasured)}</header>
${section(tr('1. RCA & Bằng chứng Kubernetes', '1. RCA & Kubernetes Evidence'), rcaHtml)}
${section(tr('2. Bằng chứng đã ghi', '2. Recorded Evidence'), evidenceHtml)}
${section(tr('3. Phê duyệt, Thực thi & Xác minh', '3. Approval, Execution & Verification'), decisionHtml)}
${section(tr('4. Thời gian (Timing)', '4. Timings'), timingHtml)}
<footer>${escapeHtml(tr('SentinelOps · HTML UTF-8 ngoại tuyến, không JS hay tài nguyên ngoài.', 'SentinelOps · Offline self-contained UTF-8 HTML, no JS or external assets.'))}</footer>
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
              ? 'Verified Pod Ready and HTTP healthy for 30 seconds (not an SLO verification).'
              : 'Đã xác minh Pod Ready và HTTP ổn định 30 giây (không phải xác minh SLO).')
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
