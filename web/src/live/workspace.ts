import { ADMIN_PATH, OPERATIONS_PATH, type AppRoute } from './adminSession';

export type WorkspaceKind = 'ecommerce' | 'education' | 'external';

export interface WorkspaceInfo {
  id: string;
  name: string;
  kind: WorkspaceKind;
  port: number;
  revision: number;
  origin?: string;
  parent_id?: string;
  archived?: boolean;
}

export interface WorkspaceConfig {
  workspace: WorkspaceInfo | null;
  workspaces: WorkspaceInfo[];
}

export interface WorkspaceSession extends WorkspaceConfig {
  config: Record<string, any>;
  prefix: string;
  spaceId: string | null;
}

export const WORKSPACE_NAME_MAX_LENGTH = 80;

const CLOUDFRONT_HOST_PATTERN =
  /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\.cloudfront\.net$/i;
const SPACE_ID_PATTERN = /^[a-z0-9][a-z0-9-]{0,62}--[a-z0-9][a-z0-9-]{0,62}$/;
const PARENT_ID_PATTERN = /^[a-z0-9][a-z0-9-]{0,62}$/;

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
  if (item.parent_id !== undefined) {
    if (typeof item.parent_id !== 'string' || !PARENT_ID_PATTERN.test(item.parent_id)) {
      return false;
    }
    if (!SPACE_ID_PATTERN.test(item.id) || !item.id.startsWith(`${item.parent_id}--`)) {
      return false;
    }
  }
  if (item.archived !== undefined && typeof item.archived !== 'boolean') {
    return false;
  }
  return true;
}

function isActiveChildOf(item: unknown, parent: WorkspaceInfo): WorkspaceInfo | null {
  if (!isValidWorkspace(item)) return null;
  const parentId = item.parent_id ?? parent.id;
  if (
    item.kind !== 'external' ||
    parentId !== parent.id ||
    !SPACE_ID_PATTERN.test(item.id) ||
    !item.id.startsWith(`${parent.id}--`) ||
    item.archived !== false ||
    item.port !== parent.port ||
    item.origin !== parent.origin
  ) {
    return null;
  }
  return item.parent_id === undefined ? { ...item, parent_id: parent.id } : item;
}

function parseActiveSpaces(rawConfig: unknown, parent: WorkspaceInfo): WorkspaceInfo[] {
  if (!rawConfig || typeof rawConfig !== 'object' || Array.isArray(rawConfig)) return [];
  const raw = rawConfig as { management_enabled?: unknown; spaces?: unknown };
  if (raw.management_enabled !== true || !Array.isArray(raw.spaces)) return [];
  const result: WorkspaceInfo[] = [];
  const seen = new Set<string>();
  for (const candidate of raw.spaces) {
    const child = isActiveChildOf(candidate, parent);
    if (!child || seen.has(child.id)) continue;
    seen.add(child.id);
    result.push(child);
  }
  return result;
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
      if (candidate.parent_id !== undefined) continue;
      if (candidate.id === current.id) pushUnique(current);
      else pushUnique(candidate);
    }
  }
  pushUnique(current);
  for (const child of parseActiveSpaces(authConfig, current)) {
    if (!seenIds.has(child.id)) {
      seenIds.add(child.id);
      list.push(child);
    }
  }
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
  return (
    a.id === b.id &&
    a.kind === b.kind &&
    a.port === b.port &&
    a.origin === b.origin &&
    a.parent_id === b.parent_id
  );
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
  const home = catalog.find(item => !item.parent_id && normalizedWorkspaceOrigin(item) === location.origin);
  if (!home || Boolean(home.origin) !== Boolean(target.origin)) return null;
  const shared =
    (home.kind === 'ecommerce' &&
      (target.kind === 'education' || target.kind === 'ecommerce' || Boolean(target.parent_id))) ||
    (home.kind === 'external' && (target.id === home.id || target.parent_id === home.id));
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

function childSessionConfig(parentConfig: Record<string, any>): Record<string, any> {
  return {
    ...parentConfig,
    external_only: true,
    external_incidents_enabled: true,
    endpoints_enabled: true,
    latency_signals_enabled: parentConfig.latency_signals_enabled === true,
    management_enabled: parentConfig.management_enabled === true,
  };
}

function isValidEducationPeer(
  education: Record<string, any>,
  primaryConfig: Record<string, any>,
  expected: WorkspaceInfo,
): WorkspaceInfo | null {
  const active = parseWorkspaceConfig(education, expected.origin).workspace;
  if (
    !active ||
    !sameWorkspace(active, expected) ||
    education.external_only !== true ||
    education.external_incidents_enabled !== true ||
    education.mode !== primaryConfig.mode ||
    (education.mode === 'oidc' &&
      (!education.client_id ||
        education.client_id === primaryConfig.client_id ||
        education.approval_scope ||
        education.domain !== primaryConfig.domain))
  ) {
    return null;
  }
  return active;
}

function mergeUniqueWorkspaces(base: WorkspaceInfo[], extra: WorkspaceInfo[]): WorkspaceInfo[] {
  const seen = new Set(base.map(item => item.id));
  const merged = [...base];
  for (const item of extra) {
    if (!seen.has(item.id)) {
      seen.add(item.id);
      merged.push(item);
    }
  }
  return merged;
}

function unavailableSelection(
  catalog: WorkspaceConfig,
  selectedId: string,
  parent: WorkspaceInfo,
  prefix: string,
): WorkspaceSession {
  const fallback: WorkspaceInfo = {
    id: selectedId,
    name: selectedId,
    kind: 'external',
    port: parent.port,
    revision: 1,
    ...(parent.origin !== undefined ? { origin: parent.origin } : {}),
    archived: true,
  };
  return {
    ...catalog,
    workspace: fallback,
    prefix,
    spaceId: null,
    config: { mode: 'unavailable' },
  };
}

