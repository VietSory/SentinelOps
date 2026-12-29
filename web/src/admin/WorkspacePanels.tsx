import * as React from 'react';
import { Lock, Pencil, Plus, RefreshCw } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { cn } from '@/lib/utils';
import {
  ECOMMERCE_CORE_SERVICES,
  EDUCATION_SUGGESTED_SERVICES,
  WORKSPACE_NAME_MAX_LENGTH,
  formatWorkspaceOrigin,
  validateWorkspaceName,
  workspaceKindLabel,
  type WorkspaceInfo,
} from '@/live/workspace';
import type { AdminApiError, Service } from './types';

const ECOMMERCE_CORE_ROLES: Record<(typeof ECOMMERCE_CORE_SERVICES)[number], { vi: string; en: string }> = {
  'checkout-service': { vi: 'Điều phối đặt hàng & thanh toán cốt lõi', en: 'Core checkout and order orchestration' },
  'payment-service': { vi: 'Xử lý giao dịch & rollback thanh toán', en: 'Core payment processing and rollback' },
  'inventory-service': { vi: 'Quản lý tồn kho & giữ chỗ sản phẩm', en: 'Core stock allocation and inventory' },
};

const EDUCATION_SERVICE_ROLES: Record<(typeof EDUCATION_SUGGESTED_SERVICES)[number], { vi: string; en: string }> = {
  'student-api': { vi: 'Cổng sinh viên, xem môn & đăng ký', en: 'Student portal, courses & enrollment' },
  'course-service': { vi: 'Danh mục môn học & đăng ký học phần', en: 'Course catalog & enrollment' },
  'grade-service': { vi: 'Chỉ đọc GET /v1/grades', en: 'Read-only GET /v1/grades' },
  'tuition-service': { vi: 'Chỉ ước tính học phí GET /v1/tuition/estimate theo số tín chỉ', en: 'Estimates tuition via GET /v1/tuition/estimate by credit count' },
};

const EDUCATION_SUGGESTED_ENDPOINTS: Record<(typeof EDUCATION_SUGGESTED_SERVICES)[number], { method: string; route: string }> = {
  'student-api': { method: 'POST', route: '/v1/student/enroll' },
  'course-service': { method: 'GET', route: '/v1/courses' },
  'grade-service': { method: 'GET', route: '/v1/grades' },
  'tuition-service': { method: 'GET', route: '/v1/tuition/estimate' },
};

