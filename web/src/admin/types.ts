import type { WorkspaceInfo } from '@/live/workspace';

export interface Service {
  endpoint_id?: string;
  name: string;
  method: string;
  route: string;
  p95_ms: number;
  error_rate_pct: number;
  enabled: boolean;
  revision: number;
  core?: boolean;
  archived?: boolean;
}

export interface ServiceHistoryEntry {
  config: Service;
  actor: string;
  at: string;
}

export interface DiscoveredService {
  name: string;
  method: string;
  route: string;
  last_seen: string;
}

export interface VerifyRequest {
  name: string;
  method: string;
  route: string;
}

export type VerifyStatus = 'ready' | 'waiting' | 'insufficient';

export interface VerifyResponse {
  status: VerifyStatus;
  last_seen: string | null;
  requests: number;
}

export type AdminRequestFn = (path: string, init?: RequestInit) => Promise<Response>;

export interface AdminAppProps {
  endpointsEnabled?: boolean;
  managementEnabled?: boolean;
  workspace?: WorkspaceInfo | null;
  workspaces?: readonly WorkspaceInfo[];
  onSwitchWorkspace?: (target: WorkspaceInfo) => void;
  onWorkspaceUpdated?: (workspace: WorkspaceInfo) => void;
  onReloadWorkspace?: () => Promise<WorkspaceInfo | null>;
  request: AdminRequestFn;
  onExit: () => void;
}

export type AdminErrorKind =
  | 'forbidden'
  | 'conflict'
  | 'unavailable'
  | 'network'
  | 'validation'
  | 'http';

export class AdminApiError extends Error {
  readonly status: number | null;
  readonly kind: AdminErrorKind;
  readonly detail: string;

  constructor(
    kind: AdminErrorKind,
    message: string,
    status: number | null = null,
    detail = '',
  ) {
    super(message);
    this.name = 'AdminApiError';
    this.kind = kind;
    this.status = status;
    this.detail = detail;
  }
}

export const HTTP_METHODS = [
  'GET',
  'POST',
  'PUT',
  'PATCH',
  'DELETE',
  'HEAD',
  'OPTIONS',
] as const;

export const SERVICE_NAME_PATTERN = /^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/;
export const SERVICE_NAME_MAX_LENGTH = 63;
export const ROUTE_MAX_LENGTH = 256;
export const ROUTE_PATTERN = /^\/[A-Za-z0-9._~:/{}-]*$/;

export const ECOMMERCE_CORE_ROUTES: Record<string, { method: string; route: string }> = {
  'checkout-service': { method: 'POST', route: '/v1/checkout' },
  'payment-service': { method: 'POST', route: '/v1/payments/charge' },
  'inventory-service': { method: 'GET', route: '/v1/inventory/{sku}' },
};

export const CORE_SERVICES = new Set(Object.keys(ECOMMERCE_CORE_ROUTES));

export function isCoreService(
  item: Pick<Service, 'name' | 'method' | 'route'> & { core?: boolean },
): boolean {
  if (item.core === true) return true;
  const spec = ECOMMERCE_CORE_ROUTES[item.name];
  return (
    Boolean(spec) &&
    spec.method === item.method.trim().toUpperCase() &&
    spec.route === item.route.trim()
  );
}

export const EXCLUDED_ROUTES = new Set([
  '__unmatched__',
  '/health',
  '/healthz',
  '/ready',
  '/readyz',
  '/livez',
  '/metrics',
  '/internal',
]);

export const EXCLUDED_ROUTE_PREFIXES = ['/internal/'] as const;

export interface ServiceDraft {
  name: string;
  method: string;
  route: string;
  p95_ms: string;
  error_rate_pct: string;
  enabled: boolean;
}

export type ServiceFieldErrors = Partial<
  Record<'name' | 'method' | 'route' | 'p95_ms' | 'error_rate_pct', string>
>;

export function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

