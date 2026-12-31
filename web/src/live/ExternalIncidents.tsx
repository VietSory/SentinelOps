import { LatencySignals } from './LatencySignals';
import * as React from 'react';
import { ExternalInvestigation, evidenceKindLabel } from './ExternalInvestigation';
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  Clock,
  FileText,
  RefreshCw,
  Search,
  Server,
  ShieldAlert,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { OpsTabs } from '@/components/ui/tabs';
import { INCIDENTS_PER_PAGE, Pagination } from '@/components/ui/pagination';
import { useLocale, type Locale } from '@/i18n/LocaleContext';
import { cn, formatNumber, formatRelativeMinutes, formatVietnamStamp } from '@/lib/utils';

export type ExternalRequestFn = (path: string, init?: RequestInit) => Promise<Response>;

export interface ExternalIncidentsProps {
  investigationsEnabled?: boolean;
  latencySignalsEnabled?: boolean;
  request: ExternalRequestFn;
}

export interface ExternalIncidentThresholds {
  p95_ms: number;
  error_rate_pct: number;
}

export interface ExternalIncidentSummary {
  endpoint_id?: string;
  incident_id: string;
  source: string;
  service: string;
  method: string;
  route: string;
  status: 'open' | 'recovered';
  state: string;
  started_at: string;
  confirmed_at: string;
  recovered_at: string | null;
  last_bucket_end: string;
  opened_revision: number;
  last_revision: number;
  recovered_revision: number | null;
  thresholds: ExternalIncidentThresholds;
  peak_p95_ms: number;
  peak_error_rate_pct: number;
  breach_buckets: number;
  recovery_buckets: number;
  evidence_count: number;
  recovery_source: string | null;
  updated_at: string;
}

export interface ExternalIncidentEvidence {
  seq: number;
  kind: string;
  event_at: string;
  bucket_end: string | null;
  config_revision: number;
  outcome: string | null;
  payload: Record<string, unknown>;
}

export interface ExternalIncidentDetail extends ExternalIncidentSummary {
  config_snapshot: Record<string, unknown>;
  next_after_seq?: number | null;
  evidence: ExternalIncidentEvidence[];
}

export interface ExternalIncidentListResponse {
  items: ExternalIncidentSummary[];
  total: number;
  limit: number;
  offset: number;
}

export const EXTERNAL_INCIDENTS_PATHS = {
  list: '/v1/operations/external-incidents',
  detail: (incidentId: string) =>
    `/v1/operations/external-incidents/${encodeURIComponent(incidentId)}`,
} as const;

const EXTERNAL_INCIDENTS_DETAIL_PREFIX = `${EXTERNAL_INCIDENTS_PATHS.list}/`;
const DEFAULT_EXTERNAL_TIMEOUT_MS = 10 * 1000;

/**
 * Allow strictly same-origin GET paths for the Operations external-incidents API.
 * Blocks cross-origin URLs, protocol-relative URLs, dot traversal, and encoded separators.
 */
export function validateExternalIncidentsPath(path: string, origin: string): string {
  if (typeof path !== 'string' || !path) {
    throw new Error('External incidents API path must be a non-empty string');
  }
  if (/[\x00-\x1f\x7f\s\\]/.test(path)) {
    throw new Error('External incidents API path contains forbidden characters');
  }
  if (path.startsWith('//')) {
    throw new Error('External incidents requests must be same-origin');
  }
  const queryIndex = path.indexOf('?');
  const hashIndex = path.indexOf('#');
  const endOfPath = [queryIndex, hashIndex].filter((i) => i >= 0).sort((a, b) => a - b)[0] ?? path.length;
  const rawPathname = path.slice(0, endOfPath);
  const isList = rawPathname === EXTERNAL_INCIDENTS_PATHS.list;
  const isDetail =
    rawPathname.startsWith(EXTERNAL_INCIDENTS_DETAIL_PREFIX) &&
    rawPathname.length > EXTERNAL_INCIDENTS_DETAIL_PREFIX.length &&
    (/^[^/]+$/.test(rawPathname.slice(EXTERNAL_INCIDENTS_DETAIL_PREFIX.length)) ||
     /^dslo-[a-f0-9]{16}\/investigation$/.test(rawPathname.slice(EXTERNAL_INCIDENTS_DETAIL_PREFIX.length)));
  const isSignal = /^\/v1\/operations\/latency-signals(?:\/ep-[a-f0-9]{32})?$/.test(path);
  const isHealth = /^\/v1\/operations\/endpoint-health\/ep-[a-f0-9]{32}\/traces\?revision=[1-9]\d*$/.test(path) ||
    /^\/v1\/operations\/endpoint-health(?:\?offset=\d{1,10})?$/.test(path);
  if (!isList && !isDetail && !isSignal && !isHealth) {
    throw new Error('External incidents requests may only target /v1/operations/external-incidents');
  }
  if (
    rawPathname.includes('..') ||
    rawPathname.includes('/./') ||
    rawPathname.endsWith('/.') ||
    /%(?:2e|2f|5c)/i.test(rawPathname)
  ) {
    throw new Error('External incidents API path traversal is not allowed');
  }
  const parsed = new URL(path, origin);
  if (
    parsed.origin !== origin ||
    parsed.username ||
    parsed.password ||
    (!isSignal && !isHealth && parsed.pathname !== EXTERNAL_INCIDENTS_PATHS.list &&
      !parsed.pathname.startsWith(EXTERNAL_INCIDENTS_DETAIL_PREFIX))
  ) {
    throw new Error('External incidents requests may only target same-origin Operations endpoints');
  }
  return parsed.pathname + parsed.search;
}