export async function loadWorkspaceSession(): Promise<WorkspaceSession> {
  // Only speculate on a previously validated dual-workspace origin. This is
  // a scheduling hint, never an authority for client, issuer or API routing.
  const dualKey = 'sentinelops.dual-workspace.v1';
  const readPeer = () => readConfig(EDUCATION_API + '/ui/auth-config').catch(() => null);
  const primaryRequest = readConfig('/ui/auth-config');
  const peerRequest = sessionStorage.getItem(dualKey) === '1' ? readPeer() : null;
  const config = await primaryRequest;
  const catalog = parseWorkspaceConfig(config);
  const parent = catalog.workspace;
  const primary: WorkspaceSession = { config, ...catalog, prefix: '', spaceId: null };
  if (!parent || (parent.kind !== 'ecommerce' && parent.kind !== 'external')) return primary;

  if (parent.kind === 'ecommerce') {
    if (location.hash === '#workspace=education') {
      history.replaceState(null, '', location.pathname + location.search);
      sessionStorage.setItem(CHOICE_KEY, 'education');
    }
    // Incident links sent by the commerce notifier always belong to Ecommerce.
    if (location.hash.startsWith('#incident=')) sessionStorage.removeItem(CHOICE_KEY);
  }

  const id = sessionStorage.getItem(CHOICE_KEY);
  const eduEntry = parent.kind === 'ecommerce'
    ? catalog.workspaces.find(item => item.kind === 'education')
    : undefined;
  const selectedIsEdu = Boolean(eduEntry && id === eduEntry.id);
  const selectedIsEduChild = Boolean(eduEntry && id && id.startsWith(`${eduEntry.id}--`));
  const shouldFetchEdu = Boolean(eduEntry && (selectedIsEdu || selectedIsEduChild || config.management_enabled === true));

  let eduConfig: Record<string, any> | null = null;
  let eduActive: WorkspaceInfo | null = null;
  let eduSpaces: WorkspaceInfo[] = [];
  if (shouldFetchEdu && eduEntry) {
    try {
      const candidate = await (peerRequest ?? readPeer());
      if (!candidate) throw new Error('Education configuration unavailable');
      const validated = isValidEducationPeer(candidate, config, eduEntry);
      if (validated) {
        try { sessionStorage.setItem(dualKey, '1'); } catch { /* Optional hint only. */ }
        eduConfig = candidate;
        eduActive = validated;
        eduSpaces = parseActiveSpaces(candidate, validated);
      }
    } catch {
      // Allow primary workspace to keep working during an Education peer outage.
    }
  }

  const baseWorkspaces = eduActive
    ? catalog.workspaces.map(item => (item.id === eduActive!.id ? eduActive! : item))
    : catalog.workspaces;
  const combinedWorkspaces = mergeUniqueWorkspaces(baseWorkspaces, eduSpaces);
  const combinedCatalog: WorkspaceConfig = { workspace: parent, workspaces: combinedWorkspaces };

  if (!id || id === parent.id) {
    return { config, ...combinedCatalog, prefix: '', spaceId: null };
  }

  if (eduEntry && id === eduEntry.id) {
    if (eduConfig && eduActive) {
      return {
        config: eduConfig,
        workspace: eduActive,
        workspaces: combinedWorkspaces,
        prefix: EDUCATION_API,
        spaceId: null,
      };
    }
    // Keep the selector usable during an outage. Never sign in to the wrong client.
    return { ...combinedCatalog, workspace: eduEntry, prefix: EDUCATION_API, spaceId: null, config: { mode: 'unavailable' } };
  }

  const selected = combinedWorkspaces.find(item => item.id === id && item.kind === 'external' && item.parent_id);
  if (!selected) {
    // Archived, missing, or invalid stored selection fails closed; user can recover via selector.
    return unavailableSelection(combinedCatalog, id, parent, selectedIsEduChild ? EDUCATION_API : '');
  }

  if (selected.parent_id === parent.id) {
    return {
      config: childSessionConfig(config),
      workspace: selected,
      workspaces: combinedWorkspaces,
      prefix: '',
      spaceId: selected.id,
    };
  }

  if (eduEntry && selected.parent_id === eduEntry.id) {
    if (eduConfig && eduActive) {
      return {
        config: childSessionConfig(eduConfig),
        workspace: selected,
        workspaces: combinedWorkspaces,
        prefix: EDUCATION_API,
        spaceId: selected.id,
      };
    }
    return { ...combinedCatalog, workspace: selected, prefix: EDUCATION_API, spaceId: null, config: { mode: 'unavailable' } };
  }

  return unavailableSelection(combinedCatalog, id, parent, '');
}

export function workspaceApiPath(path: string, prefix: string, spaceId?: string | null): string {
  const match = /^\/v1\/(admin|operations)\/(.+)$/.exec(path);
  if (!match || (prefix !== '' && prefix !== EDUCATION_API)) {
    throw new Error('Invalid workspace request');
  }
  if (!spaceId) return prefix + path;
  if (!SPACE_ID_PATTERN.test(spaceId)) {
    throw new Error('Invalid workspace space ID');
  }
  return `${prefix}/v1/${match[1]}/space/${spaceId}/${match[2]}`;
}

export function workspaceFetcher(prefix: string, spaceId?: string | null): typeof fetch {
  return (path, init) => {
    if (typeof path !== 'string') throw new Error('Invalid workspace request');
    // The Admin and Operations clients have already validated the relative path.
    return fetch(workspaceApiPath(path, prefix, spaceId), init);
  };
}