export function isIsoTimestamp(value: unknown): value is string {
  return typeof value === 'string' && Number.isFinite(Date.parse(value));
}

export function isValidService(raw: unknown): raw is Service {
  if (!raw || typeof raw !== 'object') return false;
  const s = raw as Record<string, unknown>;
  return (
    isNonEmptyString(s.name) &&
    isNonEmptyString(s.method) &&
    typeof s.route === 'string' &&
    s.route.startsWith('/') &&
    typeof s.p95_ms === 'number' &&
    Number.isFinite(s.p95_ms) &&
    s.p95_ms > 0 &&
    typeof s.error_rate_pct === 'number' &&
    Number.isFinite(s.error_rate_pct) &&
    s.error_rate_pct >= 0 &&
    s.error_rate_pct <= 100 &&
    typeof s.enabled === 'boolean' &&
    typeof s.revision === 'number' &&
    Number.isSafeInteger(s.revision) &&
    s.revision >= 1 &&
    (s.core === undefined || typeof s.core === 'boolean') &&
    (s.archived === undefined || typeof s.archived === 'boolean')
  );
}

export function isValidHistoryEntry(raw: unknown): raw is ServiceHistoryEntry {
  if (!raw || typeof raw !== 'object') return false;
  const entry = raw as Record<string, unknown>;
  return (
    isValidService(entry.config) &&
    isNonEmptyString(entry.actor) &&
    isIsoTimestamp(entry.at)
  );
}

export function isValidDiscoveredService(raw: unknown): raw is DiscoveredService {
  if (!raw || typeof raw !== 'object') return false;
  const d = raw as Record<string, unknown>;
  return (
    isNonEmptyString(d.name) &&
    isNonEmptyString(d.method) &&
    typeof d.route === 'string' &&
    d.route.startsWith('/') &&
    isIsoTimestamp(d.last_seen)
  );
}

export function isValidVerifyResponse(raw: unknown): raw is VerifyResponse {
  if (!raw || typeof raw !== 'object') return false;
  const v = raw as Record<string, unknown>;
  const validStatus =
    v.status === 'ready' || v.status === 'waiting' || v.status === 'insufficient';
  const validLastSeen = v.last_seen === null || isIsoTimestamp(v.last_seen);
  const validRequests =
    typeof v.requests === 'number' &&
    Number.isFinite(v.requests) &&
    v.requests >= 0;
  return validStatus && validLastSeen && validRequests;
}

export function validateServiceName(
  rawName: string,
  options: {
    isEditing: boolean;
    existingNames: ReadonlySet<string>;
    isEn: boolean;
    allowCore?: boolean;
  },
): string | undefined {
  const { isEditing, existingNames, isEn, allowCore = false } = options;
  const name = rawName.trim();
  if (!name) {
    return isEn ? 'Service name is required.' : 'Cần nhập tên service.';
  }
  if (name.length > SERVICE_NAME_MAX_LENGTH || !SERVICE_NAME_PATTERN.test(name)) {
    return isEn
      ? 'Use lowercase slug (a-z, 0-9, single "-"), 1–63 chars.'
      : 'Chỉ dùng slug chữ thường (a-z, 0-9, dấu "-" đơn), dài 1–63 ký tự.';
  }
  if (CORE_SERVICES.has(name) && !(isEditing && allowCore)) {
    return isEn
      ? `"${name}" is a reserved core service and cannot be registered here.`
      : `"${name}" là service cốt lõi mặc định, không thể đăng ký tại đây.`;
  }
  if (!isEditing && existingNames.has(name)) {
    return isEn
      ? `Service "${name}" already exists.`
      : `Service "${name}" đã tồn tại.`;
  }
  return undefined;
}

export function validateEndpointMethod(rawMethod: string, isEn: boolean): string | undefined {
  const method = rawMethod.trim().toUpperCase();
  if (!method || !(HTTP_METHODS as readonly string[]).includes(method)) {
    return isEn ? 'Select a valid HTTP method.' : 'Chọn phương thức HTTP hợp lệ.';
  }
  return undefined;
}