export interface ExternalIncidentsRequesterOptions {
  getToken: () => string | null;
  fetcher?: typeof globalThis.fetch;
  origin?: string;
  onUnauthorized?: (status?: number) => void;
  timeoutMs?: number;
}

export function createExternalIncidentsRequester({
  getToken,
  fetcher = globalThis.fetch.bind(globalThis),
  origin = globalThis.location?.origin ?? '',
  onUnauthorized,
  timeoutMs = DEFAULT_EXTERNAL_TIMEOUT_MS,
}: ExternalIncidentsRequesterOptions): ExternalRequestFn {
  return async (path: string, init?: RequestInit): Promise<Response> => {
    const method = (init?.method ?? 'GET').toUpperCase();
    if (method !== 'GET') {
      throw new Error('External incidents requests only allow GET');
    }
    const safePath = validateExternalIncidentsPath(path, origin);
    const token = getToken();
    if (!token) {
      const error = new Error('Authentication required') as Error & { status?: number };
      error.status = 401;
      onUnauthorized?.(401);
      throw error;
    }

    const headers = new Headers(init?.headers);
    if (!headers.has('Accept')) headers.set('Accept', 'application/json');
    headers.set('Authorization', `Bearer ${token}`);

    const controller = new AbortController();
    const callerSignal = init?.signal;
    const onAbort = () => controller.abort(callerSignal?.reason);
    if (callerSignal) {
      if (callerSignal.aborted) controller.abort(callerSignal.reason);
      else callerSignal.addEventListener('abort', onAbort, { once: true });
    }
    const timer = setTimeout(
      () => controller.abort(new DOMException('External incidents request timed out', 'TimeoutError')),
      timeoutMs,
    );

    try {
      const response = await fetcher(safePath, {
        ...init,
        method: 'GET',
        headers,
        signal: controller.signal,
        credentials: 'omit',
        cache: 'no-store',
        redirect: 'error',
      });
      if (response.status === 401 && token === getToken()) onUnauthorized?.(401);
      if (response.status === 403) {
        const body = await response.clone().json().catch(() => null);
        const code = body?.code ?? body?.detail;
        if (token === getToken() && (code === 'insufficient_scope' || code === 'operator_required')) {
          onUnauthorized?.(403);
        }
      }
      return response;
    } finally {
      clearTimeout(timer);
      callerSignal?.removeEventListener('abort', onAbort);
    }
  };
}

type StatusFilter = 'all' | 'open' | 'recovered';

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function isAbortError(error: unknown): boolean {
  return (
    (typeof DOMException !== 'undefined' &&
      error instanceof DOMException &&
      error.name === 'AbortError') ||
    (error instanceof Error && error.name === 'AbortError')
  );
}

export function isValidExternalIncidentSummary(raw: unknown): raw is ExternalIncidentSummary {
  if (!isRecord(raw)) return false;
  const thresholds = raw.thresholds;
  return (
    isNonEmptyString(raw.incident_id) &&
    typeof raw.source === 'string' &&
    isNonEmptyString(raw.service) &&
    isNonEmptyString(raw.method) &&
    typeof raw.route === 'string' &&
    (raw.status === 'open' || raw.status === 'recovered') &&
    typeof raw.state === 'string' &&
    isNonEmptyString(raw.started_at) &&
    isNonEmptyString(raw.confirmed_at) &&
    (raw.recovered_at === null || typeof raw.recovered_at === 'string') &&
    isNonEmptyString(raw.last_bucket_end) &&
    isFiniteNumber(raw.opened_revision) &&
    isFiniteNumber(raw.last_revision) &&
    (raw.recovered_revision === null || isFiniteNumber(raw.recovered_revision)) &&
    isRecord(thresholds) &&
    isFiniteNumber(thresholds.p95_ms) &&
    isFiniteNumber(thresholds.error_rate_pct) &&
    isFiniteNumber(raw.peak_p95_ms) &&
    isFiniteNumber(raw.peak_error_rate_pct) &&
    isFiniteNumber(raw.breach_buckets) &&
    isFiniteNumber(raw.recovery_buckets) &&
    isFiniteNumber(raw.evidence_count) &&
    (raw.recovery_source === null || typeof raw.recovery_source === 'string') &&
    isNonEmptyString(raw.updated_at)
  );
}

