/** Same-origin session and routing helpers for the /ui/admin/ shell. */

export const OPERATIONS_PATH = '/ui/';
export const ADMIN_PATH = '/ui/admin/';
export const CALLBACK_PATH = '/ui/callback';
export const ADMIN_API_PREFIX = '/v1/admin/';
const ADMIN_SPACE_API_PREFIX = '/v1/admin/space/';
const ADMIN_SPACE_PATH_PATTERN =
  /^\/v1\/admin\/space\/(?!.*--.*--)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?--[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\/(?!space(?:\/|$)).+$/;
const ALLOWED_ADMIN_METHODS = new Set(['GET', 'POST', 'PUT', 'DELETE']);
export const RETURN_TO_STORAGE_KEY = 'sentinelops.admin.return.v1';
export const RETURN_TO_TTL_MS = 10 * 60 * 1000;
const RETURN_TO_FUTURE_SKEW_MS = 5 * 1000;
const DEFAULT_ADMIN_TIMEOUT_MS = 10 * 1000;

export type AppRoute = 'operations' | 'admin';

export type AdminAuthConfig = {
  mode?: unknown;
  admin_scope?: unknown;
  scopes?: unknown;
};

type StorageLike = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

export function isAdminRoute(pathname: string): boolean {
  return pathname === '/ui/admin' || pathname === '/ui/admin/' || pathname.startsWith('/ui/admin/');
}

export function routeFromPathname(pathname: string): AppRoute {
  return isAdminRoute(pathname) ? 'admin' : 'operations';
}

export function safeInternalReturnPath(candidate: unknown): string {
  if (typeof candidate !== 'string') return OPERATIONS_PATH;
  const trimmed = candidate.trim();
  if (trimmed === '/ui/admin' || trimmed === '/ui/admin/') return ADMIN_PATH;
  if (trimmed === '/ui' || trimmed === '/ui/') return OPERATIONS_PATH;
  return OPERATIONS_PATH;
}

export function getAdminScope(config: unknown): string | null {
  if (!config || typeof config !== 'object' || Array.isArray(config)) return null;
  const raw = (config as AdminAuthConfig).admin_scope;
  if (typeof raw !== 'string') return null;
  if (!raw || raw.length > 256 || /\s/.test(raw)) return null;
  return raw;
}

export function getReadScope(config: unknown): string | null {
  if (!config || typeof config !== 'object' || Array.isArray(config)) return null;
  const raw = (config as { read_scope?: unknown }).read_scope;
  if (typeof raw !== 'string') return null;
  if (!raw || raw.length > 256 || /\s/.test(raw)) return null;
  return raw;
}

export function isAdminScopeConfigured(config: unknown): boolean {
  return getAdminScope(config) !== null;
}

export function isExternalIncidentsEnabled(config: unknown): boolean {
  return Boolean(
    config &&
      typeof config === 'object' &&
      !Array.isArray(config) &&
      (config as { external_incidents_enabled?: unknown }).external_incidents_enabled === true,
  );
}

/**
 * Determine whether an Admin-initiated session may be reused when switching to Operations.
 * Only OIDC sessions carrying read_scope may be shared across Operations and Admin.
 * Manual local sessions never cross the Admin/Operations boundary.
 */
export function canReuseSessionForOperations(
  mode: string,
  token: string | null | undefined,
  config: unknown,
): boolean {
  if (mode !== 'oidc' || !token) return false;
  const readScope = getReadScope(config);
  if (!readScope) return false;
  return hasJwtScope(token, readScope) === true;
}

function decodeBase64Url(value: string): string {
  const padded = value.replaceAll('-', '+').replaceAll('_', '/') + '='.repeat((4 - (value.length % 4)) % 4);
  const binary = atob(padded);
  const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0));
  return new TextDecoder().decode(bytes);
}

/**
 * UI-only hint from decoded JWT scope/scp claims.
 * Returns null for non-JWT tokens (e.g. local manual bearer tokens).
 * Backend API always verifies signature and scope authoritatively.
 */
export function hasJwtScope(token: string | null | undefined, requiredScope: string | null): boolean | null {
  if (!requiredScope || typeof token !== 'string' || !token) return null;
  const parts = token.split('.');
  if (parts.length !== 3 || !parts[1]) return null;
  try {
    const claims = JSON.parse(decodeBase64Url(parts[1])) as Record<string, unknown>;
    if (!claims || typeof claims !== 'object' || Array.isArray(claims)) return null;
    if (typeof claims.scope === 'string') {
      return claims.scope.split(/\s+/).filter(Boolean).includes(requiredScope);
    }
    if (Array.isArray(claims.scp) && claims.scp.every((item) => typeof item === 'string')) {
      return claims.scp.includes(requiredScope);
    }
    return false;
  } catch {
    return null;
  }
}

export function savePendingReturnPath(
  pathname: string,
  storage: StorageLike | undefined = globalThis.sessionStorage,
  now: () => number = Date.now,
): string {
  const target = safeInternalReturnPath(pathname);
  if (!storage) return target;
  if (target === OPERATIONS_PATH) {
    storage.removeItem(RETURN_TO_STORAGE_KEY);
    return target;
  }
  storage.setItem(RETURN_TO_STORAGE_KEY, JSON.stringify({ path: target, created_at: now() }));
  return target;
}

export function clearPendingReturnPath(
  storage: StorageLike | undefined = globalThis.sessionStorage,
): void {
  storage?.removeItem(RETURN_TO_STORAGE_KEY);
}

