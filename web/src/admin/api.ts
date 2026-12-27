import {
  AdminApiError,
  isValidDiscoveredService,
  isValidHistoryEntry,
  isValidService,
  isValidVerifyResponse,
  type AdminRequestFn,
  type DiscoveredService,
  type Service,
  type ServiceHistoryEntry,
  type VerifyRequest,
  type VerifyResponse,
} from './types';

export const ADMIN_PATHS = {
  services: '/v1/admin/services',
  discovery: '/v1/admin/discovery',
  verify: '/v1/admin/verify',
  service: (name: string) => `/v1/admin/services/${encodeURIComponent(name)}`,
  history: (name: string) => `/v1/admin/services/${encodeURIComponent(name)}/history`,
} as const;

export function verifyEndpointKey(name: string, method: string, route: string): string {
  return `${name.trim()}::${method.trim().toUpperCase()}::${route.trim()}`;
}

export function isAbortError(error: unknown): boolean {
  return (
    (typeof DOMException !== 'undefined' &&
      error instanceof DOMException &&
      error.name === 'AbortError') ||
    (error instanceof Error && error.name === 'AbortError')
  );
}

export interface RequestToken {
  id: number;
  signal: AbortSignal;
}

/**
 * Tracks in-flight async requests per slot key.
 * Starting a new request aborts the previous one and invalidates its token,
 * so late responses/errors are ignored even if the caller ignores AbortSignal.
 */
export function createRequestGuard() {
  let seq = 0;
  const active = new Map<string, { id: number; controller: AbortController }>();

  return {
    start(key: string): RequestToken {
      active.get(key)?.controller.abort();
      const id = ++seq;
      const controller = new AbortController();
      active.set(key, { id, controller });
      return { id, signal: controller.signal };
    },
    isCurrent(key: string, id: number): boolean {
      return active.get(key)?.id === id;
    },
    finish(key: string, id: number): boolean {
      if (active.get(key)?.id !== id) return false;
      active.delete(key);
      return true;
    },
    cancel(key: string): void {
      const entry = active.get(key);
      if (!entry) return;
      active.delete(key);
      entry.controller.abort();
    },
    cancelAll(): void {
      for (const entry of active.values()) entry.controller.abort();
      active.clear();
    },
  };
}

async function readErrorDetail(response: Response): Promise<string> {
  try {
    const contentType = response.headers.get('content-type') ?? '';
    if (contentType.includes('application/json')) {
      const body = (await response.json()) as Record<string, unknown>;
      const raw = body.detail ?? body.message ?? body.error;
      if (typeof raw === 'string' && raw.trim()) return raw.trim().slice(0, 300);
    } else {
      const text = (await response.text()).trim();
      if (text) return text.slice(0, 300);
    }
  } catch {
    // Ignore unreadable error bodies
  }
  return '';
}

function classifyStatus(status: number): AdminApiError['kind'] {
  if (status === 403) return 'forbidden';
  if (status === 409) return 'conflict';
  if (status === 503) return 'unavailable';
  return 'http';
}

async function requestJson<T>(
  request: AdminRequestFn,
  path: string,
  init: RequestInit | undefined,
  validate: (body: unknown) => T,
): Promise<T> {
  let response: Response;
  try {
    response = await request(path, init);
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error;
    const message = error instanceof Error ? error.message : 'Network error';
    throw new AdminApiError('network', message);
  }

  if (!response.ok) {
    const detail = await readErrorDetail(response);
    throw new AdminApiError(
      classifyStatus(response.status),
      detail || `HTTP ${response.status}`,
      response.status,
      detail,
    );
  }

  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw new AdminApiError('validation', 'Invalid JSON response', response.status);
  }

  return validate(body);
}

export async function fetchServices(
  request: AdminRequestFn,
  signal?: AbortSignal,
): Promise<Service[]> {
  return requestJson(request, ADMIN_PATHS.services, { method: 'GET', signal }, (body) => {
    const items = (body as { items?: unknown } | null)?.items;
    if (!Array.isArray(items) || !items.every(isValidService)) {
      throw new AdminApiError('validation', 'Invalid services payload');
    }
    return items;
  });
}

export async function saveService(
  request: AdminRequestFn,
  service: Service,
  signal?: AbortSignal,
): Promise<Service> {
  return requestJson(
    request,
    ADMIN_PATHS.service(service.name),
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(service),
      signal,
    },
    (body) => {
      if (!isValidService(body)) {
        throw new AdminApiError('validation', 'Invalid service response');
      }
      return body;
    },
  );
}

export async function fetchServiceHistory(
  request: AdminRequestFn,
  name: string,
  signal?: AbortSignal,
): Promise<ServiceHistoryEntry[]> {
  return requestJson(request, ADMIN_PATHS.history(name), { method: 'GET', signal }, (body) => {
    const items = (body as { items?: unknown } | null)?.items;
    if (!Array.isArray(items) || !items.every(isValidHistoryEntry)) {
      throw new AdminApiError('validation', 'Invalid history payload');
    }
    return [...items].sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  });
}

export async function fetchDiscovery(
  request: AdminRequestFn,
  signal?: AbortSignal,
): Promise<DiscoveredService[]> {
  return requestJson(request, ADMIN_PATHS.discovery, { method: 'GET', signal }, (body) => {
    const items = (body as { items?: unknown } | null)?.items;
    if (!Array.isArray(items) || !items.every(isValidDiscoveredService)) {
      throw new AdminApiError('validation', 'Invalid discovery payload');
    }
    return items;
  });
}

export async function verifyServiceEndpoint(
  request: AdminRequestFn,
  payload: VerifyRequest,
  signal?: AbortSignal,
): Promise<VerifyResponse> {
  return requestJson(
    request,
    ADMIN_PATHS.verify,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: payload.name.trim(),
        method: payload.method.trim().toUpperCase(),
        route: payload.route.trim(),
      }),
      signal,
    },
    (body) => {
      if (!isValidVerifyResponse(body)) {
        throw new AdminApiError('validation', 'Invalid verify response');
      }
      return body;
    },
  );
}
