import * as React from 'react';
import {
  AlertTriangle,
  Bell,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Database,
  History,
  Plus,
  RefreshCw,
  Shield,
  Trash2,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { cn } from '@/lib/utils';
import { createRequestGuard, isAbortError } from './api';
import type { AdminRequestFn } from './types';

export type PreferenceSection = 'access' | 'sources' | 'notifications' | 'audit';
export type WorkspaceRole = 'admin' | 'operator' | 'viewer';
export type NotificationEvent =
  | 'early_warning'
  | 'warning_cleared'
  | 'incident_opened'
  | 'proposal_pending'
  | 'outcome';

export interface PreferencesState {
  revision: number;
  roles: Record<string, WorkspaceRole>;
  notifications: {
    enabled: boolean;
    events: NotificationEvent[];
  };
  sources: {
    prometheus: boolean;
    jaeger: boolean;
    otel: boolean;
  };
}

export interface PreferencesResponse {
  preferences: PreferencesState;
  actor: string;
  oidc: boolean;
  sns_configured: boolean;
  connections: {
    prometheus: boolean;
    jaeger: boolean;
    otel: boolean;
  };
}

export interface AuditItem {
  at: string;
  actor: string;
  resource: string;
  revision: number;
  before: Record<string, unknown> | null;
  after: Record<string, unknown>;
}

export interface PreferencePanelProps {
  section: PreferenceSection;
  request: AdminRequestFn;
  isEn: boolean;
  onSaved?: () => void;
}

const PREFERENCES_PATH = '/v1/admin/preferences';
const AUDIT_PATH = '/v1/admin/audit';
const SUBJECT_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const ROLES: readonly WorkspaceRole[] = ['admin', 'operator', 'viewer'];
const EVENTS: readonly NotificationEvent[] = [
  'early_warning',
  'warning_cleared',
  'incident_opened',
  'proposal_pending',
  'outcome',
];
const SOURCES = ['prometheus', 'jaeger', 'otel'] as const;

const ROLE_LABELS: Record<WorkspaceRole, { vi: string; en: string }> = {
  admin: { vi: 'Quản trị (admin)', en: 'Admin' },
  operator: { vi: 'Vận hành (operator)', en: 'Operator' },
  viewer: { vi: 'Chỉ xem (viewer)', en: 'Viewer' },
};

const EVENT_LABELS: Record<NotificationEvent, { vi: string; en: string; descVi: string; descEn: string }> = {
  early_warning: {
    vi: 'Cảnh báo sớm',
    en: 'Early warning',
    descVi: 'Dự báo nguy cơ suy giảm SLO trước khi xảy ra sự cố.',
    descEn: 'Predicted SLO degradation risk before an incident opens.',
  },
  warning_cleared: {
    vi: 'Hết cảnh báo sớm',
    en: 'Warning cleared',
    descVi: 'Chỉ số rủi ro quay lại vùng an toàn.',
    descEn: 'Risk score returned below the watch threshold.',
  },
  incident_opened: {
    vi: 'Mở sự cố',
    en: 'Incident opened',
    descVi: 'Hệ thống ghi nhận nhóm sự cố mới.',
    descEn: 'A new incident group was opened.',
  },
  proposal_pending: {
    vi: 'Đề xuất chờ duyệt',
    en: 'Proposal pending',
    descVi: 'Có đề xuất xử lý cần người trực phê duyệt.',
    descEn: 'A remediation proposal is awaiting operator approval.',
  },
  outcome: {
    vi: 'Kết quả xử lý',
    en: 'Outcome',
    descVi: 'Trạng thái xác minh cuối cùng sau khi thực thi hoặc đóng.',
    descEn: 'Final verification outcome after execution or closure.',
  },
};

const SOURCE_LABELS: Record<(typeof SOURCES)[number], { vi: string; en: string; descVi: string; descEn: string }> = {
  prometheus: {
    vi: 'Prometheus (SLO động)',
    en: 'Prometheus (dynamic SLO)',
    descVi: 'Tạm dừng theo dõi SLO động của workspace; không ảnh hưởng pipeline lõi.',
    descEn: 'Pauses dynamic SLO monitoring for this workspace; core pipelines stay running.',
  },
  jaeger: {
    vi: 'Jaeger (tra cứu trace)',
    en: 'Jaeger (trace lookup)',
    descVi: 'Tạm dừng truy vấn trace Jaeger của workspace; không ảnh hưởng pipeline lõi.',
    descEn: 'Pauses workspace Jaeger trace lookups; core pipelines stay running.',
  },
  otel: {
    vi: 'OTel Collector metrics',
    en: 'OTel Collector metrics',
    descVi: 'Bật/tắt việc sử dụng metric thu thập từ OTel Collector.',
    descEn: 'Controls use of metrics collected via the OTel Collector.',
  },
};

function isBool(value: unknown): value is boolean {
  return typeof value === 'boolean';
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function isValidPreferencesResponse(raw: unknown): raw is PreferencesResponse {
  if (!isRecord(raw)) return false;
  const { preferences, actor, oidc, sns_configured, connections } = raw;
  if (typeof actor !== 'string' || !actor.trim()) return false;
  if (!isBool(oidc) || !isBool(sns_configured)) return false;
  if (!isRecord(connections) || !SOURCES.every((k) => isBool(connections[k]))) return false;
  if (!isRecord(preferences)) return false;
  if (typeof preferences.revision !== 'number' || !Number.isSafeInteger(preferences.revision) || preferences.revision < 1) {
    return false;
  }
  if (!isRecord(preferences.roles)) return false;
  for (const [k, v] of Object.entries(preferences.roles)) {
    if (!SUBJECT_PATTERN.test(k) || !ROLES.includes(v as WorkspaceRole)) return false;
  }
  if (!isRecord(preferences.notifications)) return false;
  if (!isBool(preferences.notifications.enabled) || !Array.isArray(preferences.notifications.events)) return false;
  if (!preferences.notifications.events.every((e) => typeof e === 'string' && EVENTS.includes(e as NotificationEvent))) {
    return false;
  }
  const sources = preferences.sources;
  if (!isRecord(sources) || !SOURCES.every((k) => isBool(sources[k]))) return false;
  return true;
}

function isValidAuditResponse(raw: unknown): raw is { items: AuditItem[] } {
  if (!isRecord(raw) || !Array.isArray(raw.items)) return false;
  return raw.items.every(
    (item) =>
      isRecord(item) &&
      typeof item.at === 'string' &&
      typeof item.actor === 'string' &&
      typeof item.resource === 'string' &&
      typeof item.revision === 'number' &&
      Number.isSafeInteger(item.revision) &&
      (item.before === null || isRecord(item.before)) &&
      isRecord(item.after),
  );
}

function clonePreferences(p: PreferencesState): PreferencesState {
  return {
    revision: p.revision,
    roles: { ...p.roles },
    notifications: {
      enabled: p.notifications.enabled,
      events: [...p.notifications.events],
    },
    sources: { ...p.sources },
  };
}

function stableEquals(a: PreferencesState, b: PreferencesState): boolean {
  const keysA = Object.keys(a.roles).sort();
  const keysB = Object.keys(b.roles).sort();
  if (keysA.length !== keysB.length || keysA.some((k, i) => k !== keysB[i] || a.roles[k] !== b.roles[k])) {
    return false;
  }
  if (a.notifications.enabled !== b.notifications.enabled) return false;
  if (
    a.notifications.events.length !== b.notifications.events.length ||
    a.notifications.events.some((e, i) => e !== b.notifications.events[i])
  ) {
    return false;
  }
  return SOURCES.every((k) => a.sources[k] === b.sources[k]);
}

async function readErrorMessage(response: Response, isEn: boolean): Promise<string> {
  try {
    const contentType = response.headers.get('content-type') ?? '';
    if (contentType.includes('application/json')) {
      const body = (await response.json()) as Record<string, unknown>;
      const raw = body.detail ?? body.message ?? body.error;
      if (typeof raw === 'string' && raw.trim()) return raw.trim().slice(0, 260);
    }
  } catch {
    // Ignore unreadable error bodies
  }
  return isEn ? `Request failed (HTTP ${response.status}).` : `Yêu cầu thất bại (HTTP ${response.status}).`;
}

function formatTime(iso: string, isEn: boolean): string {
  const parsed = Date.parse(iso);
  if (!Number.isFinite(parsed)) return iso;
  return new Date(parsed).toLocaleString(isEn ? 'en-US' : 'vi-VN');
}

function validateSubject(raw: string, existing: Record<string, WorkspaceRole>, isEn: boolean): string | null {
  const value = raw.trim();
  if (!value) {
    return isEn ? 'Enter a Cognito subject ID.' : 'Nhập mã subject Cognito.';
  }
  if (value.includes('@') || value.includes('://') || !SUBJECT_PATTERN.test(value)) {
    return isEn
      ? 'Use a non-email subject ID (letters, digits, ., _, -; 1–128 chars).'
      : 'Chỉ dùng mã subject không phải email (chữ, số, ., _, -; 1–128 ký tự).';
  }
  if (Object.prototype.hasOwnProperty.call(existing, value)) {
    return isEn ? 'This subject is already listed.' : 'Subject này đã có trong danh sách.';
  }
  return null;
}

export function PreferencePanel({ section, request, isEn, onSaved }: PreferencePanelProps) {
  const guardRef = React.useRef(createRequestGuard());
  const [loading, setLoading] = React.useState(true);
  const [saving, setSaving] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [conflict, setConflict] = React.useState(false);
  const [savedMsg, setSavedMsg] = React.useState<string | null>(null);

  const [prefsData, setPrefsData] = React.useState<PreferencesResponse | null>(null);
  const [draft, setDraft] = React.useState<PreferencesState | null>(null);
  const [newSubject, setNewSubject] = React.useState('');
  const [newRole, setNewRole] = React.useState<WorkspaceRole>('viewer');
  const [subjectError, setSubjectError] = React.useState<string | null>(null);

  const [auditItems, setAuditItems] = React.useState<AuditItem[]>([]);
  const [expandedKeys, setExpandedKeys] = React.useState<Record<string, boolean>>({});

  const loadPreferences = React.useCallback(async () => {
    const token = guardRef.current.start('prefs');
    setLoading(true);
    setError(null);
    setConflict(false);
    setSavedMsg(null);
    try {
      const response = await request(PREFERENCES_PATH, { signal: token.signal });
      if (!guardRef.current.isCurrent('prefs', token.id)) return;
      if (!response.ok) {
        setError(await readErrorMessage(response, isEn));
        return;
      }
      const body: unknown = await response.json();
      if (!guardRef.current.isCurrent('prefs', token.id)) return;
      if (!isValidPreferencesResponse(body)) {
        setError(isEn ? 'Invalid preferences response format.' : 'Dữ liệu cấu hình trả về không hợp lệ.');
        return;
      }
      setPrefsData(body);
      setDraft(clonePreferences(body.preferences));
      setSubjectError(null);
    } catch (err) {
      if (isAbortError(err) || !guardRef.current.isCurrent('prefs', token.id)) return;
      setError(isEn ? 'Unable to load preferences.' : 'Không thể tải cấu hình workspace.');
    } finally {
      if (guardRef.current.finish('prefs', token.id)) setLoading(false);
    }
  }, [request, isEn]);

  const loadAudit = React.useCallback(async () => {
    const token = guardRef.current.start('audit');
    setLoading(true);
    setError(null);
    try {
      const response = await request(AUDIT_PATH, { signal: token.signal });
      if (!guardRef.current.isCurrent('audit', token.id)) return;
      if (!response.ok) {
        setError(await readErrorMessage(response, isEn));
        return;
      }
      const body: unknown = await response.json();
      if (!guardRef.current.isCurrent('audit', token.id)) return;
      if (!isValidAuditResponse(body)) {
        setError(isEn ? 'Invalid audit response format.' : 'Dữ liệu nhật ký trả về không hợp lệ.');
        return;
      }
      setAuditItems(body.items);
    } catch (err) {
      if (isAbortError(err) || !guardRef.current.isCurrent('audit', token.id)) return;
      setError(isEn ? 'Unable to load audit log.' : 'Không thể tải nhật ký kiểm toán.');
    } finally {
      if (guardRef.current.finish('audit', token.id)) setLoading(false);
    }
  }, [request, isEn]);

  React.useEffect(() => {
    const guard = guardRef.current;
    if (section === 'audit') {
      void loadAudit();
    } else {
      void loadPreferences();
    }
    return () => {
      guard.cancelAll();
    };
  }, [section, loadAudit, loadPreferences]);

  const dirty = Boolean(prefsData && draft && !stableEquals(prefsData.preferences, draft));
  const actor = prefsData?.actor ?? '';

  const savePreferences = async () => {
    if (!draft || !prefsData) return;
    if (Object.keys(draft.roles).length > 0 && draft.roles[actor] !== 'admin') {
      setError(
        isEn
          ? 'Cannot save: removing or demoting your own admin role would lock you out.'
          : 'Không thể lưu: tự hạ quyền hoặc xóa chính bạn sẽ gây tự khóa.',
      );
      return;
    }
    const token = guardRef.current.start('save');
    setSaving(true);
    setError(null);
    setConflict(false);
    setSavedMsg(null);
    try {
      const response = await request(PREFERENCES_PATH, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(draft),
        signal: token.signal,
      });
      if (!guardRef.current.isCurrent('save', token.id)) return;
      if (response.status === 409 || response.status === 412) {
        setConflict(true);
        setError(
          isEn
            ? 'Preferences were updated elsewhere (HTTP 409). Reload to avoid overwriting newer changes.'
            : 'Cấu hình đã bị sửa ở phiên khác (HTTP 409). Tải lại để tránh ghi đè dữ liệu mới.',
        );
        return;
      }
      if (!response.ok) {
        setError(await readErrorMessage(response, isEn));
        return;
      }
      const body: unknown = await response.json();
      if (!guardRef.current.isCurrent('save', token.id)) return;
      if (!isValidPreferencesResponse(body)) {
        setError(isEn ? 'Invalid response after saving.' : 'Phản hồi sau khi lưu không hợp lệ.');
        return;
      }
      setPrefsData(body);
      setDraft(clonePreferences(body.preferences));
      setSavedMsg(isEn ? `Saved revision r${body.preferences.revision}.` : `Đã lưu phiên bản r${body.preferences.revision}.`);
      onSaved?.();
    } catch (err) {
      if (isAbortError(err) || !guardRef.current.isCurrent('save', token.id)) return;
      setError(isEn ? 'Network error while saving.' : 'Lỗi mạng khi lưu cấu hình.');
    } finally {
      if (guardRef.current.finish('save', token.id)) setSaving(false);
    }
  };

  const handleAddRole = (event: React.FormEvent) => {
    event.preventDefault();
    if (!draft) return;
    const err = validateSubject(newSubject, draft.roles, isEn);
    if (err) {
      setSubjectError(err);
      return;
    }
    const clean = newSubject.trim();
    const nextRoles: Record<string, WorkspaceRole> = { ...draft.roles, [clean]: newRole };
    if (Object.keys(draft.roles).length === 0 && clean !== actor && !nextRoles[actor]) {
      setSubjectError(
        isEn
          ? `Add your own subject (${actor}) as admin first to avoid self-lockout.`
          : `Hãy thêm chính subject của bạn (${actor}) với quyền admin trước để tránh tự khóa.`,
      );
      return;
    }
    setDraft({ ...draft, roles: nextRoles });
    setNewSubject('');
    setSubjectError(null);
    setSavedMsg(null);
  };

  const toggleEvent = (eventName: NotificationEvent) => {
    if (!draft) return;
    const exists = draft.notifications.events.includes(eventName);
    const next = exists
      ? draft.notifications.events.filter((e) => e !== eventName)
      : EVENTS.filter((e) => e === eventName || draft.notifications.events.includes(e));
    setDraft({ ...draft, notifications: { ...draft.notifications, events: next } });
    setSavedMsg(null);
  };

  const toggleAuditKey = (key: string) => {
    setExpandedKeys((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const headerMeta = {
    access: {
      icon: Shield,
      title: isEn ? 'Access limits' : 'Giới hạn truy cập',
      desc: isEn
        ? 'Only restricts existing Cognito privileges by subject ID in this workspace; cannot elevate roles. Empty list keeps existing privileges.'
        : 'Chỉ thu hẹp quyền Cognito sẵn có theo mã subject trong workspace này; không thể nâng quyền. Để trống sẽ giữ nguyên quyền hiện có.',
    },
    sources: {
      icon: Database,
      title: isEn ? 'Telemetry sources' : 'Nguồn dữ liệu quan sát',
      desc: isEn
        ? 'Badges reflect actual backend connections; switches only toggle configured workspace use and do not change backend bindings or core pipelines.'
        : 'Nhãn phản ánh kết nối thực tế; công tắc chỉ bật/tắt việc dùng trong workspace, không đổi liên kết hạ tầng hay pipeline lõi.',
    },
    notifications: {
      icon: Bell,
      title: isEn ? 'Notification events' : 'Sự kiện thông báo',
      desc: isEn
        ? 'Admin alerts sent only via the linked SNS email topic. No delivery occurs if SNS is unset.'
        : 'Chỉ gửi cảnh báo quản trị qua SNS email topic đã liên kết. Không gửi nếu chưa cấu hình SNS.',
    },
    audit: {
      icon: History,
      title: isEn ? 'Audit history' : 'Nhật ký kiểm toán',
      desc: isEn
        ? 'Newest-first configuration changes with expandable before/after snapshots.'
        : 'Thay đổi cấu hình mới nhất ở trên, có thể mở rộng xem trước/sau.',
    },
  }[section];

  const HeaderIcon = headerMeta.icon;

  return (
    <Card data-testid={`preference-panel-${section}`}>
      <CardHeader className="border-b border-slate-100 py-4 gap-3 flex-wrap">
        <div className="flex items-start gap-2.5 min-w-0">
          <HeaderIcon className="h-5 w-5 text-orange-600 shrink-0 mt-0.5" aria-hidden="true" />
          <div className="min-w-0">
            <CardTitle>{headerMeta.title}</CardTitle>
            <CardDescription>{headerMeta.desc}</CardDescription>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          {section !== 'audit' && prefsData && (
            <Badge tone="neutral" className="font-mono text-[11px] tabular-nums">
              r{prefsData.preferences.revision}
            </Badge>
          )}
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={loading || saving}
            onClick={() => void (section === 'audit' ? loadAudit() : loadPreferences())}
          >
            <RefreshCw className={cn('h-3.5 w-3.5', loading && 'animate-spin')} aria-hidden="true" />
            {isEn ? 'Reload' : 'Tải lại'}
          </Button>
          {section !== 'audit' && (
            <Button
              type="button"
              size="sm"
              disabled={loading || saving || !dirty || conflict}
              onClick={() => void savePreferences()}
            >
              {saving ? (isEn ? 'Saving…' : 'Đang lưu…') : isEn ? 'Save' : 'Lưu'}
            </Button>
          )}
        </div>
      </CardHeader>

      <CardContent className="p-4 space-y-4">
        {error && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800"
          >
            <span className="flex items-center gap-2 min-w-0">
              <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span className="[overflow-wrap:anywhere]">{error}</span>
            </span>
            {conflict && (
              <Button type="button" size="sm" variant="secondary" onClick={() => void loadPreferences()}>
                {isEn ? 'Reload latest' : 'Tải bản mới nhất'}
              </Button>
            )}
          </div>
        )}

        {savedMsg && !error && (
          <div
            role="status"
            aria-live="polite"
            className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800"
          >
            <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{savedMsg}</span>
          </div>
        )}

        {loading && !prefsData && section !== 'audit' && (
          <p className="text-sm text-slate-500">{isEn ? 'Loading preferences…' : 'Đang tải cấu hình…'}</p>
        )}

        {loading && section === 'audit' && auditItems.length === 0 && (
          <p className="text-sm text-slate-500">{isEn ? 'Loading audit log…' : 'Đang tải nhật ký…'}</p>
        )}

        {section === 'access' && prefsData && draft && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600">
              <span>{isEn ? 'Current actor:' : 'Tài khoản hiện tại:'}</span>
              <code className="rounded bg-slate-100 px-2 py-0.5 font-mono text-slate-900 break-all">{actor}</code>
              <Badge tone={prefsData.oidc ? 'success' : 'neutral'} dot={prefsData.oidc}>
                {prefsData.oidc ? 'OIDC' : isEn ? 'Local session' : 'Phiên cục bộ'}
              </Badge>
            </div>

            <form onSubmit={handleAddRole} className="grid grid-cols-1 sm:grid-cols-[1fr_auto_auto] gap-2 items-start" noValidate>
              <div className="min-w-0">
                <label htmlFor="pref-role-subject" className="sr-only">
                  {isEn ? 'Cognito subject ID' : 'Mã subject Cognito'}
                </label>
                <input
                  id="pref-role-subject"
                  type="text"
                  value={newSubject}
                  onChange={(e) => {
                    setNewSubject(e.target.value);
                    if (subjectError) setSubjectError(null);
                  }}
                  placeholder={isEn ? 'Cognito subject ID (non-email)' : 'Mã subject Cognito (không dùng email)'}
                  aria-invalid={Boolean(subjectError)}
                  aria-describedby={subjectError ? 'pref-role-subject-error' : undefined}
                  className={cn(
                    'h-10 w-full rounded-lg border bg-white px-3 text-sm font-mono text-slate-900',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-500/40',
                    subjectError ? 'border-red-400' : 'border-slate-300',
                  )}
                />
                {subjectError && (
                  <p id="pref-role-subject-error" role="alert" className="mt-1 text-xs text-red-700">
                    {subjectError}
                  </p>
                )}
              </div>
              <label htmlFor="pref-role-select" className="sr-only">
                {isEn ? 'Role limit' : 'Giới hạn quyền'}
              </label>
              <select
                id="pref-role-select"
                value={newRole}
                onChange={(e) => setNewRole(e.target.value as WorkspaceRole)}
                className="h-10 rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-500/40"
              >
                {ROLES.map((role) => (
                  <option key={role} value={role}>
                    {isEn ? ROLE_LABELS[role].en : ROLE_LABELS[role].vi}
                  </option>
                ))}
              </select>
              <Button type="submit" variant="secondary" className="h-10">
                <Plus className="h-4 w-4" aria-hidden="true" />
                {isEn ? 'Add' : 'Thêm'}
              </Button>
            </form>

            {Object.keys(draft.roles).length === 0 ? (
              <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50/70 px-3 py-3 text-xs text-slate-600">
                {isEn
                  ? 'No workspace role limits set. Signed-in users inherit their original roles.'
                  : 'Chưa đặt giới hạn riêng. Người dùng đã đăng nhập kế thừa quyền gốc.'}
              </p>
            ) : (
              <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200">
                {Object.entries(draft.roles)
                  .sort(([a], [b]) => a.localeCompare(b))
                  .map(([subject, role]) => {
                    const isSelf = subject === actor;
                    return (
                      <li key={subject} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5">
                        <div className="flex flex-wrap items-center gap-2 min-w-0">
                          <code className="font-mono text-xs text-slate-900 break-all">{subject}</code>
                          {isSelf && <Badge tone="orange">{isEn ? 'You' : 'Bạn'}</Badge>}
                        </div>
                        <div className="flex items-center gap-2 shrink-0">
                          <label htmlFor={`role-${subject}`} className="sr-only">
                            {isEn ? `Role for ${subject}` : `Quyền cho ${subject}`}
                          </label>
                          <select
                            id={`role-${subject}`}
                            value={role}
                            disabled={isSelf}
                            title={
                              isSelf
                                ? isEn
                                  ? 'Self-demotion is blocked.'
                                  : 'Không thể tự hạ quyền của chính mình.'
                                : undefined
                            }
                            onChange={(e) => {
                              setDraft({
                                ...draft,
                                roles: { ...draft.roles, [subject]: e.target.value as WorkspaceRole },
                              });
                              setSavedMsg(null);
                            }}
                            className="h-9 rounded-lg border border-slate-300 bg-white px-2.5 text-xs text-slate-900 disabled:bg-slate-100 disabled:text-slate-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-500/40"
                          >
                            {ROLES.map((opt) => (
                              <option key={opt} value={opt}>
                                {isEn ? ROLE_LABELS[opt].en : ROLE_LABELS[opt].vi}
                              </option>
                            ))}
                          </select>
                          <Button
                            type="button"
                            variant="secondary"
                            size="sm"
                            disabled={isSelf}
                            aria-label={isEn ? `Remove ${subject}` : `Xóa ${subject}`}
                            onClick={() => {
                              const next = { ...draft.roles };
                              delete next[subject];
                              setDraft({ ...draft, roles: next });
                              setSavedMsg(null);
                            }}
                          >
                            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                          </Button>
                        </div>
                      </li>
                    );
                  })}
              </ul>
            )}
          </div>
        )}

        {section === 'sources' && prefsData && draft && (
          <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200">
            {SOURCES.map((sourceKey) => {
              const connected = prefsData.connections[sourceKey];
              const enabled = draft.sources[sourceKey];
              const label = SOURCE_LABELS[sourceKey];
              return (
                <li key={sourceKey} className="p-3 flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <label htmlFor={`source-toggle-${sourceKey}`} className="text-sm font-medium text-slate-900 cursor-pointer">
                        {isEn ? label.en : label.vi}
                      </label>
                      <Badge tone={connected ? 'success' : 'neutral'} dot={connected}>
                        {connected
                          ? isEn ? 'Connected' : 'Kết nối thực'
                          : isEn ? 'Not connected' : 'Chưa kết nối'}
                      </Badge>
                      <Badge tone={enabled ? 'orange' : 'neutral'} className="text-[11px]">
                        {enabled
                          ? isEn ? 'Enabled' : 'Đang bật'
                          : isEn ? 'Disabled' : 'Đang tắt'}
                      </Badge>
                    </div>
                    <p className="text-xs text-slate-600 mt-0.5">{isEn ? label.descEn : label.descVi}</p>
                  </div>
                  <input
                    id={`source-toggle-${sourceKey}`}
                    type="checkbox"
                    role="switch"
                    aria-checked={enabled}
                    checked={enabled}
                    onChange={(e) => {
                      setDraft({
                        ...draft,
                        sources: { ...draft.sources, [sourceKey]: e.target.checked },
                      });
                      setSavedMsg(null);
                    }}
                    className="h-5 w-5 rounded border-slate-300 text-orange-600 accent-orange-600 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-500/40"
                  />
                </li>
              );
            })}
          </ul>
        )}

        {section === 'notifications' && prefsData && draft && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Badge tone={prefsData.sns_configured ? 'success' : 'medium'} dot>
                {prefsData.sns_configured
                  ? isEn ? 'SNS topic linked' : 'Đã liên kết SNS topic'
                  : isEn ? 'SNS not configured' : 'Chưa cấu hình SNS'}
              </Badge>
              {!prefsData.sns_configured && (
                <span className="text-amber-800">
                  {isEn
                    ? 'No email notifications will be delivered until an SNS topic is linked.'
                    : 'Không gửi email thông báo nào cho đến khi liên kết SNS topic.'}
                </span>
              )}
            </div>

            <div className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 p-3">
              <div className="min-w-0">
                <label htmlFor="pref-notif-enabled" className="text-sm font-medium text-slate-900 cursor-pointer">
                  {isEn ? 'Enable SNS email notifications' : 'Bật thông báo email qua SNS'}
                </label>
                <p className="text-xs text-slate-600 mt-0.5">
                  {isEn
                    ? 'Applies only to admin events below via the linked topic.'
                    : 'Chỉ áp dụng cho các sự kiện quản trị bên dưới qua topic đã liên kết.'}
                </p>
              </div>
              <input
                id="pref-notif-enabled"
                type="checkbox"
                role="switch"
                aria-checked={draft.notifications.enabled}
                checked={draft.notifications.enabled}
                onChange={(e) => {
                  setDraft({
                    ...draft,
                    notifications: { ...draft.notifications, enabled: e.target.checked },
                  });
                  setSavedMsg(null);
                }}
                className="h-5 w-5 rounded border-slate-300 text-orange-600 accent-orange-600 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-500/40"
              />
            </div>

            <fieldset className="rounded-lg border border-slate-200 divide-y divide-slate-100">
              <legend className="px-3 text-xs font-semibold text-slate-700">
                {isEn ? 'Subscribed events' : 'Sự kiện đăng ký'}
              </legend>
              {EVENTS.map((eventName) => {
                const checked = draft.notifications.events.includes(eventName);
                const meta = EVENT_LABELS[eventName];
                return (
                  <label
                    key={eventName}
                    htmlFor={`event-${eventName}`}
                    className={cn(
                      'flex items-start justify-between gap-3 px-3 py-2.5 cursor-pointer',
                      !draft.notifications.enabled && 'opacity-65',
                    )}
                  >
                    <div className="min-w-0">
                      <span className="block text-sm font-medium text-slate-900">
                        {isEn ? meta.en : meta.vi}
                      </span>
                      <span className="block text-xs text-slate-600">
                        {isEn ? meta.descEn : meta.descVi}
                      </span>
                    </div>
                    <input
                      id={`event-${eventName}`}
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleEvent(eventName)}
                      className="mt-1 h-4 w-4 rounded border-slate-300 accent-orange-600 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-500/40"
                    />
                  </label>
                );
              })}
            </fieldset>
          </div>
        )}

        {section === 'audit' && !loading && (
          auditItems.length === 0 ? (
            <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50/70 px-3 py-4 text-xs text-slate-600">
              {isEn ? 'No configuration changes recorded yet.' : 'Chưa có thay đổi cấu hình nào được ghi nhận.'}
            </p>
          ) : (
            <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200">
              {auditItems.map((item, idx) => {
                const key = `${item.resource}-${item.revision}-${item.at}-${idx}`;
                const expanded = Boolean(expandedKeys[key]);
                return (
                  <li key={key} className="min-w-0">
                    <button
                      type="button"
                      aria-expanded={expanded}
                      onClick={() => toggleAuditKey(key)}
                      className="w-full flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 text-left hover:bg-slate-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-orange-500/40"
                    >
                      <div className="flex flex-wrap items-center gap-2 min-w-0">
                        {expanded ? (
                          <ChevronDown className="h-4 w-4 text-slate-500 shrink-0" aria-hidden="true" />
                        ) : (
                          <ChevronRight className="h-4 w-4 text-slate-500 shrink-0" aria-hidden="true" />
                        )}
                        <code className="text-xs font-semibold text-slate-900 break-all">{item.resource}</code>
                        <Badge tone="neutral" className="font-mono text-[11px] tabular-nums">
                          r{item.revision}
                        </Badge>
                        <code className="text-xs text-slate-600 break-all">{item.actor}</code>
                      </div>
                      <span className="text-xs text-slate-500 tabular-nums shrink-0">
                        {formatTime(item.at, isEn)}
                      </span>
                    </button>
                    {expanded && (
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 border-t border-slate-100 bg-slate-50/70 p-3">
                        <div className="min-w-0">
                          <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500 mb-1">
                            {isEn ? 'Before' : 'Trước'}
                          </div>
                          <pre className="overflow-x-auto rounded border border-slate-200 bg-white p-2 text-[11px] leading-relaxed text-slate-800">
                            {item.before === null ? 'null' : JSON.stringify(item.before, null, 2)}
                          </pre>
                        </div>
                        <div className="min-w-0">
                          <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500 mb-1">
                            {isEn ? 'After' : 'Sau'}
                          </div>
                          <pre className="overflow-x-auto rounded border border-slate-200 bg-white p-2 text-[11px] leading-relaxed text-slate-800">
                            {JSON.stringify(item.after, null, 2)}
                          </pre>
                        </div>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )
        )}
      </CardContent>
    </Card>
  );
}