export function consumePendingReturnPath(
  storage: StorageLike | undefined = globalThis.sessionStorage,
  now: () => number = Date.now,
): string {
  if (!storage) return OPERATIONS_PATH;
  const raw = storage.getItem(RETURN_TO_STORAGE_KEY);
  storage.removeItem(RETURN_TO_STORAGE_KEY);
  if (!raw) return OPERATIONS_PATH;
  try {
    const parsed = JSON.parse(raw) as { path?: unknown; created_at?: unknown };
    const current = now();
    if (
      !parsed ||
      typeof parsed !== 'object' ||
      typeof parsed.created_at !== 'number' ||
      !Number.isFinite(parsed.created_at) ||
      current - parsed.created_at > RETURN_TO_TTL_MS ||
      parsed.created_at > current + RETURN_TO_FUTURE_SKEW_MS
    ) {
      return OPERATIONS_PATH;
    }
    return safeInternalReturnPath(parsed.path);
  } catch {
    return OPERATIONS_PATH;
  }
}

/**
 * Validate that an Admin API target is strictly a same-origin /v1/admin/ path.
 * Blocks cross-origin URLs, protocol-relative URLs, dot traversal, and encoded separators.
 */
export function validateAdminApiPath(path: string, origin: string): string {
  if (typeof path !== 'string' || !path) {
    throw new Error('Admin API path must be a non-empty string');
  }
  if (/[\x00-\x1f\x7f\s\\]/.test(path)) {
    throw new Error('Admin API path contains forbidden characters');
  }
  if (!path.startsWith(ADMIN_API_PREFIX) || path.startsWith('//')) {
    throw new Error('Admin requests may only target same-origin /v1/admin/ paths');
  }
  const queryIndex = path.indexOf('?');
  const hashIndex = path.indexOf('#');
  const endOfPath = [queryIndex, hashIndex].filter((index) => index >= 0).sort((a, b) => a - b)[0] ?? path.length;
  const rawPathname = path.slice(0, endOfPath);
  if (
    rawPathname.includes('..') ||
    rawPathname.includes('/./') ||
    rawPathname.endsWith('/.') ||
    /%(?:2e|2f|5c)/i.test(rawPathname)
  ) {
    throw new Error('Admin API path traversal is not allowed');
  }
  const parsed = new URL(path, origin);
  if (
    parsed.origin !== origin ||
    parsed.username ||
    parsed.password ||
    !parsed.pathname.startsWith(ADMIN_API_PREFIX)
  ) {
    throw new Error('Admin requests may only target same-origin /v1/admin/ paths');
  }
  if (parsed.pathname.startsWith(ADMIN_SPACE_API_PREFIX) && !ADMIN_SPACE_PATH_PATTERN.test(parsed.pathname)) {
    throw new Error('Invalid logical space Admin API path');
  }
  return parsed.pathname + parsed.search;
}

export interface AdminRequesterOptions {
  getToken: () => string | null;
  fetcher?: typeof globalThis.fetch;
  origin?: string;
  onUnauthorized?: (status?: number) => void;
  onForbidden?: (path: string) => void;
  timeoutMs?: number;
}

export function createAdminRequester({
  getToken,
  fetcher = globalThis.fetch.bind(globalThis),
  origin = globalThis.location?.origin ?? '',
  onUnauthorized,
  onForbidden,
  timeoutMs = DEFAULT_ADMIN_TIMEOUT_MS,
}: AdminRequesterOptions): (path: string, init?: RequestInit) => Promise<Response> {
  return async (path: string, init?: RequestInit): Promise<Response> => {
    const safePath = validateAdminApiPath(path, origin);
    const method = (init?.method ?? 'GET').toUpperCase();
    if (!ALLOWED_ADMIN_METHODS.has(method)) {
      throw new Error(`Unsupported Admin HTTP method: ${method}`);
    }
    const token = getToken();
    if (!token) {
      const error = new Error('Authentication required') as Error & { status?: number; code?: string };
      error.status = 401;
      error.code = 'unauthorized';
      onUnauthorized?.();
      throw error;
    }

    const headers = new Headers(init?.headers);
    if (!headers.has('Accept')) headers.set('Accept', 'application/json');
    // Force Authorization from the live session token so callers cannot override it.
    headers.set('Authorization', `Bearer ${token}`);

    const controller = new AbortController();
    const callerSignal = init?.signal;
    const onAbort = () => controller.abort(callerSignal?.reason);
    if (callerSignal) {
      if (callerSignal.aborted) controller.abort(callerSignal.reason);
      else callerSignal.addEventListener('abort', onAbort, { once: true });
    }
    const timer = setTimeout(() => controller.abort(new DOMException('Admin request timed out', 'TimeoutError')), timeoutMs);

    try {
      const response = await fetcher(safePath, {
        ...init,
        method,
        headers,
        signal: controller.signal,
        credentials: 'omit',
        cache: 'no-store',
        redirect: 'error',
      });
      if (response.status === 401) {
        onUnauthorized?.();
      } else if (response.status === 403) {
        const body = await response.clone().json().catch(() => null);
        if (body?.code === 'insufficient_scope' || body?.detail === 'insufficient_scope') onUnauthorized?.(403);
        else onForbidden?.(safePath);
      }
      return response;
    } finally {
      clearTimeout(timer);
      callerSignal?.removeEventListener('abort', onAbort);
    }
  };
}
