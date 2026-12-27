import * as React from 'react';
import { Download, Network } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { downloadVerificationHtml, escapeHtml, redactSensitiveValue } from './verificationExport';
import type { ExternalIncidentDetail, ExternalRequestFn } from './ExternalIncidents';

type Edge = { caller: string; callee: string; calls: number; errors: number; max_ms: number };
type Span = { trace_id: string; span_id: string; service: string; kind: string; duration_ms: number; http_status: number | null };
type Investigation = {
  status: 'ranked' | 'abstained' | 'unavailable' | 'no_violation';
  qualified_root: string | null;
  source: 'jaeger';
  policy: 'external-trace-rca/v1';
  actions_allowed: false;
  incident_id: string;
  endpoint_id: string;
  service: string;
  method: string;
  route: string;
  revision: number;
  window_start: string;
  window_end: string;
  received_at: string | null;
  trace_count: number;
  violating_count: number;
  votes: number;
  abstention_reasons: string[];
  edges: Edge[];
  evidence: Span[];
  evidence_truncated: boolean;
};

const validTime = (value: unknown) => typeof value === 'string' && Number.isFinite(Date.parse(value));
const name = (value: unknown) => typeof value === 'string' && /^[a-z][a-z0-9.-]{0,62}$/.test(value);
const count = (value: number) => Number.isSafeInteger(value) && value >= 0;
const ms = (value: number) => Number.isFinite(value) && value >= 0;

export function parseInvestigation(raw: unknown, detail: ExternalIncidentDetail): Investigation {
  const data = raw as Investigation;
  if (!data || data.source !== 'jaeger' || data.policy !== 'external-trace-rca/v1' ||
    data.incident_id !== detail.incident_id || !detail.endpoint_id || data.endpoint_id !== detail.endpoint_id ||
    data.service !== detail.service || data.method !== detail.method || data.route !== detail.route ||
    data.revision !== detail.opened_revision || data.actions_allowed !== false ||
    !validTime(data.window_start) || !validTime(data.window_end) ||
    Date.parse(data.window_start) !== Date.parse(detail.started_at) ||
    Date.parse(data.window_end) - Date.parse(data.window_start) !== 120_000 ||
    (data.received_at !== null && (!validTime(data.received_at) || Date.parse(data.received_at) < Date.parse(data.window_end))) ||
    !['ranked','abstained','unavailable','no_violation'].includes(data.status) ||
    (data.status === 'ranked' ? !name(data.qualified_root) || !data.received_at : data.qualified_root !== null) ||
    ![data.votes,data.trace_count,data.violating_count].every(count) ||
    data.votes > data.violating_count || data.violating_count > data.trace_count ||
    !Array.isArray(data.abstention_reasons) || data.abstention_reasons.length > 16 ||
    !data.abstention_reasons.every(r => typeof r === 'string' && /^[a-z-]{1,64}$/.test(r)) ||
    !Array.isArray(data.edges) || data.edges.length > 200 || !data.edges.every(e => e && name(e.caller) && name(e.callee) &&
      count(e.calls) && count(e.errors) && e.errors <= e.calls && ms(e.max_ms)) ||
    typeof data.evidence_truncated !== 'boolean' || !Array.isArray(data.evidence) || data.evidence.length > 200 || !data.evidence.every(e => e && name(e.service) && ms(e.duration_ms) &&
      /^[a-f0-9]{32}$/i.test(e.trace_id) && /^[a-f0-9]{16}$/i.test(e.span_id) &&
      typeof e.kind === 'string' && /^[a-z_]{1,24}$/i.test(e.kind) &&
      (e.http_status === null || (count(e.http_status) && e.http_status >= 100 && e.http_status <= 599)))) {
    throw new Error('Invalid investigation');
  }
  if (data.status === 'ranked') {
    const reachable = new Set([detail.service]);
    for (const service of reachable) {
      for (const edge of data.edges) {
        if (edge.caller === service && edge.calls > 0) reachable.add(edge.callee);
      }
    }
    if (data.abstention_reasons.length || data.votes < 2 || !data.qualified_root ||
        !reachable.has(data.qualified_root) ||
        !data.evidence.some(e => e.service === data.qualified_root && e.kind === 'server')) {
      throw new Error('Missing evidence for ranked service');
    }
  }
  return data;
}

