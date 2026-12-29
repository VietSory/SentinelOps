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

/**
 * Build a strict workspace origin URL for full-page navigation.
 * Only permits origins present in allowedWorkspaces, prevents HTTPS-to-HTTP downgrade,
 * and drops all query params (except lang), hashes, credentials, and tokens.
 */
export function buildWorkspaceUrl(
  target: WorkspaceInfo,
  allowedWorkspaces: readonly WorkspaceInfo[],
  route: AppRoute,
  locale?: string | null,
  currentOrigin: string | undefined = globalThis.location?.origin,
): string | null {
  const match = allowedWorkspaces.find(
    (item) =>
      item.id === target.id &&
      item.port === target.port &&
      item.kind === target.kind &&
      item.origin === target.origin &&
      isValidLocalPort(item.port),
  );
  if (!match) return null;

  const path = route === 'admin' ? ADMIN_PATH : OPERATIONS_PATH;
  if (match.origin !== undefined) {
    if (!isValidCloudOrigin(match.origin, match.port)) return null;
    const url = new URL(path, match.origin);
    if (locale === 'vi' || locale === 'en') {
      url.searchParams.set('lang', locale);
    }
    if (
      url.protocol !== 'https:' ||
      url.origin !== match.origin ||
      url.pathname !== path ||
      url.hash !== '' ||
      url.username !== '' ||
      url.password !== ''
    ) {
      return null;
    }
    return url.toString();
  }

  if (currentOrigin !== undefined && currentOrigin.startsWith('https:')) {
    return null;
  }
  const url = new URL(`http://127.0.0.1:${match.port}${path}`);
  if (locale === 'vi' || locale === 'en') {
    url.searchParams.set('lang', locale);
  }
  if (
    url.protocol !== 'http:' ||
    url.hostname !== '127.0.0.1' ||
    url.port !== String(match.port) ||
    url.pathname !== path ||
    url.hash !== '' ||
    url.username !== '' ||
    url.password !== ''
  ) {
    return null;
  }
  return url.toString();
}
