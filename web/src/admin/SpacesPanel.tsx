import * as React from 'react';
import {
  AlertTriangle,
  Archive,
  CheckCircle2,
  GitBranch,
  Layers,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { NativeDialog } from '@/components/ui/dialog';
import { cn } from '@/lib/utils';
import {
  WORKSPACE_NAME_MAX_LENGTH,
  validateWorkspaceName,
  type WorkspaceInfo,
} from '@/live/workspace';
import { AdminApiError, isNonEmptyString, type AdminRequestFn } from './types';

export type SpaceWorkspace = WorkspaceInfo & { parent_id?: string };

export interface SpaceItem {
  id: string;
  parent_id: string;
  name: string;
  archived: boolean;
  revision: number;
}

export interface SpacesPanelProps {
  workspace: SpaceWorkspace;
  request: AdminRequestFn;
  isEn: boolean;
  onChanged?: () => void;
}

export const SPACE_SLUG_MAX_LENGTH = 32;
export const SPACE_SLUG_PATTERN = /^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/;

const SPACES_PATH = '/v1/admin/spaces';

function isValidSpaceItem(raw: unknown): raw is SpaceItem {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return false;
  const item = raw as Record<string, unknown>;
  return (
    isNonEmptyString(item.id) &&
    isNonEmptyString(item.parent_id) &&
    isNonEmptyString(item.name) &&
    typeof item.archived === 'boolean' &&
    typeof item.revision === 'number' &&
    Number.isSafeInteger(item.revision) &&
    item.revision >= 1
  );
}

export function validateSpaceSlug(rawSlug: string, isEn: boolean): string | undefined {
  const slug = rawSlug.trim();
  if (!slug) {
    return isEn ? 'Space slug is required.' : 'Cần nhập slug không gian.';
  }
  if (slug.length > SPACE_SLUG_MAX_LENGTH || !SPACE_SLUG_PATTERN.test(slug)) {
    return isEn
      ? `Start with a-z; use lowercase a-z, 0-9, single "-", max ${SPACE_SLUG_MAX_LENGTH} chars.`
      : `Bắt đầu bằng a-z; chỉ dùng chữ thường a-z, 0-9, dấu "-" đơn, tối đa ${SPACE_SLUG_MAX_LENGTH} ký tự.`;
  }
  return undefined;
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

function formatError(error: AdminApiError, isEn: boolean): string {
  if (error.kind === 'forbidden') {
    return isEn
      ? 'Access denied (403). Your session cannot manage logical workspaces.'
      : 'Không có quyền quản trị (403). Phiên hiện tại không thể quản lý workspace logic.';
  }
  if (error.kind === 'conflict') {
    return isEn
      ? `Conflict (${error.status}). Slug already exists or revision changed; reload and retry.`
      : `Xung đột (${error.status}). Slug đã tồn tại hoặc phiên bản đã đổi; hãy tải lại rồi thử lại.`;
  }
  if (error.kind === 'unavailable') {
    return isEn
      ? 'Spaces API unavailable (503). Please retry shortly.'
      : 'Dịch vụ quản lý workspace logic tạm ngưng (503). Vui lòng thử lại sau.';
  }
  return error.detail || error.message;
}

async function requestSpacesJson<T>(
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

function isAbortError(error: unknown): boolean {
  return (
    (typeof DOMException !== 'undefined' &&
      error instanceof DOMException &&
      error.name === 'AbortError') ||
    (error instanceof Error && error.name === 'AbortError')
  );
}

function sortSpaces(items: SpaceItem[]): SpaceItem[] {
  return [...items].sort((a, b) => Number(a.archived) - Number(b.archived) || a.id.localeCompare(b.id));
}

export function SpacesPanel({ workspace, request, isEn, onChanged }: SpacesPanelProps) {
  const isChild = Boolean(workspace.parent_id);

  const [spaces, setSpaces] = React.useState<SpaceItem[]>([]);
  const [loading, setLoading] = React.useState(!isChild);
  const [error, setError] = React.useState<AdminApiError | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);

  const [slugDraft, setSlugDraft] = React.useState('');
  const [nameDraft, setNameDraft] = React.useState('');
  const [slugError, setSlugError] = React.useState<string | undefined>();
  const [nameError, setNameError] = React.useState<string | undefined>();
  const [creating, setCreating] = React.useState(false);

  const [editingId, setEditingId] = React.useState<string | null>(null);
  const [editNameDraft, setEditNameDraft] = React.useState('');
  const [editNameError, setEditNameError] = React.useState<string | undefined>();
  const [busyId, setBusyId] = React.useState<string | null>(null);

  const [archiveTarget, setArchiveTarget] = React.useState<SpaceItem | null>(null);

  const loadSpaces = React.useCallback(
    async (signal?: AbortSignal) => {
      if (isChild) return;
      setLoading(true);
      setError(null);
      try {
        const items = await requestSpacesJson(
          request,
          SPACES_PATH,
          { method: 'GET', signal },
          (body) => {
            const raw = (body as { items?: unknown } | null)?.items;
            if (!Array.isArray(raw) || !raw.every(isValidSpaceItem)) {
              throw new AdminApiError('validation', 'Invalid spaces payload');
            }
            return sortSpaces(raw);
          },
        );
        if (signal?.aborted) return;
        setSpaces(items);
      } catch (err) {
        if (signal?.aborted || isAbortError(err)) return;
        setError(
          err instanceof AdminApiError
            ? err
            : new AdminApiError('network', err instanceof Error ? err.message : 'Network error'),
        );
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [isChild, request],
  );

  React.useEffect(() => {
    if (isChild) return;
    const controller = new AbortController();
    void loadSpaces(controller.signal);
    return () => controller.abort();
  }, [isChild, workspace.id, loadSpaces]);

  React.useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 5000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  if (isChild) {
    return (
      <Card data-testid="spaces-child-info">
        <CardContent className="p-4 flex flex-wrap items-start gap-3">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-100 text-slate-600">
            <GitBranch className="h-4 w-4" aria-hidden="true" />
          </span>
          <div className="min-w-0 flex-1 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-sm font-semibold text-slate-900">
                {isEn ? 'Logical workspace' : 'Workspace logic'}
              </h2>
              <Badge tone="neutral" className="font-mono text-[11px]">
                {isEn ? `parent: ${workspace.parent_id}` : `gốc: ${workspace.parent_id}`}
              </Badge>
            </div>
            <p className="text-xs text-slate-600 leading-relaxed">
              {isEn
                ? 'Inherits identity, roles, and telemetry from the parent workspace while keeping its own SLO thresholds and history.'
                : 'Kế thừa định danh, phân quyền và telemetry từ workspace gốc; có ngưỡng SLO và lịch sử riêng.'}
            </p>
            <p className="text-xs text-slate-500">
              {isEn
                ? `To create, rename, archive, or reactivate logical workspaces, switch to parent workspace "${workspace.parent_id}".`
                : `Để tạo, đổi tên, lưu trữ hoặc kích hoạt lại workspace logic, hãy chuyển sang workspace gốc "${workspace.parent_id}".`}
            </p>
          </div>
        </CardContent>
      </Card>
    );
  }

  const upsertSpace = (item: SpaceItem) => {
    setSpaces((prev) =>
      sortSpaces(
        prev.some((s) => s.id === item.id)
          ? prev.map((s) => (s.id === item.id ? item : s))
          : [...prev, item],
      ),
    );
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    const sErr = validateSpaceSlug(slugDraft, isEn);
    const nErr = validateWorkspaceName(nameDraft, isEn);
    setSlugError(sErr);
    setNameError(nErr);
    if (sErr || nErr) return;

    const slug = slugDraft.trim();
    const name = nameDraft.trim();
    setCreating(true);
    setError(null);
    try {
      const created = await requestSpacesJson(
        request,
        SPACES_PATH,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ slug, name }),
        },
        (body) => {
          if (!isValidSpaceItem(body)) {
            throw new AdminApiError('validation', 'Invalid space response');
          }
          return body;
        },
      );
      upsertSpace(created);
      setSlugDraft('');
      setNameDraft('');
      setNotice(
        isEn
          ? `Created logical workspace "${created.name}" (${created.id}).`
          : `Đã tạo workspace logic "${created.name}" (${created.id}).`,
      );
      onChanged?.();
    } catch (err) {
      setError(
        err instanceof AdminApiError
          ? err
          : new AdminApiError('network', err instanceof Error ? err.message : 'Network error'),
      );
    } finally {
      setCreating(false);
    }
  };

  const updateSpace = async (
    target: SpaceItem,
    patch: { name: string; archived: boolean },
    successMessage: string,
  ): Promise<boolean> => {
    setBusyId(target.id);
    setError(null);
    try {
      const updated = await requestSpacesJson(
        request,
        `${SPACES_PATH}/${encodeURIComponent(target.id)}`,
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            revision: target.revision,
            name: patch.name.trim(),
            archived: patch.archived,
          }),
        },
        (body) => {
          if (!isValidSpaceItem(body)) {
            throw new AdminApiError('validation', 'Invalid space response');
          }
          return body;
        },
      );
      upsertSpace(updated);
      setNotice(successMessage);
      onChanged?.();
      return true;
    } catch (err) {
      setError(
        err instanceof AdminApiError
          ? err
          : new AdminApiError('network', err instanceof Error ? err.message : 'Network error'),
      );
      return false;
    } finally {
      setBusyId(null);
    }
  };

  const handleRenameSubmit = async (e: React.FormEvent, item: SpaceItem) => {
    e.preventDefault();
    const errMsg = validateWorkspaceName(editNameDraft, isEn);
    setEditNameError(errMsg);
    if (errMsg) return;
    const trimmed = editNameDraft.trim();
    if (trimmed === item.name) {
      setEditingId(null);
      return;
    }
    const ok = await updateSpace(
      item,
      { name: trimmed, archived: item.archived },
      isEn
        ? `Renamed "${item.name}" to "${trimmed}".`
        : `Đã đổi tên "${item.name}" thành "${trimmed}".`,
    );
    if (ok) {
      setEditingId(null);
      setEditNameError(undefined);
    }
  };

  const handleConfirmArchive = async () => {
    if (!archiveTarget) return;
    const target = archiveTarget;
    const ok = await updateSpace(
      target,
      { name: target.name, archived: true },
      isEn
        ? `Archived "${target.name}". Existing records are preserved.`
        : `Đã lưu trữ "${target.name}". Dữ liệu lịch sử được giữ nguyên.`,
    );
    if (ok) setArchiveTarget(null);
  };

  const activeCount = spaces.filter((s) => !s.archived).length;
  const archivedCount = spaces.length - activeCount;

  return (
    <>
      <Card data-testid="spaces-panel">
        <CardHeader className="border-b border-slate-100 py-3.5">
          <div className="min-w-0 space-y-0.5">
            <div className="flex flex-wrap items-center gap-2">
              <Layers className="h-4 w-4 text-orange-600 shrink-0" aria-hidden="true" />
              <CardTitle className="text-sm font-semibold">
                {isEn ? 'Logical workspaces' : 'Workspace logic'}
              </CardTitle>
              <Badge tone="neutral" className="text-[11px] tabular-nums">
                {isEn
                  ? `${activeCount} active · ${archivedCount} archived`
                  : `${activeCount} hoạt động · ${archivedCount} lưu trữ`}
              </Badge>
            </div>
            <CardDescription className="text-xs">
              {isEn
                ? 'Inherits identity, roles, and telemetry from this parent workspace, with separate SLO thresholds and history. Archiving preserves all records.'
                : 'Kế thừa định danh, phân quyền và telemetry từ workspace gốc; tách riêng ngưỡng SLO và lịch sử. Lưu trữ giữ nguyên toàn bộ bản ghi.'}
            </CardDescription>
          </div>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={loading || creating || busyId !== null}
            onClick={() => void loadSpaces()}
          >
            <RefreshCw className={cn('h-3.5 w-3.5', loading && 'animate-spin')} aria-hidden="true" />
            {isEn ? 'Reload' : 'Tải lại'}
          </Button>
        </CardHeader>

        <CardContent className="p-4 space-y-3">
          {error && (
            <div
              role="alert"
              data-testid="spaces-error"
              className={cn(
                'rounded-lg border px-3 py-2 text-xs flex flex-wrap items-center justify-between gap-2',
                error.kind === 'conflict'
                  ? 'border-amber-200 bg-amber-50 text-amber-950'
                  : 'border-red-200 bg-red-50 text-red-900',
              )}
            >
              <span className="flex items-center gap-2 min-w-0 break-words [overflow-wrap:anywhere]">
                <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                {formatError(error, isEn)}
              </span>
              {(error.kind === 'conflict' || error.kind === 'unavailable') && (
                <Button type="button" variant="secondary" size="sm" onClick={() => void loadSpaces()}>
                  {isEn ? 'Reload' : 'Tải lại'}
                </Button>
              )}
            </div>
          )}

          {notice && (
            <div
              role="status"
              aria-live="polite"
              className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-900 flex items-center gap-2"
            >
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" aria-hidden="true" />
              <span className="break-words [overflow-wrap:anywhere]">{notice}</span>
            </div>
          )}

          <form onSubmit={handleCreate} className="grid grid-cols-1 sm:grid-cols-[minmax(0,180px)_1fr_auto] gap-2 items-start" noValidate>
            <div className="min-w-0">
              <label htmlFor="space-slug-input" className="sr-only">
                {isEn ? 'Space slug' : 'Slug workspace logic'}
              </label>
              <input
                id="space-slug-input"
                type="text"
                maxLength={SPACE_SLUG_MAX_LENGTH}
                value={slugDraft}
                onChange={(e) => {
                  setSlugDraft(e.target.value);
                  if (slugError) setSlugError(undefined);
                }}
                aria-invalid={Boolean(slugError)}
                aria-describedby={slugError ? 'space-slug-error' : undefined}
                placeholder={isEn ? 'slug (e.g. billing-qa)' : 'slug (vd: billing-qa)'}
                className={cn(
                  'h-9 w-full rounded-lg border bg-white px-3 text-sm font-mono text-slate-900 placeholder:font-sans placeholder:text-slate-400',
                  slugError ? 'border-red-400' : 'border-slate-300',
                )}
              />
              {slugError && (
                <p id="space-slug-error" role="alert" className="mt-1 text-[11px] text-red-700">
                  {slugError}
                </p>
              )}
            </div>

            <div className="min-w-0">
              <label htmlFor="space-name-input" className="sr-only">
                {isEn ? 'Space name' : 'Tên workspace logic'}
              </label>
              <input
                id="space-name-input"
                type="text"
                maxLength={WORKSPACE_NAME_MAX_LENGTH}
                value={nameDraft}
                onChange={(e) => {
                  setNameDraft(e.target.value);
                  if (nameError) setNameError(undefined);
                }}
                aria-invalid={Boolean(nameError)}
                aria-describedby={nameError ? 'space-name-error' : undefined}
                placeholder={isEn ? 'Display name' : 'Tên hiển thị'}
                className={cn(
                  'h-9 w-full rounded-lg border bg-white px-3 text-sm text-slate-900 placeholder:text-slate-400',
                  nameError ? 'border-red-400' : 'border-slate-300',
                )}
              />
              {nameError && (
                <p id="space-name-error" role="alert" className="mt-1 text-[11px] text-red-700">
                  {nameError}
                </p>
              )}
            </div>

            <Button type="submit" size="sm" className="h-9" disabled={creating || error?.kind === 'forbidden'}>
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              {creating ? (isEn ? 'Creating…' : 'Đang tạo…') : isEn ? 'Create' : 'Tạo'}
            </Button>
          </form>

          {loading && spaces.length === 0 ? (
            <p className="py-4 text-center text-xs text-slate-500" role="status">
              {isEn ? 'Loading logical workspaces…' : 'Đang tải danh sách workspace logic…'}
            </p>
          ) : error?.kind === 'forbidden' ? null : spaces.length === 0 ? (
            <p className="py-4 text-center text-xs text-slate-500" role="status">
              {isEn
                ? 'No logical workspaces yet. Create one above to separate SLO thresholds and history.'
                : 'Chưa có workspace logic nào. Tạo mới ở trên để tách riêng ngưỡng SLO và lịch sử.'}
            </p>
          ) : (
            <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200/80 bg-white">
              {spaces.map((item) => {
                const isEditing = editingId === item.id;
                const isBusy = busyId === item.id;
                return (
                  <li
                    key={item.id}
                    className={cn(
                      'px-3 py-2.5 flex flex-wrap items-center justify-between gap-2 text-sm',
                      item.archived && 'bg-slate-50/80',
                    )}
                  >
                    {isEditing ? (
                      <form
                        onSubmit={(e) => void handleRenameSubmit(e, item)}
                        className="flex flex-wrap items-start gap-2 w-full"
                        noValidate
                      >
                        <div className="flex-1 min-w-[180px]">
                          <label htmlFor={`space-rename-${item.id}`} className="sr-only">
                            {isEn ? `Rename ${item.name}` : `Đổi tên ${item.name}`}
                          </label>
                          <input
                            id={`space-rename-${item.id}`}
                            type="text"
                            maxLength={WORKSPACE_NAME_MAX_LENGTH}
                            value={editNameDraft}
                            onChange={(e) => {
                              setEditNameDraft(e.target.value);
                              if (editNameError) setEditNameError(undefined);
                            }}
                            aria-invalid={Boolean(editNameError)}
                            aria-describedby={editNameError ? `space-rename-err-${item.id}` : undefined}
                            className={cn(
                              'h-8 w-full rounded-md border bg-white px-2.5 text-xs text-slate-900',
                              editNameError ? 'border-red-400' : 'border-slate-300',
                            )}
                          />
                          {editNameError && (
                            <p id={`space-rename-err-${item.id}`} role="alert" className="mt-1 text-[11px] text-red-700">
                              {editNameError}
                            </p>
                          )}
                        </div>
                        <div className="flex items-center gap-1.5">
                          <Button type="submit" size="sm" className="h-8 text-xs" disabled={isBusy}>
                            {isBusy ? (isEn ? 'Saving…' : 'Đang lưu…') : isEn ? 'Save' : 'Lưu'}
                          </Button>
                          <Button
                            type="button"
                            variant="secondary"
                            size="sm"
                            className="h-8 text-xs"
                            disabled={isBusy}
                            onClick={() => {
                              setEditingId(null);
                              setEditNameError(undefined);
                            }}
                          >
                            {isEn ? 'Cancel' : 'Hủy'}
                          </Button>
                        </div>
                      </form>
                    ) : (
                      <>
                        <div className="flex flex-wrap items-center gap-2 min-w-0">
                          <span className={cn('font-semibold break-words [overflow-wrap:anywhere]', item.archived ? 'text-slate-600' : 'text-slate-900')}>
                            {item.name}
                          </span>
                          <code className="font-mono text-[11px] text-slate-500 break-all">{item.id}</code>
                          <Badge tone="neutral" className="font-mono text-[11px] tabular-nums">
                            r{item.revision}
                          </Badge>
                          <Badge tone={item.archived ? 'neutral' : 'success'} dot={!item.archived} className="text-[11px]">
                            {item.archived
                              ? isEn ? 'Archived' : 'Đã lưu trữ'
                              : isEn ? 'Active' : 'Đang hoạt động'}
                          </Badge>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                          <Button
                            type="button"
                            variant="secondary"
                            size="sm"
                            className="h-7 px-2 text-xs"
                            disabled={isBusy}
                            onClick={() => {
                              setEditingId(item.id);
                              setEditNameDraft(item.name);
                              setEditNameError(undefined);
                            }}
                          >
                            <Pencil className="h-3 w-3" aria-hidden="true" />
                            {isEn ? 'Rename' : 'Đổi tên'}
                          </Button>
                          {item.archived ? (
                            <Button
                              type="button"
                              variant="secondary"
                              size="sm"
                              className="h-7 px-2 text-xs"
                              disabled={isBusy}
                              onClick={() =>
                                void updateSpace(
                                  item,
                                  { name: item.name, archived: false },
                                  isEn
                                    ? `Reactivated "${item.name}".`
                                    : `Đã kích hoạt lại "${item.name}".`,
                                )
                              }
                            >
                              <RotateCcw className="h-3 w-3" aria-hidden="true" />
                              {isBusy
                                ? isEn ? 'Saving…' : 'Đang lưu…'
                                : isEn ? 'Reactivate' : 'Kích hoạt lại'}
                            </Button>
                          ) : (
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              className="h-7 px-2 text-xs text-red-700 hover:bg-red-50 hover:text-red-800"
                              disabled={isBusy}
                              onClick={() => setArchiveTarget(item)}
                            >
                              <Archive className="h-3 w-3" aria-hidden="true" />
                              {isEn ? 'Archive' : 'Lưu trữ'}
                            </Button>
                          )}
                        </div>
                      </>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </CardContent>
      </Card>

      <NativeDialog
        open={archiveTarget !== null}
        onClose={() => {
          if (busyId === null) setArchiveTarget(null);
        }}
        title={
          isEn
            ? `Archive workspace: ${archiveTarget?.name ?? ''}`
            : `Lưu trữ workspace: ${archiveTarget?.name ?? ''}`
        }
        description={
          archiveTarget
            ? isEn
              ? `Archive "${archiveTarget.name}" (${archiveTarget.id}, r${archiveTarget.revision}).`
              : `Lưu trữ "${archiveTarget.name}" (${archiveTarget.id}, r${archiveTarget.revision}).`
            : undefined
        }
      >
        {archiveTarget && (
          <div className="space-y-4">
            <div className="rounded-xl border border-amber-200 bg-amber-50 p-3.5 text-xs sm:text-sm text-amber-950 flex items-start gap-2.5">
              <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
              <span>
                {isEn
                  ? 'All SLO records and history are preserved. You can reactivate this logical workspace at any time.'
                  : 'Toàn bộ cấu hình SLO và lịch sử được giữ nguyên. Bạn có thể kích hoạt lại workspace logic này bất kỳ lúc nào.'}
              </span>
            </div>
            <div className="flex flex-wrap justify-end gap-2 pt-2 border-t border-slate-100">
              <Button
                type="button"
                variant="secondary"
                disabled={busyId !== null}
                onClick={() => setArchiveTarget(null)}
              >
                {isEn ? 'Cancel' : 'Hủy'}
              </Button>
              <Button
                type="button"
                className="bg-red-600 text-white hover:bg-red-700"
                disabled={busyId !== null}
                onClick={() => void handleConfirmArchive()}
              >
                <Archive className="h-4 w-4" aria-hidden="true" />
                {busyId !== null
                  ? isEn ? 'Archiving…' : 'Đang lưu trữ…'
                  : isEn ? 'Confirm archive' : 'Xác nhận lưu trữ'}
              </Button>
            </div>
          </div>
        )}
      </NativeDialog>
    </>
  );
}