const reasons: Record<string,[string,string]> = {
  'source-unavailable': ['Không đọc được Jaeger', 'Jaeger unavailable'],
  'source-busy': ['Đang có nhiều lượt điều tra. Hãy thử lại.', 'Investigation capacity reached. Retry shortly.'],
  'source-timeout': ['Jaeger không phản hồi kịp', 'Jaeger timed out'],
  truncated: ['Dữ liệu bị cắt', 'Partial trace response'],
  'conflicting-spans': ['Span trùng có nội dung khác nhau', 'Conflicting spans'],
  'insufficient-traces': ['Chưa đủ trace vi phạm', 'Insufficient violating traces'],
  'unobserved-peer-boundary': ['Thiếu span của dịch vụ nhận lời gọi', 'Missing downstream span'],
  ambiguous: ['Nhiều nguyên nhân có bằng chứng tương đương', 'No clear leading candidate'],
  timeout: ['Chưa xác định được nguồn gây timeout', 'Timeout origin unclear'],
  'invalid-trace': ['Trace không hợp lệ', 'Invalid trace'],
  'no-violation': ['Không thấy vi phạm trong mẫu', 'No violation observed in sample'],
  'missing-parent': ['Thiếu span cha', 'Missing parent span'],
};

export function investigationSections(detail: ExternalIncidentDetail, raw: unknown, isEn: boolean) {
  const d = parseInvestigation(raw, detail);
  const tr = (vi: string, en: string) => isEn ? en : vi;
  const title = {
    ranked: tr('Nghi phạm chính', 'Leading suspect') + ' · ' + d.qualified_root,
    abstained: tr('Chưa đủ căn cứ kết luận', 'Inconclusive'),
    unavailable: tr('Không tải được trace', 'Trace source unavailable'),
    no_violation: tr('Mẫu không có vi phạm', 'No violation in sample'),
  }[d.status];
  const why = d.abstention_reasons.map(code => Object.hasOwn(reasons,code)
    ? reasons[code][isEn ? 1 : 0] : tr('Thiếu bằng chứng', 'Incomplete evidence'));
  const stamp = (t: string) => new Date(t).toISOString();
  const rows = (items: string[]) => items.length > 200
    ? [...items.slice(0,200), tr('Chỉ hiện 200 dòng đầu', 'Only the first 200 rows shown')] : items;
  return [
    {title, lines: [
      ...why,
      ...(d.evidence_truncated ? [tr('Chỉ trích dẫn một phần span (tối đa 200 dòng)', 'Partial span list (up to 200 rows)')] : []),
      `${tr('Trace vi phạm', 'Violating traces')} ${d.violating_count}/${d.trace_count} · ${tr('Phiếu ủng hộ', 'Supporting votes')} ${d.votes}`,
      tr('Số phiếu không phải xác suất.', 'Votes are not probabilities.'),
      `${tr('Phân tích theo quy tắc', 'Rule-based analysis')} · ${d.policy} · ${tr('Chỉ đọc', 'Read only')}`,
    ]},
    {title: tr('Phạm vi điều tra', 'Investigation scope'), lines: [
      `${d.incident_id} · ${d.endpoint_id} · r${d.revision}`,
      `${d.service} · ${d.method} ${d.route}`,
      `SLO · p95 ${detail.thresholds.p95_ms} ms · ${tr('Tỷ lệ lỗi','Error rate')} ${detail.thresholds.error_rate_pct}%`,
      `${stamp(d.window_start)} — ${stamp(d.window_end)}`,
      `Jaeger · ${tr('Nhận lúc', 'Received')} ${d.received_at ? stamp(d.received_at) : '—'}`,
    ]},
    {title: tr('Lời gọi quan sát được', 'Observed calls'), lines: rows(d.edges.map(e =>
      `${e.caller} → ${e.callee} · ${e.calls} ${tr('lượt', 'calls')} · ${e.errors} ${tr('lỗi', 'errors')} · max ${e.max_ms} ms`))},
    {title: tr('Span đối chiếu', 'Supporting spans'), lines: rows(d.evidence.map(e =>
      `${e.service} · ${e.kind} · ${e.duration_ms} ms · HTTP ${e.http_status ?? '—'} · trace ${e.trace_id} · span ${e.span_id}`))},
  ].map(section => ({title: redactSensitiveValue(section.title), lines: section.lines.length
    ? section.lines.map(redactSensitiveValue) : [tr('Chưa ghi nhận', 'None observed')]}));
}

