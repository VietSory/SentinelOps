// Pure verification record exporter (no imports: node --test and offline tools load this directly).

export type VerificationSourceMode = 'live' | 'demo' | 'offline-receipt';
export type VerificationLocale = 'vi' | 'en';
export type VerificationRcaQualification = 'qualified' | 'abstained' | 'unknown' | 'not_provided';

export interface VerificationEvidenceEntry {
  id: string;
  category: string;
  service: string;
  title: string;
  fact: string;
  observedAt?: string | null;
  sourceRef?: string | null;
  highlighted?: boolean;
}

export interface VerificationMilestone {
  stage: string;
  at?: string | null;
  detail?: string | null;
  status?: 'done' | 'running' | 'failed' | 'pending' | 'recorded' | null;
}

export interface VerificationCheckEntry {
  metric: string;
  before?: string | null;
  after?: string | null;
  target?: string | null;
  passed?: boolean | null;
}

export interface VerificationFact {
  label: string;
  value: string;
}

export interface VerificationProposalInput {
  incidentId: string;
  incidentRevision?: number | null;
  proposalId?: string | null;
  runbookId?: string | null;
  runbookName?: string | null;
  status?: string | null;
  approvalMode?: string | null;
  approvalHashMatches?: boolean | null;
  approvedBy?: string | null;
  approvedAt?: string | null;
  decisionReason?: string | null;
  summary?: string | null;
}

export interface VerificationExecutionInput {
  incidentId: string;
  incidentRevision?: number | null;
  phase?: string | null;
  outcome?: 'success' | 'failed' | 'running' | null;
  reason?: string | null;
  dispatches?: number | null;
  recordedAt?: string | null;
  milestones?: VerificationMilestone[];
  verificationSummary?: string | null;
  verificationChecks?: VerificationCheckEntry[];
  kubernetesFacts?: VerificationFact[];
}

export interface VerificationReportInput {
  sourceMode: VerificationSourceMode;
  locale: VerificationLocale;
  exportedAt?: string | null;
  sourceNote?: string | null;
  incident: {
    id: string;
    revision?: number | null;
    title?: string | null;
    summary?: string | null;
    severity?: string | null;
    status?: string | null;
    environment?: string | null;
    affectedServices?: string[];
    primaryService?: string | null;
    detectedAt?: string | null;
    startedAt?: string | null;
  };
  rca?: {
    qualification?: VerificationRcaQualification;
    suspectedService?: string | null;
    score?: number | null;
    coverage?: number | null;
    reason?: string | null;
    aiSummary?: string | null;
    aiState?: string | null;
    resourceVerifiedOom?: boolean | null;
    resourceFacts?: string[];
  } | null;
  evidence?: VerificationEvidenceEntry[];
  warningLeadSeconds?: number | null;
  warningService?: string | null;
  warningSteps?: { key: string; at: string; secondsFromPrevious?: number | null }[];
  proposal?: VerificationProposalInput | null;
  execution?: VerificationExecutionInput | null;
  timings?: {
    mttdMin?: number | null;
    mttiMin?: number | null;
    mttrMin?: number | null;
  } | null;
}

export interface BuiltVerificationRecord {
  sourceMode: VerificationSourceMode;
  locale: VerificationLocale;
  exportedAt: string | null;
  sourceNote: string | null;
  incident: {
    id: string;
    revision: number | null;
    title: string | null;
    summary: string | null;
    severity: string | null;
    status: string | null;
    environment: string | null;
    affectedServices: string[];
    primaryService: string | null;
    detectedAt: string | null;
    startedAt: string | null;
  };
  rca: {
    qualification: VerificationRcaQualification;
    suspectedService: string | null;
    score: number | null;
    coverage: number | null;
    reason: string | null;
    aiSummary: string | null;
    aiState: string | null;
    resourceVerifiedOom: boolean | null;
    resourceFacts: string[];
  };
  evidence: VerificationEvidenceEntry[];
  warningLeadSeconds: number | null;
  warningService: string | null;
  warningSteps: { key: string; at: string; secondsFromPrevious: number | null }[];
  proposal: VerificationProposalInput | null;
  execution: VerificationExecutionInput | null;
  timings: {
    mttdMin: number | null;
    mttiMin: number | null;
    mttrMin: number | null;
  };
  excludedMismatches: ('proposal' | 'execution')[];
}

type Row = Record<string, any>;

const HTML_ESCAPES: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
};

const SECRET_KEY_RE = /(?:token|secret|password|authorization|cookie|credential|api[-_]?key|dsn)/i;
const MAX_TEXT = 1000;

export function escapeHtml(value: unknown): string {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => HTML_ESCAPES[ch]);
}

function cleanText(value: unknown, maxLength = MAX_TEXT): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  return trimmed.length > maxLength ? `${trimmed.slice(0, maxLength - 1)}…` : trimmed;
}

function finiteOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function scalarInUnitOrNull(value: unknown): number | null {
  const n = finiteOrNull(value);
  return n !== null && n >= 0 && n <= 1 ? n : null;
}

function sameIncidentAndRevision(
  targetId: string,
  targetRevision: number | null,
  itemId: string,
  itemRevision?: number | null,
): boolean {
  if (!targetId || itemId !== targetId) return false;
  const rev = typeof itemRevision === 'number' && Number.isSafeInteger(itemRevision) ? itemRevision : null;
  if (targetRevision !== null || rev !== null) {
    return targetRevision === rev;
  }
  return true;
}

function formatNumberLocale(value: number, digits: number, locale: VerificationLocale): string {
  const fixed = value.toFixed(digits);
  return locale === 'en' ? fixed : fixed.replace('.', ',');
}

function formatDurationSeconds(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  return `${Math.floor(total / 60)}m ${String(total % 60).padStart(2, '0')}s`;
}

function formatStamp(value: string | null | undefined): string | null {
  const raw = cleanText(value, 128);
  if (!raw) return null;
  const parsed = Date.parse(raw);
  if (!Number.isFinite(parsed)) return raw;
  return raw;
}

function safeFactValue(key: string, value: unknown): string | null {
  if (SECRET_KEY_RE.test(key)) return null;
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return cleanText(value, 256);
}

function collectAllowlistedFacts(
  obj: Row | null | undefined,
  fields: readonly (readonly [string, string])[],
): VerificationFact[] {
  if (!obj || typeof obj !== 'object') return [];
  const facts: VerificationFact[] = [];
  for (const [key, label] of fields) {
    if (!(key in obj)) continue;
    const formatted = safeFactValue(key, obj[key]);
    if (formatted !== null) facts.push({ label, value: formatted });
  }
  return facts;
}