export function WorkspaceSettingsCard({
  workspace,
  draft,
  saving,
  reloading,
  fieldError,
  apiError,
  isEn,
  hasReload,
  onDraftChange,
  onSave,
  onReload,
  renderError,
}: {
  workspace: WorkspaceInfo;
  draft: string;
  saving: boolean;
  reloading: boolean;
  fieldError: string | null;
  apiError: AdminApiError | null;
  isEn: boolean;
  hasReload: boolean;
  onDraftChange: (value: string) => void;
  onSave: (e: React.FormEvent) => void;
  onReload: () => void;
  renderError: (error: AdminApiError) => React.ReactNode;
}) {
  const label = isEn ? 'Workspace name' : 'Tên workspace';
  const validationError = fieldError ?? (draft.trim() ? validateWorkspaceName(draft, isEn) : undefined);
  const unchanged = draft.trim() === workspace.name;
  const invalid = Boolean(validateWorkspaceName(draft, isEn));

  return (
    <Card data-testid="workspace-settings-card">
      <CardContent className="p-4 space-y-2.5">
        {apiError && renderError(apiError)}
        <form onSubmit={onSave} className="flex flex-wrap items-center gap-3" noValidate>
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <Badge tone="orange">{workspaceKindLabel(workspace.kind, isEn)}</Badge>
            <span className="font-mono text-xs text-slate-500 break-all">{formatWorkspaceOrigin(workspace)}</span>
            <Badge tone="neutral" className="font-mono text-[11px] tabular-nums">
              r{workspace.revision}
            </Badge>
          </div>
          <div className="flex flex-1 min-w-[200px] items-center gap-2">
            <label htmlFor="workspace-name-input" className="sr-only">
              {label}
            </label>
            <input
              id="workspace-name-input"
              aria-label={label}
              type="text"
              required
              maxLength={WORKSPACE_NAME_MAX_LENGTH}
              value={draft}
              onChange={(e) => onDraftChange(e.target.value)}
              aria-invalid={Boolean(validationError)}
              aria-describedby={validationError ? 'workspace-name-error' : undefined}
              placeholder={label}
              className={cn(
                'h-9 flex-1 min-w-0 rounded-lg border bg-white px-3 text-sm text-slate-900',
                validationError ? 'border-red-400' : 'border-slate-300',
              )}
            />
            {hasReload && (
              <Button type="button" variant="secondary" size="sm" disabled={saving || reloading} onClick={onReload}>
                <RefreshCw className={cn('h-3.5 w-3.5', reloading && 'animate-spin')} aria-hidden="true" />
                {isEn ? 'Reload' : 'Tải lại'}
              </Button>
            )}
            <Button type="submit" size="sm" disabled={saving || reloading || unchanged || invalid}>
              {saving ? (isEn ? 'Saving…' : 'Đang lưu…') : isEn ? 'Save' : 'Lưu'}
            </Button>
          </div>
        </form>
        {validationError && (
          <p id="workspace-name-error" role="alert" className="text-xs text-red-700">
            {validationError}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

export function EcommerceCoreServicesCard({ isEn }: { isEn: boolean }) {
  return (
    <Card data-testid="ecommerce-core-services">
      <CardHeader className="border-b border-slate-100 py-4">
        <div className="min-w-0">
          <CardTitle>{isEn ? 'Fixed core services' : 'Ba dịch vụ lõi cố định'}</CardTitle>
          <CardDescription>
            {isEn
              ? 'Read-only platform services. Adding or editing endpoints is disabled in this workspace.'
              : 'Dịch vụ lõi mặc định ở chế độ chỉ đọc. Không thêm hoặc sửa endpoint tại workspace này.'}
          </CardDescription>
        </div>
        <Badge tone="neutral" className="shrink-0">
          <Lock className="h-3.5 w-3.5" aria-hidden="true" />
          {isEn ? 'Read-only' : 'Chỉ đọc'}
        </Badge>
      </CardHeader>
      <CardContent className="pt-3 pb-3">
        <ul className="divide-y divide-slate-100">
          {ECOMMERCE_CORE_SERVICES.map((name) => (
            <li key={name} className="py-2.5 flex flex-wrap items-center justify-between gap-2 text-sm">
              <div className="min-w-0">
                <code className="font-mono font-semibold text-slate-900">{name}</code>
                <span className="ml-2 text-xs text-slate-600">
                  {isEn ? ECOMMERCE_CORE_ROLES[name].en : ECOMMERCE_CORE_ROLES[name].vi}
                </span>
              </div>
              <Badge tone="neutral">
                <Lock className="h-3 w-3" aria-hidden="true" />
                {isEn ? 'Fixed · Read-only' : 'Cố định · Chỉ đọc'}
              </Badge>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

export function EducationSuggestedCard({
  services,
  endpointsEnabled,
  disabled,
  isEn,
  onAdd,
  onEdit,
}: {
  services: readonly Service[];
  endpointsEnabled: boolean;
  disabled: boolean;
  isEn: boolean;
  onAdd: (preset: { name: string; method: string; route: string }) => void;
  onEdit: (service: Service) => void;
}) {
  return (
    <Card data-testid="education-suggested-services">
      <CardContent className="p-4 space-y-2.5">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-sm font-semibold text-slate-900">
            {isEn ? 'Suggested services' : 'Dịch vụ gợi ý'}
          </h2>
          <p className="text-xs text-slate-500">
            {isEn
              ? 'Suggested list is distinct from configured endpoints below.'
              : 'Tách biệt với danh sách endpoint đã cấu hình bên dưới.'}
          </p>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-2.5">
          {EDUCATION_SUGGESTED_SERVICES.map((name) => {
            const preset = EDUCATION_SUGGESTED_ENDPOINTS[name];
            const matching = services.filter((s) => s.name === name);
            const exact = matching.find(
              (s) => s.method.toUpperCase() === preset.method && s.route === preset.route,
            );
            const editTarget = exact ?? (!endpointsEnabled ? matching[0] : undefined);
            const configured = Boolean(editTarget);
            return (
              <div
                key={name}
                className={cn(
                  'rounded-lg border px-3 py-2.5 flex flex-col justify-between gap-2',
                  configured ? 'border-emerald-200 bg-emerald-50/40' : 'border-dashed border-slate-300 bg-slate-50/60',
                )}
              >
                <div className="min-w-0">
                  <code className="font-mono text-xs font-bold text-slate-900 break-all">{name}</code>
                  <p className="font-mono text-[11px] text-slate-500 mt-0.5 break-all">
                    {preset.method} {preset.route}
                  </p>
                  <p className="text-[11px] text-slate-600 mt-0.5 leading-snug">
                    {isEn ? EDUCATION_SERVICE_ROLES[name].en : EDUCATION_SERVICE_ROLES[name].vi}
                  </p>
                </div>
                <div className="flex items-center justify-between gap-1.5">
                  <Badge tone={configured ? 'success' : 'neutral'} dot={configured} className="text-[11px]">
                    {configured
                      ? isEn ? 'Configured' : 'Đã cấu hình'
                      : isEn ? 'Suggested' : 'Gợi ý'}
                  </Badge>
                  {editTarget ? (
                    <Button size="sm" variant="secondary" className="h-7 px-2 text-xs" onClick={() => onEdit(editTarget)}>
                      <Pencil className="h-3 w-3" aria-hidden="true" />
                      {isEn ? 'Edit' : 'Sửa'}
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      variant={configured ? 'secondary' : 'subtle'}
                      className="h-7 px-2 text-xs"
                      disabled={disabled}
                      onClick={() => onAdd({ name, method: preset.method, route: preset.route })}
                    >
                      <Plus className="h-3 w-3" aria-hidden="true" />
                      {isEn ? 'Add' : 'Thêm'}
                    </Button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </CardContent>
    </Card>
  );
}