export function evidenceKindLabel(kind: string, isEn: boolean): string {
  const labels: Record<string, [string, string]> = {
    breach: ['Vi phạm', 'Breach'],
    healthy: ['Đạt SLO', 'Healthy'],
    gap: ['Thiếu dữ liệu', 'Gap'],
    enabled: ['Đã bật', 'Enabled'],
    disabled: ['Đã tắt', 'Disabled'],
    bucket: ['Cửa sổ 60s', '60s bucket'],
    incident_confirmed: ['Xác nhận sự cố', 'Incident confirmed'],
    migration_pause: ['Tạm dừng khi nâng cấp', 'Paused during migration'],
    incident_opened: ['Mở sự cố', 'Incident opened'],
    incident_recovered: ['Tự hồi phục', 'Recovered'],
    gap_detected: ['Thiếu khoảng đo', 'Gap detected'],
    stale_observation: ['Dữ liệu trễ', 'Stale observation'],
    insufficient_traffic: ['Chưa đủ lưu lượng', 'Insufficient traffic'],
    revision_changed: ['Đổi cấu hình', 'Config revision changed'],
    service_disabled: ['Tắt giám sát', 'Service disabled'],
    service_enabled: ['Bật giám sát', 'Service enabled'],
  };
  return labels[kind]?.[isEn ? 1 : 0] ?? kind;
}

export function investigationHtml(detail: ExternalIncidentDetail, raw: unknown, isEn: boolean) {
  const sections = investigationSections(detail, raw, isEn);
  const timeline = detail.evidence.filter(e => e.config_revision >= detail.opened_revision &&
    e.config_revision <= detail.last_revision).slice(0,200);
  const tr = (vi: string, en: string) => isEn ? en : vi;
  const number = new Intl.NumberFormat(isEn ? 'en-US' : 'vi-VN', {maximumFractionDigits: 2});
  const fmt = (n: unknown) => typeof n === 'number' && ms(n) ? number.format(n) : '—';
  const recovered = detail.status === 'recovered';
  const duration = detail.recovered_at ? (Date.parse(detail.recovered_at) - Date.parse(detail.started_at)) / 1000 : NaN;
  sections.unshift({
    title: recovered ? tr('Đã hồi phục', 'Recovered') : tr('Đang mở', 'Open'),
    lines: [
      `${detail.service} · ${detail.method} ${detail.route} · r${detail.opened_revision}`,
      `${tr('p95 cao nhất','Peak p95')} ${fmt(detail.peak_p95_ms)} ms · SLO ${fmt(detail.thresholds.p95_ms)} ms`,
      `${tr('Tỷ lệ lỗi cao nhất','Peak error rate')} ${fmt(detail.peak_error_rate_pct)}% · SLO ${fmt(detail.thresholds.error_rate_pct)}%`,
      `${detail.started_at} — ${detail.recovered_at ?? '…'}`,
      ...(recovered && ms(duration) ? [`${tr('Thời lượng','Duration')} ${Math.round(duration)} s`] : []),
      ...(recovered && detail.recovery_source === 'natural' ? [tr('Hồi phục tự nhiên theo SLO', 'Natural recovery per SLO')] : []),
      `Dynamic SLO · Jaeger · ${tr('Xuất lúc', 'Exported')} ${new Date().toISOString()}`,
    ],
  });
  sections.splice(-1, 0, {title: tr('Diễn biến SLO', 'SLO timeline'), lines: [
    `${tr('Số bản ghi trong tệp','Included entries')} ${timeline.length}/${detail.evidence_count}`,
    ...timeline.map(e => {
      const p = e.payload;
      const values = e.kind === 'bucket'
        ? ` · ${tr('Lỗi / yêu cầu','Errors / requests')} ${fmt(p.errors)} / ${fmt(p.requests)} · p95 ${fmt(p.p95_ms)} ms` : '';
      return `#${e.seq} · ${e.event_at} · r${e.config_revision} · ${evidenceKindLabel(e.kind,isEn)} · ${e.outcome ? evidenceKindLabel(e.outcome,isEn) : '—'}${values}`;
    }),
  ]});
  const title = isEn ? 'External incident investigation' : 'Điều tra sự cố dịch vụ ngoài';
  return `<!doctype html><html lang="${isEn?'en':'vi'}"><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>SentinelOps · ${title}</title>
<style>body{max-width:900px;margin:auto;padding:24px;font:16px/1.5 system-ui;color:#172336;overflow-wrap:anywhere}
h1{font-size:24px}h2{font-size:18px;color:#9a3412}section{border-top:1px solid #cbd5e1}p{margin:8px 0}</style>
<main>SentinelOps<h1>${title}</h1>${sections.map(s =>
    `<section><h2>${escapeHtml(s.title)}</h2>${s.lines.map(l => `<p>${escapeHtml(l)}</p>`).join('')}</section>`).join('')}</main></html>`;
}