export function validateEndpointRoute(rawRoute: string, isEn: boolean): string | undefined {
  const route = rawRoute.trim();
  if (!route) {
    return isEn ? 'Endpoint route is required.' : 'Cần nhập đường dẫn route.';
  }
  if (route.length > ROUTE_MAX_LENGTH) {
    return isEn
      ? `Route must be at most ${ROUTE_MAX_LENGTH} characters.`
      : `Route tối đa ${ROUTE_MAX_LENGTH} ký tự.`;
  }
  if (
    EXCLUDED_ROUTES.has(route) ||
    EXCLUDED_ROUTE_PREFIXES.some((prefix) => route.startsWith(prefix))
  ) {
    return isEn
      ? 'Probe and internal routes cannot be registered.'
      : 'Không thể đăng ký route kiểm tra (probe) hoặc nội bộ (/internal).';
  }
  if (!route.startsWith('/')) {
    return isEn ? 'Route must start with "/".' : 'Route phải bắt đầu bằng "/".';
  }
  if (route.includes('//') || route.split('/').includes('..')) {
    return isEn
      ? 'Route must not contain "//" or ".." segments.'
      : 'Route không được chứa "//" hoặc đoạn "..".';
  }
  if (!ROUTE_PATTERN.test(route)) {
    return isEn
      ? 'Route contains invalid characters (no spaces, query strings, or fragments).'
      : 'Route chứa ký tự không hợp lệ (không dấu cách, query string hoặc fragment).';
  }
  return undefined;
}

export function validateEndpointDraft(
  draft: Pick<ServiceDraft, 'name' | 'method' | 'route'>,
  options: {
    isEditing: boolean;
    existingNames: ReadonlySet<string>;
    isEn: boolean;
    allowCore?: boolean;
  },
): Pick<ServiceFieldErrors, 'name' | 'method' | 'route'> {
  const errors: Pick<ServiceFieldErrors, 'name' | 'method' | 'route'> = {};
  const nameErr = validateServiceName(draft.name, options);
  const methodErr = validateEndpointMethod(draft.method, options.isEn);
  const routeErr = validateEndpointRoute(draft.route, options.isEn);
  if (nameErr) errors.name = nameErr;
  if (methodErr) errors.method = methodErr;
  if (routeErr) errors.route = routeErr;
  return errors;
}

export function validateServiceDraft(
  draft: ServiceDraft,
  options: {
    isEditing: boolean;
    existingNames: ReadonlySet<string>;
    isEn: boolean;
    allowCore?: boolean;
  },
): ServiceFieldErrors {
  const { isEn } = options;
  const errors: ServiceFieldErrors = validateEndpointDraft(draft, options);
  const p95 = Number(draft.p95_ms);
  const errorRate = Number(draft.error_rate_pct);

  if (draft.p95_ms.trim() === '' || !Number.isFinite(p95) || p95 <= 0) {
    errors.p95_ms = isEn
      ? 'Enter a p95 threshold greater than 0 ms.'
      : 'Nhập ngưỡng p95 lớn hơn 0 ms.';
  }

  if (
    draft.error_rate_pct.trim() === '' ||
    !Number.isFinite(errorRate) ||
    errorRate < 0 ||
    errorRate > 100
  ) {
    errors.error_rate_pct = isEn
      ? 'Error rate must be between 0 and 100%.'
      : 'Tỷ lệ lỗi phải nằm trong khoảng 0 đến 100%.';
  }

  return errors;
}

export function buildServicePayload(draft: ServiceDraft, revision: number): Service {
  return {
    name: draft.name.trim(),
    method: draft.method.trim().toUpperCase(),
    route: draft.route.trim(),
    p95_ms: Number(draft.p95_ms),
    error_rate_pct: Number(draft.error_rate_pct),
    enabled: draft.enabled,
    revision,
  };
}