export function parseExternalIncidentList(body: unknown): ExternalIncidentListResponse {
  if (!isRecord(body)) throw new Error('Invalid external incidents response.');
  if (!Array.isArray(body.items) || !body.items.every(isValidExternalIncidentSummary)) {
    throw new Error('Invalid external incidents list payload.');
  }
  if (!isFiniteNumber(body.total) || !isFiniteNumber(body.limit) || !isFiniteNumber(body.offset)) {
    throw new Error('Invalid pagination metadata in external incidents response.');
  }
  return {
    items: body.items,
    total: body.total,
    limit: body.limit,
    offset: body.offset,
  };
}

export async function loadExternalIncidents(request: ExternalRequestFn, signal: AbortSignal, isEn: boolean) {
  const items: ExternalIncidentSummary[] = [];
  const ids = new Set<string>();
  let total: number | undefined;
  do {
    signal.throwIfAborted();
    const path = EXTERNAL_INCIDENTS_PATHS.list;
    const response = await request(items.length ? `${path}?offset=${items.length}&limit=500` : path, {
      method: 'GET', signal,
    });
    if (!response.ok) throw new Error(await readErrorMessage(response, isEn));
    const page = parseExternalIncidentList(await response.json());
    total ??= page.total;
    for (const item of page.items) ids.add(item.incident_id);
    // A new incident can shift offset pagination. Never publish partial counts.
    if (!Number.isSafeInteger(total) || page.total !== total || page.offset !== items.length ||
        ids.size !== items.length + page.items.length || ids.size > total ||
        (page.items.length === 0 && ids.size < total)) {
      throw new Error(isEn ? 'Incident list changed or incomplete. Retry.' : 'Danh sách sự cố đã thay đổi hoặc chưa đầy đủ. Hãy thử lại.');
    }
    items.push(...page.items);
  } while (items.length < total);
  return items;
}

export function parseExternalIncidentDetail(body: unknown, expectedId: string, after = 0): ExternalIncidentDetail {
  if (!isValidExternalIncidentSummary(body) || !isRecord(body)) {
    throw new Error('Invalid external incident detail payload.');
  }
  if (body.incident_id !== expectedId) throw new Error('Unexpected external incident ID.');
  const raw = body as unknown as Record<string, unknown>;
  if (!isRecord(raw.config_snapshot) || !Array.isArray(raw.evidence)) {
    throw new Error('Missing config_snapshot or evidence in external incident detail.');
  }
  const validEvidence = raw.evidence.every(
    (entry) =>
      isRecord(entry) &&
      isFiniteNumber(entry.seq) &&
      isNonEmptyString(entry.kind) &&
      isNonEmptyString(entry.event_at) &&
      (entry.bucket_end === null || typeof entry.bucket_end === 'string') &&
      isFiniteNumber(entry.config_revision) &&
      (entry.outcome === null || typeof entry.outcome === 'string') &&
      isRecord(entry.payload),
  );
  const next = raw.next_after_seq;
  if (!validEvidence || raw.evidence.some((entry, i) => entry.seq !== after + i + 1) ||
      (next == null ? after + raw.evidence.length !== body.evidence_count :
       !raw.evidence.length || next !== after + raw.evidence.length || next >= body.evidence_count)) {
    throw new Error('Invalid evidence entry in external incident detail.');
  }
  return {
    ...body,
    config_snapshot: raw.config_snapshot,
    evidence: raw.evidence as ExternalIncidentEvidence[],
  };
}

// Translate browser failures at render time so switching languages keeps the evidence.
function incidentErrorText(message: string, isEn: boolean): string {
  if (['Failed to fetch', 'NetworkError when attempting to fetch resource.', 'Load failed'].includes(message)) {
    return isEn
      ? 'Could not reach the incident service. Check your connection and try again.'
      : 'Không kết nối được với dịch vụ sự cố. Hãy kiểm tra kết nối và thử lại.';
  }
  if (message === 'External incidents request timed out') {
    return isEn ? 'The request timed out. Try again.' : 'Yêu cầu đã hết thời gian chờ. Hãy thử lại.';
  }
  return message;
}

async function readErrorMessage(response: Response, isEn: boolean): Promise<string> {
  if (response.status === 403) {
    return isEn
      ? 'Access denied (403): insufficient permission to read external incidents.'
      : 'Không có quyền truy cập (403): phiên không được phép xem sự cố dịch vụ ngoài.';
  }
  if (response.status === 404) {
    return isEn
      ? 'External incident not found (404).'
      : 'Không tìm thấy sự cố dịch vụ ngoài (404).';
  }
  if (response.status === 503) {
    return isEn
      ? 'External incident feed is temporarily unavailable (503).'
      : 'Nguồn dữ liệu sự cố dịch vụ ngoài tạm ngưng (503).';
  }
  try {
    const contentType = response.headers.get('content-type') ?? '';
    if (contentType.includes('application/json')) {
      const body = (await response.json()) as Record<string, unknown>;
      const detail = body.detail ?? body.message ?? body.error;
      if (typeof detail === 'string' && detail.trim()) return detail.trim().slice(0, 240);
    }
  } catch {
    // Fall through to status code message
  }
  return `HTTP ${response.status}`;
}

