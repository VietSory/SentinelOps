import { ADMIN_PATH, OPERATIONS_PATH, type AppRoute } from './adminSession';

export type WorkspaceKind = 'ecommerce' | 'education' | 'external';

export interface WorkspaceInfo {
  id: string;
  name: string;
  kind: WorkspaceKind;
  port: number;
  revision: number;
  origin?: string;
}

export interface WorkspaceConfig {
  workspace: WorkspaceInfo | null;
  workspaces: WorkspaceInfo[];
}

export const WORKSPACE_NAME_MAX_LENGTH = 80;

const CLOUDFRONT_HOST_PATTERN =
  /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.cloudfront\.net$/i;

export const ECOMMERCE_CORE_SERVICES = [
  'checkout-service',
  'payment-service',
  'inventory-service',
] as const;

export const EDUCATION_SUGGESTED_SERVICES = [
  'student-api',
  'course-service',
  'grade-service',
  'tuition-service',
] as const;

export function isValidWorkspaceKind(value: unknown): value is WorkspaceKind {
  return value === 'ecommerce' || value === 'education' || value === 'external';
}

export function isValidLocalPort(value: unknown): value is number {
  return (
    typeof value === 'number' &&
    Number.isSafeInteger(value) &&
    value >= 1 &&
    value <= 65535
  );
}

/**
 * Validate a canonical HTTPS CloudFront origin (no credentials, query, hash, or path).
 * Requires exact port 443 and exact canonical origin format without trailing slash.
 */
export function isValidCloudOrigin(value: unknown, port: number): value is string {
  if (typeof value !== 'string' || !value || port !== 443) return false;
  if (/[\x00-\x20\x7f\\]/.test(value)) return false;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return false;
  }
  return (
    url.protocol === 'https:' &&
    url.username === '' &&
    url.password === '' &&
    url.search === '' &&
    url.hash === '' &&
    url.pathname === '/' &&
    (url.port === '' || url.port === '443') &&
    CLOUDFRONT_HOST_PATTERN.test(url.hostname) &&
    value === url.origin
  );
}

export function isValidWorkspace(raw: unknown): raw is WorkspaceInfo {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return false;
  const item = raw as Record<string, unknown>;
  if (
    typeof item.id !== 'string' ||
    item.id.trim().length === 0 ||
    item.id.length > 128 ||
    typeof item.name !== 'string' ||
    item.name.trim().length === 0 ||
    item.name.length > WORKSPACE_NAME_MAX_LENGTH + 48 ||
    !isValidWorkspaceKind(item.kind) ||
    !isValidLocalPort(item.port) ||
    typeof item.revision !== 'number' ||
    !Number.isSafeInteger(item.revision) ||
    item.revision < 1
  ) {
    return false;
  }
  if (item.origin !== undefined && !isValidCloudOrigin(item.origin, item.port)) {
    return false;
  }
  return true;
}

export function formatWorkspaceOrigin(workspace: WorkspaceInfo): string {
  return workspace.origin ?? `127.0.0.1:${workspace.port}`;
}

function normalizedWorkspaceOrigin(item: WorkspaceInfo): string {
  return item.origin ?? `http://127.0.0.1:${item.port}`;
}

/**
 * Extract validated workspace metadata from /ui/auth-config.
 * Returns { workspace: null, workspaces: [] } when absent or malformed
 * so single-workspace legacy deployments keep their existing behavior.
 * In cloud mode (origin present), enforces exact match against currentOrigin
 * and rejects mixing local HTTP entries with HTTPS CloudFront entries.
 */
export function parseWorkspaceConfig(
  authConfig: unknown,
  currentOrigin: string | undefined = globalThis.location?.origin,
): WorkspaceConfig {
  if (!authConfig || typeof authConfig !== 'object' || Array.isArray(authConfig)) {
    return { workspace: null, workspaces: [] };
  }
  const raw = authConfig as { workspace?: unknown; workspaces?: unknown };
  if (!isValidWorkspace(raw.workspace)) {
    return { workspace: null, workspaces: [] };
  }
  const current = raw.workspace;
  const isCloud = current.origin !== undefined;
  if (isCloud && currentOrigin !== undefined && current.origin !== currentOrigin) {
    return { workspace: null, workspaces: [] };
  }
  if (!isCloud && currentOrigin !== undefined && currentOrigin.startsWith('https:')) {
    return { workspace: null, workspaces: [] };
  }
  const list: WorkspaceInfo[] = [];
  const seenIds = new Set<string>();
  const seenOrigins = new Set<string>();

  const pushUnique = (item: WorkspaceInfo) => {
    if ((item.origin !== undefined) !== isCloud) return;
    const originKey = normalizedWorkspaceOrigin(item);
    if (seenIds.has(item.id) || seenOrigins.has(originKey)) return;
    seenIds.add(item.id);
    seenOrigins.add(originKey);
    list.push(item);
  };

  if (Array.isArray(raw.workspaces)) {
    for (const candidate of raw.workspaces) {
      if (!isValidWorkspace(candidate)) continue;
      if (candidate.id === current.id) pushUnique(current);
      else pushUnique(candidate);
    }
  }
  pushUnique(current);
  return { workspace: current, workspaces: list };
}

