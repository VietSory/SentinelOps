import { ADMIN_PATH, OPERATIONS_PATH, type AppRoute } from './adminSession';

export type WorkspaceKind = 'ecommerce' | 'education' | 'external';

export interface WorkspaceInfo {
  id: string;
  name: string;
  kind: WorkspaceKind;
  port: number;
  revision: number;
}

export interface WorkspaceConfig {
  workspace: WorkspaceInfo | null;
  workspaces: WorkspaceInfo[];
}

export const WORKSPACE_NAME_MAX_LENGTH = 80;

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

export function isValidWorkspace(raw: unknown): raw is WorkspaceInfo {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return false;
  const item = raw as Record<string, unknown>;
  return (
    typeof item.id === 'string' &&
    item.id.trim().length > 0 &&
    item.id.length <= 128 &&
    typeof item.name === 'string' &&
    item.name.trim().length > 0 &&
    item.name.length <= WORKSPACE_NAME_MAX_LENGTH + 48 &&
    isValidWorkspaceKind(item.kind) &&
    isValidLocalPort(item.port) &&
    typeof item.revision === 'number' &&
    Number.isSafeInteger(item.revision) &&
    item.revision >= 1
  );
}

/**
 * Extract validated workspace metadata from /ui/auth-config.
 * Returns { workspace: null, workspaces: [] } when absent or malformed
 * so single-workspace legacy deployments keep their existing behavior.
 */
export function parseWorkspaceConfig(authConfig: unknown): WorkspaceConfig {
  if (!authConfig || typeof authConfig !== 'object' || Array.isArray(authConfig)) {
    return { workspace: null, workspaces: [] };
  }
  const raw = authConfig as { workspace?: unknown; workspaces?: unknown };
  if (!isValidWorkspace(raw.workspace)) {
    return { workspace: null, workspaces: [] };
  }
  const current = raw.workspace;
  const list: WorkspaceInfo[] = [];
  const seenIds = new Set<string>();
  const seenPorts = new Set<number>();

  const pushUnique = (item: WorkspaceInfo) => {
    if (seenIds.has(item.id) || seenPorts.has(item.port)) return;
    seenIds.add(item.id);
    seenPorts.add(item.port);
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
 * Build a strict local workspace origin URL for full-page navigation.
 * Only permits ports present in allowedWorkspaces and drops all query params
 * (except lang), hashes, credentials, and tokens.
 */
export function buildWorkspaceUrl(
  target: WorkspaceInfo,
  allowedWorkspaces: readonly WorkspaceInfo[],
  route: AppRoute,
  locale?: string | null,
): string | null {
  const match = allowedWorkspaces.find(
    (item) =>
      item.id === target.id &&
      item.port === target.port &&
      item.kind === target.kind &&
      isValidLocalPort(item.port),
  );
  if (!match) return null;

  const path = route === 'admin' ? ADMIN_PATH : OPERATIONS_PATH;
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
