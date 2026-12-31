import * as React from 'react';
import { AnimatePresence, MotionConfig, motion } from 'framer-motion';
import {
  Activity,
  AlertTriangle,
  Archive,
  ArrowLeft,
  Bell,
  CheckCircle2,
  Clock,
  Database,
  History,
  Layers,
  LayoutDashboard,
  Lock,
  Menu,
  Pencil,
  Plus,
  Radar,
  RefreshCw,
  RotateCcw,
  ScrollText,
  Search,
  ServerCog,
  Shield,
  ShieldAlert,
  X,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { NativeDialog } from '@/components/ui/dialog';
import { OpsTabs } from '@/components/ui/tabs';
import { WorkspaceSelector } from '@/components/WorkspaceSelector';
import { useLocale, type Locale } from '@/i18n/LocaleContext';
import { cn, formatNumber, formatRelativeMinutes, formatVietnamStamp } from '@/lib/utils';
import { ECOMMERCE_CORE_SERVICES, validateWorkspaceName } from '@/live/workspace';
import {
  archiveEndpoint,
  createRequestGuard,
  fetchDiscovery,
  fetchServiceHistory,
  fetchEndpointHistory,
  serviceKey,
  sameEndpoint,
  fetchServices,
  fetchWorkspace,
  isAbortError,
  restoreArchivedEndpoint,
  saveService,
  updateWorkspace,
  verifyEndpointKey,
  verifyServiceEndpoint,
} from './api';
import {
  EcommerceCoreServicesCard,
  EducationSuggestedCard,
  WorkspaceSettingsCard,
} from './WorkspacePanels';
import { PreferencePanel, type PreferenceSection } from './PreferencePanel';
import { SpacesPanel } from './SpacesPanel';
import {
  AdminApiError,
  HTTP_METHODS,
  ROUTE_MAX_LENGTH,
  SERVICE_NAME_MAX_LENGTH,
  buildServicePayload,
  isCoreService,
  validateEndpointDraft,
  validateServiceDraft,
  type AdminAppProps,
  type DiscoveredService,
  type Service,
  type ServiceDraft,
  type ServiceFieldErrors,
  type ServiceHistoryEntry,
  type VerifyResponse,
} from './types';

type AdminSection =
  | 'overview'
  | 'services'
  | 'discovery'
  | 'workspaces'
  | 'sources'
  | 'access'
  | 'notifications'
  | 'audit';
type EnabledFilter = 'all' | 'enabled' | 'disabled' | 'archived';

interface EditorState {
  mode: 'create' | 'edit';
  revision: number;
  source: Service | null;
  draft: ServiceDraft;
}

const EMPTY_DRAFT: ServiceDraft = {
  name: '',
  method: 'GET',
  route: '/',
  p95_ms: '500',
  error_rate_pct: '1',
  enabled: true,
};

function draftFromService(service: Service): ServiceDraft {
  return {
    name: service.name,
    method: service.method.toUpperCase(),
    route: service.route,
    p95_ms: String(service.p95_ms),
    error_rate_pct: String(service.error_rate_pct),
    enabled: service.enabled,
  };
}

function draftFromDiscovery(item: Pick<DiscoveredService, 'name' | 'method' | 'route'>): ServiceDraft {
  return {
    name: item.name,
    method: item.method.toUpperCase(),
    route: item.route,
    p95_ms: '500',
    error_rate_pct: '1',
    enabled: true,
  };
}

function normalizeError(error: unknown, isEn: boolean): AdminApiError {
  if (error instanceof AdminApiError) return error;
  const message =
    error instanceof Error && error.message
      ? error.message
      : isEn
        ? 'Unexpected request failure.'
        : 'Yêu cầu thất bại ngoài dự kiến.';
  return new AdminApiError('network', message);
}

function formatErrorMessage(error: AdminApiError, isEn: boolean): { title: string; body: string } {
  switch (error.kind) {
    case 'forbidden':
      return {
        title: isEn ? 'Access denied (403)' : 'Không có quyền quản trị (403)',
        body: isEn
          ? 'Your session does not have permission to view or change admin service configuration.'
          : 'Phiên đăng nhập hiện tại không có quyền xem hoặc thay đổi cấu hình quản trị.',
      };
    case 'conflict':
      return {
        title: `${isEn ? 'Revision conflict' : 'Xung đột phiên bản'} (${error.status})`,
        body: isEn
          ? 'This configuration already exists or has changed. Reload the latest configuration before saving again.'
          : 'Cấu hình đã tồn tại hoặc đã thay đổi. Hãy tải lại bản mới nhất trước khi lưu.',
      };
    case 'unavailable':
      return {
        title: isEn ? 'Admin API unavailable (503)' : 'Dịch vụ quản trị tạm ngưng (503)',
        body: isEn
          ? 'The configuration backend is temporarily unavailable. Retry in a moment.'
          : 'Hệ thống cấu hình tạm thời không khả dụng. Vui lòng thử lại sau ít phút.',
      };
    case 'validation':
      return {
        title: isEn ? 'Invalid server response' : 'Phản hồi không hợp lệ',
        body: error.detail || error.message,
      };
    case 'network':
      return {
        title: isEn ? 'Connection error' : 'Lỗi kết nối',
        body: error.message,
      };
    default:
      return {
        title: error.status
          ? isEn
            ? `Request failed (${error.status})`
            : `Yêu cầu thất bại (${error.status})`
          : isEn
            ? 'Request failed'
            : 'Yêu cầu thất bại',
        body: error.detail || error.message,
      };
  }
}

function ErrorBanner({
  error,
  isEn,
  onRetry,
  onReload,
  onExit,
  onDismiss,
}: {
  error: AdminApiError;
  isEn: boolean;
  onRetry?: () => void;
  onReload?: () => void;
  onExit?: () => void;
  onDismiss?: () => void;
}) {
  const { title, body } = formatErrorMessage(error, isEn);
  const Icon =
    error.kind === 'forbidden'
      ? Lock
      : error.kind === 'conflict'
        ? AlertTriangle
        : ShieldAlert;

  const toneClass =
    error.kind === 'conflict'
      ? 'border-amber-200 bg-amber-50 text-amber-950'
      : 'border-red-200 bg-red-50 text-red-900';

  return (
    <div
      role="alert"
      data-testid={`admin-error-${error.kind}`}
      className={cn(
        'min-w-0 rounded-xl border p-4 text-sm flex flex-col sm:flex-row sm:items-start justify-between gap-3',
        toneClass,
      )}
    >
      <div className="flex items-start gap-3 min-w-0">
        <Icon className="h-5 w-5 shrink-0 mt-0.5" aria-hidden="true" />
        <div className="min-w-0">
          <p className="font-semibold">{title}</p>
          <p className="mt-0.5 text-xs sm:text-sm opacity-90 break-words [overflow-wrap:anywhere]">
            {body}
          </p>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2 shrink-0">
        {error.kind === 'conflict' && onReload && (
          <Button variant="secondary" size="sm" onClick={onReload}>
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            {isEn ? 'Reload latest' : 'Tải bản mới nhất'}
          </Button>
        )}
        {error.kind === 'unavailable' && onRetry && (
          <Button variant="secondary" size="sm" onClick={onRetry}>
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            {isEn ? 'Retry' : 'Thử lại'}
          </Button>
        )}
        {error.kind === 'forbidden' && onExit && (
          <Button variant="secondary" size="sm" onClick={onExit}>
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
            {isEn ? 'Back to Operations' : 'Về Operations'}
          </Button>
        )}
        {onDismiss && (
          <Button variant="ghost" size="sm" onClick={onDismiss} aria-label={isEn ? 'Dismiss error' : 'Đóng thông báo lỗi'}>
            <X className="h-4 w-4" aria-hidden="true" />
          </Button>
        )}
      </div>
    </div>
  );
}

function VerifyBadge({ result, isEn }: { result: VerifyResponse; isEn: boolean }) {
  const meta =
    result.status === 'ready'
      ? {
          tone: 'success' as const,
          label: isEn ? 'Ready' : 'Sẵn sàng',
        }
      : result.status === 'waiting'
        ? {
            tone: 'medium' as const,
            label: isEn ? 'Waiting' : 'Đang chờ',
          }
        : {
            tone: 'high' as const,
            label: isEn ? 'Insufficient' : 'Chưa đủ dữ liệu',
          };

  return (
    <div className="flex flex-col gap-0.5 min-w-0">
      <Badge tone={meta.tone} dot className="w-fit">
        {meta.label}
      </Badge>
      <span className="text-[11px] text-slate-500 tabular-nums">
        {formatNumber(result.requests, 0, isEn ? 'en' : 'vi')}{' '}
        {isEn ? 'req' : 'lượt'}
        {result.last_seen ? ` · ${formatRelativeMinutes(result.last_seen, isEn ? 'en' : 'vi')}` : ''}
      </span>
    </div>
  );
}

function MethodTag({ method }: { method: string }) {
  return (
    <span className="inline-flex items-center rounded-md border border-slate-200 bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] font-bold uppercase text-slate-700 shrink-0">
      {method}
    </span>
  );
}

function EndpointCell({ method, route }: { method: string; route: string }) {
  return (
    <div className="flex items-center gap-2 min-w-0">
      <MethodTag method={method} />
      <code className="font-mono text-xs text-slate-700 break-all">{route}</code>
    </div>
  );
}

function KpiCard({
  label,
  value,
  icon: Icon,
  iconClassName,
}: {
  label: string;
  value: string;
  icon: React.ComponentType<{ className?: string }>;
  iconClassName: string;
}) {
  return (
    <Card>
      <CardContent className="p-4 flex items-center justify-between gap-3">
        <div>
          <p className="text-xs font-medium text-slate-500">{label}</p>
          <p className="mt-1 text-2xl font-bold text-slate-900 tabular-nums">{value}</p>
        </div>
        <span className={cn('flex h-10 w-10 items-center justify-center rounded-xl', iconClassName)}>
          <Icon className="h-5 w-5" aria-hidden="true" />
        </span>
      </CardContent>
    </Card>
  );
}

function SearchField({
  id,
  label,
  value,
  onChange,
  placeholder,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder: string;
}) {
  return (
    <div className="relative w-full sm:w-72">
      <Search
        className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"
        aria-hidden="true"
      />
      <label htmlFor={id} className="sr-only">
        {label}
      </label>
      <input
        id={id}
        type="search"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className="h-9 w-full rounded-lg border border-slate-200 bg-white pl-9 pr-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-orange-500"
      />
    </div>
  );
}

export default function AdminApp({
  request,
  onExit,
  endpointsEnabled = false,
  managementEnabled = false,
  workspace = null,
  workspaces = [],
  onSwitchWorkspace,
  onWorkspaceUpdated,
  onReloadWorkspace,
}: AdminAppProps) {
  const { locale, setLocale, isEn } = useLocale();
  const isEcommerce = workspace?.kind === 'ecommerce';
  const isUnified = Boolean(managementEnabled && workspace && endpointsEnabled);
  const isLegacyEcommerce = isEcommerce && !endpointsEnabled;
  const isEducation = workspace?.kind === 'education';
  const [section, setSection] = React.useState<AdminSection>(isUnified ? 'overview' : 'services');
  const activeSection: AdminSection = isLegacyEcommerce
    ? 'services'
    : !isUnified && section !== 'services' && section !== 'discovery'
      ? 'services'
      : section;
  const [mobileNavOpen, setMobileNavOpen] = React.useState(false);
  const [workspaceDraft, setWorkspaceDraft] = React.useState(workspace?.name ?? '');
  const [workspaceSaving, setWorkspaceSaving] = React.useState(false);
  const [workspaceReloading, setWorkspaceReloading] = React.useState(false);
  const [workspaceFieldError, setWorkspaceFieldError] = React.useState<string | null>(null);
  const [workspaceError, setWorkspaceError] = React.useState<AdminApiError | null>(null);
  const workspaceId = workspace?.id ?? null;
  const workspaceOrigin = workspace?.origin;
  const onWorkspaceUpdatedRef = React.useRef(onWorkspaceUpdated);
  onWorkspaceUpdatedRef.current = onWorkspaceUpdated;
  const isEnRef = React.useRef(isEn);
  isEnRef.current = isEn;
  const [ecommerceVerified, setEcommerceVerified] = React.useState(false);
  const [ecommerceAuthLoading, setEcommerceAuthLoading] = React.useState(isEcommerce);
  const [ecommerceAuthError, setEcommerceAuthError] = React.useState<AdminApiError | null>(null);

  const verifyEcommerceWorkspace = React.useCallback(
    async (signal?: AbortSignal) => {
      if (!isEcommerce || !workspaceId) return;
      setEcommerceAuthLoading(true);
      setEcommerceAuthError(null);
      try {
        const fresh = await fetchWorkspace(request, signal);
        if (signal?.aborted) return;
        if (fresh.id !== workspaceId || fresh.origin !== workspaceOrigin) {
          throw new AdminApiError('validation', 'Workspace identity mismatch');
        }
        onWorkspaceUpdatedRef.current?.(fresh);
        setEcommerceVerified(true);
      } catch (err) {
        if (signal?.aborted || isAbortError(err)) return;
        setEcommerceVerified(false);
        setEcommerceAuthError(normalizeError(err, isEnRef.current));
      } finally {
        if (!signal?.aborted) setEcommerceAuthLoading(false);
      }
    },
    [isEcommerce, workspaceId, workspaceOrigin, request],
  );

  React.useEffect(() => {
    if (!isEcommerce) {
      setEcommerceVerified(false);
      setEcommerceAuthError(null);
      setEcommerceAuthLoading(false);
      return;
    }
    const controller = new AbortController();
    void verifyEcommerceWorkspace(controller.signal);
    return () => controller.abort();
  }, [isEcommerce, verifyEcommerceWorkspace]);

  React.useEffect(() => {
    setWorkspaceDraft(workspace?.name ?? '');
    setWorkspaceFieldError(null);
    setWorkspaceError(null);
  }, [workspace?.id, workspace?.revision, workspace?.name]);

  const [services, setServices] = React.useState<Service[]>([]);
  const [archivedServices, setArchivedServices] = React.useState<Service[]>([]);
  const [servicesLoading, setServicesLoading] = React.useState(true);
  const [servicesError, setServicesError] = React.useState<AdminApiError | null>(null);
  const [archiveTarget, setArchiveTarget] = React.useState<Service | null>(null);
  const [archiving, setArchiving] = React.useState(false);
  const [archiveError, setArchiveError] = React.useState<AdminApiError | null>(null);
  const [restoringArchivedKey, setRestoringArchivedKey] = React.useState<string | null>(null);

  const [discovery, setDiscovery] = React.useState<DiscoveredService[]>([]);
  const [discoveryLoading, setDiscoveryLoading] = React.useState(true);
  const [discoveryError, setDiscoveryError] = React.useState<AdminApiError | null>(null);

  const [searchQuery, setSearchQuery] = React.useState('');
  const [enabledFilter, setEnabledFilter] = React.useState<EnabledFilter>('all');
  const [discoveryQuery, setDiscoveryQuery] = React.useState('');

  const [statusNotice, setStatusNotice] = React.useState<string | null>(null);
  const [actionError, setActionError] = React.useState<AdminApiError | null>(null);

  const [verifyMap, setVerifyMap] = React.useState<Record<string, VerifyResponse>>({});
  const [verifyingKeys, setVerifyingKeys] = React.useState<Record<string, boolean>>({});
  const [togglingName, setTogglingName] = React.useState<string | null>(null);

  const verifyGuardRef = React.useRef<ReturnType<typeof createRequestGuard> | null>(null);
  const editorVerifyGuardRef = React.useRef<ReturnType<typeof createRequestGuard> | null>(null);
  const historyGuardRef = React.useRef<ReturnType<typeof createRequestGuard> | null>(null);
  if (!verifyGuardRef.current) verifyGuardRef.current = createRequestGuard();
  if (!editorVerifyGuardRef.current) editorVerifyGuardRef.current = createRequestGuard();
  if (!historyGuardRef.current) historyGuardRef.current = createRequestGuard();

  const editorEndpointRef = React.useRef<string | null>(null);
  const historyKeyRef = React.useRef<string | null>(null);

  // Service Editor Dialog state
  const [editor, setEditor] = React.useState<EditorState | null>(null);
  const [fieldErrors, setFieldErrors] = React.useState<ServiceFieldErrors>({});
  const [editorError, setEditorError] = React.useState<AdminApiError | null>(null);
  const [editorSaving, setEditorSaving] = React.useState(false);
  const [editorVerify, setEditorVerify] = React.useState<VerifyResponse | null>(null);
  const [editorVerifying, setEditorVerifying] = React.useState(false);
  const [touchedFields, setTouchedFields] = React.useState<Record<string, boolean>>({});

  // History & Restore Dialog state
  const [historyTarget, setHistoryTarget] = React.useState<Service | null>(null);
  const [historyItems, setHistoryItems] = React.useState<ServiceHistoryEntry[]>([]);
  const [historyNext, setHistoryNext] = React.useState<number | null>(null);
  const [historyLoading, setHistoryLoading] = React.useState(false);
  const [historyError, setHistoryError] = React.useState<AdminApiError | null>(null);
  const [restoreCandidate, setRestoreCandidate] = React.useState<ServiceHistoryEntry | null>(null);
  const [restoring, setRestoring] = React.useState(false);

  const sortServices = (list: Service[]) =>
    [...list].sort(
      (a, b) =>
        a.name.localeCompare(b.name) ||
        a.method.localeCompare(b.method) ||
        a.route.localeCompare(b.route),
    );

  const loadServices = React.useCallback(
    async (signal?: AbortSignal) => {
      if (isLegacyEcommerce) {
        setServices([]);
        setArchivedServices([]);
        setServicesError(null);
        setServicesLoading(false);
        return;
      }
      setServicesLoading(true);
      setServicesError(null);
      try {
        const [items, archived] = endpointsEnabled
          ? await Promise.all([
              fetchServices(request, signal, true, false),
              fetchServices(request, signal, true, true),
            ])
          : [await fetchServices(request, signal, false), []];
        if (signal?.aborted) return;
        setServices(items);
        setArchivedServices(archived);
      } catch (err) {
        if (signal?.aborted || (err instanceof DOMException && err.name === 'AbortError')) return;
        setServicesError(normalizeError(err, isEn));
      } finally {
        if (!signal?.aborted) setServicesLoading(false);
      }
    },
    [request, isEn, endpointsEnabled, isLegacyEcommerce],
  );

  const loadDiscovery = React.useCallback(
    async (signal?: AbortSignal) => {
      if (isLegacyEcommerce) {
        setDiscovery([]);
        setDiscoveryError(null);
        setDiscoveryLoading(false);
        return;
      }
      setDiscoveryLoading(true);
      setDiscoveryError(null);
      try {
        const items = await fetchDiscovery(request, signal);
        if (signal?.aborted) return;
        setDiscovery(items);
      } catch (err) {
        if (signal?.aborted || (err instanceof DOMException && err.name === 'AbortError')) return;
        setDiscoveryError(normalizeError(err, isEn));
      } finally {
        if (!signal?.aborted) setDiscoveryLoading(false);
      }
    },
    [request, isEn, isLegacyEcommerce],
  );

  const handleWorkspaceReload = React.useCallback(async () => {
    if (!onReloadWorkspace) return;
    setWorkspaceReloading(true);
    setWorkspaceError(null);
    setWorkspaceFieldError(null);
    try {
      const fresh = await onReloadWorkspace();
      if (fresh) {
        setWorkspaceDraft(fresh.name);
        setStatusNotice(
          isEn
            ? `Reloaded workspace "${fresh.name}" (r${fresh.revision}).`
            : `Đã tải lại workspace "${fresh.name}" (r${fresh.revision}).`,
        );
      }
    } catch (err) {
      setWorkspaceError(normalizeError(err, isEn));
    } finally {
      setWorkspaceReloading(false);
    }
  }, [onReloadWorkspace, isEn]);

  const handleWorkspaceSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!workspace) return;
    const errorMsg = validateWorkspaceName(workspaceDraft, isEn);
    if (errorMsg) {
      setWorkspaceFieldError(errorMsg);
      return;
    }
    const trimmed = workspaceDraft.trim();
    if (trimmed === workspace.name) return;
    setWorkspaceFieldError(null);
    setWorkspaceError(null);
    setWorkspaceSaving(true);
    try {
      const updated = await updateWorkspace(request, {
        name: trimmed,
        revision: workspace.revision,
      });
      onWorkspaceUpdated?.(updated);
      setWorkspaceDraft(updated.name);
      setStatusNotice(
        isEn
          ? `Updated workspace name to "${updated.name}" (r${updated.revision}).`
          : `Đã cập nhật tên workspace thành "${updated.name}" (r${updated.revision}).`,
      );
    } catch (err) {
      setWorkspaceError(normalizeError(err, isEn));
    } finally {
      setWorkspaceSaving(false);
    }
  };

  const refreshAll = React.useCallback(() => {
    setActionError(null);
    if (isLegacyEcommerce) {
      if (onReloadWorkspace) void handleWorkspaceReload();
      return;
    }
    void loadServices();
    void loadDiscovery();
  }, [isLegacyEcommerce, onReloadWorkspace, handleWorkspaceReload, loadServices, loadDiscovery]);

  React.useEffect(() => {
    const controller = new AbortController();
    void loadServices(controller.signal);
    void loadDiscovery(controller.signal);
    return () => controller.abort();
  }, [loadServices, loadDiscovery]);

  React.useEffect(
    () => () => {
      verifyGuardRef.current?.cancelAll();
      editorVerifyGuardRef.current?.cancelAll();
      historyGuardRef.current?.cancelAll();
    },
    [],
  );

  React.useEffect(() => {
    if (!statusNotice) return;
    const id = window.setTimeout(() => setStatusNotice(null), 5000);
    return () => window.clearTimeout(id);
  }, [statusNotice]);

  const identity = React.useCallback((item: Service | DiscoveredService) => endpointsEnabled
    ? verifyEndpointKey(item.name, item.method, item.route) : item.name, [endpointsEnabled]);
  const configured = React.useMemo(() => {
    const map = new Map<string, Service>();
    for (const s of services) map.set(identity(s), s);
    return map;
  }, [services, identity]);

  const existingNames = React.useMemo(() => new Set(endpointsEnabled ? [] : services.map((s) => s.name)), [services, endpointsEnabled]);

  const filteredServices = React.useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const source = enabledFilter === 'archived' && endpointsEnabled ? archivedServices : services;
    return source.filter((s) => {
      if (enabledFilter === 'enabled' && !s.enabled) return false;
      if (enabledFilter === 'disabled' && s.enabled) return false;
      if (!q) return true;
      return (
        s.name.toLowerCase().includes(q) ||
        s.route.toLowerCase().includes(q) ||
        s.method.toLowerCase().includes(q)
      );
    });
  }, [services, archivedServices, endpointsEnabled, searchQuery, enabledFilter]);

  const filteredDiscovery = React.useMemo(() => {
    const q = discoveryQuery.trim().toLowerCase();
    if (!q) return discovery;
    return discovery.filter(
      (d) =>
        d.name.toLowerCase().includes(q) ||
        d.route.toLowerCase().includes(q) ||
        d.method.toLowerCase().includes(q),
    );
  }, [discovery, discoveryQuery]);

  const enabledCount = services.filter((s) => s.enabled).length;
  const disabledCount = services.length - enabledCount;
  const unconfiguredCount = discovery.filter((d) => !configured.has(identity(d))).length;

  const runVerify = async (payload: { name: string; method: string; route: string }) => {
    const key = verifyEndpointKey(payload.name, payload.method, payload.route);
    const guard = verifyGuardRef.current!;
    const token = guard.start(key);
    setVerifyingKeys((prev) => ({ ...prev, [key]: true }));
    setActionError(null);
    try {
      const result = await verifyServiceEndpoint(request, payload, token.signal);
      if (!guard.isCurrent(key, token.id)) return;
      setVerifyMap((prev) => ({ ...prev, [key]: result }));
      setStatusNotice(
        isEn
          ? `Verified ${payload.name}: ${result.status} (${result.requests} requests).`
          : `Đã kiểm tra ${payload.name}: ${result.status} (${result.requests} lượt).`,
      );
    } catch (err) {
      if (isAbortError(err) || !guard.isCurrent(key, token.id)) return;
      setActionError(normalizeError(err, isEn));
    } finally {
      if (guard.finish(key, token.id)) {
        setVerifyingKeys((prev) => {
          const next = { ...prev };
          delete next[key];
          return next;
        });
      }
    }
  };

  const handleToggleEnabled = async (service: Service) => {
    if (isCoreService(service)) return;
    setTogglingName(serviceKey(service));
    setActionError(null);
    try {
      const updated = await saveService(request, {
        ...service,
        enabled: !service.enabled,
      }, undefined, endpointsEnabled);
      setServices((prev) => prev.map((s) => (sameEndpoint(s, updated) ? updated : s)));
      setStatusNotice(
        isEn
          ? `${updated.name} ${updated.enabled ? 'enabled' : 'disabled'} (r${updated.revision}).`
          : `Đã ${updated.enabled ? 'bật' : 'tắt'} ${updated.name} (r${updated.revision}).`,
      );
    } catch (err) {
      setActionError(normalizeError(err, isEn));
    } finally {
      setTogglingName(null);
    }
  };

  const openArchiveDialog = (service: Service) => {
    if (!endpointsEnabled || isCoreService(service) || !service.endpoint_id) return;
    setArchiveError(null);
    setArchiveTarget(service);
  };

  const closeArchiveDialog = () => {
    if (archiving) return;
    setArchiveTarget(null);
    setArchiveError(null);
  };

  const confirmArchive = async () => {
    if (!archiveTarget || isCoreService(archiveTarget)) return;
    setArchiving(true);
    setArchiveError(null);
    try {
      const archived = await archiveEndpoint(request, archiveTarget);
      setServices((prev) => prev.filter((s) => !sameEndpoint(s, archived)));
      setArchivedServices((prev) => {
        const exists = prev.some((s) => sameEndpoint(s, archived));
        return sortServices(
          exists
            ? prev.map((s) => (sameEndpoint(s, archived) ? archived : s))
            : [...prev, archived],
        );
      });
      setArchiveTarget(null);
      setStatusNotice(
        isEn
          ? `Archived ${archived.name} (${archived.method} ${archived.route}, r${archived.revision}).`
          : `Đã lưu trữ ${archived.name} (${archived.method} ${archived.route}, r${archived.revision}).`,
      );
    } catch (err) {
      setArchiveError(normalizeError(err, isEn));
    } finally {
      setArchiving(false);
    }
  };

  const handleRestoreArchived = async (service: Service) => {
    if (!endpointsEnabled) return;
    const key = serviceKey(service);
    setRestoringArchivedKey(key);
    setActionError(null);
    try {
      const restored = await restoreArchivedEndpoint(request, service);
      setArchivedServices((prev) => prev.filter((s) => !sameEndpoint(s, restored)));
      setServices((prev) => {
        const exists = prev.some((s) => sameEndpoint(s, restored));
        return sortServices(
          exists
            ? prev.map((s) => (sameEndpoint(s, restored) ? restored : s))
            : [...prev, restored],
        );
      });
      setStatusNotice(
        isEn
          ? `Restored ${restored.name} (${restored.method} ${restored.route}, r${restored.revision}).`
          : `Đã khôi phục ${restored.name} (${restored.method} ${restored.route}, r${restored.revision}).`,
      );
    } catch (err) {
      setActionError(normalizeError(err, isEn));
    } finally {
      setRestoringArchivedKey(null);
    }
  };

  const resetEditorVerify = () => {
    editorVerifyGuardRef.current?.cancelAll();
    setEditorVerify(null);
    setEditorVerifying(false);
  };

  const openCreateEditor = (prefill?: Pick<DiscoveredService, 'name' | 'method' | 'route'>) => {
    if (isLegacyEcommerce) return;
    const draft = prefill ? draftFromDiscovery(prefill) : { ...EMPTY_DRAFT };
    resetEditorVerify();
    editorEndpointRef.current = verifyEndpointKey(draft.name, draft.method, draft.route);
    setEditor({
      mode: 'create',
      revision: 0,
      source: null,
      draft,
    });
    setFieldErrors({});
    setEditorError(null);
    setTouchedFields({});
  };

  const openEditEditor = (service: Service) => {
    if (isLegacyEcommerce) return;
    const draft = draftFromService(service);
    resetEditorVerify();
    editorEndpointRef.current = verifyEndpointKey(draft.name, draft.method, draft.route);
    setEditor({
      mode: 'edit',
      revision: service.revision,
      source: service,
      draft,
    });
    setFieldErrors({});
    setEditorError(null);
    setTouchedFields({});
  };

  const closeEditor = () => {
    if (editorSaving) return;
    resetEditorVerify();
    editorEndpointRef.current = null;
    setEditor(null);
    setFieldErrors({});
    setEditorError(null);
    setTouchedFields({});
  };

  const editorIsCore = Boolean(
    editor?.mode === 'edit' && editor.source && isCoreService(editor.source),
  );

  const updateDraftField = <K extends keyof ServiceDraft>(key: K, value: ServiceDraft[K]) => {
    editorVerifyGuardRef.current?.cancel('reload');
    setEditor((prev) => {
      if (!prev) return prev;
      const allowCore = prev.mode === 'edit' && Boolean(prev.source && isCoreService(prev.source));
      const nextDraft = { ...prev.draft, [key]: value };
      if (key === 'name' || key === 'method' || key === 'route') {
        const nextEndpoint = verifyEndpointKey(nextDraft.name, nextDraft.method, nextDraft.route);
        if (nextEndpoint !== editorEndpointRef.current) {
          editorEndpointRef.current = nextEndpoint;
          resetEditorVerify();
          setEditorError((err) => (err?.kind === 'validation' ? null : err));
        }
      }
      if (touchedFields[key]) {
        setFieldErrors(
          validateServiceDraft(nextDraft, {
            isEditing: prev.mode === 'edit',
            existingNames,
            isEn,
            allowCore,
          }),
        );
      }
      return { ...prev, draft: nextDraft };
    });
  };

  const markFieldTouched = (key: keyof ServiceDraft) => {
    setTouchedFields((prev) => ({ ...prev, [key]: true }));
    if (!editor) return;
    setFieldErrors(
      validateServiceDraft(editor.draft, {
        isEditing: editor.mode === 'edit',
        existingNames,
        isEn,
        allowCore: editorIsCore,
      }),
    );
  };

  const handleEditorVerify = async () => {
    if (!editor) return;
    const endpointErrors = validateEndpointDraft(editor.draft, {
      isEditing: editor.mode === 'edit',
      existingNames,
      isEn,
      allowCore: editorIsCore,
    });
    if (Object.keys(endpointErrors).length > 0) {
      setTouchedFields((prev) => ({ ...prev, name: true, method: true, route: true }));
      setFieldErrors((prev) => ({ ...prev, ...endpointErrors }));
      setEditorError(null);
      return;
    }
    const name = editor.draft.name.trim();
    const method = editor.draft.method.trim().toUpperCase();
    const route = editor.draft.route.trim();
    const key = verifyEndpointKey(name, method, route);
    editorEndpointRef.current = key;
    const guard = editorVerifyGuardRef.current!;
    const token = guard.start('editor');
    setEditorVerifying(true);
    setEditorError(null);
    try {
      const result = await verifyServiceEndpoint(request, { name, method, route }, token.signal);
      if (!guard.isCurrent('editor', token.id) || editorEndpointRef.current !== key) return;
      setEditorVerify(result);
      setVerifyMap((prev) => ({ ...prev, [key]: result }));
    } catch (err) {
      if (isAbortError(err) || !guard.isCurrent('editor', token.id) || editorEndpointRef.current !== key) return;
      setEditorError(normalizeError(err, isEn));
    } finally {
      if (guard.finish('editor', token.id)) setEditorVerifying(false);
    }
  };

  const handleReloadAfterConflict = async () => {
    const guard = editor ? editorVerifyGuardRef.current! : historyGuardRef.current!;
    const token = guard.start('reload');
    try {
      const [items, archived] = endpointsEnabled
        ? await Promise.all([
            fetchServices(request, token.signal, true, false),
            fetchServices(request, token.signal, true, true),
          ])
        : [await fetchServices(request, token.signal, false), []];
      if (!guard.isCurrent('reload', token.id)) return;
      setServices(items);
      setArchivedServices(archived);
      setArchiveTarget(null);
      setArchiveError(null);
      if (editor?.mode === 'create') {
        closeEditor();
        setStatusNotice(isEn ? 'Configuration list refreshed.' : 'Đã tải lại danh sách cấu hình.');
      }
      if (editor?.mode === 'edit') {
        const latest = items.find((s) => editor.source && sameEndpoint(s, editor.source));
        if (latest) {
          resetEditorVerify();
          const draft = draftFromService(latest);
          editorEndpointRef.current = verifyEndpointKey(draft.name, draft.method, draft.route);
          setEditor({
            mode: 'edit',
            revision: latest.revision,
            source: latest,
            draft,
          });
          setEditorError(null);
          setStatusNotice(
            isEn
              ? `Reloaded ${latest.name} at r${latest.revision}.`
              : `Đã tải lại ${latest.name} ở r${latest.revision}.`,
          );
        }
      }
      if (historyTarget && historyKeyRef.current === serviceKey(historyTarget)) {
        const latest = items.find((s) => sameEndpoint(s, historyTarget));
        if (latest) {
          setHistoryTarget(latest);
          setRestoreCandidate(null);
          void loadHistory(latest);
        }
      }
    } catch (err) {
      if (!guard.isCurrent('reload', token.id)) return;
      setServicesError(normalizeError(err, isEn));
    } finally {
      guard.finish('reload', token.id);
    }
  };

  const handleEditorSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editor) return;

    const errors = validateServiceDraft(editor.draft, {
      isEditing: editor.mode === 'edit',
      existingNames,
      isEn,
      allowCore: editorIsCore,
    });
    setFieldErrors(errors);
    setTouchedFields({ name: true, method: true, route: true, p95_ms: true, error_rate_pct: true });
    if (Object.keys(errors).length > 0) return;

    editorVerifyGuardRef.current?.cancel('reload');
    setEditorSaving(true);
    setEditorError(null);
    try {
      const payload = buildServicePayload(editor.draft, editor.revision);
      if (editor.source?.endpoint_id) payload.endpoint_id = editor.source.endpoint_id;
      if (editorIsCore && editor.source) {
        payload.name = editor.source.name;
        payload.method = editor.source.method;
        payload.route = editor.source.route;
        payload.enabled = true;
      }
      const saved = await saveService(request, payload, undefined, endpointsEnabled);
      setServices((prev) => {
        const exists = prev.some((s) => sameEndpoint(s, saved));
        return exists
          ? prev.map((s) => (sameEndpoint(s, saved) ? saved : s))
          : [...prev, saved].sort((a, b) => a.name.localeCompare(b.name) || a.method.localeCompare(b.method) || a.route.localeCompare(b.route));
      });
      setStatusNotice(
        editor.mode === 'create'
          ? isEn
            ? `Created ${saved.name} (r${saved.revision}).`
            : `Đã tạo cấu hình ${saved.name} (r${saved.revision}).`
          : isEn
            ? `Updated ${saved.name} (r${saved.revision}).`
            : `Đã cập nhật ${saved.name} (r${saved.revision}).`,
      );
      resetEditorVerify();
      editorEndpointRef.current = null;
      setEditor(null);
      setFieldErrors({});
    } catch (err) {
      setEditorError(normalizeError(err, isEn));
    } finally {
      setEditorSaving(false);
    }
  };

  const loadHistory = async (service: Service, after?: number) => {
    const serviceName = serviceKey(service);
    historyKeyRef.current = serviceName;
    const guard = historyGuardRef.current!;
    const token = guard.start('history');
    setHistoryLoading(true);
    setHistoryError(null);
    try {
      const {items, next} = endpointsEnabled
        ? await fetchEndpointHistory(request, service, token.signal, after)
        : {items: await fetchServiceHistory(request, serviceName, token.signal), next: null};
      if (!guard.isCurrent('history', token.id) || historyKeyRef.current !== serviceName) return;
      setHistoryNext(next);
      const valid = items.filter((entry) => sameEndpoint(service, entry.config));
      setHistoryItems(previous => after ? [...previous, ...valid] : valid);
    } catch (err) {
      if (
        isAbortError(err) ||
        !guard.isCurrent('history', token.id) ||
        historyKeyRef.current !== serviceName
      ) {
        return;
      }
      setHistoryError(normalizeError(err, isEn));
    } finally {
      if (guard.finish('history', token.id)) setHistoryLoading(false);
    }
  };

  const openHistory = (service: Service) => {
    historyGuardRef.current?.cancelAll();
    historyKeyRef.current = serviceKey(service);
    setHistoryNext(null);
    setHistoryTarget(service);
    setHistoryItems([]);
    setHistoryError(null);
    setRestoreCandidate(null);
    void loadHistory(service);
  };

  const closeHistory = () => {
    if (restoring) return;
    historyGuardRef.current?.cancelAll();
    historyKeyRef.current = null;
    setHistoryTarget(null);
    setHistoryItems([]);
    setHistoryError(null);
    setRestoreCandidate(null);
    setHistoryLoading(false);
  };

  const confirmRestore = async () => {
    if (!historyTarget || !restoreCandidate) return;
    if (!sameEndpoint(historyTarget, restoreCandidate.config)) {
      setRestoreCandidate(null);
      setHistoryError(
        new AdminApiError(
          'validation',
          isEn
            ? 'Selected history revision belongs to a different service.'
            : 'Phiên bản lịch sử được chọn không khớp service hiện tại.',
        ),
      );
      return;
    }
    const targetName = serviceKey(historyTarget);
    historyGuardRef.current?.cancel('reload');
    setRestoring(true);
    setHistoryError(null);
    try {
      const payload: Service = {
        ...restoreCandidate.config,
        name: historyTarget.name,
        method: endpointsEnabled ? historyTarget.method : restoreCandidate.config.method,
        route: endpointsEnabled ? historyTarget.route : restoreCandidate.config.route,
        endpoint_id: historyTarget.endpoint_id ?? restoreCandidate.config.endpoint_id,
        enabled: isCoreService(historyTarget) ? true : restoreCandidate.config.enabled,
        revision: historyTarget.revision,
      };
      const saved = await saveService(request, payload, undefined, endpointsEnabled);
      setServices((prev) => prev.map((s) => (sameEndpoint(s, saved) ? saved : s)));
      if (historyKeyRef.current !== targetName) return;
      setHistoryTarget(saved);
      setRestoreCandidate(null);
      setStatusNotice(
        isEn
          ? `Restored ${saved.name} from r${restoreCandidate.config.revision} to r${saved.revision}.`
          : `Đã khôi phục ${saved.name} từ r${restoreCandidate.config.revision} lên r${saved.revision}.`,
      );
      await loadHistory(saved);
    } catch (err) {
      if (historyKeyRef.current !== targetName) return;
      setHistoryError(normalizeError(err, isEn));
    } finally {
      setRestoring(false);
    }
  };

  const serviceNavItems: {
    id: AdminSection;
    label: string;
    pageTitle: string;
    pageSubtitle: string;
    icon: React.ComponentType<{ className?: string }>;
    badge?: number;
  }[] = [
    {
      id: 'services',
      label: isEn ? 'Services' : 'Dịch vụ',
      pageTitle: isEn ? 'Service Configuration' : 'Cấu hình dịch vụ',
      pageSubtitle: isEn
        ? 'Manage monitored endpoints, SLO thresholds, enabled status, and revision history.'
        : 'Quản lý endpoint giám sát, ngưỡng SLO, trạng thái bật/tắt và lịch sử phiên bản.',
      icon: ServerCog,
      badge: services.length,
    },
    {
      id: 'discovery',
      label: isEn ? 'Discovery' : 'Khám phá',
      pageTitle: isEn ? 'Endpoint Discovery' : 'Khám phá endpoint',
      pageSubtitle: isEn
        ? 'Inspect observed service endpoints and add them to monitoring configuration.'
        : 'Xem các endpoint đã ghi nhận lưu lượng và thêm vào cấu hình giám sát.',
      icon: Radar,
      badge: unconfiguredCount,
    },
  ];

  const navItems: {
    id: AdminSection;
    label: string;
    pageTitle: string;
    pageSubtitle: string;
    icon: React.ComponentType<{ className?: string }>;
    badge?: number;
  }[] = isLegacyEcommerce
    ? [
        {
          id: 'services',
          label: isEn ? 'Core Services' : 'Dịch vụ lõi',
          pageTitle: isEn ? 'Core E-commerce Services' : 'Dịch vụ lõi E-commerce',
          pageSubtitle: isEn
            ? 'Three fixed core services are read-only in this workspace. Rename the workspace below if needed.'
            : 'Ba dịch vụ lõi cố định ở chế độ chỉ đọc trong workspace này. Có thể đổi tên workspace bên dưới.',
          icon: ServerCog,
          badge: ECOMMERCE_CORE_SERVICES.length,
        },
      ]
    : isUnified
      ? [
          {
            id: 'overview',
            label: isEn ? 'Overview' : 'Tổng quan',
            pageTitle: isEn ? 'Admin Overview' : 'Tổng quan quản trị',
            pageSubtitle: isEn
              ? 'Configuration summary and quick access to services, SLO targets, and workspace controls.'
              : 'Tóm tắt cấu hình và lối tắt đến dịch vụ, ngưỡng SLO và thiết lập workspace.',
            icon: LayoutDashboard,
          },
          ...serviceNavItems,
          {
            id: 'workspaces',
            label: isEn ? 'Workspaces' : 'Không gian',
            pageTitle: isEn ? 'Workspaces' : 'Quản lý không gian',
            pageSubtitle: isEn
              ? 'Rename the active workspace and manage logical child workspaces.'
              : 'Đổi tên workspace hiện hành và quản lý các workspace logic con.',
            icon: Layers,
          },
          {
            id: 'sources',
            label: isEn ? 'Sources' : 'Nguồn dữ liệu',
            pageTitle: isEn ? 'Telemetry Sources' : 'Nguồn dữ liệu telemetry',
            pageSubtitle: isEn ? 'Enable or disable telemetry collectors.' : 'Bật hoặc tắt các nguồn telemetry.',
            icon: Database,
          },
          {
            id: 'access',
            label: isEn ? 'Access' : 'Phân quyền',
            pageTitle: isEn ? 'Access & Roles' : 'Phân quyền truy cập',
            pageSubtitle: isEn ? 'Assign workspace roles by subject.' : 'Gán vai trò theo định danh người dùng.',
            icon: Shield,
          },
          {
            id: 'notifications',
            label: isEn ? 'Notifications' : 'Thông báo',
            pageTitle: isEn ? 'Notifications' : 'Thông báo cảnh báo',
            pageSubtitle: isEn ? 'Configure alert event subscriptions.' : 'Cấu hình sự kiện gửi thông báo.',
            icon: Bell,
          },
          {
            id: 'audit',
            label: isEn ? 'Audit' : 'Nhật ký',
            pageTitle: isEn ? 'Audit Log' : 'Nhật ký thay đổi',
            pageSubtitle: isEn ? 'Review configuration changes and revisions.' : 'Theo dõi lịch sử thay đổi cấu hình.',
            icon: ScrollText,
          },
        ]
      : serviceNavItems;

  const currentNav = navItems.find((item) => item.id === activeSection) ?? navItems[0];

  const renderSidebarContent = (showSidebarWorkspace = false) => {
    const brandContent = (
      <>
        <span
          className={cn(
            'flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-orange-600 text-white font-bold text-base shadow-sm',
            !workspace && 'group-hover:bg-orange-700 transition-colors',
          )}
        >
          S
        </span>
        <div className="min-w-0">
          <span className="block text-base font-bold tracking-tight text-slate-900">
            SentinelOps
          </span>
          <span className="block text-[11px] font-medium text-slate-500 truncate max-w-[160px]">
            {workspace
              ? `${isEn ? 'Admin' : 'Quản trị'} · ${workspace.name}`
              : isEn
                ? 'Admin Configuration'
                : 'Cấu hình quản trị'}
          </span>
        </div>
      </>
    );

    return (
    <div className="flex h-full flex-col">
      <div className="px-5 py-5 border-b border-slate-200/80">
        {workspace ? (
          <div className="flex items-center gap-3 text-left min-w-0" data-testid="admin-brand">
            {brandContent}
          </div>
        ) : (
          <button
            type="button"
            onClick={() => {
              setSection('services');
              setMobileNavOpen(false);
            }}
            className="flex items-center gap-3 text-left cursor-pointer group min-w-0"
          >
            {brandContent}
          </button>
        )}
      </div>

      <nav
        aria-label={isEn ? 'Admin navigation' : 'Điều hướng quản trị'}
        className="flex-1 overflow-y-auto px-3 py-4 space-y-1"
      >
        {navItems.map((item) => {
          const Icon = item.icon;
          const active = activeSection === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => {
                setSection(item.id);
                setMobileNavOpen(false);
              }}
              aria-current={active ? 'page' : undefined}
              className={cn(
                'w-full flex items-center justify-between gap-3 rounded-xl px-3 py-2.5 text-sm font-semibold transition-colors cursor-pointer',
                active
                  ? 'bg-orange-50 text-orange-700 ring-1 ring-orange-200/80'
                  : 'text-slate-600 hover:bg-slate-100/80 hover:text-slate-900',
              )}
            >
              <span className="flex items-center gap-2.5 min-w-0">
                <Icon
                  className={cn(
                    'h-[18px] w-[18px] shrink-0',
                    active ? 'text-orange-600' : 'text-slate-400',
                  )}
                  aria-hidden="true"
                />
                <span className="truncate">{item.label}</span>
              </span>
              {typeof item.badge === 'number' && item.badge > 0 && (
                <span
                  className={cn(
                    'rounded-full px-2 py-0.5 text-[11px] font-bold tabular-nums',
                    active
                      ? 'bg-orange-200/80 text-orange-900'
                      : 'bg-slate-100 text-slate-600',
                  )}
                >
                  {item.badge}
                </span>
              )}
            </button>
          );
        })}
      </nav>

      <div className="p-3 border-t border-slate-200/80 space-y-2">
        {workspace ? (
          showSidebarWorkspace && onSwitchWorkspace && (
            <WorkspaceSelector
              id="admin-workspace-selector-sidebar"
              variant="sidebar"
              workspace={workspace}
              workspaces={workspaces}
              hasSession
              onSelect={onSwitchWorkspace}
            />
          )
        ) : (
          <Button
            variant="secondary"
            className="w-full justify-start"
            onClick={onExit}
          >
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
            {isEn ? 'Back to Operations' : 'Quay lại Operations'}
          </Button>
        )}
      </div>
    </div>
    );
  };

  if (isEcommerce && !ecommerceVerified) {
    return (
      <MotionConfig reducedMotion="user">
        <div className="min-h-screen bg-[#FAFAFB] text-slate-900 flex flex-col">
          <header className="sticky top-0 z-30 border-b border-slate-200/90 bg-white/92 backdrop-blur-md">
            <div className="mx-auto max-w-[1440px] px-4 sm:px-6 lg:px-8 h-15 flex items-center justify-between gap-3">
              <div className="flex items-center gap-2 text-xs text-slate-500 min-w-0 truncate">
                <span className="font-semibold text-slate-800 hidden sm:inline">SentinelOps</span>
                <span className="hidden sm:inline">/</span>
                <span className="text-sm font-semibold text-orange-700 truncate">
                  {workspace
                    ? `${isEn ? 'Admin' : 'Quản trị'} · ${workspace.name}`
                    : isEn
                      ? 'Admin Settings'
                      : 'Cấu hình Admin'}
                </span>
              </div>
              <div className="flex items-center gap-2 shrink-0 min-w-0">
                {workspace && onSwitchWorkspace && (
                  <WorkspaceSelector id="admin-workspace-selector" workspace={workspace} workspaces={workspaces} hasSession onSelect={onSwitchWorkspace} />
                )}
                {!workspace && (
                  <Button variant="secondary" size="sm" onClick={onExit}>
                    <ArrowLeft className="h-4 w-4" aria-hidden="true" />
                    <span className="hidden sm:inline">{isEn ? 'Back to Operations' : 'Quay lại Operations'}</span>
                  </Button>
                )}
              </div>
            </div>
          </header>
          <main className="flex-1 mx-auto w-full max-w-2xl px-4 py-10 space-y-4">
            {ecommerceAuthLoading ? (
              <Card>
                <CardContent className="p-6 text-sm text-slate-600" role="status">
                  {isEn ? 'Verifying Admin session…' : 'Đang xác thực phiên Admin…'}
                </CardContent>
              </Card>
            ) : ecommerceAuthError ? (
              <ErrorBanner
                error={ecommerceAuthError}
                isEn={isEn}
                onRetry={() => void verifyEcommerceWorkspace()}
                onReload={() => void verifyEcommerceWorkspace()}
                onExit={onExit}
              />
            ) : null}
          </main>
        </div>
      </MotionConfig>
    );
  }

  return (
    <MotionConfig reducedMotion="user">
      <div className="min-h-screen bg-[#FAFAFB] text-slate-900 flex">
        {/* Desktop Sidebar */}
        <aside className="hidden lg:block w-64 shrink-0 border-r border-slate-200/90 bg-white sticky top-0 h-screen">
          {renderSidebarContent(true)}
        </aside>

        {/* Mobile Drawer */}
        <AnimatePresence>
          {mobileNavOpen && (
            <>
              <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                onClick={() => setMobileNavOpen(false)}
                className="fixed inset-0 z-40 bg-slate-900/40 backdrop-blur-[2px] lg:hidden"
              />
              <motion.aside
                initial={{ x: -280 }}
                animate={{ x: 0 }}
                exit={{ x: -280 }}
                transition={{ duration: 0.2, ease: 'easeOut' }}
                className="fixed inset-y-0 left-0 z-50 w-64 bg-white border-r border-slate-200 shadow-xl lg:hidden"
              >
                <div className="absolute right-3 top-4">
                  <button
                    type="button"
                    onClick={() => setMobileNavOpen(false)}
                    aria-label={isEn ? 'Close navigation menu' : 'Đóng menu điều hướng'}
                    className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 cursor-pointer"
                  >
                    <X className="h-5 w-5" aria-hidden="true" />
                  </button>
                </div>
                {renderSidebarContent(false)}
              </motion.aside>
            </>
          )}
        </AnimatePresence>

        {/* Main Column */}
        <div className="flex-1 min-w-0 flex flex-col">
          {/* Topbar */}
          <header className="sticky top-0 z-30 border-b border-slate-200/90 bg-white/92 backdrop-blur-md">
            <div className="mx-auto max-w-[1440px] px-4 sm:px-6 lg:px-8 h-15 flex items-center justify-between gap-3">
              <div className="flex items-center gap-3 min-w-0">
                <button
                  type="button"
                  onClick={() => setMobileNavOpen(true)}
                  aria-label={isEn ? 'Open navigation menu' : 'Mở menu điều hướng'}
                  className="lg:hidden rounded-lg p-2 text-slate-600 hover:bg-slate-100 cursor-pointer"
                >
                  <Menu className="h-5 w-5" aria-hidden="true" />
                </button>
                <div className="flex items-center gap-2 text-xs text-slate-500 min-w-0 truncate">
                  <span className="font-semibold text-slate-800 hidden sm:inline">SentinelOps</span>
                  <span className="hidden sm:inline">/</span>
                  <span className="hidden sm:inline font-semibold text-slate-700">{isEn ? 'Admin' : 'Quản trị'}</span>
                  <span className="hidden sm:inline">/</span>
                  <span className="font-semibold text-orange-700 truncate">{currentNav.label}</span>
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0 min-w-0">
                {workspace && onSwitchWorkspace && (
                  <div className="lg:hidden min-w-0">
                    <WorkspaceSelector
                      id="admin-workspace-selector"
                      workspace={workspace}
                      workspaces={workspaces}
                      hasSession
                      onSelect={onSwitchWorkspace}
                    />
                  </div>
                )}
                <span className="hidden xl:inline-flex rounded-md bg-slate-100 px-2 py-1 text-[11px] font-semibold text-slate-700">
                  {isEn ? 'Config only' : 'Chỉ cấu hình'}
                </span>

                <Button
                  variant="ghost"
                  size="sm"
                  onClick={refreshAll}
                  disabled={servicesLoading || discoveryLoading}
                  aria-label={isEn ? 'Refresh configuration' : 'Làm mới cấu hình'}
                >
                  <RefreshCw
                    className={cn(
                      'h-4 w-4',
                      (servicesLoading || discoveryLoading) && 'animate-spin',
                    )}
                    aria-hidden="true"
                  />
                  <span className="hidden sm:inline">{isEn ? 'Refresh' : 'Làm mới'}</span>
                </Button>

                {!workspace && (
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={onExit}
                    className="lg:hidden"
                    aria-label={isEn ? 'Back to Operations' : 'Quay lại Operations'}
                  >
                    <ArrowLeft className="h-4 w-4" aria-hidden="true" />
                  </Button>
                )}

                <div
                  role="group"
                  aria-label={isEn ? 'Language switcher' : 'Chuyển ngôn ngữ'}
                  className="inline-flex items-center rounded-lg border border-slate-200 bg-slate-50 p-0.5"
                >
                  {(['vi', 'en'] as Locale[]).map((code) => {
                    const active = locale === code;
                    return (
                      <button
                        key={code}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setLocale(code)}
                        className={cn(
                          'rounded-md px-2.5 py-1 text-xs font-bold uppercase tracking-wide transition-colors cursor-pointer',
                          active
                            ? 'bg-orange-600 text-white shadow-2xs'
                            : 'text-slate-600 hover:text-slate-900',
                        )}
                      >
                        {code}
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          </header>

          {/* Main Content */}
          <main className="flex-1 mx-auto w-full max-w-[1440px] px-4 sm:px-6 lg:px-8 py-6 md:py-7 space-y-6">
            <div className="flex flex-wrap items-end justify-between gap-4">
              <div className="min-w-0">
                <h1 className="text-2xl md:text-[28px] font-bold tracking-tight text-slate-900">
                  {currentNav.pageTitle}
                </h1>
                <p className="mt-1 text-sm text-slate-500">{currentNav.pageSubtitle}</p>
              </div>
              {activeSection === 'services' && !isLegacyEcommerce && (
                <Button onClick={() => openCreateEditor()} disabled={servicesError?.kind === 'forbidden'}>
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  {endpointsEnabled ? (isEn ? 'Add endpoint' : 'Thêm endpoint') : (isEn ? 'Add service' : 'Thêm dịch vụ')}
                </Button>
              )}
            </div>

            {statusNotice && (
              <div
                role="status"
                aria-live="polite"
                className="flex items-center justify-between gap-3 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900"
              >
                <span className="flex items-center gap-2 min-w-0">
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" aria-hidden="true" />
                  <span className="break-words [overflow-wrap:anywhere]">{statusNotice}</span>
                </span>
                <button
                  type="button"
                  onClick={() => setStatusNotice(null)}
                  aria-label={isEn ? 'Dismiss notice' : 'Đóng thông báo'}
                  className="rounded-md p-1 text-emerald-700 hover:bg-emerald-100 cursor-pointer"
                >
                  <X className="h-4 w-4" aria-hidden="true" />
                </button>
              </div>
            )}

            {actionError && (
              <ErrorBanner
                error={actionError}
                isEn={isEn}
                onRetry={refreshAll}
                onReload={refreshAll}
                onExit={onExit}
                onDismiss={() => setActionError(null)}
              />
            )}

            {workspace && (!isUnified || activeSection === 'workspaces') && (
              <WorkspaceSettingsCard
                workspace={workspace}
                draft={workspaceDraft}
                saving={workspaceSaving}
                reloading={workspaceReloading}
                fieldError={workspaceFieldError}
                apiError={workspaceError}
                isEn={isEn}
                hasReload={Boolean(onReloadWorkspace)}
                onDraftChange={(value) => {
                  setWorkspaceDraft(value);
                  setWorkspaceFieldError(null);
                }}
                onSave={handleWorkspaceSave}
                onReload={() => void handleWorkspaceReload()}
                renderError={(err) => (
                  <ErrorBanner
                    error={err}
                    isEn={isEn}
                    onReload={onReloadWorkspace ? () => void handleWorkspaceReload() : undefined}
                    onRetry={onReloadWorkspace ? () => void handleWorkspaceReload() : undefined}
                    onExit={onExit}
                    onDismiss={() => setWorkspaceError(null)}
                  />
                )}
              />
            )}

            {isUnified && workspace && activeSection === 'workspaces' && (
              <SpacesPanel
                workspace={workspace}
                request={request}
                isEn={isEn}
                onChanged={() => {
                  if (onReloadWorkspace) void handleWorkspaceReload();
                }}
              />
            )}

            {/* KPI Summary Cards (Config only — no incident/health) */}
            {!isLegacyEcommerce && (!isUnified || activeSection === 'overview' || activeSection === 'services') && (
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                <KpiCard
                  label={endpointsEnabled ? (isEn ? 'Configured endpoints' : 'Endpoint đã cấu hình') : (isEn ? 'Configured services' : 'Dịch vụ đã cấu hình')}
                  value={servicesLoading ? '—' : formatNumber(services.length, 0, locale)}
                  icon={ServerCog}
                  iconClassName="bg-orange-50 text-orange-600"
                />
                <KpiCard
                  label={isEn ? 'Enabled / Disabled' : 'Đang bật / Tạm tắt'}
                  value={
                    servicesLoading
                      ? '—'
                      : `${formatNumber(enabledCount, 0, locale)} / ${formatNumber(disabledCount, 0, locale)}`
                  }
                  icon={Activity}
                  iconClassName="bg-emerald-50 text-emerald-600"
                />
                <KpiCard
                  label={isEn ? 'Unconfigured discovered' : 'Endpoint chưa cấu hình'}
                  value={discoveryLoading ? '—' : formatNumber(unconfiguredCount, 0, locale)}
                  icon={Radar}
                  iconClassName="bg-slate-100 text-slate-600"
                />
              </div>
            )}

            {isUnified && activeSection === 'overview' && (
              <Card data-testid="admin-overview-summary">
                <CardHeader className="border-b border-slate-100">
                  <div className="min-w-0">
                    <CardTitle>{isEn ? 'Service & SLO Summary' : 'Tóm tắt dịch vụ & SLO'}</CardTitle>
                    <CardDescription>
                      {isEn
                        ? `${formatNumber(archivedServices.length, 0, locale)} archived endpoints preserved.`
                        : `${formatNumber(archivedServices.length, 0, locale)} endpoint đã lưu trữ được giữ nguyên.`}
                    </CardDescription>
                  </div>
                  <div className="flex flex-wrap gap-2 shrink-0">
                    <Button size="sm" onClick={() => setSection('services')}>
                      <ServerCog className="h-3.5 w-3.5" aria-hidden="true" />
                      {isEn ? 'Manage services' : 'Quản lý dịch vụ'}
                    </Button>
                    <Button size="sm" variant="secondary" onClick={() => setSection('discovery')}>
                      <Radar className="h-3.5 w-3.5" aria-hidden="true" />
                      {isEn ? 'Discovery' : 'Khám phá'}
                    </Button>
                    <Button size="sm" variant="secondary" onClick={() => setSection('workspaces')}>
                      <Layers className="h-3.5 w-3.5" aria-hidden="true" />
                      {isEn ? 'Workspaces' : 'Không gian'}
                    </Button>
                  </div>
                </CardHeader>
                <CardContent className="p-4">
                  {servicesError ? (
                    <ErrorBanner error={servicesError} isEn={isEn} onRetry={() => void loadServices()} onExit={onExit} />
                  ) : servicesLoading ? (
                    <p className="py-6 text-center text-sm text-slate-500" role="status">
                      {isEn ? 'Loading services…' : 'Đang tải danh sách dịch vụ…'}
                    </p>
                  ) : services.length === 0 ? (
                    <div className="py-6 text-center space-y-3" role="status">
                      <p className="text-sm text-slate-600">
                        {isEn ? 'No monitored endpoints configured yet.' : 'Chưa có endpoint nào được cấu hình.'}
                      </p>
                      <Button size="sm" onClick={() => { setSection('services'); openCreateEditor(); }}>
                        <Plus className="h-4 w-4" aria-hidden="true" />
                        {isEn ? 'Add endpoint' : 'Thêm endpoint'}
                      </Button>
                    </div>
                  ) : (
                    <ul className="divide-y divide-slate-100">
                      {services.slice(0, 6).map((svc) => (
                        <li key={serviceKey(svc)} className="py-2.5 flex flex-wrap items-center justify-between gap-2 text-sm">
                          <div className="flex flex-wrap items-center gap-2 min-w-0">
                            <span className="font-semibold text-slate-900">{svc.name}</span>
                            {isCoreService(svc) && (
                              <Badge tone="orange" className="text-[11px]">
                                <Lock className="h-3 w-3" aria-hidden="true" />
                                {isEn ? 'Core' : 'Lõi'}
                              </Badge>
                            )}
                            <EndpointCell method={svc.method} route={svc.route} />
                          </div>
                          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-600 tabular-nums">
                            <span>p95 ≤ {formatNumber(svc.p95_ms, 0, locale)} ms</span>
                            <span>{isEn ? 'Error' : 'Lỗi'} ≤ {formatNumber(svc.error_rate_pct, 2, locale)}%</span>
                            <Badge tone={svc.enabled ? 'success' : 'neutral'} dot={svc.enabled} className="text-[11px]">
                              {svc.enabled ? (isEn ? 'Enabled' : 'Đang bật') : (isEn ? 'Disabled' : 'Tạm tắt')}
                            </Badge>
                          </div>
                        </li>
                      ))}
                    </ul>
                  )}
                </CardContent>
              </Card>
            )}

            {isUnified &&
              (activeSection === 'sources' ||
                activeSection === 'access' ||
                activeSection === 'notifications' ||
                activeSection === 'audit') && (
                <PreferencePanel
                  key={activeSection}
                  section={activeSection as PreferenceSection}
                  request={request}
                  isEn={isEn}
                />
              )}

            {isLegacyEcommerce && <EcommerceCoreServicesCard isEn={isEn} />}

            {isEducation && activeSection === 'services' && (
              <EducationSuggestedCard
                services={services}
                endpointsEnabled={endpointsEnabled}
                disabled={servicesError?.kind === 'forbidden'}
                isEn={isEn}
                onAdd={openCreateEditor}
                onEdit={openEditEditor}
              />
            )}

            {/* SERVICES SECTION */}
            {!isLegacyEcommerce && activeSection === 'services' && (
              <div className="space-y-4">
                {servicesError && (
                  <ErrorBanner
                    error={servicesError}
                    isEn={isEn}
                    onRetry={() => void loadServices()}
                    onReload={() => void loadServices()}
                    onExit={onExit}
                  />
                )}

                <Card>
                  <CardHeader className="border-b border-slate-100">
                    <div className="min-w-0">
                      <CardTitle>{endpointsEnabled ? (isEn ? 'Monitored endpoints' : 'Endpoint được giám sát') : (isEn ? 'Monitored Services' : 'Danh sách dịch vụ')}</CardTitle>
                      <CardDescription>
                        {isEn
                          ? 'Set p95 latency and error rate targets separately for each HTTP endpoint.'
                          : 'Đặt ngưỡng SLO độ trễ p95 và tỷ lệ lỗi riêng cho từng endpoint HTTP.'}
                      </CardDescription>
                    </div>
                    <SearchField
                      id="admin-service-search"
                      label={isEn ? 'Search services' : 'Tìm kiếm dịch vụ'}
                      value={searchQuery}
                      onChange={setSearchQuery}
                      placeholder={isEn ? 'Search name or route…' : 'Tìm theo tên hoặc route…'}
                    />
                  </CardHeader>

                  <div className="px-5 pt-2">
                    <OpsTabs
                      label={isEn ? 'Filter services by status' : 'Lọc dịch vụ theo trạng thái'}
                      value={enabledFilter}
                      onChange={setEnabledFilter}
                      className="!grid grid-cols-2 sm:!flex sm:!flex-wrap !overflow-visible gap-y-1 [&>.ops-tab]:!justify-between sm:[&>.ops-tab]:!justify-start"
                      tabs={[
                        { id: 'all', label: isEn ? 'All' : 'Tất cả', count: services.length },
                        { id: 'enabled', label: isEn ? 'Enabled' : 'Đang bật', count: enabledCount },
                        { id: 'disabled', label: isEn ? 'Disabled' : 'Tạm tắt', count: disabledCount },
                        ...(endpointsEnabled
                          ? [{ id: 'archived' as const, label: isEn ? 'Archived' : 'Đã lưu trữ', count: archivedServices.length }]
                          : []),
                      ]}
                    />
                  </div>

                  <CardContent className="pt-4">
                    {servicesLoading ? (
                      <div className="py-10 text-center text-sm text-slate-500" role="status">
                        {isEn ? 'Loading services…' : 'Đang tải danh sách dịch vụ…'}
                      </div>
                    ) : servicesError?.kind === 'forbidden' ? (
                      <div className="py-10 text-center text-sm text-slate-500">
                        {isEn
                          ? 'Service list is hidden because admin access was denied.'
                          : 'Danh sách dịch vụ được ẩn do phiên không có quyền quản trị.'}
                      </div>
                    ) : filteredServices.length === 0 ? (
                      <div className="py-10 text-center space-y-3" role="status">
                        <p className="text-sm text-slate-600">
                          {enabledFilter === 'archived'
                            ? archivedServices.length === 0
                              ? isEn
                                ? 'No archived endpoints.'
                                : 'Chưa có endpoint nào được lưu trữ.'
                              : isEn
                                ? 'No archived endpoints match the search.'
                                : 'Không có endpoint lưu trữ nào khớp từ khóa.'
                            : services.length === 0
                              ? isEn
                                ? 'No services configured yet.'
                                : 'Chưa có service nào được cấu hình.'
                              : isEn
                                ? 'No services match the current filter.'
                                : 'Không tìm thấy service phù hợp bộ lọc.'}
                        </p>
                        {enabledFilter !== 'archived' && services.length === 0 && (
                          <div className="flex flex-wrap justify-center gap-2">
                            <Button size="sm" onClick={() => openCreateEditor()}>
                              <Plus className="h-4 w-4" aria-hidden="true" />
                              {isEn ? 'Add first service' : 'Thêm service đầu tiên'}
                            </Button>
                            {discovery.length > 0 && (
                              <Button
                                variant="secondary"
                                size="sm"
                                onClick={() => setSection('discovery')}
                              >
                                <Radar className="h-4 w-4" aria-hidden="true" />
                                {isEn ? 'Browse discovery' : 'Xem danh sách khám phá'}
                              </Button>
                            )}
                          </div>
                        )}
                      </div>
                    ) : (
                      <div className="table-wrapper" tabIndex={0}>
                        <table className="ops-data-table responsive-stack text-sm">
                          <thead>
                            <tr className="text-left text-xs font-semibold uppercase tracking-wide text-slate-500">
                              <th className="py-2.5 px-3 border-b border-slate-200">{isEn ? 'Service' : 'Dịch vụ'}</th>
                              <th className="py-2.5 px-3 border-b border-slate-200">{isEn ? 'Endpoint' : 'Endpoint'}</th>
                              <th className="py-2.5 px-3 border-b border-slate-200">{isEn ? 'SLO Targets' : 'Ngưỡng SLO'}</th>
                              <th className="py-2.5 px-3 border-b border-slate-200">{isEn ? 'Status' : 'Trạng thái'}</th>
                              <th className="py-2.5 px-3 border-b border-slate-200">{isEn ? 'Verify' : 'Kiểm kết nối'}</th>
                              <th className="py-2.5 px-3 border-b border-slate-200 text-right">{isEn ? 'Actions' : 'Thao tác'}</th>
                            </tr>
                          </thead>
                          <tbody>
                            {filteredServices.map((svc) => {
                              const key = verifyEndpointKey(svc.name, svc.method, svc.route);
                              const result = verifyMap[key];
                              const isVerifying = Boolean(verifyingKeys[key]);
                              const rowKey = serviceKey(svc);
                              const isToggling = togglingName === rowKey;
                              const isCore = isCoreService(svc);
                              const isArchivedView = enabledFilter === 'archived' && endpointsEnabled;
                              const isRestoringArchived = restoringArchivedKey === rowKey;
                              return (
                                <tr
                                  key={rowKey}
                                  className="hover:bg-slate-50/70 transition-colors"
                                >
                                  <th scope="row" className="py-3 px-3 border-b border-slate-100 text-left align-top">
                                    <div className="flex flex-wrap items-center gap-2">
                                      <span className="font-semibold text-slate-900 break-words [overflow-wrap:anywhere]">
                                        {svc.name}
                                      </span>
                                      <Badge tone="neutral" className="font-mono text-[11px] tabular-nums">
                                        r{svc.revision}
                                      </Badge>
                                      {isCore && (
                                        <Badge tone="orange" className="text-[11px]">
                                          <Lock className="h-3 w-3" aria-hidden="true" />
                                          {isEn ? 'Core' : 'Lõi'}
                                        </Badge>
                                      )}
                                    </div>
                                  </th>
                                  <td
                                    data-label="Endpoint"
                                    className="py-3 px-3 border-b border-slate-100 align-top"
                                  >
                                    <EndpointCell method={svc.method} route={svc.route} />
                                  </td>
                                  <td
                                    data-label={isEn ? 'SLO Targets' : 'Ngưỡng SLO'}
                                    className="py-3 px-3 border-b border-slate-100 align-top whitespace-nowrap"
                                  >
                                    <div className="text-xs text-slate-700 tabular-nums space-y-0.5 whitespace-nowrap">
                                      <div>
                                        <span className="text-slate-500">p95 ≤ </span>
                                        <strong className="font-semibold text-slate-900">
                                          {formatNumber(svc.p95_ms, 0, locale)} ms
                                        </strong>
                                      </div>
                                      <div>
                                        <span className="text-slate-500">
                                          {isEn ? 'Error ≤ ' : 'Lỗi ≤ '}
                                        </span>
                                        <strong className="font-semibold text-slate-900">
                                          {formatNumber(svc.error_rate_pct, 2, locale)}%
                                        </strong>
                                      </div>
                                    </div>
                                  </td>
                                  <td
                                    data-label={isEn ? 'Status' : 'Trạng thái'}
                                    className="py-3 px-3 border-b border-slate-100 align-top"
                                  >
                                    {isArchivedView ? (
                                      <Badge tone="neutral" className="text-xs whitespace-nowrap shrink-0">
                                        <Archive className="h-3 w-3" aria-hidden="true" />
                                        {isEn ? 'Archived' : 'Đã lưu trữ'}
                                      </Badge>
                                    ) : (
                                      <button
                                        type="button"
                                        disabled={isToggling || isCore}
                                        aria-pressed={svc.enabled}
                                        onClick={() => void handleToggleEnabled(svc)}
                                        className={cn(
                                          'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-semibold whitespace-nowrap shrink-0 transition-colors',
                                          isCore
                                            ? 'border-emerald-200 bg-emerald-50 text-emerald-800 opacity-75 cursor-not-allowed'
                                            : 'cursor-pointer disabled:opacity-50',
                                          !isCore &&
                                            (svc.enabled
                                              ? 'border-emerald-200 bg-emerald-50 text-emerald-800 hover:bg-emerald-100'
                                              : 'border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-200'),
                                        )}
                                        title={
                                          isCore
                                            ? isEn
                                              ? 'Core service cannot be disabled'
                                              : 'Dịch vụ lõi không thể tạm tắt'
                                            : isEn
                                              ? svc.enabled
                                                ? 'Click to disable'
                                                : 'Click to enable'
                                              : svc.enabled
                                                ? 'Nhấn để tạm tắt'
                                                : 'Nhấn để bật lại'
                                        }
                                      >
                                        <span
                                          aria-hidden="true"
                                          className={cn(
                                            'h-1.5 w-1.5 rounded-full',
                                            svc.enabled ? 'bg-emerald-500' : 'bg-slate-400',
                                          )}
                                        />
                                        {isToggling
                                          ? isEn
                                            ? 'Saving…'
                                            : 'Đang lưu…'
                                          : svc.enabled
                                            ? isEn
                                              ? 'Enabled'
                                              : 'Đang bật'
                                            : isEn
                                              ? 'Disabled'
                                              : 'Tạm tắt'}
                                      </button>
                                    )}
                                  </td>
                                  <td
                                    data-label={isEn ? 'Verify' : 'Kiểm kết nối'}
                                    className="py-3 px-3 border-b border-slate-100 align-top whitespace-nowrap"
                                  >
                                    {result ? (
                                      <VerifyBadge result={result} isEn={isEn} />
                                    ) : (
                                      <span className="text-xs text-slate-400 whitespace-nowrap">
                                        {isEn ? 'Not checked' : 'Chưa kiểm'}
                                      </span>
                                    )}
                                  </td>
                                  <td
                                    data-label={isEn ? 'Actions' : 'Thao tác'}
                                    className="py-3 px-3 border-b border-slate-100 align-top"
                                  >
                                    <div className="flex flex-wrap lg:flex-nowrap lg:justify-end gap-1.5">
                                      {isArchivedView ? (
                                        <Button
                                          variant="secondary"
                                          size="sm"
                                          disabled={isRestoringArchived}
                                          onClick={() => void handleRestoreArchived(svc)}
                                        >
                                          <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                                          {isRestoringArchived
                                            ? isEn
                                              ? 'Restoring…'
                                              : 'Đang khôi phục…'
                                            : isEn
                                              ? 'Restore'
                                              : 'Khôi phục'}
                                        </Button>
                                      ) : (
                                        <>
                                          <Button
                                            variant="secondary"
                                            size="sm"
                                            disabled={isVerifying}
                                            onClick={() =>
                                              void runVerify({
                                                name: svc.name,
                                                method: svc.method,
                                                route: svc.route,
                                              })
                                            }
                                          >
                                            <Activity className="h-3.5 w-3.5" aria-hidden="true" />
                                            {isVerifying
                                              ? isEn
                                                ? 'Checking…'
                                                : 'Đang kiểm…'
                                              : isEn
                                                ? 'Verify'
                                                : 'Kiểm'}
                                          </Button>
                                          <Button
                                            variant="secondary"
                                            size="sm"
                                            onClick={() => openEditEditor(svc)}
                                          >
                                            <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                                            {isEn ? 'Edit' : 'Sửa'}
                                          </Button>
                                          <Button
                                            variant="ghost"
                                            size="sm"
                                            onClick={() => openHistory(svc)}
                                          >
                                            <History className="h-3.5 w-3.5" aria-hidden="true" />
                                            {isEn ? 'History' : 'Lịch sử'}
                                          </Button>
                                          {endpointsEnabled && !isCore && svc.endpoint_id && (
                                            <Button
                                              variant="ghost"
                                              size="sm"
                                              className="text-red-700 hover:bg-red-50 hover:text-red-800"
                                              onClick={() => openArchiveDialog(svc)}
                                            >
                                              <Archive className="h-3.5 w-3.5" aria-hidden="true" />
                                              {isEn ? 'Archive' : 'Lưu trữ'}
                                            </Button>
                                          )}
                                        </>
                                      )}
                                    </div>
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </CardContent>
                </Card>
              </div>
            )}

            {/* DISCOVERY SECTION */}
            {!isLegacyEcommerce && activeSection === 'discovery' && (
              <div className="space-y-4">
                {discoveryError && (
                  <ErrorBanner
                    error={discoveryError}
                    isEn={isEn}
                    onRetry={() => void loadDiscovery()}
                    onExit={onExit}
                  />
                )}

                <Card>
                  <CardHeader className="border-b border-slate-100">
                    <div className="min-w-0">
                      <CardTitle>{isEn ? 'Discovered Endpoints' : 'Endpoint đã phát hiện'}</CardTitle>
                      <CardDescription>
                        {isEn
                          ? 'Observed traffic candidates from telemetry discovery. Verify connectivity before adding.'
                          : 'Danh sách endpoint ghi nhận từ telemetry. Nên kiểm kết nối trước khi thêm vào cấu hình.'}
                      </CardDescription>
                    </div>
                    <SearchField
                      id="admin-discovery-search"
                      label={isEn ? 'Search discovered endpoints' : 'Tìm kiếm endpoint đã phát hiện'}
                      value={discoveryQuery}
                      onChange={setDiscoveryQuery}
                      placeholder={isEn ? 'Filter discovery…' : 'Lọc kết quả khám phá…'}
                    />
                  </CardHeader>

                  <CardContent className="pt-4">
                    {discoveryLoading ? (
                      <div className="py-10 text-center text-sm text-slate-500" role="status">
                        {isEn ? 'Loading discovery…' : 'Đang tải danh sách khám phá…'}
                      </div>
                    ) : discoveryError?.kind === 'forbidden' ? (
                      <div className="py-10 text-center text-sm text-slate-500">
                        {isEn
                          ? 'Discovery data is hidden because admin access was denied.'
                          : 'Dữ liệu khám phá được ẩn do phiên không có quyền quản trị.'}
                      </div>
                    ) : filteredDiscovery.length === 0 ? (
                      <div className="py-10 text-center text-sm text-slate-500" role="status">
                        {discovery.length === 0
                          ? isEn
                            ? 'No endpoints discovered yet.'
                            : 'Chưa phát hiện endpoint nào.'
                          : isEn
                            ? 'No discovered endpoints match the search.'
                            : 'Không có endpoint nào khớp từ khóa tìm kiếm.'}
                      </div>
                    ) : (
                      <div className="table-wrapper" tabIndex={0}>
                        <table className="ops-data-table responsive-stack text-sm">
                          <thead>
                            <tr className="text-left text-xs font-semibold uppercase tracking-wide text-slate-500">
                              <th className="py-2.5 px-3 border-b border-slate-200">{isEn ? 'Service' : 'Dịch vụ'}</th>
                              <th className="py-2.5 px-3 border-b border-slate-200">{isEn ? 'Endpoint' : 'Endpoint'}</th>
                              <th className="py-2.5 px-3 border-b border-slate-200">{isEn ? 'Last seen' : 'Ghi nhận gần nhất'}</th>
                              <th className="py-2.5 px-3 border-b border-slate-200">{isEn ? 'Configuration' : 'Cấu hình'}</th>
                              <th className="py-2.5 px-3 border-b border-slate-200">{isEn ? 'Verify' : 'Kiểm kết nối'}</th>
                              <th className="py-2.5 px-3 border-b border-slate-200 text-right">{isEn ? 'Actions' : 'Thao tác'}</th>
                            </tr>
                          </thead>
                          <tbody>
                            {filteredDiscovery.map((item) => {
                              const existing = configured.get(identity(item));
                              const key = verifyEndpointKey(item.name, item.method, item.route);
                              const result = verifyMap[key];
                              const isVerifying = Boolean(verifyingKeys[key]);
                              return (
                                <tr
                                  key={`${item.name}-${item.method}-${item.route}`}
                                  className="hover:bg-slate-50/70 transition-colors"
                                >
                                  <th scope="row" className="py-3 px-3 border-b border-slate-100 text-left align-top">
                                    <span className="font-semibold text-slate-900 break-words [overflow-wrap:anywhere]">
                                      {item.name}
                                    </span>
                                  </th>
                                  <td
                                    data-label="Endpoint"
                                    className="py-3 px-3 border-b border-slate-100 align-top"
                                  >
                                    <EndpointCell method={item.method} route={item.route} />
                                  </td>
                                  <td
                                    data-label={isEn ? 'Last seen' : 'Ghi nhận gần nhất'}
                                    className="py-3 px-3 border-b border-slate-100 align-top"
                                  >
                                    <div className="text-xs text-slate-700 tabular-nums" title={item.last_seen}>
                                      <div className="flex items-center gap-1.5">
                                        <Clock className="h-3.5 w-3.5 text-slate-400 shrink-0" aria-hidden="true" />
                                        <span>{formatVietnamStamp(item.last_seen, locale)}</span>
                                      </div>
                                      <div className="text-slate-500 mt-0.5">
                                        {formatRelativeMinutes(item.last_seen, locale)}
                                      </div>
                                    </div>
                                  </td>
                                  <td
                                    data-label={isEn ? 'Configuration' : 'Cấu hình'}
                                    className="py-3 px-3 border-b border-slate-100 align-top"
                                  >
                                    {existing ? (
                                      <Badge tone="success" dot>
                                        {isEn ? `Configured (r${existing.revision})` : `Đã cấu hình (r${existing.revision})`}
                                      </Badge>
                                    ) : (
                                      <Badge tone="neutral">
                                        {isEn ? 'Not configured' : 'Chưa cấu hình'}
                                      </Badge>
                                    )}
                                  </td>
                                  <td
                                    data-label={isEn ? 'Verify' : 'Kiểm kết nối'}
                                    className="py-3 px-3 border-b border-slate-100 align-top whitespace-nowrap"
                                  >
                                    {result ? (
                                      <VerifyBadge result={result} isEn={isEn} />
                                    ) : (
                                      <span className="text-xs text-slate-400 whitespace-nowrap">
                                        {isEn ? 'Not checked' : 'Chưa kiểm'}
                                      </span>
                                    )}
                                  </td>
                                  <td
                                    data-label={isEn ? 'Actions' : 'Thao tác'}
                                    className="py-3 px-3 border-b border-slate-100 align-top"
                                  >
                                    <div className="flex flex-wrap lg:flex-nowrap lg:justify-end gap-1.5">
                                      <Button
                                        variant="secondary"
                                        size="sm"
                                        disabled={isVerifying}
                                        onClick={() =>
                                          void runVerify({
                                            name: item.name,
                                            method: item.method,
                                            route: item.route,
                                          })
                                        }
                                      >
                                        <Activity className="h-3.5 w-3.5" aria-hidden="true" />
                                        {isVerifying
                                          ? isEn
                                            ? 'Checking…'
                                            : 'Đang kiểm…'
                                          : isEn
                                            ? 'Verify'
                                            : 'Kiểm'}
                                      </Button>
                                      {existing ? (
                                        <Button
                                          variant="secondary"
                                          size="sm"
                                          onClick={() => openEditEditor(existing)}
                                        >
                                          <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                                          {isEn ? 'Edit' : 'Sửa'}
                                        </Button>
                                      ) : (
                                        <Button
                                          size="sm"
                                          onClick={() => openCreateEditor(item)}
                                        >
                                          <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                                          {isEn ? 'Add' : 'Thêm'}
                                        </Button>
                                      )}
                                    </div>
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </CardContent>
                </Card>
              </div>
            )}
          </main>
        </div>

        {/* Service Create / Edit Dialog */}
        <NativeDialog
          open={!isLegacyEcommerce && editor !== null}
          onClose={closeEditor}
          title={
            editor?.mode === 'edit'
              ? isEn
                ? `Edit ${editor.draft.name}`
                : `Chỉnh sửa ${editor.draft.name}`
              : endpointsEnabled ? (isEn ? 'Add endpoint' : 'Thêm endpoint') : (isEn ? 'Add service' : 'Thêm dịch vụ')
          }
          description={
            editor?.mode === 'edit'
              ? isEn
                ? `Updating expected revision r${editor.revision}. Reload before saving if the configuration changes.`
                : `Đang sửa theo phiên bản r${editor.revision}. Nếu cấu hình thay đổi, hãy tải lại trước khi lưu.`
              : isEn
                ? 'Create a new monitored service endpoint (expected revision 0).'
                : 'Tạo cấu hình endpoint giám sát mới (phiên bản kỳ vọng 0).'
          }
        >
          {editor && (
            <form onSubmit={handleEditorSubmit} className="space-y-4" noValidate>
              {editorError && (
                <ErrorBanner
                  error={editorError}
                  isEn={isEn}
                  onReload={() => void handleReloadAfterConflict()}
                  onExit={onExit}
                />
              )}

              <div>
                <label htmlFor="svc-name" className="block text-sm font-medium text-slate-800">
                  {isEn ? 'Service name' : 'Tên service'}{' '}
                  <span className="text-red-600" aria-hidden="true">*</span>
                </label>
                <input
                  id="svc-name"
                  type="text"
                  required
                  readOnly={editor.mode === 'edit'}
                  value={editor.draft.name}
                  onChange={(e) => updateDraftField('name', e.target.value)}
                  onBlur={() => markFieldTouched('name')}
                  aria-invalid={Boolean(fieldErrors.name)}
                  aria-describedby={fieldErrors.name ? 'svc-name-error' : 'svc-name-help'}
                  maxLength={SERVICE_NAME_MAX_LENGTH}
                  placeholder="billing-api"
                  className={cn(
                    'mt-1.5 h-10 w-full rounded-lg border px-3 text-sm font-mono',
                    editor.mode === 'edit'
                      ? 'border-slate-200 bg-slate-100 text-slate-600 cursor-not-allowed'
                      : fieldErrors.name
                        ? 'border-red-400 bg-white text-slate-900'
                        : 'border-slate-300 bg-white text-slate-900',
                  )}
                />
                {fieldErrors.name ? (
                  <p id="svc-name-error" role="alert" className="mt-1 text-xs text-red-700">
                    {fieldErrors.name}
                  </p>
                ) : (
                  <p id="svc-name-help" className="mt-1 text-xs text-slate-500">
                    {editor.mode === 'edit'
                      ? isEn
                        ? 'Unique service key cannot be renamed.'
                        : 'Khóa định danh service không thể đổi tên.'
                      : isEn
                        ? 'Lowercase slug (a-z, 0-9, single "-"), 1–63 chars; core services reserved.'
                        : 'Slug chữ thường (a-z, 0-9, "-" đơn), 1–63 ký tự; không dùng 3 service lõi.'}
                  </p>
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-[120px_1fr] gap-3">
                <div>
                  <label htmlFor="svc-method" className="block text-sm font-medium text-slate-800">
                    {isEn ? 'Method' : 'Phương thức'}{' '}
                    <span className="text-red-600" aria-hidden="true">*</span>
                  </label>
                  <select
                    id="svc-method"
                    disabled={endpointsEnabled && editor.mode === 'edit'}
                    value={editor.draft.method}
                    onChange={(e) => updateDraftField('method', e.target.value)}
                    onBlur={() => markFieldTouched('method')}
                    aria-invalid={Boolean(fieldErrors.method)}
                    aria-describedby={fieldErrors.method ? 'svc-method-error' : undefined}
                    className="mt-1.5 h-10 w-full rounded-lg border border-slate-300 bg-white px-2.5 text-sm font-mono font-semibold text-slate-900 disabled:border-slate-200 disabled:bg-slate-100 disabled:text-slate-600 disabled:cursor-not-allowed"
                  >
                    {HTTP_METHODS.map((m) => (
                      <option key={m} value={m}>
                        {m}
                      </option>
                    ))}
                  </select>
                  {fieldErrors.method && (
                    <p id="svc-method-error" role="alert" className="mt-1 text-xs text-red-700">
                      {fieldErrors.method}
                    </p>
                  )}
                </div>

                <div>
                  <label htmlFor="svc-route" className="block text-sm font-medium text-slate-800">
                    {isEn ? 'Route' : 'Đường dẫn route'}{' '}
                    <span className="text-red-600" aria-hidden="true">*</span>
                  </label>
                  <input
                    id="svc-route"
                    readOnly={endpointsEnabled && editor.mode === 'edit'}
                    type="text"
                    required
                    maxLength={ROUTE_MAX_LENGTH}
                    value={editor.draft.route}
                    onChange={(e) => updateDraftField('route', e.target.value)}
                    onBlur={() => markFieldTouched('route')}
                    aria-invalid={Boolean(fieldErrors.route)}
                    aria-describedby={fieldErrors.route ? 'svc-route-error' : undefined}
                    placeholder="/api/payments"
                    className={cn(
                      'mt-1.5 h-10 w-full rounded-lg border px-3 text-sm font-mono text-slate-900 read-only:border-slate-200 read-only:bg-slate-100 read-only:text-slate-600 read-only:cursor-not-allowed',
                      fieldErrors.route ? 'border-red-400' : 'border-slate-300',
                    )}
                  />
                  {fieldErrors.route && (
                    <p id="svc-route-error" role="alert" className="mt-1 text-xs text-red-700">
                      {fieldErrors.route}
                    </p>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label htmlFor="svc-p95" className="block text-sm font-medium text-slate-800">
                    {isEn ? 'SLO p95 latency (ms)' : 'Ngưỡng SLO p95 (ms)'}{' '}
                    <span className="text-red-600" aria-hidden="true">*</span>
                  </label>
                  <input
                    id="svc-p95"
                    type="number"
                    min="1"
                    step="any"
                    required
                    value={editor.draft.p95_ms}
                    onChange={(e) => updateDraftField('p95_ms', e.target.value)}
                    onBlur={() => markFieldTouched('p95_ms')}
                    aria-invalid={Boolean(fieldErrors.p95_ms)}
                    aria-describedby={fieldErrors.p95_ms ? 'svc-p95-error' : undefined}
                    className={cn(
                      'mt-1.5 h-10 w-full rounded-lg border px-3 text-sm tabular-nums text-slate-900',
                      fieldErrors.p95_ms ? 'border-red-400' : 'border-slate-300',
                    )}
                  />
                  {fieldErrors.p95_ms && (
                    <p id="svc-p95-error" role="alert" className="mt-1 text-xs text-red-700">
                      {fieldErrors.p95_ms}
                    </p>
                  )}
                </div>

                <div>
                  <label htmlFor="svc-error-rate" className="block text-sm font-medium text-slate-800">
                    {isEn ? 'SLO error rate (%)' : 'Ngưỡng tỷ lệ lỗi (%)'}{' '}
                    <span className="text-red-600" aria-hidden="true">*</span>
                  </label>
                  <input
                    id="svc-error-rate"
                    type="number"
                    min="0"
                    max="100"
                    step="any"
                    required
                    value={editor.draft.error_rate_pct}
                    onChange={(e) => updateDraftField('error_rate_pct', e.target.value)}
                    onBlur={() => markFieldTouched('error_rate_pct')}
                    aria-invalid={Boolean(fieldErrors.error_rate_pct)}
                    aria-describedby={fieldErrors.error_rate_pct ? 'svc-error-rate-error' : 'svc-error-rate-help'}
                    className={cn(
                      'mt-1.5 h-10 w-full rounded-lg border px-3 text-sm tabular-nums text-slate-900',
                      fieldErrors.error_rate_pct ? 'border-red-400' : 'border-slate-300',
                    )}
                  />
                  {fieldErrors.error_rate_pct ? (
                    <p id="svc-error-rate-error" role="alert" className="mt-1 text-xs text-red-700">
                      {fieldErrors.error_rate_pct}
                    </p>
                  ) : (
                    <p id="svc-error-rate-help" className="mt-1 text-xs text-slate-500">
                      {isEn ? 'Range: 0 to 100.' : 'Giá trị từ 0 đến 100.'}
                    </p>
                  )}
                </div>
              </div>

              <label
                className={cn(
                  'flex items-center gap-3 rounded-xl border border-slate-200 bg-slate-50 p-3',
                  editorIsCore ? 'opacity-70 cursor-not-allowed' : 'cursor-pointer',
                )}
              >
                <input
                  type="checkbox"
                  disabled={editorIsCore}
                  checked={editorIsCore ? true : editor.draft.enabled}
                  onChange={(e) => updateDraftField('enabled', e.target.checked)}
                  className="h-4 w-4 rounded border-slate-300 text-orange-600 focus:ring-orange-500 disabled:cursor-not-allowed"
                />
                <span className="text-sm font-medium text-slate-800">
                  {editorIsCore
                    ? isEn
                      ? 'Core endpoint stays enabled (threshold edits only)'
                      : 'Endpoint lõi luôn bật (chỉ sửa ngưỡng SLO)'
                    : endpointsEnabled
                      ? isEn
                        ? 'Enable monitoring for this endpoint'
                        : 'Bật giám sát cho endpoint này'
                      : isEn
                        ? 'Enable monitoring for this service'
                        : 'Bật giám sát cho service này'}
                </span>
              </label>

              {/* Inline Connectivity Verification */}
              <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-slate-700">
                    {isEn ? 'Endpoint verification' : 'Kiểm kết nối endpoint'}
                  </span>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={editorVerifying}
                    onClick={() => void handleEditorVerify()}
                  >
                    <Activity className="h-3.5 w-3.5" aria-hidden="true" />
                    {editorVerifying
                      ? isEn
                        ? 'Checking…'
                        : 'Đang kiểm…'
                      : isEn
                        ? 'Verify connectivity'
                        : 'Kiểm kết nối'}
                  </Button>
                </div>
                {editorVerify && (
                  <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                    <VerifyBadge result={editorVerify} isEn={isEn} />
                    {editorVerify.last_seen && (
                      <span className="text-xs text-slate-500 tabular-nums" title={editorVerify.last_seen}>
                        {formatVietnamStamp(editorVerify.last_seen, locale)}
                      </span>
                    )}
                  </div>
                )}
              </div>

              <div className="flex flex-wrap justify-end gap-2 pt-2 border-t border-slate-100">
                <Button type="button" variant="secondary" onClick={closeEditor} disabled={editorSaving}>
                  {isEn ? 'Cancel' : 'Hủy'}
                </Button>
                <Button type="submit" disabled={editorSaving}>
                  {editorSaving
                    ? isEn
                      ? 'Saving…'
                      : 'Đang lưu…'
                    : editor.mode === 'edit'
                      ? isEn
                        ? `Save changes (r${editor.revision})`
                        : `Lưu thay đổi (r${editor.revision})`
                      : endpointsEnabled ? (isEn ? 'Create endpoint' : 'Tạo endpoint') : (isEn ? 'Create service' : 'Tạo service')}
                </Button>
              </div>
            </form>
          )}
        </NativeDialog>

        {/* Confirm Archive Endpoint Dialog */}
        <NativeDialog
          open={archiveTarget !== null}
          onClose={closeArchiveDialog}
          title={
            isEn
              ? `Archive endpoint: ${archiveTarget?.name ?? ''}`
              : `Lưu trữ endpoint: ${archiveTarget?.name ?? ''}`
          }
          description={
            archiveTarget
              ? isEn
                ? `${archiveTarget.method} ${archiveTarget.route} (r${archiveTarget.revision}) will be archived and removed from active monitoring. You can restore it later from the Archived tab.`
                : `${archiveTarget.method} ${archiveTarget.route} (r${archiveTarget.revision}) sẽ được lưu trữ và gỡ khỏi danh sách giám sát. Có thể khôi phục sau tại tab Đã lưu trữ.`
              : undefined
          }
        >
          {archiveTarget && (
            <div className="space-y-4">
              {archiveError && (
                <ErrorBanner
                  error={archiveError}
                  isEn={isEn}
                  onReload={() => void handleReloadAfterConflict()}
                  onExit={onExit}
                />
              )}
              <div className="rounded-xl border border-red-200 bg-red-50 p-3.5 text-xs sm:text-sm text-red-900 flex items-start gap-2.5">
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
                <span>
                  {isEn
                    ? 'Confirm archiving this non-core endpoint. Core services cannot be archived.'
                    : 'Xác nhận lưu trữ endpoint không phải lõi này. Dịch vụ lõi không thể lưu trữ.'}
                </span>
              </div>
              <div className="flex flex-wrap justify-end gap-2 pt-2 border-t border-slate-100">
                <Button variant="secondary" onClick={closeArchiveDialog} disabled={archiving}>
                  {isEn ? 'Cancel' : 'Hủy'}
                </Button>
                <Button
                  className="bg-red-600 text-white hover:bg-red-700"
                  onClick={() => void confirmArchive()}
                  disabled={archiving}
                >
                  <Archive className="h-4 w-4" aria-hidden="true" />
                  {archiving
                    ? isEn
                      ? 'Archiving…'
                      : 'Đang lưu trữ…'
                    : isEn
                      ? 'Confirm archive'
                      : 'Xác nhận lưu trữ'}
                </Button>
              </div>
            </div>
          )}
        </NativeDialog>

        {/* History & Confirm Restore Dialog */}
        <NativeDialog
          open={historyTarget !== null}
          onClose={closeHistory}
          className="max-h-[85vh] overflow-y-auto"
          title={
            restoreCandidate
              ? isEn
                ? `Confirm restore: ${historyTarget?.name}`
                : `Xác nhận khôi phục: ${historyTarget?.name}`
              : isEn
                ? `Revision history: ${historyTarget?.name}`
                : `Lịch sử cấu hình: ${historyTarget?.name}`
          }
          description={
            restoreCandidate && historyTarget
              ? isEn
                ? `Apply values from r${restoreCandidate.config.revision} using expected current revision r${historyTarget.revision}.`
                : `Áp dụng giá trị của r${restoreCandidate.config.revision} kèm revision hiện hành r${historyTarget.revision}.`
              : historyTarget
                ? isEn
                  ? `Current revision r${historyTarget.revision}. Newest changes appear first.`
                  : `Phiên bản hiện hành r${historyTarget.revision}. Các thay đổi mới nhất nằm ở trên.`
                : undefined
          }
        >
          {historyTarget && (
            <div className="space-y-4">
              {historyError && (
                <ErrorBanner
                  error={historyError}
                  isEn={isEn}
                  onReload={() => void handleReloadAfterConflict()}
                  onRetry={() => void loadHistory(historyTarget)}
                  onExit={onExit}
                />
              )}

              {restoreCandidate ? (
                <div className="space-y-4">
                  <div className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-950 space-y-2">
                    <p className="font-semibold flex items-center gap-2">
                      <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
                      {isEn
                        ? 'This writes a new configuration revision.'
                        : 'Thao tác này sẽ ghi một revision cấu hình mới.'}
                    </p>
                    <p className="text-xs sm:text-sm">
                      {isEn
                        ? `Current r${historyTarget.revision} will be updated with values from r${restoreCandidate.config.revision} (actor: ${restoreCandidate.actor}).`
                        : `Phiên bản r${historyTarget.revision} sẽ được cập nhật bằng giá trị của r${restoreCandidate.config.revision} (người sửa: ${restoreCandidate.actor}).`}
                    </p>
                  </div>

                  <dl className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs rounded-xl border border-slate-200 p-3 bg-slate-50">
                    <div>
                      <dt className="text-slate-500">{isEn ? 'Endpoint' : 'Endpoint'}</dt>
                      <dd className="font-mono font-semibold text-slate-900 mt-0.5 break-all">
                        {restoreCandidate.config.method} {restoreCandidate.config.route}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500">{isEn ? 'Status' : 'Trạng thái'}</dt>
                      <dd className="font-semibold text-slate-900 mt-0.5">
                        {restoreCandidate.config.enabled
                          ? isEn
                            ? 'Enabled'
                            : 'Đang bật'
                          : isEn
                            ? 'Disabled'
                            : 'Tạm tắt'}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500">p95 SLO</dt>
                      <dd className="font-semibold text-slate-900 tabular-nums mt-0.5">
                        {formatNumber(historyTarget.p95_ms, 0, locale)} ms →{' '}
                        <span className="text-orange-700">
                          {formatNumber(restoreCandidate.config.p95_ms, 0, locale)} ms
                        </span>
                      </dd>
                    </div>
                    <div>
                      <dt className="text-slate-500">{isEn ? 'Error rate SLO' : 'Tỷ lệ lỗi SLO'}</dt>
                      <dd className="font-semibold text-slate-900 tabular-nums mt-0.5">
                        {formatNumber(historyTarget.error_rate_pct, 2, locale)}% →{' '}
                        <span className="text-orange-700">
                          {formatNumber(restoreCandidate.config.error_rate_pct, 2, locale)}%
                        </span>
                      </dd>
                    </div>
                  </dl>

                  <div className="flex flex-wrap justify-end gap-2 pt-2 border-t border-slate-100">
                    <Button
                      variant="secondary"
                      onClick={() => setRestoreCandidate(null)}
                      disabled={restoring}
                    >
                      {isEn ? 'Back to history' : 'Quay lại lịch sử'}
                    </Button>
                    <Button onClick={() => void confirmRestore()} disabled={restoring}>
                      <RotateCcw className="h-4 w-4" aria-hidden="true" />
                      {restoring
                        ? isEn
                          ? 'Restoring…'
                          : 'Đang khôi phục…'
                        : isEn
                          ? 'Confirm restore'
                          : 'Xác nhận khôi phục'}
                    </Button>
                  </div>
                </div>
              ) : historyLoading ? (
                <div className="py-8 text-center text-sm text-slate-500" role="status">
                  {isEn ? 'Loading history…' : 'Đang tải lịch sử…'}
                </div>
              ) : historyItems.length === 0 ? (
                <div className="py-8 text-center text-sm text-slate-500" role="status">
                  {isEn ? 'No revision history returned.' : 'Chưa có lịch sử cấu hình.'}
                </div>
              ) : (
                <div className="space-y-2.5">
                  {historyItems.map((entry, idx) => {
                    const isCurrent = entry.config.revision === historyTarget.revision && idx === 0;
                    return (
                      <div
                        key={`${entry.config.revision}-${entry.at}`}
                        className={cn(
                          'rounded-xl border p-3.5 space-y-2',
                          isCurrent
                            ? 'border-orange-200 bg-orange-50/40'
                            : 'border-slate-200 bg-white',
                        )}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge tone={isCurrent ? 'orange' : 'neutral'} className="font-mono tabular-nums">
                              r{entry.config.revision}
                            </Badge>
                            <span className="text-xs font-semibold text-slate-800 break-all">
                              {entry.actor}
                            </span>
                            {isCurrent && (
                              <Badge tone="success">
                                {isEn ? 'Current' : 'Hiện hành'}
                              </Badge>
                            )}
                          </div>
                          <span className="text-[11px] text-slate-500 tabular-nums" title={entry.at}>
                            {formatVietnamStamp(entry.at, locale)}
                          </span>
                        </div>

                        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-700">
                          <div className="flex flex-wrap items-center gap-2 min-w-0">
                            <MethodTag method={entry.config.method} />
                            <code className="font-mono break-all">{entry.config.route}</code>
                            <span className="text-slate-400">·</span>
                            <span className="tabular-nums">
                              p95 ≤ {formatNumber(entry.config.p95_ms, 0, locale)} ms
                            </span>
                            <span className="text-slate-400">·</span>
                            <span className="tabular-nums">
                              {isEn ? 'Error' : 'Lỗi'} ≤{' '}
                              {formatNumber(entry.config.error_rate_pct, 2, locale)}%
                            </span>
                            <span className="text-slate-400">·</span>
                            <span>
                              {entry.config.enabled
                                ? isEn
                                  ? 'Enabled'
                                  : 'Bật'
                                : isEn
                                  ? 'Disabled'
                                  : 'Tắt'}
                            </span>
                          </div>
                          {!isCurrent && (
                            <Button
                              variant="secondary"
                              size="sm"
                              onClick={() => setRestoreCandidate(entry)}
                            >
                              <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                              {isEn ? 'Restore' : 'Khôi phục'}
                            </Button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                  <div className="flex justify-end pt-2 border-t border-slate-100">
                    {historyNext && <Button variant="secondary" onClick={() => void loadHistory(historyTarget, historyNext)}>
                      {isEn ? 'Earlier versions' : 'Phiên bản cũ hơn'}
                    </Button>}
                    <Button variant="secondary" onClick={closeHistory}>
                      {isEn ? 'Close' : 'Đóng'}
                    </Button>
                  </div>
                </div>
              )}
            </div>
          )}
        </NativeDialog>
      </div>
    </MotionConfig>
  );
}