function statusBadgeMeta(status: ExternalIncidentSummary['status'], state: string, isEn: boolean) {
  if (status === 'recovered') {
    return {
      tone: 'success' as const,
      label: isEn ? 'Recovered' : 'Đã hồi phục',
    };
  }
  if (state === 'recovering') {
    return {
      tone: 'medium' as const,
      label: isEn ? 'Recovering' : 'Đang hồi phục',
    };
  }
  return {
    tone: 'critical' as const,
    label: isEn ? 'Open' : 'Đang mở',
  };
}

function outcomeTone(outcome: string | null): 'critical' | 'success' | 'medium' | 'neutral' {
  if (outcome === 'breach') return 'critical';
  if (outcome === 'healthy' || outcome === 'enabled') return 'success';
  if (outcome === 'gap' || outcome === 'stale_observation' || outcome === 'insufficient_traffic' || outcome === 'disabled') {
    return 'medium';
  }
  return 'neutral';
}

function ThresholdMetric({
  label,
  value,
  threshold,
  over,
}: {
  label: string;
  value: string;
  threshold: string;
  over: boolean;
}) {
  return (
    <div className="rounded-lg bg-slate-50 px-3 py-2">
      <span className="block text-slate-500">{label}</span>
      <span className="mt-0.5 flex items-center gap-1 font-semibold">
        {over && <AlertTriangle className="h-3.5 w-3.5 text-red-600 shrink-0" aria-hidden="true" />}
        <span className={over ? 'text-red-700' : 'text-slate-900'}>{value}</span>
        <span className="text-slate-400">/</span>
        <span className="text-slate-700">{threshold}</span>
      </span>
    </div>
  );
}

function EvidencePayloadSummary({
  entry,
  locale,
  isEn,
}: {
  entry: ExternalIncidentEvidence;
  locale: Locale;
  isEn: boolean;
}) {
  const p = entry.payload;
  if (entry.kind === 'bucket') {
    const p95 = isFiniteNumber(p.p95_ms) ? p.p95_ms : null;
    const thP95 = isFiniteNumber(p.threshold_p95_ms) ? p.threshold_p95_ms : null;
    const errPct = isFiniteNumber(p.error_rate_pct) ? p.error_rate_pct : null;
    const thErr = isFiniteNumber(p.threshold_error_rate_pct) ? p.threshold_error_rate_pct : null;
    const requests = isFiniteNumber(p.requests) ? p.requests : null;
    const errors = isFiniteNumber(p.errors) ? p.errors : null;
    const reasons = Array.isArray(p.reasons) ? p.reasons.map(String) : [];

    return (
      <div className="space-y-1 text-xs text-slate-700 tabular-nums">
        <div className="flex flex-wrap gap-x-3 gap-y-1">
          {p95 !== null && (
            <span>
              p95: <strong className={cn(thP95 !== null && p95 > thP95 ? 'text-red-700' : 'text-slate-900')}>
                {formatNumber(p95, 1, locale)} ms
              </strong>
              {thP95 !== null ? ` / ${formatNumber(thP95, 0, locale)} ms` : ''}
            </span>
          )}
          {errPct !== null && (
            <span>
              {isEn ? 'Error' : 'Lỗi'}:{' '}
              <strong className={cn(thErr !== null && errPct > thErr ? 'text-red-700' : 'text-slate-900')}>
                {formatNumber(errPct, 2, locale)}%
              </strong>
              {thErr !== null ? ` / ${formatNumber(thErr, 2, locale)}%` : ''}
            </span>
          )}
          {requests !== null && (
            <span>
              {formatNumber(requests, 0, locale)} {isEn ? 'req' : 'lượt'}
              {errors !== null ? ` (${formatNumber(errors, 0, locale)} ${isEn ? 'err' : 'lỗi'})` : ''}
            </span>
          )}
        </div>
        {reasons.length > 0 && (
          <p className="text-[11px] text-slate-500">
            {isEn ? 'Reasons' : 'Lý do'}: <code className="font-mono">{reasons.join(', ')}</code>
          </p>
        )}
      </div>
    );
  }

  return (
    <details className="text-xs text-slate-600">
      <summary className="cursor-pointer font-medium text-slate-700 hover:text-orange-700">
        {isEn ? 'Show event payload' : 'Xem chi tiết dữ liệu sự kiện'}
      </summary>
      <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-slate-200 bg-slate-50 p-2.5 font-mono text-[11px] text-slate-800">
        {JSON.stringify(p, null, 2)}
      </pre>
    </details>
  );
}

