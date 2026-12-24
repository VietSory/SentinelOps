import { useLocale } from '@/i18n/LocaleContext';
import { cn } from '@/lib/utils';
import type { AiExplanationState, Incident } from '@/types/sentinelops';
import { scoreValue } from '@/live/demoLogic';

export interface ConfidenceBadgeProps {
  /** RCA ranking score scaled to 0-100, or null when unavailable. Not a probability. */
  value: number | null;
  /** Score provenance: explanation, fallback, abstention, RCA ranking or the fixed OOM rule. */
  source: AiExplanationState | 'ranking' | 'rule' | 'unavailable';
  size?: 'sm' | 'lg';
  className?: string;
}

export function incidentConfidence(incident: Incident): Pick<ConfidenceBadgeProps, 'value' | 'source'> {
  if (incident.resourceEvidence) return {
    value: incident.resourceEvidence.verifiedOOM ? incident.rcaConfidence : null,
    source: incident.resourceEvidence.verifiedOOM ? 'rule' : 'ranking',
  };
  if (incident.source === 'live' && incident.rcaAbstained !== false) return {
    value: null, source: incident.rcaAbstained === true ? 'abstained' : 'unavailable',
  };
  const score = incident.aiExplanation?.score;
  return {
    value: score != null ? score * 100 : incident.rcaAbstained ? null : incident.rcaConfidence,
    source: incident.aiExplanation?.state ?? 'ranking',
  };
}

export function ConfidenceBadge({ value, source, size = 'sm', className }: ConfidenceBadgeProps) {
  const { isEn } = useLocale();
  const label = source === 'rule' ? (isEn ? 'OOM rule score' : 'Điểm quy tắc OOM')
    : (isEn ? 'RCA score' : 'Điểm RCA');
  const note = source === 'rule'
    ? (isEn ? 'fixed rule score 0-1, not an ML probability' : 'điểm quy tắc cố định 0-1, không phải xác suất ML')
    : (isEn ? 'weighted evidence score 0-1, not a probability' : 'điểm bằng chứng có trọng số 0-1, không phải xác suất');
  const sourceLabel = {
    ai: 'AI',
    fallback: 'Fallback',
    abstained: null,
    ranking: isEn ? 'RCA ranking' : 'Xếp hạng RCA',
    rule: isEn ? 'Kubernetes evidence' : 'Bằng chứng Kubernetes',
    unavailable: isEn ? 'Qualification unknown' : 'Chưa xác minh điều kiện kết luận',
  }[source];
  const score = source === 'abstained' || !Number.isFinite(value) ? null : value;
  const result = score === null
    ? source === 'abstained' ? (isEn ? 'AI abstained' : 'AI chưa kết luận')
      : (isEn ? 'Not recorded' : 'Chưa ghi nhận')
    : scoreValue(score, isEn ? 'en' : 'vi');
  const displayLabel = [label, result, sourceLabel, note].filter(Boolean).join('. ');
  const tone = score === null
    ? 'bg-[#475569] text-white'
    : score >= 70
      ? 'bg-[#b9380b] text-white'
      : score >= 40
        ? 'bg-[#fcd34d] text-[#422006]'
        : 'bg-[#334155] text-white';

  return (
    <span
      role="group"
      aria-label={displayLabel}
      title={displayLabel}
      data-testid="rca-confidence"
      data-source={source}
      data-size={size}
      className={cn(
        'inline-grid min-w-0 max-w-full gap-1 rounded-lg align-top leading-tight break-words shadow-sm',
        size === 'lg' ? 'px-4 py-3' : 'px-2.5 py-2',
        tone,
        className,
      )}
    >
      <span className="font-semibold text-xs">{label}</span>
      <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className={cn(
          'font-extrabold tabular-nums',
          score === null ? 'text-sm' : size === 'lg' ? 'text-4xl' : 'text-2xl',
        )}>
          {result}
        </span>
        {sourceLabel && (
          <span className="rounded-full bg-white px-2 py-0.5 text-[10px] font-bold text-slate-900">
            {sourceLabel}
          </span>
        )}
      </span>
      <span className="text-[11px]">{note}</span>
    </span>
  );
}