export function workspaceKindLabel(kind: WorkspaceKind, isEn: boolean): string {
  switch (kind) {
    case 'ecommerce':
      return isEn ? 'E-commerce' : 'Thương mại điện tử';
    case 'education':
      return isEn ? 'Education' : 'Giáo dục';
    case 'external':
      return isEn ? 'External' : 'Dịch vụ ngoài';
  }
}

export function validateWorkspaceName(rawName: string, isEn: boolean): string | undefined {
  const name = rawName.trim();
  if (!name) {
    return isEn ? 'Workspace name is required.' : 'Cần nhập tên workspace.';
  }
  if (name.length > WORKSPACE_NAME_MAX_LENGTH) {
    return isEn
      ? `Workspace name must be at most ${WORKSPACE_NAME_MAX_LENGTH} characters.`
      : `Tên workspace tối đa ${WORKSPACE_NAME_MAX_LENGTH} ký tự.`;
  }
  return undefined;
}

const EDUCATION_API = '/v1/workspaces/education';
const CHOICE_KEY = 'sentinelops.workspace.v1';

function sameWorkspace(a: WorkspaceInfo, b: WorkspaceInfo): boolean {
  return a.id === b.id && a.kind === b.kind && a.port === b.port && a.origin === b.origin;
}

// Only a validated catalog entry can select a backend. Storage never supplies a URL.
export function workspaceDestination(
  target: WorkspaceInfo,
  catalog: readonly WorkspaceInfo[],
  route: AppRoute,
  location: Pick<Location, 'origin' | 'search'>,
  storage: Pick<Storage, 'setItem'>,
): string | null {
  if (!catalog.some(item => sameWorkspace(item, target)) || !isValidWorkspace(target)) return null;
  const home = catalog.find(item => normalizedWorkspaceOrigin(item) === location.origin);
  if (!home || Boolean(home.origin) !== Boolean(target.origin)) return null;
  const shared = home.kind === 'ecommerce' && (target.kind === 'education' || target.kind === 'ecommerce');
  const url = new URL(route === 'admin' ? ADMIN_PATH : OPERATIONS_PATH,
    shared ? location.origin : normalizedWorkspaceOrigin(target));
  const lang = new URLSearchParams(location.search).get('lang');
  if (lang === 'vi' || lang === 'en') url.searchParams.set('lang', lang);
  if (shared) storage.setItem(CHOICE_KEY, target.id);
  return url.href;
}

// An old Education bookmark enters the same shell as an Ecommerce bookmark.
// A fixed, one-use fragment carries the selection without forwarding user input.
export function canonicalWorkspaceLink(catalog: WorkspaceConfig, route: AppRoute): string | null {
  if (catalog.workspace?.kind !== 'education') return null;
  const home = catalog.workspaces.find(item => item.kind === 'ecommerce');
  if (!home) return null;
  const url = new URL(route === 'admin' ? ADMIN_PATH : OPERATIONS_PATH, normalizedWorkspaceOrigin(home));
  const lang = new URLSearchParams(location.search).get('lang');
  if (lang === 'vi' || lang === 'en') url.searchParams.set('lang', lang);
  url.hash = 'workspace=education';
  return url.href;
}

async function readConfig(path: string) {
  const response = await fetch(path, {cache: 'no-store', credentials: 'omit', redirect: 'error'});
  if (!response.ok) throw new Error('Sign-in configuration unavailable');
  return response.json();
}

export async function loadWorkspaceSession() {
  const config = await readConfig('/ui/auth-config');
  const catalog = parseWorkspaceConfig(config);
  const primary = {config, ...catalog, prefix: ''};
  if (catalog.workspace?.kind !== 'ecommerce') return primary;
  if (location.hash === '#workspace=education') {
    history.replaceState(null, '', location.pathname + location.search);
    sessionStorage.setItem(CHOICE_KEY, 'education');
  }
  // Incident links sent by the commerce notifier always belong to Ecommerce.
  if (location.hash.startsWith('#incident=')) sessionStorage.removeItem(CHOICE_KEY);
  const id = sessionStorage.getItem(CHOICE_KEY);
  const selected = catalog.workspaces.find(item => item.kind === 'education' && item.id === id);
  if (!selected) return primary;
  try {
    const education = await readConfig(EDUCATION_API + '/ui/auth-config');
    const active = parseWorkspaceConfig(education, selected.origin).workspace;
    if (!active || !sameWorkspace(active, selected) || education.external_only !== true ||
        education.external_incidents_enabled !== true || education.mode !== config.mode ||
        (education.mode === 'oidc' && (!education.client_id || education.client_id === config.client_id ||
          education.approval_scope || education.domain !== config.domain))) {
      throw new Error('Invalid Education configuration');
    }
    return {
      config: education,
      workspace: active,
      workspaces: catalog.workspaces.map(item => item.id === active.id ? active : item),
      prefix: EDUCATION_API,
    };
  } catch {
    // Keep the selector usable during an outage. Never sign in to the wrong client.
    return {...catalog, workspace: selected, prefix: EDUCATION_API, config: {mode: 'unavailable'}};
  }
}

export function workspaceFetcher(prefix: string): typeof fetch {
  return (path, init) => {
    if (typeof path !== 'string' || !/^\/v1\/(admin|operations)\//.test(path) ||
        (prefix !== '' && prefix !== EDUCATION_API)) throw new Error('Invalid workspace request');
    // The Admin and Operations clients have already validated the relative path.
    return fetch(prefix + path, init);
  };
}