export function sanitizeFilename(
  incidentId: string,
  revision?: number | null,
  sourceMode: VerificationSourceMode = 'live',
): string {
  const safeId = (incidentId || 'incident').replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 80) || 'incident';
  const revPart = typeof revision === 'number' && Number.isSafeInteger(revision) ? `rev${revision}` : 'rev-unknown';
  const modeSuffix = sourceMode === 'demo' ? '-demo' : sourceMode === 'offline-receipt' ? '-receipt' : '';
  return `sentinelops-${safeId}-${revPart}${modeSuffix}.html`;
}

export function buildVerificationRecord(input: VerificationReportInput): BuiltVerificationRecord {
  const targetId = cleanText(input.incident?.id, 256) ?? '';
  const targetRevision =
    typeof input.incident?.revision === 'number' && Number.isSafeInteger(input.incident.revision)
      ? input.incident.revision
      : null;
  const excludedMismatches: ('proposal' | 'execution')[] = [];

  let proposal: VerificationProposalInput | null = null;
  if (input.proposal) {
    if (sameIncidentAndRevision(targetId, targetRevision, input.proposal.incidentId, input.proposal.incidentRevision)) {
      proposal = {
        incidentId: targetId,
        incidentRevision: targetRevision,
        proposalId: cleanText(input.proposal.proposalId, 160),
        runbookId: cleanText(input.proposal.runbookId, 160),
        runbookName: cleanText(input.proposal.runbookName, 200),
        status: cleanText(input.proposal.status, 64),
        approvalMode: cleanText(input.proposal.approvalMode, 64),
        approvalHashMatches: typeof input.proposal.approvalHashMatches === 'boolean' ? input.proposal.approvalHashMatches : null,
        approvedBy: cleanText(input.proposal.approvedBy, 160),
        approvedAt: formatStamp(input.proposal.approvedAt),
        decisionReason: cleanText(input.proposal.decisionReason, 600),
        summary: cleanText(input.proposal.summary, 600),
      };
    } else {
      excludedMismatches.push('proposal');
    }
  }

  let execution: VerificationExecutionInput | null = null;
  if (input.execution) {
    if (sameIncidentAndRevision(targetId, targetRevision, input.execution.incidentId, input.execution.incidentRevision)) {
      execution = {
        incidentId: targetId,
        incidentRevision: targetRevision,
        phase: cleanText(input.execution.phase, 64),
        outcome: input.execution.outcome === 'success' || input.execution.outcome === 'failed' || input.execution.outcome === 'running'
          ? input.execution.outcome
          : null,
        reason: cleanText(input.execution.reason, 600),
        dispatches: finiteOrNull(input.execution.dispatches),
        recordedAt: formatStamp(input.execution.recordedAt),
        milestones: Array.isArray(input.execution.milestones)
          ? input.execution.milestones
              .filter((m) => m && typeof m.stage === 'string' && m.stage.trim())
              .map((m) => ({
                stage: cleanText(m.stage, 120) ?? '',
                at: formatStamp(m.at),
                detail: cleanText(m.detail, 400),
                status: m.status ?? null,
              }))
          : [],
        verificationSummary: cleanText(input.execution.verificationSummary, 600),
        verificationChecks: Array.isArray(input.execution.verificationChecks)
          ? input.execution.verificationChecks
              .filter((c) => c && typeof c.metric === 'string' && c.metric.trim())
              .map((c) => ({
                metric: cleanText(c.metric, 160) ?? '',
                before: cleanText(c.before, 120),
                after: cleanText(c.after, 120),
                target: cleanText(c.target, 120),
                passed: typeof c.passed === 'boolean' ? c.passed : null,
              }))
          : [],
        kubernetesFacts: Array.isArray(input.execution.kubernetesFacts)
          ? input.execution.kubernetesFacts
              .filter((f) => f && typeof f.label === 'string' && typeof f.value === 'string' && !SECRET_KEY_RE.test(f.label))
              .map((f) => ({
                label: cleanText(f.label, 120) ?? '',
                value: cleanText(f.value, 256) ?? '',
              }))
              .filter((f) => f.label && f.value)
          : [],
      };
    } else {
      excludedMismatches.push('execution');
    }
  }

  const evidence: VerificationEvidenceEntry[] = Array.isArray(input.evidence)
    ? input.evidence
        .filter((e) => e && typeof e.fact === 'string' && e.fact.trim())
        .map((e, index) => ({
          id: cleanText(e.id, 120) ?? `EV-${index + 1}`,
          category: cleanText(e.category, 64) ?? 'unknown',
          service: cleanText(e.service, 120) ?? 'unknown',
          title: cleanText(e.title, 200) ?? cleanText(e.category, 64) ?? 'Evidence',
          fact: cleanText(e.fact, 600) ?? '',
          observedAt: formatStamp(e.observedAt),
          sourceRef: cleanText(e.sourceRef, 300),
          highlighted: Boolean(e.highlighted),
        }))
    : [];

  const rcaInput = input.rca ?? null;
  const qualification: VerificationRcaQualification =
    rcaInput?.qualification === 'qualified' ||
    rcaInput?.qualification === 'abstained' ||
    rcaInput?.qualification === 'unknown' ||
    rcaInput?.qualification === 'not_provided'
      ? rcaInput.qualification
      : 'not_provided';

  return {
    sourceMode: input.sourceMode,
    locale: input.locale,
    exportedAt: formatStamp(input.exportedAt),
    sourceNote: cleanText(input.sourceNote, 500),
    incident: {
      id: targetId,
      revision: targetRevision,
      title: cleanText(input.incident?.title, 240),
      summary: cleanText(input.incident?.summary, 600),
      severity: cleanText(input.incident?.severity, 32),
      status: cleanText(input.incident?.status, 32),
      environment: cleanText(input.incident?.environment, 64),
      affectedServices: Array.isArray(input.incident?.affectedServices)
        ? input.incident.affectedServices.map((s) => cleanText(s, 120)).filter((s): s is string => Boolean(s))
        : [],
      primaryService: cleanText(input.incident?.primaryService, 120),
      detectedAt: formatStamp(input.incident?.detectedAt),
      startedAt: formatStamp(input.incident?.startedAt),
    },
    rca: {
      qualification,
      suspectedService: cleanText(rcaInput?.suspectedService, 120),
      score: scalarInUnitOrNull(rcaInput?.score),
      coverage: scalarInUnitOrNull(rcaInput?.coverage),
      reason: cleanText(rcaInput?.reason, 600),
      aiSummary: cleanText(rcaInput?.aiSummary, 800),
      aiState: cleanText(rcaInput?.aiState, 40),
      resourceVerifiedOom: typeof rcaInput?.resourceVerifiedOom === 'boolean' ? rcaInput.resourceVerifiedOom : null,
      resourceFacts: Array.isArray(rcaInput?.resourceFacts)
        ? rcaInput.resourceFacts.map((f) => cleanText(f, 500)).filter((f): f is string => Boolean(f))
        : [],
    },
    evidence,
    warningLeadSeconds: finiteOrNull(input.warningLeadSeconds),
    warningService: cleanText(input.warningService, 120),
    warningSteps: Array.isArray(input.warningSteps)
      ? input.warningSteps
          .filter((s) => s && typeof s.key === 'string' && typeof s.at === 'string' && s.at.trim())
          .map((s) => ({
            key: cleanText(s.key, 64) ?? '',
            at: formatStamp(s.at) ?? '',
            secondsFromPrevious: finiteOrNull(s.secondsFromPrevious),
          }))
      : [],
    proposal,
    execution,
    timings: {
      mttdMin: finiteOrNull(input.timings?.mttdMin),
      mttiMin: finiteOrNull(input.timings?.mttiMin),
      mttrMin: finiteOrNull(input.timings?.mttrMin),
    },
    excludedMismatches,
  };
}