export function ExternalInvestigation({detail,request,isEn}: {
  detail: ExternalIncidentDetail; request: ExternalRequestFn; isEn: boolean;
}) {
  const [result,setResult] = React.useState<Investigation | null>(null);
  const [loading,setLoading] = React.useState(false);
  const [error,setError] = React.useState(false);
  const pending = React.useRef<AbortController | null>(null);
  React.useEffect(() => {
    setResult(null);
    setLoading(false);
    setError(false);
    return () => pending.current?.abort();
  }, [request, detail.incident_id, detail.endpoint_id, detail.opened_revision]);
  const load = async () => {
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true); setError(false); setResult(null);
    try {
      const path = '/v1/operations/external-incidents/' + encodeURIComponent(detail.incident_id) + '/investigation';
      const response = await request(path, {method:'GET',signal:controller.signal});
      if (!response.ok) throw new Error('Investigation unavailable');
      const data = parseInvestigation(await response.json(), detail);
      if (!controller.signal.aborted) setResult(data);
    } catch {
      if (!controller.signal.aborted) setError(true);
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  };
  const download = () => {
    try {
      const filename = /^dslo-[a-f0-9]+$/.test(detail.incident_id) ? detail.incident_id : 'incident';
      downloadVerificationHtml(investigationHtml(detail, result, isEn), `sentinelops-${filename}-r${detail.opened_revision}.html`);
    } catch { setError(true); }
  };
  return <section className="rounded-xl border border-slate-200 bg-white p-4 space-y-3 min-w-0">
    <div className="flex flex-wrap items-center gap-2">
      <h4 className="text-sm font-semibold mr-auto">{isEn ? 'Trace investigation' : 'Điều tra bằng trace'}</h4>
      <Button variant="secondary" size="sm" disabled={loading} onClick={load}>
        <Network className="size-4" aria-hidden="true"/>
        {loading ? (isEn ? 'Loading…' : 'Đang tải…') : (isEn ? 'Investigate' : 'Điều tra')}
      </Button>
      {result && <Button variant="secondary" size="sm" onClick={download}>
        <Download className="size-4" aria-hidden="true"/>{isEn ? 'Export HTML' : 'Xuất HTML'}
      </Button>}
    </div>
    {error && <p role="alert" className="text-sm text-red-800">{isEn ? 'Investigation failed. Retry.' : 'Không thể hoàn tất điều tra. Hãy thử lại.'}</p>}
    <div aria-live="polite" className="grid gap-3 sm:grid-cols-2 [overflow-wrap:anywhere]">
      {result && investigationSections(detail,result,isEn).map(({title,lines},i) => (
        <div key={title} className={i===0 ? 'rounded-lg bg-slate-50 p-3' : 'p-3'}>
          <h5 className="font-semibold text-sm text-slate-900">{title}</h5>
          <ul className="mt-1 space-y-1 text-xs text-slate-700 max-h-60 overflow-auto">
            {lines.map((line,index) => <li key={index}>{line}</li>)}
          </ul>
        </div>
      ))}
    </div>
  </section>;
}
