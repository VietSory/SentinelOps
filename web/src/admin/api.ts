import { isValidWorkspace, type WorkspaceInfo } from '@/live/workspace';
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
  endpoints: '/v1/admin/endpoints',
  services: '/v1/admin/services',
  discovery: '/v1/admin/discovery',
  verify: '/v1/admin/verify',
  workspace: '/v1/admin/workspace',
  preferences: '/v1/admin/preferences',
  audit: '/v1/admin/audit',
  spaces: '/v1/admin/spaces',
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
  if (status === 409 || status === 412) return 'conflict';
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

export function serviceKey(s: Service): string {
  return s.endpoint_id ?? s.name;
}

export function sameEndpoint(a: Service, b: Service): boolean {
  return a.name === b.name && (!a.endpoint_id ||
    (a.endpoint_id === b.endpoint_id && a.route === b.route && a.method === b.method));
}

const validId = (id: unknown): id is string => typeof id === 'string' && /^ep-[a-f0-9]{32}$/.test(id);

export async function fetchServices(
  request: AdminRequestFn,
  signal?: AbortSignal,
  endpoints = false,
  archived = false,
): Promise<Service[]> {
  if (endpoints) {
    const result: Service[] = [];
    const seen = new Set<string>();
    const archivedParam = archived ? '&archived=true' : '';
    while (true) {
      const page = await requestJson(
        request,
        `${ADMIN_PATHS.endpoints}?limit=100&offset=${result.length}${archivedParam}`,
        { method: 'GET', signal }, body => {
          const { items, total } = (body ?? {}) as {items?: unknown; total?: number};
          if (!Array.isArray(items) || items.length > 100 || !items.every(isValidService)
              || !Number.isSafeInteger(total) || total! < result.length + items.length) {
            throw new AdminApiError('validation', 'Invalid endpoint page');
          }
          return {items, total};
        });
      for (const row of page.items) {
        if (!validId(row.endpoint_id) || seen.has(row.endpoint_id)) {
          throw new AdminApiError('validation', 'Invalid or duplicate endpoint');
        }
        result.push(row);
        seen.add(row.endpoint_id);
      }
      if (page.total === result.length) return result;
      if (!page.items.length) throw new AdminApiError('validation', 'Incomplete endpoint list');
    }
  }
  return requestJson(request, ADMIN_PATHS.services, { method: 'GET', signal }, (body) => {
    const items = (body as { items?: unknown } | null)?.items;
    if (!Array.isArray(items) || !items.every(isValidService)) {
      throw new AdminApiError('validation', 'Invalid services payload');
    }
    return items;
  });
}

export async function archiveEndpoint(
  request: AdminRequestFn,
  service: Service,
  signal?: AbortSignal,
): Promise<Service> {
  const { endpoint_id, revision, name, method, route } = service;
  if (!validId(endpoint_id) || !revision) {
    throw new AdminApiError('validation', 'Endpoint identity mismatch');
  }
  return requestJson(
    request,
    `${ADMIN_PATHS.endpoints}/${endpoint_id}`,
    {
      method: 'DELETE',
      headers: { 'If-Match': `"${revision}"` },
      signal,
    },
    (body) => {
      if (
        !isValidService(body) ||
        !validId(body.endpoint_id) ||
        body.endpoint_id !== endpoint_id ||
        body.revision !== revision + 1 ||
        body.name !== name ||
        body.method !== method ||
        body.route !== route
      ) {
        throw new AdminApiError('validation', 'Endpoint response mismatch');
      }
      return body;
    },
  );
}

export async function restoreArchivedEndpoint(
  request: AdminRequestFn,
  service: Service,
  signal?: AbortSignal,
): Promise<Service> {
  return saveService(request, { ...service, enabled: true }, signal, true);
}

export async function saveService(
  request: AdminRequestFn,
  service: Service,
  signal?: AbortSignal,
  endpoints = false,
): Promise<Service> {
  if (endpoints) {
    const { endpoint_id, revision, name, method, route, p95_ms, error_rate_pct, enabled } = service;
    if (revision ? !validId(endpoint_id) : endpoint_id !== undefined) {
      throw new AdminApiError('validation', 'Endpoint identity mismatch');
    }
    return requestJson(request, endpoint_id ? `${ADMIN_PATHS.endpoints}/${endpoint_id}` : ADMIN_PATHS.endpoints, {
      method: endpoint_id ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json', ...(endpoint_id ? {'If-Match': `"${revision}"`} : {}) },
      body: JSON.stringify({endpoint_id, name, method, route, p95_ms, error_rate_pct, enabled}),
      signal,
    }, body => {
      if (!isValidService(body) || !validId(body.endpoint_id) || body.revision !== revision + 1 ||
          (endpoint_id && endpoint_id !== body.endpoint_id) ||
          body.name !== name || body.method !== method || body.route !== route) {
        throw new AdminApiError('validation', 'Endpoint response mismatch');
      }
      return body;
    });
  }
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

export async function fetchEndpointHistory(
  request: AdminRequestFn, service: Service, signal: AbortSignal, after?: number,
): Promise<{items: ServiceHistoryEntry[]; next: number | null}> {
  const id = service.endpoint_id;
  if (!validId(id)) throw new AdminApiError('validation', 'Invalid endpoint ID');
  const path = `${ADMIN_PATHS.endpoints}/${id}/history?limit=50${after ? '&after_revision=' + after : ''}`;
  return requestJson(request, path, {method: 'GET', signal}, body => {
    const {items, next_after_revision: next} = (body ?? {}) as {items: unknown; next_after_revision: number | null};
    if (!Array.isArray(items) || items.length > 50 || !items.every(isValidHistoryEntry) ||
        items.some(({config}, i) => config.name !== service.name || config.method !== service.method ||
          config.route !== service.route || (config.endpoint_id !== undefined && config.endpoint_id !== id) ||
          config.revision >= (i ? items[i - 1].config.revision : after ?? Infinity)) ||
        (next !== null && (!next || next !== items.at(-1)?.config.revision))) {
      throw new AdminApiError('validation', 'Invalid endpoint history');
    }
    return {items: items.map(entry => ({...entry, config: {...entry.config, endpoint_id:id}})), next};
  });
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

function parseWorkspaceResponse(body: unknown): WorkspaceInfo {
  if (!isValidWorkspace(body)) {
    throw new AdminApiError('validation', 'Invalid workspace response');
  }
  return body;
}

export async function fetchWorkspace(
  request: AdminRequestFn,
  signal?: AbortSignal,
): Promise<WorkspaceInfo> {
  return requestJson(request, ADMIN_PATHS.workspace, { method: 'GET', signal }, parseWorkspaceResponse);
}

export async function updateWorkspace(
  request: AdminRequestFn,
  payload: { name: string; revision: number },
  signal?: AbortSignal,
): Promise<WorkspaceInfo> {
  return requestJson(
    request,
    ADMIN_PATHS.workspace,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: payload.name.trim(), revision: payload.revision }),
      signal,
    },
    parseWorkspaceResponse,
  );
}