function sourceBannerMeta(mode: VerificationSourceMode, isEn: boolean) {
  if (mode === 'demo') {
    return {
      tone: 'demo',
      badge: isEn ? 'SIMULATED DEMO DATA' : 'DỮ LIỆU MÔ PHỎNG (DEMO)',
      note: isEn
        ? 'Generated from in-browser simulation data. Not evidence from a live cluster or production incident.'
        : 'Xuất từ dữ liệu mô phỏng trên trình duyệt. Không phải bằng chứng từ cụm EKS hoặc sự cố vận hành thật.',
    };
  }
  if (mode === 'offline-receipt') {
    return {
      tone: 'fixture',
      badge: isEn ? 'OFFLINE RECEIPT FIXTURE' : 'HỒ SƠ BIÊN NHẬN NGOẠI TUYẾN (FIXTURE)',
      note: isEn
        ? 'Generated offline from an official receipt artifact. Fields absent from the receipt (revision, RCA, lifecycle timings) are left unmeasured.'
        : 'Xuất ngoại tuyến từ tệp biên nhận công khai. Các trường không có trong biên nhận (revision, RCA, timing) được giữ nguyên chưa đo.',
    };
  }
  return {
    tone: 'live',
    badge: isEn ? 'RECORDED LIVE DATA' : 'DỮ LIỆU ĐÃ GHI (LIVE)',
    note: isEn
      ? 'Selected fields from the operator API for a single incident ID and revision. Raw logs, full payloads, and credentials are excluded.'
      : 'Chỉ trích xuất trường được chọn từ API vận hành theo đúng incident ID và revision. Đã loại bỏ raw logs, full payload và thông tin xác thực.',
  };
}

