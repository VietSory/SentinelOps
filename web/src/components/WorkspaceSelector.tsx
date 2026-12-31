import * as React from 'react';
import {
  Check,
  ChevronDown,
  ChevronRight,
  GraduationCap,
  Info,
  Layers,
  ShoppingBag,
} from 'lucide-react';
import { NativeDialog } from '@/components/ui/dialog';
import { useLocale } from '@/i18n/LocaleContext';
import { cn } from '@/lib/utils';
import {
  workspaceKindLabel,
  type WorkspaceInfo,
  type WorkspaceKind,
} from '@/live/workspace';

export interface WorkspaceSelectorProps {
  id?: string;
  workspace: WorkspaceInfo;
  workspaces: readonly WorkspaceInfo[];
  hasSession?: boolean;
  onSelect: (target: WorkspaceInfo) => void;
  className?: string;
  variant?: 'sidebar' | 'compact';
}

function WorkspaceIcon({
  kind,
  className,
}: {
  kind: WorkspaceKind;
  className?: string;
}) {
  if (kind === 'ecommerce') {
    return <ShoppingBag className={className} aria-hidden="true" />;
  }
  if (kind === 'education') {
    return <GraduationCap className={className} aria-hidden="true" />;
  }
  return <Layers className={className} aria-hidden="true" />;
}