export default function ExternalIncidents({ request, investigationsEnabled, latencySignalsEnabled }: ExternalIncidentsProps) {
  const { locale, isEn } = useLocale();
  const [panelOpen, setPanelOpen] = React.useState(true);
  const [items, setItems] = React.useState<ExternalIncidentSummary[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  const [statusFilter, setStatusFilter] = React.useState<StatusFilter>('all');
  const [searchQuery, setSearchQuery] = React.useState('');
  const [page, setPage] = React.useState(1);

  const [expandedId, setExpandedId] = React.useState<string | null>(null);
  const [detail, setDetail] = React.useState<ExternalIncidentDetail | null>(null);
  const [detailLoadingId, setDetailLoadingId] = React.useState<string | null>(null);
  const [detailError, setDetailError] = React.useState<string | null>(null);

  const listSeqRef = React.useRef(0);
  const listCtrlRef = React.useRef<AbortController | null>(null);
  const detailSeqRef = React.useRef(0);
  const detailCtrlRef = React.useRef<AbortController | null>(null);

  // A language change must not refetch the incident and discard its trace evidence.
  const language = React.useRef(isEn);
  React.useEffect(() => { language.current = isEn; }, [isEn]);

  const loadList = React.useCallback(async () => {
    listCtrlRef.current?.abort();
    const controller = new AbortController();
    listCtrlRef.current = controller;
    const seq = ++listSeqRef.current;

    setLoading(true);
    setError(null);
    try {
      const loaded = await loadExternalIncidents(request, controller.signal, language.current);
      if (seq !== listSeqRef.current) return;
      setDetail(null);
      setDetailError(null);
      setItems(loaded);
    } catch (err) {
      if (isAbortError(err) || seq !== listSeqRef.current) return;
      setError(
        err instanceof Error && err.message
          ? err.message
          : language.current
            ? 'Could not load external incidents.'
            : 'Không tải được danh sách sự cố dịch vụ ngoài.',
      );
    } finally {
      if (seq === listSeqRef.current) setLoading(false);
    }
  }, [request]);

  const loadDetail = React.useCallback(
    async (incidentId: string, previous?: ExternalIncidentDetail) => {
      detailCtrlRef.current?.abort();
      const controller = new AbortController();
      detailCtrlRef.current = controller;
      const seq = ++detailSeqRef.current;

      setDetailLoadingId(incidentId);
      if (!previous) setDetail(null);
      setDetailError(null);
      const after = previous?.next_after_seq ?? 0;
      try {
        const path = EXTERNAL_INCIDENTS_PATHS.detail(incidentId);
        const response = await request(after ? `${path}?after_seq=${after}&limit=100` : path, {
          method: 'GET',
          signal: controller.signal,
        });
        if (seq !== detailSeqRef.current) return;
        if (!response.ok) {
          const message = await readErrorMessage(response, language.current);
          if (seq !== detailSeqRef.current) return;
          setDetailError(message);
          return;
        }
        const parsed = parseExternalIncidentDetail(await response.json(), incidentId, after);
        if (previous) {
          if (previous.endpoint_id !== parsed.endpoint_id || previous.opened_revision !== parsed.opened_revision)
            throw new Error(language.current ? 'Incident changed' : 'Sự cố đã thay đổi');
          parsed.evidence = [...previous.evidence, ...parsed.evidence];
        }
        if (seq !== detailSeqRef.current) return;
        setDetail(parsed);
      } catch (err) {
        if (isAbortError(err) || seq !== detailSeqRef.current) return;
        const message =
          err instanceof Error && err.message
            ? err.message
            : language.current
              ? 'Could not load incident evidence.'
              : 'Không tải được bằng chứng sự cố.';
        setDetailError(message);
      } finally {
        if (seq === detailSeqRef.current) setDetailLoadingId(null);
      }
    },
    [request],
  );

  React.useEffect(() => {
    void loadList();
    return () => {
      listCtrlRef.current?.abort();
      detailCtrlRef.current?.abort();
    };
  }, [loadList]);

  React.useEffect(() => {
    if (!expandedId || !items.some(item => item.incident_id === expandedId)) return;
    void loadDetail(expandedId);
    return () => {
      detailCtrlRef.current?.abort();
      detailSeqRef.current += 1;
    };
  }, [expandedId, items, loadDetail]);

  const toggleIncident = (incidentId: string) => {
    setDetail(null);
    setDetailError(null);
    setExpandedId(expandedId === incidentId ? null : incidentId);
  };

  const openCount = items.filter((item) => item.status === 'open').length;
  const recoveredCount = items.filter((item) => item.status === 'recovered').length;

  const countsAvailable = !loading && !error;
  const filteredItems = React.useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return items.filter((item) => {
      if (statusFilter !== 'all' && item.status !== statusFilter) return false;
      if (!q) return true;
      return (
        item.service.toLowerCase().includes(q) ||
        item.route.toLowerCase().includes(q) ||
        item.incident_id.toLowerCase().includes(q)
      );
    });
  }, [items, statusFilter, searchQuery]);
  const currentPage = Math.min(page, Math.max(1, Math.ceil(filteredItems.length / INCIDENTS_PER_PAGE)));
  const start = (currentPage - 1) * INCIDENTS_PER_PAGE;

  return (
    <Card className="min-w-0" data-testid="external-incidents-section">
      <CardHeader className={cn(panelOpen && 'border-b border-slate-100')}>
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <CardTitle>
              {isEn ? 'External Service Incidents' : 'Sự cố dịch vụ ngoài'}
            </CardTitle>
            <Badge tone="neutral">
              {isEn ? 'Dynamic SLO · Read-only' : 'SLO động · Chỉ đọc'}
            </Badge>
            {countsAvailable && (
              <Badge tone={openCount > 0 ? 'critical' : 'success'} dot>
                {openCount > 0
                  ? isEn
                    ? `${openCount} open`
                    : `${openCount} đang mở`
                  : isEn
                    ? '0 open'
                    : '0 đang mở'}
              </Badge>
            )}
          </div>
          <CardDescription>
            {isEn
              ? 'SLO breaches by endpoint. Open an incident to inspect trace evidence. No AI RCA or automated remediation is attached.'
              : 'Các đợt vi phạm SLO theo endpoint. Mở sự cố để điều tra bằng trace. Không có AI RCA hoặc tự động khắc phục.'}
          </CardDescription>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => void loadList()}
            disabled={loading}
            aria-label={isEn ? 'Refresh external incidents' : 'Làm mới sự cố dịch vụ ngoài'}
          >
            <RefreshCw className={cn('h-4 w-4', loading && 'animate-spin')} aria-hidden="true" />
            <span className="hidden sm:inline">{isEn ? 'Refresh' : 'Làm mới'}</span>
          </Button>
          <Button
            variant="secondary"
            size="sm"
            aria-expanded={panelOpen}
            onClick={() => setPanelOpen((prev) => !prev)}
          >
            {panelOpen ? (
              <>
                <ChevronUp className="h-4 w-4" aria-hidden="true" />
                {isEn ? 'Collapse' : 'Thu gọn'}
              </>
            ) : (
              <>
                <ChevronDown className="h-4 w-4" aria-hidden="true" />
                {isEn ? `Expand (${items.length})` : `Mở rộng (${items.length})`}
              </>
            )}
          </Button>
        </div>
      </CardHeader>

      {panelOpen && (
        <CardContent className="pt-4 space-y-4">
          {latencySignalsEnabled && <LatencySignals request={request}/>}
          {error && (
            <div
              role="alert"
              data-testid="external-incidents-error"
              className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-900"
            >
              <span className="flex items-start gap-2.5 min-w-0">
                <ShieldAlert className="h-5 w-5 shrink-0 mt-0.5" aria-hidden="true" />
                <span className="break-words [overflow-wrap:anywhere]">{incidentErrorText(error, isEn)}</span>
              </span>
              <Button variant="secondary" size="sm" onClick={() => void loadList()} className="shrink-0">
                <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                {isEn ? 'Retry' : 'Thử lại'}
              </Button>
            </div>
          )}

          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <OpsTabs
              label={isEn ? 'Filter external incidents' : 'Lọc sự cố dịch vụ ngoài'}
              value={statusFilter}
              onChange={(status) => { setStatusFilter(status); setPage(1); }}
              tabs={[
                { id: 'all', label: isEn ? 'All' : 'Tất cả', count: countsAvailable ? items.length : undefined },
                { id: 'open', label: isEn ? 'Open' : 'Đang mở', count: countsAvailable ? openCount : undefined, highlight: countsAvailable && openCount > 0 },
                { id: 'recovered', label: isEn ? 'Recovered' : 'Đã hồi phục', count: countsAvailable ? recoveredCount : undefined },
              ]}
            />
            <div className="relative w-full sm:w-64">
              <Search
                className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"
                aria-hidden="true"
              />
              <label htmlFor="ext-inc-search" className="sr-only">
                {isEn ? 'Search external incidents' : 'Tìm sự cố dịch vụ ngoài'}
              </label>
              <input
                id="ext-inc-search"
                type="search"
                value={searchQuery}
                onChange={(e) => { setSearchQuery(e.target.value); setPage(1); }}
                placeholder={isEn ? 'Filter service or route…' : 'Lọc service hoặc route…'}
                className="h-9 w-full rounded-lg border border-slate-200 bg-white pl-9 pr-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-orange-500"
              />
            </div>
          </div>

          {loading ? (
            <div className="py-8 text-center text-sm text-slate-500" role="status">
              {isEn ? 'Loading external incidents…' : 'Đang tải sự cố dịch vụ ngoài…'}
            </div>
          ) : error && items.length === 0 ? null : filteredItems.length === 0 ? (
            <div
              role="status"
              data-testid="external-incidents-empty"
              className="rounded-xl border border-dashed border-slate-200 bg-slate-50/70 py-8 px-4 text-center text-sm text-slate-600"
            >
              {items.length === 0
                ? isEn
                  ? 'No external service SLO incidents recorded yet.'
                  : 'Chưa ghi nhận sự cố SLO nào từ dịch vụ ngoài.'
                : isEn
                  ? 'No external incidents match the current filter.'
                  : 'Không có sự cố nào phù hợp bộ lọc hiện tại.'}
            </div>
          ) : (
            <div className="space-y-3">
              {filteredItems.slice(start, start + INCIDENTS_PER_PAGE).map((item) => {
                const expanded = expandedId === item.incident_id;
                const detailLoading = detailLoadingId === item.incident_id;
                const badge = statusBadgeMeta(item.status, item.state, isEn);
                const p95Over = item.peak_p95_ms > item.thresholds.p95_ms;
                const errOver = item.peak_error_rate_pct > item.thresholds.error_rate_pct;

                return (
                  <div
                    key={item.incident_id}
                    data-testid={`external-incident-${item.incident_id}`}
                    className={cn(
                      'rounded-xl border bg-white transition-colors',
                      expanded ? 'border-orange-300 ring-1 ring-orange-100' : 'border-slate-200',
                    )}
                  >
                    <div className="p-4 flex flex-col gap-3">
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <Server className="h-4 w-4 text-slate-400 shrink-0" aria-hidden="true" />
                            <span className="font-semibold text-slate-900 break-words [overflow-wrap:anywhere]">
                              {item.service}
                            </span>
                            <Badge tone={badge.tone} dot pulse={item.status === 'open'}>
                              {badge.label}
                            </Badge>
                            <Badge tone="neutral" className="font-mono text-[11px] tabular-nums">
                              r{item.opened_revision}
                              {item.last_revision !== item.opened_revision
                                ? ` → r${item.last_revision}`
                                : ''}
                            </Badge>
                          </div>
                          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600">
                            <span className="inline-flex items-center rounded border border-slate-200 bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] font-bold uppercase text-slate-700">
                              {item.method}
                            </span>
                            <code className="font-mono break-all text-slate-700">{item.route}</code>
                            <span className="text-slate-400">·</span>
                            <code className="font-mono text-[11px] text-slate-500 break-all">
                              {item.incident_id}
                            </code>
                          </div>
                        </div>

                        <Button
                          variant={expanded ? 'subtle' : 'secondary'}
                          size="sm"
                          aria-expanded={expanded}
                          onClick={() => toggleIncident(item.incident_id)}
                        >
                          <FileText className="h-3.5 w-3.5" aria-hidden="true" />
                          {expanded
                            ? isEn
                              ? 'Hide evidence'
                              : 'Thu gọn bằng chứng'
                            : isEn
                              ? `Evidence (${item.evidence_count})`
                              : `Bằng chứng (${item.evidence_count})`}
                        </Button>
                      </div>

                      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs tabular-nums">
                        <ThresholdMetric
                          label={isEn ? 'Peak p95 / Threshold' : 'Đỉnh p95 / Ngưỡng'}
                          value={`${formatNumber(item.peak_p95_ms, 1, locale)} ms`}
                          threshold={`${formatNumber(item.thresholds.p95_ms, 0, locale)} ms`}
                          over={p95Over}
                        />
                        <ThresholdMetric
                          label={isEn ? 'Peak error / Threshold' : 'Đỉnh lỗi / Ngưỡng'}
                          value={`${formatNumber(item.peak_error_rate_pct, 2, locale)}%`}
                          threshold={`${formatNumber(item.thresholds.error_rate_pct, 2, locale)}%`}
                          over={errOver}
                        />

                        <div className="rounded-lg bg-slate-50 px-3 py-2">
                          <span className="block text-slate-500">
                            {isEn ? 'Breach / Recovery buckets' : 'Cửa sổ vi phạm / hồi phục'}
                          </span>
                          <span className="mt-0.5 block font-semibold text-slate-900">
                            {formatNumber(item.breach_buckets, 0, locale)} /{' '}
                            {formatNumber(item.recovery_buckets, 0, locale)}
                            {item.recovery_source ? (
                              <span className="ml-1.5 font-normal text-slate-500">
                                ({item.recovery_source})
                              </span>
                            ) : null}
                          </span>
                        </div>

                        <div className="rounded-lg bg-slate-50 px-3 py-2">
                          <span className="block text-slate-500">
                            {isEn ? 'Confirmed' : 'Thời điểm xác nhận'}
                          </span>
                          <span className="mt-0.5 flex items-center gap-1 font-semibold text-slate-900">
                            <Clock className="h-3.5 w-3.5 text-slate-400 shrink-0" aria-hidden="true" />
                            <time dateTime={item.confirmed_at}>{formatVietnamStamp(item.confirmed_at, locale)}</time>
                          </span>
                          {item.recovered_at && (
                            <>
                              <span className="mt-1 block text-slate-500">{isEn ? 'Recovered at' : 'Thời điểm hồi phục'}</span>
                              <time className="block font-semibold text-slate-900" dateTime={item.recovered_at}>
                                {formatVietnamStamp(item.recovered_at, locale)}
                              </time>
                            </>
                          )}
                          <span className="block text-[11px] text-slate-500">
                            {formatRelativeMinutes(item.updated_at, locale)}
                          </span>
                        </div>
                      </div>
                    </div>

                    {expanded && (
                      <div className="border-t border-slate-100 bg-slate-50/50 p-4 space-y-4">
                        {detailLoading && (
                          <p className="text-sm text-slate-500" role="status">
                            {isEn ? 'Loading evidence timeline…' : 'Đang tải dòng bằng chứng…'}
                          </p>
                        )}

                        {detailError && (
                          <div
                            role="alert"
                            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-900"
                          >
                            <span className="break-words [overflow-wrap:anywhere]">{incidentErrorText(detailError, isEn)}</span>
                            <Button
                              variant="secondary"
                              size="sm"
                              onClick={() => void loadDetail(item.incident_id)}
                            >
                              {isEn ? 'Retry' : 'Thử lại'}
                            </Button>
                          </div>
                        )}

                        {detail?.incident_id === item.incident_id && (
                          <>
                            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-xs text-slate-600 tabular-nums">
                              <div title={detail.started_at}>
                                <span className="text-slate-500">{isEn ? 'Started' : 'Bắt đầu'}:</span>{' '}
                                <strong className="text-slate-800">
                                  {formatVietnamStamp(detail.started_at, locale)}
                                </strong>
                              </div>
                              <div title={detail.last_bucket_end}>
                                <span className="text-slate-500">{isEn ? 'Last bucket' : 'Cửa sổ cuối'}:</span>{' '}
                                <strong className="text-slate-800">
                                  {formatVietnamStamp(detail.last_bucket_end, locale)}
                                </strong>
                              </div>
                              <div title={detail.recovered_at ?? undefined}>
                                <span className="text-slate-500">{isEn ? 'Recovered' : 'Hồi phục'}:</span>{' '}
                                <strong className="text-slate-800">
                                  {detail.recovered_at
                                    ? formatVietnamStamp(detail.recovered_at, locale)
                                    : isEn
                                      ? 'Not yet'
                                      : 'Chưa hồi phục'}
                                </strong>
                              </div>
                            </div>

                            {investigationsEnabled && detail.endpoint_id && (
                              <ExternalInvestigation key={detail.incident_id} request={request} detail={detail} isEn={isEn}/>
                            )}
                            <div className="space-y-2">
                              <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                                {isEn
                                  ? `Evidence timeline (${detail.evidence.length})`
                                  : `Dòng bằng chứng (${detail.evidence.length})`}
                              </h4>
                              {detail.evidence.length === 0 ? (
                                <p className="text-xs text-slate-500">
                                  {isEn ? 'No evidence entries recorded.' : 'Chưa có bản ghi bằng chứng.'}
                                </p>
                              ) : (
                                <ol className="space-y-2">
                                  {detail.evidence.map((ev) => (
                                    <li
                                      key={ev.seq}
                                      className="rounded-lg border border-slate-200 bg-white p-3 space-y-1.5"
                                    >
                                      <div className="flex flex-wrap items-center justify-between gap-2">
                                        <div className="flex flex-wrap items-center gap-2">
                                          <span className="font-mono text-[11px] font-semibold text-slate-500 tabular-nums">
                                            #{ev.seq}
                                          </span>
                                          <span className="text-xs font-semibold text-slate-900">
                                            {evidenceKindLabel(ev.kind, isEn)}
                                          </span>
                                          {ev.outcome && (
                                            <Badge tone={outcomeTone(ev.outcome)} className="text-[11px]">
                                              {evidenceKindLabel(ev.outcome, isEn)}
                                            </Badge>
                                          )}
                                          <Badge tone="neutral" className="font-mono text-[11px] tabular-nums">
                                            r{ev.config_revision}
                                          </Badge>
                                        </div>
                                        <span
                                          className="text-[11px] text-slate-500 tabular-nums"
                                          title={ev.bucket_end ?? ev.event_at}
                                        >
                                          {formatVietnamStamp(ev.bucket_end ?? ev.event_at, locale)}
                                        </span>
                                      </div>
                                      <EvidencePayloadSummary entry={ev} locale={locale} isEn={isEn} />
                                    </li>
                                  ))}
                                </ol>
                              )}
                              {detail.next_after_seq && <Button disabled={detailLoading} size="sm" variant="secondary"
                                onClick={() => void loadDetail(detail.incident_id, detail)}>
                                {isEn ? 'More evidence' : 'Xem thêm bằng chứng'} ({detail.evidence.length}/{detail.evidence_count})
                              </Button>}
                            </div>

                            <details className="rounded-lg border border-slate-200 bg-white p-3 text-xs">
                              <summary className="cursor-pointer font-semibold text-slate-700 hover:text-orange-700">
                                {isEn
                                  ? 'Config snapshot at episode start'
                                  : 'Bản chụp cấu hình khi mở sự cố'}
                              </summary>
                              <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-50 p-2.5 font-mono text-[11px] text-slate-800">
                                {JSON.stringify(detail.config_snapshot, null, 2)}
                              </pre>
                            </details>
                          </>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
              {filteredItems.length > INCIDENTS_PER_PAGE && (
                <Pagination currentPage={currentPage} totalItems={filteredItems.length} onPageChange={setPage} />
              )}
            </div>
          )}
        </CardContent>
      )}
    </Card>
  );
}