export function renderVerificationHtml(input: VerificationReportInput): string {
  const record = buildVerificationRecord(input);
  const isEn = record.locale === 'en';
  const tr = (vi: string, en: string) => (isEn ? en : vi);
  const missingEvidence = tr('Thiếu bằng chứng', 'Missing evidence');
  const notMeasured = tr('Chưa đo', 'Not measured');
  const banner = sourceBannerMeta(record.sourceMode, isEn);

  const renderField = (label: string, value: string | null | undefined, fallback = notMeasured) =>
    `<div class="field"><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value ?? fallback)}</dd></div>`;

  const revLabel = record.incident.revision !== null ? `rev ${record.incident.revision}` : tr('Chưa có revision', 'Revision not recorded');
  const titleText = `${tr('Hồ sơ kiểm chứng sự cố', 'Incident Verification Record')} · ${record.incident.id || tr('Không rõ ID', 'Unknown ID')}`;

  const mttrText =
    record.timings.mttrMin !== null
      ? `${formatNumberLocale(record.timings.mttrMin, 1, record.locale)} ${tr('phút', 'min')}`
      : record.incident.status === 'recovered'
        ? notMeasured
        : record.incident.status
          ? tr('Đang mở', 'Open')
          : notMeasured;

  const rcaQualLabel: Record<VerificationRcaQualification, string> = {
    qualified: tr('Đã xác minh điều kiện kết luận RCA', 'RCA qualification recorded'),
    abstained: tr('RCA chủ động chưa kết luận (abstained)', 'RCA abstained'),
    unknown: tr('Chưa xác minh điều kiện kết luận RCA', 'RCA qualification unknown'),
    not_provided: missingEvidence,
  };

  const stepNames: Record<string, string> = {
    warning: tr('Cảnh báo sớm', 'Early warning'),
    breach: record.warningService
      ? tr(`Vi phạm SLO (${record.warningService})`, `${record.warningService} SLO breach`)
      : tr('Vi phạm SLO', 'SLO breach'),
    incident: tr('Mở sự cố', 'Incident opened'),
    approved: tr('Người trực duyệt', 'On-call approved'),
    recovered: tr('Đã hồi phục', 'Recovered'),
  };

  const mismatchHtml = record.excludedMismatches.length
    ? `<aside class="callout warn" role="note"><strong>${escapeHtml(tr('Đã loại bỏ dữ liệu lệch incident/revision', 'Excluded mismatched incident/revision data'))}:</strong> ${escapeHtml(record.excludedMismatches.join(', '))}</aside>`
    : '';

  const rcaBody = `
    <dl class="grid">
      ${renderField(tr('Trạng thái RCA', 'RCA status'), rcaQualLabel[record.rca.qualification], missingEvidence)}
      ${renderField(tr('Dịch vụ nghi ngờ', 'Suspected service'), record.rca.suspectedService, missingEvidence)}
      ${renderField(tr('Điểm RCA (0–1, không phải xác suất)', 'RCA score (0–1, not probability)'), record.rca.score !== null ? formatNumberLocale(record.rca.score, 2, record.locale) : null)}
      ${renderField(tr('Độ phủ bằng chứng (0–1)', 'Evidence coverage (0–1)'), record.rca.coverage !== null ? formatNumberLocale(record.rca.coverage, 2, record.locale) : null)}
      ${renderField(tr('Ghi chú / lý do RCA', 'RCA note / reason'), record.rca.reason, missingEvidence)}
      ${record.rca.aiSummary ? renderField(tr(`Tóm tắt giải thích (${record.rca.aiState ?? 'recorded'})`, `Explanation summary (${record.rca.aiState ?? 'recorded'})`), record.rca.aiSummary) : ''}
    </dl>
    ${record.rca.resourceVerifiedOom !== null || record.rca.resourceFacts.length ? `
      <div class="subblock">
        <h3>${escapeHtml(tr('Bằng chứng tài nguyên Kubernetes (OOM)', 'Kubernetes resource evidence (OOM)'))}</h3>
        <p>${escapeHtml(record.rca.resourceVerifiedOom
          ? tr('OOM có bằng chứng termination từ Kubernetes.', 'OOM supported by Kubernetes termination evidence.')
          : tr('Chưa xác lập RCA OOM từ bằng chứng termination.', 'OOM RCA not established from termination evidence.'))}</p>
        ${record.rca.resourceFacts.length
          ? `<ul class="plain-list">${record.rca.resourceFacts.map((f) => `<li>${escapeHtml(f)}</li>`).join('')}</ul>`
          : `<p class="muted">${escapeHtml(missingEvidence)}</p>`}
      </div>` : ''}
  `;

  const evidenceBody = record.evidence.length
    ? `<div class="table-wrap"><table>
        <thead><tr>
          <th>${escapeHtml(tr('Mã / Loại', 'ID / Type'))}</th>
          <th>${escapeHtml(tr('Dịch vụ', 'Service'))}</th>
          <th>${escapeHtml(tr('Nội dung bằng chứng', 'Evidence fact'))}</th>
          <th>${escapeHtml(tr('Thời điểm', 'Observed at'))}</th>
          <th>${escapeHtml(tr('Nguồn', 'Source'))}</th>
        </tr></thead>
        <tbody>
          ${record.evidence.map((e) => `<tr${e.highlighted ? ' class="hl"' : ''}>
            <td class="mono">${escapeHtml(e.id)}<br><span class="chip">${escapeHtml(e.category)}</span></td>
            <td>${escapeHtml(e.service)}</td>
            <td><strong>${escapeHtml(e.title)}</strong><br>${escapeHtml(e.fact)}</td>
            <td class="mono">${escapeHtml(e.observedAt ?? notMeasured)}</td>
            <td class="mono">${escapeHtml(e.sourceRef ?? tr('Thiếu nguồn', 'Source missing'))}</td>
          </tr>`).join('')}
        </tbody>
      </table></div>`
    : `<p class="empty">${escapeHtml(missingEvidence)} — ${escapeHtml(tr('không có mục bằng chứng RCA/telemetry được ghi nhận cho hồ sơ này.', 'no RCA/telemetry evidence entries recorded for this record.'))}</p>`;

  const approvalBody = record.proposal
    ? `<dl class="grid">
        ${renderField(tr('Mã đề xuất', 'Proposal ID'), record.proposal.proposalId, notMeasured)}
        ${renderField('Runbook', record.proposal.runbookName ?? record.proposal.runbookId, notMeasured)}
        ${renderField(tr('Mã Runbook', 'Runbook ID'), record.proposal.runbookId, notMeasured)}
        ${renderField(tr('Trạng thái đề xuất', 'Proposal status'), record.proposal.status, notMeasured)}
        ${renderField(tr('Người duyệt', 'Approved by'), record.proposal.approvedBy, notMeasured)}
        ${renderField(tr('Thời điểm duyệt', 'Approved at'), record.proposal.approvedAt, notMeasured)}
        ${renderField(tr('Chế độ duyệt', 'Approval mode'), record.proposal.approvalMode, tr('Mặc định / chưa ghi', 'Default / not recorded'))}
        ${renderField(tr('Khớp hash phê duyệt', 'Approval hash match'), record.proposal.approvalHashMatches === null || record.proposal.approvalHashMatches === undefined ? null : String(record.proposal.approvalHashMatches))}
        ${renderField(tr('Lý do quyết định', 'Decision reason'), record.proposal.decisionReason, notMeasured)}
        ${record.proposal.summary ? renderField(tr('Tóm tắt đề xuất', 'Proposal summary'), record.proposal.summary) : ''}
      </dl>`
    : `<p class="empty">${escapeHtml(tr('Chưa ghi nhận đề xuất hoặc phê duyệt cho incident/revision này.', 'No proposal or approval recorded for this incident/revision.'))}</p>`;

  const execBody = record.execution
    ? `<dl class="grid">
        ${renderField(tr('Phase thực thi', 'Execution phase'), record.execution.phase, notMeasured)}
        ${renderField(tr('Kết quả thực thi', 'Execution outcome'), record.execution.outcome, notMeasured)}
        ${renderField(tr('Số lần gửi (dispatches)', 'Dispatches'), record.execution.dispatches !== null && record.execution.dispatches !== undefined ? String(record.execution.dispatches) : null)}
        ${renderField(tr('Thời điểm ghi nhận', 'Recorded at'), record.execution.recordedAt, notMeasured)}
        ${renderField(tr('Lý do / kết luận', 'Reason / conclusion'), record.execution.reason, notMeasured)}
      </dl>
      ${record.execution.milestones && record.execution.milestones.length ? `
        <div class="subblock">
          <h3>${escapeHtml(tr('Mốc thực thi đã ghi', 'Recorded execution milestones'))}</h3>
          <ol class="timeline">
            ${record.execution.milestones.map((m) => `<li>
              <div class="tl-head"><strong>${escapeHtml(m.stage)}</strong>${m.status ? ` <span class="chip">${escapeHtml(m.status)}</span>` : ''}${m.at ? ` <span class="mono muted">${escapeHtml(m.at)}</span>` : ''}</div>
              ${m.detail ? `<p>${escapeHtml(m.detail)}</p>` : ''}
            </li>`).join('')}
          </ol>
        </div>` : `<p class="empty">${escapeHtml(tr('Chưa ghi mốc bước thực thi chi tiết.', 'No detailed execution step milestones recorded.'))}</p>`}
      ${record.execution.kubernetesFacts && record.execution.kubernetesFacts.length ? `
        <div class="subblock">
          <h3>${escapeHtml(tr('Bằng chứng Kubernetes đã chọn', 'Selected Kubernetes evidence'))}</h3>
          <dl class="grid">
            ${record.execution.kubernetesFacts.map((f) => renderField(f.label, f.value)).join('')}
          </dl>
        </div>` : ''}
      <div class="subblock">
        <h3>${escapeHtml(tr('Kết quả xác minh sau khắc phục', 'Post-remediation verification'))}</h3>
        ${record.execution.verificationSummary ? `<p>${escapeHtml(record.execution.verificationSummary)}</p>` : ''}
        ${record.execution.verificationChecks && record.execution.verificationChecks.length
          ? `<div class="table-wrap"><table>
              <thead><tr>
                <th>${escapeHtml(tr('Chỉ số', 'Metric'))}</th>
                <th>${escapeHtml(tr('Trước', 'Before'))}</th>
                <th>${escapeHtml(tr('Sau', 'After'))}</th>
                <th>${escapeHtml(tr('Ngưỡng', 'Target'))}</th>
                <th>${escapeHtml(tr('Kết quả', 'Result'))}</th>
              </tr></thead>
              <tbody>
                ${record.execution.verificationChecks.map((c) => `<tr>
                  <td>${escapeHtml(c.metric)}</td>
                  <td class="mono">${escapeHtml(c.before ?? notMeasured)}</td>
                  <td class="mono">${escapeHtml(c.after ?? notMeasured)}</td>
                  <td>${escapeHtml(c.target ?? notMeasured)}</td>
                  <td>${escapeHtml(c.passed === true ? tr('Đạt', 'Passed') : c.passed === false ? tr('Không đạt', 'Failed') : notMeasured)}</td>
                </tr>`).join('')}
              </tbody>
            </table></div>`
          : `<p class="muted">${escapeHtml(tr('Chưa có bảng kiểm tra SLO hậu khắc phục.', 'No post-remediation SLO verification table recorded.'))}</p>`}
      </div>`
    : `<p class="empty">${escapeHtml(tr('Chưa ghi nhận thực thi hoặc xác minh cho incident/revision này.', 'No execution or verification recorded for this incident/revision.'))}</p>`;

  const timingsBody = `
    <dl class="grid timings">
      ${renderField('MTTD', record.timings.mttdMin !== null ? `${formatNumberLocale(record.timings.mttdMin, 1, record.locale)} ${tr('phút', 'min')}` : null)}
      ${renderField('MTTI', record.timings.mttiMin !== null ? `${formatNumberLocale(record.timings.mttiMin, 1, record.locale)} ${tr('phút', 'min')}` : null)}
      ${renderField('MTTR', mttrText)}
      ${renderField(tr('Cảnh báo sớm trước vi phạm SLO', 'Early warning lead'), record.warningLeadSeconds !== null ? `${formatDurationSeconds(record.warningLeadSeconds)}${record.warningService ? ` (${record.warningService})` : ''}` : null)}
    </dl>
    ${record.warningSteps.length ? `
      <div class="subblock">
        <h3>${escapeHtml(tr('Dòng thời gian cảnh báo → hồi phục', 'Warning-to-recovery timeline'))}</h3>
        <ol class="timeline">
          ${record.warningSteps.map((s) => `<li>
            <div class="tl-head"><strong>${escapeHtml(stepNames[s.key] ?? s.key)}</strong> <span class="mono muted">${escapeHtml(s.at)}</span>${s.secondsFromPrevious !== null ? ` <span class="chip">+${escapeHtml(formatDurationSeconds(s.secondsFromPrevious))}</span>` : ''}</div>
          </li>`).join('')}
        </ol>
      </div>` : ''}
  `;

  return `<!doctype html>
<html lang="${record.locale}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none';">
<title>${escapeHtml(titleText)}</title>
<style>
  :root { color-scheme: light; --bg: #f8fafc; --surface: #ffffff; --text: #0f172a; --muted: #475569; --border: #cbd5e1; --accent: #c2410c; --accent-soft: #fff7ed; }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; font-size: 14px; line-height: 1.55; color: var(--text); background: var(--bg); }
  main { max-width: 980px; margin: 0 auto; padding: 24px 16px 40px; }
  .banner { border-radius: 10px; padding: 12px 16px; margin-bottom: 16px; border: 1px solid var(--border); background: var(--surface); overflow-wrap: anywhere; }
  .banner.live { border-color: #86efac; background: #f0fdf4; color: #14532d; }
  .banner.demo { border-color: #fdba74; background: #fff7ed; color: #7c2d12; }
  .banner.fixture { border-color: #93c5fd; background: #eff6ff; color: #1e3a8a; }
  .banner-badge { display: inline-block; font-size: 11px; font-weight: 700; letter-spacing: 0.04em; margin-right: 8px; }
  header.card, section.card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 18px 20px; margin-bottom: 16px; }
  h1 { margin: 0 0 8px; font-size: 20px; line-height: 1.3; overflow-wrap: anywhere; }
  h2 { margin: 0 0 12px; font-size: 16px; line-height: 1.35; color: var(--text); border-bottom: 1px solid #e2e8f0; padding-bottom: 8px; }
  h3 { margin: 14px 0 8px; font-size: 14px; color: var(--text); }
  p { margin: 6px 0; overflow-wrap: anywhere; }
  .meta { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }
  .chip { display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 11px; font-weight: 600; background: #f1f5f9; color: #334155; border: 1px solid #cbd5e1; overflow-wrap: anywhere; }
  .chip.accent { background: var(--accent-soft); color: var(--accent); border-color: #fdba74; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; margin: 0; }
  .field { min-width: 0; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px 12px; }
  dt { font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.03em; color: var(--muted); }
  dd { margin: 4px 0 0; font-size: 13px; color: var(--text); overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
  .table-wrap { width: 100%; overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; vertical-align: top; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; overflow-wrap: anywhere; }
  th { font-size: 11px; text-transform: uppercase; letter-spacing: 0.03em; color: var(--muted); background: #f8fafc; }
  tr.hl td { background: #fff7ed; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; overflow-wrap: anywhere; }
  .muted { color: var(--muted); }
  .empty { color: var(--muted); font-style: italic; }
  .callout.warn { margin-bottom: 16px; padding: 12px 14px; border-radius: 10px; border: 1px solid #fcd34d; background: #fffbeb; color: #78350f; overflow-wrap: anywhere; }
  .subblock { margin-top: 14px; padding-top: 10px; border-top: 1px dashed #cbd5e1; }
  .plain-list { margin: 8px 0 0; padding-left: 18px; }
  .plain-list li { margin-bottom: 6px; overflow-wrap: anywhere; }
  .timeline { margin: 0; padding-left: 18px; }
  .timeline li { margin-bottom: 8px; overflow-wrap: anywhere; }
  .tl-head { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  footer { margin-top: 18px; font-size: 12px; color: var(--muted); text-align: center; overflow-wrap: anywhere; }
  @media (max-width: 600px) { main { padding: 12px 10px 28px; } header.card, section.card { padding: 14px; } .grid { grid-template-columns: 1fr; } }
  @media print { body { background: #ffffff; } main { max-width: none; padding: 0; } header.card, section.card { break-inside: avoid; border-color: #94a3b8; } }
</style>
</head>
<body>
<main>
  <aside class="banner ${banner.tone}" role="note">
    <span class="banner-badge">${escapeHtml(banner.badge)}</span>
    <span>${escapeHtml(banner.note)}</span>
    ${record.sourceNote ? `<p>${escapeHtml(record.sourceNote)}</p>` : ''}
  </aside>
  ${mismatchHtml}
  <header class="card">
    <div class="meta">
      <span class="chip accent mono">${escapeHtml(record.incident.id || tr('Không rõ ID', 'Unknown ID'))} · ${escapeHtml(revLabel)}</span>
      <span class="chip">${escapeHtml(record.incident.severity ?? notMeasured)}</span>
      <span class="chip">${escapeHtml(record.incident.status ?? notMeasured)}</span>
      <span class="chip">${escapeHtml(record.incident.environment ?? notMeasured)}</span>
    </div>
    <h1>${escapeHtml(record.incident.title ?? record.incident.id ?? titleText)}</h1>
    ${record.incident.summary ? `<p class="muted">${escapeHtml(record.incident.summary)}</p>` : ''}
    <dl class="grid" style="margin-top:12px;">
      ${renderField(tr('Dịch vụ bị ảnh hưởng', 'Affected services'), record.incident.affectedServices.length ? record.incident.affectedServices.join(', ') : null, notMeasured)}
      ${renderField(tr('Dịch vụ trọng tâm', 'Primary service'), record.incident.primaryService, notMeasured)}
      ${renderField(tr('Thời điểm phát hiện', 'Detected at'), record.incident.detectedAt, notMeasured)}
      ${renderField(tr('Thời điểm xuất hồ sơ', 'Exported at'), record.exportedAt, notMeasured)}
    </dl>
  </header>
  <section class="card"><h2>${escapeHtml(tr('1. Phân tích nguyên nhân gốc (RCA)', '1. Root Cause Analysis (RCA)'))}</h2>${rcaBody}</section>
  <section class="card"><h2>${escapeHtml(tr('2. Bằng chứng RCA / Telemetry', '2. RCA / Telemetry Evidence'))}</h2>${evidenceBody}</section>
  <section class="card"><h2>${escapeHtml(tr('3. Đề xuất & Phê duyệt', '3. Proposal & Approval'))}</h2>${approvalBody}</section>
  <section class="card"><h2>${escapeHtml(tr('4. Thực thi & Xác minh hồi phục', '4. Execution & Recovery Verification'))}</h2>${execBody}</section>
  <section class="card"><h2>${escapeHtml(tr('5. Thời gian & Dòng thời gian', '5. Timings & Timeline'))}</h2>${timingsBody}</section>
  <footer>${escapeHtml(tr('SentinelOps · Hồ sơ kiểm chứng HTML tự chứa, hoạt động ngoại tuyến. Không chứa JavaScript hay tài nguyên bên ngoài.', 'SentinelOps · Self-contained offline HTML verification record. Contains no JavaScript or external assets.'))}</footer>
</main>
</body>
</html>
`;
}

