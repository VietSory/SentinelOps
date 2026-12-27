export interface Service {
  name: string;
  method: string;
  route: string;
  p95_ms: number;
  error_rate_pct: number;
  enabled: boolean;
  revision: number;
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

export const SERVICE_NAME_PATTERN = /^[a-zA-Z0-9][a-zA-Z0-9._-]*$/;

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
    s.revision >= 1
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

export function validateServiceDraft(
  draft: ServiceDraft,
  options: { isEditing: boolean; existingNames: ReadonlySet<string>; isEn: boolean },
): ServiceFieldErrors {
  const { isEditing, existingNames, isEn } = options;
  const errors: ServiceFieldErrors = {};
  const name = draft.name.trim();
  const method = draft.method.trim().toUpperCase();
  const route = draft.route.trim();
  const p95 = Number(draft.p95_ms);
  const errorRate = Number(draft.error_rate_pct);

  if (!isEditing) {
    if (!name) {
      errors.name = isEn ? 'Service name is required.' : 'Cần nhập tên service.';
    } else if (!SERVICE_NAME_PATTERN.test(name)) {
      errors.name = isEn
        ? 'Use letters, digits, ".", "_" or "-" (start with letter/digit).'
        : 'Chỉ dùng chữ, số, ".", "_" hoặc "-" (bắt đầu bằng chữ/số).';
    } else if (existingNames.has(name)) {
      errors.name = isEn
        ? `Service "${name}" already exists.`
        : `Service "${name}" đã tồn tại.`;
    }
  }

  if (!method || !(HTTP_METHODS as readonly string[]).includes(method)) {
    errors.method = isEn ? 'Select a valid HTTP method.' : 'Chọn phương thức HTTP hợp lệ.';
  }

  if (!route) {
    errors.route = isEn ? 'Endpoint route is required.' : 'Cần nhập đường dẫn route.';
  } else if (!route.startsWith('/')) {
    errors.route = isEn ? 'Route must start with "/".' : 'Route phải bắt đầu bằng "/".';
  } else if (/\s/.test(route)) {
    errors.route = isEn ? 'Route must not contain spaces.' : 'Route không được chứa khoảng trắng.';
  }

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