export function WorkspaceSelector({
  id = 'workspace-selector',
  workspace,
  workspaces,
  hasSession = false,
  onSelect,
  className,
  variant = 'compact',
}: WorkspaceSelectorProps) {
  const { isEn } = useLocale();
  const [open, setOpen] = React.useState(false);
  const triggerRef = React.useRef<HTMLButtonElement>(null);
  const optionRefs = React.useRef<Array<HTMLButtonElement | null>>([]);
  const switchingRef = React.useRef(false);

  const options = workspaces.length > 0 ? workspaces : [workspace];
  const currentIndex = Math.max(
    0,
    options.findIndex((item) => item.id === workspace.id),
  );
  const manageLabel = isEn ? 'Manage workspace' : 'Quản lý workspace';
  const currentBadgeLabel = isEn ? 'Current' : 'Đang dùng';
  const switchHint = hasSession
    ? isEn
      ? 'Switching workspace signs out the current session.'
      : 'Đổi workspace sẽ kết thúc phiên đăng nhập hiện tại.'
    : isEn
      ? 'Each workspace keeps its own data and sign-in session.'
      : 'Mỗi workspace có dữ liệu và phiên đăng nhập riêng.';

  const closeDialog = React.useCallback(() => {
    setOpen(false);
    switchingRef.current = false;
  }, []);

  React.useEffect(() => {
    if (!open) return;
    switchingRef.current = false;
    const frame = window.requestAnimationFrame(() => {
      optionRefs.current[currentIndex]?.focus();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [open, currentIndex]);

  const handleChoose = (item: WorkspaceInfo) => {
    if (switchingRef.current) return;
    if (item.id === workspace.id) {
      closeDialog();
      return;
    }
    switchingRef.current = true;
    setOpen(false);
    onSelect(item);
  };

  const handleListKeyDown = (
    event: React.KeyboardEvent<HTMLButtonElement>,
    index: number,
  ) => {
    if (options.length <= 1) return;
    let nextIndex: number | null = null;
    if (event.key === 'ArrowDown') {
      nextIndex = (index + 1) % options.length;
    } else if (event.key === 'ArrowUp') {
      nextIndex = (index - 1 + options.length) % options.length;
    } else if (event.key === 'Home') {
      nextIndex = 0;
    } else if (event.key === 'End') {
      nextIndex = options.length - 1;
    }
    if (nextIndex !== null) {
      event.preventDefault();
      optionRefs.current[nextIndex]?.focus();
    }
  };

  const isSidebar = variant === 'sidebar';

  return (
    <div className={cn(isSidebar ? 'w-full' : 'inline-flex min-w-0', className)}>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        data-testid="workspace-selector"
        aria-label={manageLabel}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen(true)}
        className={cn(
          'group cursor-pointer rounded-xl border border-slate-200 bg-white text-left text-slate-900 shadow-2xs transition-colors duration-150 hover:border-slate-300 hover:bg-slate-50/80 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-orange-600 motion-reduce:transition-none',
          isSidebar
            ? 'flex w-full min-h-[52px] items-center gap-3 px-3 py-2.5'
            : 'inline-flex min-h-[38px] max-w-[min(180px,calc(100vw-224px))] sm:max-w-[240px] min-w-0 items-center gap-2 px-2.5 py-1.5',
        )}
      >
        <span
          className={cn(
            'flex shrink-0 items-center justify-center rounded-lg bg-orange-50 text-orange-600 ring-1 ring-inset ring-orange-200/70',
            isSidebar ? 'h-9 w-9' : 'hidden sm:flex h-6 w-6',
          )}
        >
          <WorkspaceIcon
            kind={workspace.kind}
            className={isSidebar ? 'h-4 w-4' : 'h-3.5 w-3.5'}
          />
        </span>

        {isSidebar ? (
          <span className="min-w-0 flex-1">
            <span className="block truncate text-[11px] font-medium leading-tight text-slate-500">
              {manageLabel}
            </span>
            <span className="mt-0.5 block truncate text-sm font-semibold leading-tight text-slate-900">
              {workspace.name}
            </span>
          </span>
        ) : (
          <span className="min-w-0 flex-1 leading-tight">
            <span className="block truncate text-xs font-semibold text-slate-900">
              {workspace.name}
            </span>
            <span className="hidden sm:block truncate text-[11px] font-medium text-slate-500">
              {manageLabel}
            </span>
          </span>
        )}

        <ChevronDown
          className={cn(
            'shrink-0 text-slate-400 transition-transform duration-150 group-hover:text-slate-600 motion-reduce:transition-none',
            isSidebar ? 'h-4 w-4' : 'h-3.5 w-3.5',
            open && 'rotate-180 text-orange-600',
          )}
          aria-hidden="true"
        />
      </button>

      <NativeDialog
        open={open}
        onClose={closeDialog}
        title={manageLabel}
        description={
          isEn
            ? 'Choose the workspace you want to open.'
            : 'Chọn workspace bạn muốn mở.'
        }
        className="p-5 sm:p-6"
      >
        <div
          className="space-y-2.5"
          role="group"
          aria-label={isEn ? 'Available workspaces' : 'Danh sách workspace'}
        >
          {options.map((item, index) => {
            const isCurrent = item.id === workspace.id;
            return (
              <button
                key={item.id}
                ref={(el) => {
                  optionRefs.current[index] = el;
                }}
                type="button"
                data-testid={`workspace-option-${item.id}`}
                aria-current={isCurrent ? 'true' : undefined}
                onClick={() => handleChoose(item)}
                onKeyDown={(event) => handleListKeyDown(event, index)}
                className={cn(
                  'flex w-full min-h-[64px] cursor-pointer items-center gap-3 rounded-xl border p-3.5 text-left transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-orange-600 motion-reduce:transition-none',
                  isCurrent
                    ? 'border-orange-300 bg-orange-50/70 text-slate-900 shadow-2xs'
                    : 'border-slate-200 bg-white text-slate-900 hover:border-slate-300 hover:bg-slate-50',
                )}
              >
                <span
                  className={cn(
                    'flex h-10 w-10 shrink-0 items-center justify-center rounded-lg ring-1 ring-inset',
                    isCurrent
                      ? 'bg-white text-orange-600 ring-orange-200'
                      : 'bg-slate-50 text-slate-600 ring-slate-200',
                  )}
                >
                  <WorkspaceIcon kind={item.kind} className="h-5 w-5" />
                </span>

                <span className="min-w-0 flex-1">
                  <span className="block [overflow-wrap:anywhere] text-sm font-semibold text-slate-900">
                    {item.name}
                  </span>
                  <span className="mt-0.5 block text-xs text-slate-600">
                    {workspaceKindLabel(item.kind, isEn)}
                  </span>
                </span>

                {isCurrent ? (
                  <span className="inline-flex shrink-0 items-center gap-1 rounded-full border border-orange-200 bg-white px-2.5 py-1 text-xs font-semibold text-orange-700">
                    <Check className="h-3.5 w-3.5" aria-hidden="true" />
                    <span className="sr-only sm:not-sr-only">{currentBadgeLabel}</span>
                  </span>
                ) : (
                  <ChevronRight
                    className="h-4 w-4 shrink-0 text-slate-400"
                    aria-hidden="true"
                  />
                )}
              </button>
            );
          })}
        </div>

        <p
          className={cn(
            'mt-4 flex items-start gap-2 rounded-lg border px-3 py-2 text-xs leading-relaxed',
            hasSession
              ? 'border-amber-200 bg-amber-50 text-amber-900'
              : 'border-slate-200 bg-slate-50 text-slate-600',
          )}
        >
          <Info
            className={cn(
              'mt-0.5 h-3.5 w-3.5 shrink-0',
              hasSession ? 'text-amber-700' : 'text-slate-500',
            )}
            aria-hidden="true"
          />
          <span>{switchHint}</span>
        </p>
      </NativeDialog>
    </div>
  );
}