export function buildVerificationInputFromReceipt(
  receipt: Row,
  locale: VerificationLocale = 'vi',
  sourceNote?: string | null,
): VerificationReportInput {
  const isEn = locale === 'en';
  const beforeFacts = collectAllowlistedFacts(receipt?.used_before, [
    ['generation', 'used_before.generation'],
    ['memory', 'used_before.memory'],
    ['oom', 'used_before.oom'],
    ['fresh_oom', 'used_before.fresh_oom'],
    ['oom_finished_at', 'used_before.oom_finished_at'],
    ['observed_at', 'used_before.observed_at'],
    ['pod_uid', 'used_before.pod_uid'],
    ['ready', 'used_before.ready'],
    ['template_sha256', 'used_before.template_sha256'],
  ]);
  const k8sFacts = collectAllowlistedFacts(receipt?.kubernetes, [
    ['deployment_uid', 'kubernetes.deployment_uid'],
    ['generation', 'kubernetes.generation'],
    ['ready_replicas', 'kubernetes.ready_replicas'],
    ['memory_limit', 'kubernetes.memory_limit'],
    ['image_unchanged', 'kubernetes.image_unchanged'],
    ['verified_pod_uid', 'kubernetes.verified_pod_uid'],
    ['restart_count', 'kubernetes.restart_count'],
  ]);
  const stateFacts = collectAllowlistedFacts(receipt?.state, [
    ['healthy_since', 'state.healthy_since'],
    ['last_good_probe_at', 'state.last_good_probe_at'],
    ['successful_probes', 'state.successful_probes'],
    ['updated_at', 'state.updated_at'],
    ['finalized', 'state.finalized'],
  ]);
  if (finiteOrNull(receipt?.stable_probe_seconds) !== null) {
    stateFacts.push({ label: 'stable_probe_seconds', value: String(receipt.stable_probe_seconds) });
  }
  const phase = cleanText(receipt?.outcome?.phase ?? receipt?.state?.phase, 64);
  const verdict = cleanText(receipt?.verdict, 120);
  const incidentId = cleanText(receipt?.incident_id, 256) ?? '';
  return {
    sourceMode: 'offline-receipt',
    locale,
    exportedAt: new Date().toISOString(),
    sourceNote:
      sourceNote ??
      (isEn
        ? 'Derived strictly from an official OOM receipt fixture. Revision, RCA ranking, and lifecycle timings are absent in the receipt and are not synthesized.'
        : 'Trích xuất đúng giá trị từ tệp biên nhận OOM công khai (fixture). Biên nhận không có revision, RCA và lifecycle timing nên không gán giả.'),
    incident: {
      id: incidentId,
      revision: null,
      title: verdict ? `OOM receipt · ${verdict}` : 'OOM receipt',
      severity: null,
      status: phase,
      environment: null,
      affectedServices: [],
      primaryService: null,
      detectedAt: null,
      startedAt: null,
    },
    rca: {
      qualification: 'not_provided',
      reason: isEn
        ? 'The public receipt omits RCA qualification, ranking, and revision.'
        : 'Biên nhận công khai không chứa thông tin thẩm định RCA, xếp hạng hay revision.',
    },
    evidence: [],
    proposal: {
      incidentId,
      incidentRevision: null,
      proposalId: cleanText(receipt?.proposal_id, 160),
      approvalMode: cleanText(receipt?.approval_mode, 64),
      approvalHashMatches: typeof receipt?.approval_hash_matches === 'boolean' ? receipt.approval_hash_matches : null,
      approvedAt: cleanText(receipt?.approved_at, 128),
      summary: verdict ? `verdict: ${verdict}` : null,
    },
    execution: {
      incidentId,
      incidentRevision: null,
      phase,
      outcome: phase === 'recovered' ? 'success' : phase === 'blocked' || phase === 'escalated' ? 'failed' : phase ? 'running' : null,
      reason: cleanText(receipt?.outcome?.reason ?? receipt?.state?.reason, 600),
      dispatches: finiteOrNull(receipt?.outcome?.dispatches ?? receipt?.state?.dispatches),
      recordedAt: cleanText(receipt?.outcome?.recorded_at ?? receipt?.state?.updated_at, 128),
      milestones: [
        ...(receipt?.used_before?.oom_finished_at ? [{ stage: 'oom_finished_at', at: receipt.used_before.oom_finished_at, status: 'recorded' as const }] : []),
        ...(receipt?.approved_at ? [{ stage: 'approved', at: receipt.approved_at, status: 'done' as const }] : []),
        ...(receipt?.state?.healthy_since ? [{ stage: 'healthy_since', at: receipt.state.healthy_since, status: 'recorded' as const }] : []),
        ...(phase ? [{ stage: phase, at: receipt?.outcome?.recorded_at ?? receipt?.state?.updated_at ?? null, detail: receipt?.outcome?.reason ?? receipt?.state?.reason ?? null, status: phase === 'recovered' ? ('done' as const) : ('recorded' as const) }] : []),
      ],
      kubernetesFacts: [...beforeFacts, ...k8sFacts, ...stateFacts],
    },
    timings: { mttdMin: null, mttiMin: null, mttrMin: null },
  };
}

