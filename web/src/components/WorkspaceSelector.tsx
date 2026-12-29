import { Layers } from 'lucide-react';
import { useLocale } from '@/i18n/LocaleContext';
import { cn } from '@/lib/utils';
import { formatWorkspaceOrigin, type WorkspaceInfo } from '@/live/workspace';

export interface WorkspaceSelectorProps {
  id?: string;
  workspace: WorkspaceInfo;
  workspaces: readonly WorkspaceInfo[];
  hasSession?: boolean;
  onSelect: (target: WorkspaceInfo) => void;
  className?: string;
}

export function WorkspaceSelector({
  id = 'workspace-selector',
  workspace,
  workspaces,
  hasSession = false,
  onSelect,
  className,
}: WorkspaceSelectorProps) {
  const { isEn } = useLocale();
  const options = workspaces.length > 0 ? workspaces : [workspace];
  const isCloud = workspace.origin !== undefined;
  const switchHint = hasSession
    ? isEn
      ? 'Switching workspace signs out the current session.'
      : 'Đổi workspace sẽ hủy phiên đăng nhập hiện tại.'
    : isCloud
      ? isEn
        ? 'Each workspace runs on its own origin.'
        : 'Mỗi workspace chạy trên origin riêng biệt.'
      : isEn
        ? 'Each workspace runs on its own local origin.'
        : 'Mỗi workspace chạy trên origin cục bộ riêng biệt.';
  const title = `${workspace.name} · ${formatWorkspaceOrigin(workspace)} — ${switchHint}`;

  return (
    <div className={cn('inline-flex items-center gap-1.5 min-w-0', className)}>
      <Layers className="h-4 w-4 text-orange-600 shrink-0 hidden sm:block" aria-hidden="true" />
      <label htmlFor={id} className="sr-only">
        Workspace
      </label>
      <select
        id={id}
        data-testid="workspace-selector"
        value={workspace.id}
        title={title}
        aria-label="Workspace"
        onChange={(event) => {
          const next = options.find((item) => item.id === event.target.value);
          if (!next || next.id === workspace.id) return;
          onSelect(next);
        }}
        className="h-8 max-w-[128px] sm:max-w-[200px] min-w-0 truncate rounded-lg border border-slate-200 bg-white px-2 text-xs font-semibold text-slate-800 shadow-2xs transition-colors hover:border-slate-300 cursor-pointer"
      >
        {options.map((item) => (
          <option key={item.id} value={item.id} title={formatWorkspaceOrigin(item)}>
            {item.name}
          </option>
        ))}
      </select>
    </div>
  );
}