export function buildVerificationInputFromLive(params: {
  locale: VerificationLocale;
  incident: Row;
  detail?: Row | null;
  proposals?: Row[] | null;
  actions?: Row[] | null;
  explanation?: Row | null;
  environment?: string | null;
  warningLeadSeconds?: number | null;
  warningService?: string | null;
  warningSteps?: { key: string; at: string; secondsFromPrevious?: number | null }[];
}): VerificationReportInput {
  const { locale, incident } = params;
  const incidentId = cleanText(incident?.id, 256) ?? '';
  const revision = typeof incident?.revision === 'number' && Number.isSafeInteger(incident.revision) ? incident.revision : null;
  const exactDetail =
    params.detail && params.detail.incident_id === incidentId && params.detail.revision === revision
      ? params.detail
      : null;

  const matchingProposal = (params.proposals ?? []).find(
    (row) => row?.proposal?.incident_id === incidentId && row?.proposal?.incident_revision === revision,
  ) ?? null;
  const p = matchingProposal?.proposal ?? null;
  const isMemory = p?.executor_runbook === 'pod-memory-limit-demo/v1';
  const matchingAction = isMemory
    ? matchingProposal?.memory_action ?? null
    : (params.actions ?? []).find(
        (a) => a?.incident_id === incidentId && a?.incident_revision === revision,
      ) ?? null;

  const assessment = exactDetail?.rca_assessment ?? null;
  const ranking: Row[] = exactDetail?.payload?.root_cause_ranking ?? [];
  const rawPrimary = ranking[0]?.service ?? null;
  const qualification: VerificationRcaQualification =
    incident?.rcaAbstained === false
      ? 'qualified'
      : incident?.rcaAbstained === true
        ? 'abstained'
        : 'unknown';

  const explanationReady =
    params.explanation?.aiExplanationStatus === 'ready' &&
    params.explanation?.aiExplanation?.revision === revision
      ? params.explanation.aiExplanation
      : null;

  const evidence: VerificationEvidenceEntry[] = Array.isArray(incident?.evidence)
    ? incident.evidence.map((e: Row) => ({
        id: e.id,
        category: e.category,
        service: e.service,
        title: e.title,
        fact: e.detail || e.annotationVi,
        observedAt: e.observedAt,
        sourceRef: e.sourceRef,
        highlighted: Boolean(e.highlight),
      }))
    : [];

  const history: Row[] = Array.isArray(matchingAction?.history) ? matchingAction.history : [];
  const milestones: VerificationMilestone[] = history.map((event: Row, index: number) => ({
    stage: String(event?.phase ?? 'unknown'),
    at: cleanText(event?.recorded_at ?? event?.at, 128),
    detail: cleanText(event?.reason, 400),
    status:
      event?.phase === 'blocked' || event?.phase === 'escalated'
        ? 'failed'
        : (event?.phase === 'dispatching' || event?.phase === 'verifying') &&
            index === history.length - 1 &&
            event?.phase === matchingAction?.phase
          ? 'running'
          : 'done',
  }));

  const k8sFacts: VerificationFact[] = [
    ...collectAllowlistedFacts(matchingProposal?.review_change, [
      ['current_memory_limit', 'review_change.current_memory_limit'],
      ['target_memory_limit', 'review_change.target_memory_limit'],
      ['deployment', 'review_change.deployment'],
      ['deployment_uid', 'review_change.deployment_uid'],
      ['generation', 'review_change.generation'],
    ]),
    ...collectAllowlistedFacts(matchingProposal?.review_images, [
      ['current_image', 'review_images.current_image'],
      ['rollback_image', 'review_images.rollback_image'],
    ]),
    ...collectAllowlistedFacts(matchingAction, [
      ['healthy_since', 'action.healthy_since'],
      ['successful_probes', 'action.successful_probes'],
      ['verified_pod_uid', 'action.verified_pod_uid'],
      ['updated_at', 'action.updated_at'],
    ]),
  ];

  const verification = matchingAction?.verification;
  const verified = !isMemory && matchingAction?.phase === 'recovered' && verification?.status === 'telemetry_verified';
  const checks: VerificationCheckEntry[] =
    verified && finiteOrNull(verification?.p95_latency_ms) !== null && finiteOrNull(verification?.error_rate) !== null
      ? [
          {
            metric: locale === 'en' ? 'Payment p95 latency' : 'Độ trễ p95 Payment',
            before: finiteOrNull(p?.symptoms?.root_p95_ms) !== null ? `${formatNumberLocale(p.symptoms.root_p95_ms, 2, locale)} ms` : null,
            after: `${formatNumberLocale(verification.p95_latency_ms, 2, locale)} ms`,
            target: locale === 'en' ? 'Verified SLO' : 'SLO đã xác minh',
            passed: true,
          },
          {
            metric: locale === 'en' ? 'Payment error rate' : 'Tỷ lệ lỗi Payment',
            before: finiteOrNull(p?.symptoms?.root_error_rate) !== null ? `${formatNumberLocale(p.symptoms.root_error_rate * 100, 2, locale)}%` : null,
            after: `${formatNumberLocale(verification.error_rate * 100, 2, locale)}%`,
            target: locale === 'en' ? 'Verified SLO' : 'SLO đã xác minh',
            passed: true,
          },
        ]
      : [];

  return {
    sourceMode: 'live',
    locale,
    exportedAt: new Date().toISOString(),
    incident: {
      id: incidentId,
      revision,
      title: incident?.title,
      summary: incident?.shortSummaryVi,
      severity: incident?.severity,
      status: incident?.status,
      environment: params.environment ?? incident?.environment,
      affectedServices: incident?.services ?? [],
      primaryService: incident?.primaryService,
      detectedAt: incident?.detectedAt,
      startedAt: incident?.startedAt,
    },
    rca: {
      qualification,
      suspectedService: incident?.rcaAbstained === false ? incident?.suspectedRootCause : null,
      score: finiteOrNull(incident?.rcaConfidence) !== null ? incident.rcaConfidence / 100 : null,
      coverage:
        scalarInUnitOrNull(assessment?.coverage?.[rawPrimary]) ??
        (finiteOrNull(incident?.rcaCoverage) !== null ? incident.rcaCoverage / 100 : null),
      reason: incident?.rcaAbstainReasonVi ?? null,
      aiSummary: explanationReady?.summary ?? null,
      aiState: explanationReady?.state ?? null,
      resourceVerifiedOom: incident?.resourceEvidence?.verifiedOOM ?? null,
      resourceFacts: incident?.resourceEvidence?.facts ?? [],
    },
    evidence,
    warningLeadSeconds: exactDetail ? params.warningLeadSeconds ?? null : null,
    warningService: exactDetail ? params.warningService ?? null : null,
    warningSteps: exactDetail ? params.warningSteps ?? [] : [],
    proposal: p
      ? {
          incidentId: p.incident_id,
          incidentRevision: p.incident_revision,
          proposalId: p.proposal_id,
          runbookId: p.runbook_id,
          runbookName: p.runbook_id,
          status: matchingProposal?.status,
          approvalMode: matchingProposal?.approval?.approval_mode ?? null,
          approvedBy: matchingProposal?.approval?.approved_by ?? null,
          approvedAt: matchingProposal?.approval?.approved_at ?? null,
          decisionReason: matchingProposal?.approval?.reason ?? null,
          summary: matchingProposal?.outcome?.reason ?? (Array.isArray(p.reasons) ? p.reasons.join(', ') : null),
        }
      : null,
    execution: matchingAction
      ? {
          incidentId: matchingAction.incident_id ?? p?.incident_id ?? incidentId,
          incidentRevision: matchingAction.incident_revision ?? p?.incident_revision ?? revision,
          phase: matchingAction.phase,
          outcome:
            matchingAction.phase === 'recovered'
              ? 'success'
              : matchingAction.phase === 'blocked' || matchingAction.phase === 'escalated'
                ? 'failed'
                : matchingAction.phase === 'dispatching' || matchingAction.phase === 'verifying'
                  ? 'running'
                  : null,
          reason: matchingAction.reason ?? matchingProposal?.outcome?.reason ?? null,
          dispatches: finiteOrNull(matchingAction.dispatches),
          recordedAt: matchingAction.updated_at ?? matchingProposal?.outcome?.recorded_at ?? null,
          milestones,
          verificationSummary: verified
            ? locale === 'en'
              ? 'Verified across 3 post-rollback buckets. After shows the highest value in those buckets.'
              : 'Đã xác minh 3 bucket sau rollback. Cột Sau xử lý hiển thị giá trị cao nhất trong 3 bucket.'
            : matchingProposal?.outcome?.reason ?? matchingAction.reason ?? null,
          verificationChecks: checks,
          kubernetesFacts: k8sFacts,
        }
      : null,
    timings: {
      mttdMin: finiteOrNull(incident?.timingsMin?.mttd),
      mttiMin: finiteOrNull(incident?.timingsMin?.mtti),
      mttrMin: finiteOrNull(incident?.timingsMin?.mttr),
    },
  };
}

export function buildVerificationInputFromDemo(
  incident: Row,
  remediation: Row | undefined,
  locale: VerificationLocale,
): VerificationReportInput {
  const incidentId = cleanText(incident?.id, 256) ?? '';
  const revision = typeof incident?.revision === 'number' && Number.isSafeInteger(incident.revision) ? incident.revision : null;
  const boundRemediation = remediation && remediation.incidentId === incidentId ? remediation : null;
  return {
    sourceMode: 'demo',
    locale,
    exportedAt: new Date().toISOString(),
    incident: {
      id: incidentId,
      revision,
      title: incident?.title,
      summary: incident?.shortSummaryVi,
      severity: incident?.severity,
      status: incident?.status,
      environment: incident?.environment,
      affectedServices: incident?.services ?? [],
      primaryService: incident?.primaryService,
      detectedAt: incident?.detectedAt,
      startedAt: incident?.startedAt,
    },
    rca: {
      qualification: incident?.rcaAbstained === true ? 'abstained' : 'qualified',
      suspectedService: incident?.rcaAbstained === true ? null : incident?.suspectedRootCause,
      score: finiteOrNull(incident?.rcaConfidence) !== null ? incident.rcaConfidence / 100 : null,
      coverage: finiteOrNull(incident?.rcaCoverage) !== null ? incident.rcaCoverage / 100 : null,
      reason: incident?.rcaAbstainReasonVi ?? incident?.hypotheses?.[0]?.descriptionVi ?? null,
    },
    evidence: Array.isArray(incident?.evidence)
      ? incident.evidence.map((e: Row) => ({
          id: e.id,
          category: e.category,
          service: e.service,
          title: e.title,
          fact: e.detail || e.annotationVi,
          observedAt: e.observedAt,
          sourceRef: e.sourceRef,
          highlighted: Boolean(e.highlight),
        }))
      : [],
    proposal: boundRemediation
      ? {
          incidentId: boundRemediation.incidentId,
          incidentRevision: revision,
          proposalId: boundRemediation.id,
          runbookId: boundRemediation.runbookId,
          runbookName: boundRemediation.runbookName,
          status: boundRemediation.status,
          approvedBy: boundRemediation.approvedBy ?? null,
          approvedAt: boundRemediation.approvedAt ?? null,
          decisionReason: boundRemediation.decisionReason ?? null,
          summary: boundRemediation.summaryVi ?? null,
        }
      : null,
    execution: boundRemediation
      ? {
          incidentId: boundRemediation.incidentId,
          incidentRevision: revision,
          phase: boundRemediation.status,
          outcome:
            boundRemediation.status === 'success'
              ? 'success'
              : boundRemediation.status === 'failed'
                ? 'failed'
                : boundRemediation.status === 'running'
                  ? 'running'
                  : null,
          milestones: Array.isArray(boundRemediation.steps)
            ? boundRemediation.steps.map((s: Row) => ({
                stage: `${s.order}. ${s.title}`,
                detail: cleanText(s.command, 400),
                status: s.status ?? null,
              }))
            : [],
          verificationSummary: boundRemediation.verificationSummaryVi ?? null,
          verificationChecks: Array.isArray(boundRemediation.verificationChecks)
            ? boundRemediation.verificationChecks.map((c: Row) => ({
                metric: c.metric,
                before: c.before,
                after: c.after,
                target: c.target,
                passed: c.passed,
              }))
            : [],
        }
      : null,
    timings: {
      mttdMin: finiteOrNull(incident?.timingsMin?.mttd),
      mttiMin: finiteOrNull(incident?.timingsMin?.mtti),
      mttrMin: finiteOrNull(incident?.timingsMin?.mttr),
    },
  };
}

export function downloadVerificationHtml(html: string, filename: string): void {
  if (typeof Blob === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function' || typeof document === 'undefined') {
    throw new Error('Browser download API is unavailable');
  }
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.rel = 'noopener';
  link.style.display = 'none';
  document.body.appendChild(link);
  try {
    link.click();
  } finally {
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}
