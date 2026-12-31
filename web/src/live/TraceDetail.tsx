import { useEffect, useState } from 'react';
import { ArrowLeft } from 'lucide-react';
import { Card } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { useLocale } from '@/i18n/LocaleContext';
import { formatVietnamStamp } from '@/lib/utils';
import { traceTarget, traceTimeline } from './trace';

const target = traceTarget(new URLSearchParams(window.location.search));
const ms = (us: number) => `${us / 1000} ms`;
type Result = ReturnType<typeof traceTimeline> | 'loading' | 'invalid' | 'login' | 'missing' | 'failed';

async function loadTrace(signal: AbortSignal): Promise<Result> {
  if (!target) return 'invalid';
  // Grafana authenticates its own Viewer cookie. Never use the Operations token here.
  const response = await fetch(target.path, { signal, cache: 'no-store', redirect: 'manual' });
  if (response.type === 'opaqueredirect' || [401, 403].includes(response.status)) return 'login';
  if (response.status === 404) return 'missing';
  if (!response.ok) return 'failed';
  return traceTimeline(await response.json(), target.id);
}

export default function TraceDetail() {
  const { locale, isEn } = useLocale();
  const [result, setResult] = useState<Result>('loading');
  useEffect(() => {
    document.title = 'Jaeger · Trace | SentinelOps';
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 15000);
    loadTrace(controller.signal).then(setResult, () => setResult('failed')).finally(() => clearTimeout(timer));
    return () => { clearTimeout(timer); controller.abort(); };
  }, []);
  const messages = {
    loading: isEn ? 'Loading trace…' : 'Đang tải trace…',
    invalid: isEn ? 'Invalid trace link.' : 'Liên kết trace không hợp lệ.',
    login: isEn ? 'Open Grafana to check your sign-in and access.' : 'Mở Grafana để kiểm tra đăng nhập và quyền xem.',
    missing: isEn ? 'Trace not found or no longer retained.' : 'Không tìm thấy trace hoặc trace đã hết hạn lưu trữ.',
    failed: isEn ? 'Could not load this trace. Reload to retry.' : 'Không thể tải trace. Tải lại trang để thử lại.',
  };
  return (
    <main className="mx-auto max-w-5xl space-y-5 px-4 py-6 sm:px-8 sm:py-10">
      <a className="inline-flex min-h-11 items-center gap-2 font-medium text-brand-700 hover:underline"
        href={target?.dashboard ?? '/grafana/'}>
        <ArrowLeft size={18} aria-hidden /> Grafana · Jaeger
        {target && <span className="capitalize">/ {target.workspace}</span>}
      </a>
      <header className="space-y-2">
        <h1 className="text-2xl font-semibold">{isEn ? 'Trace details' : 'Chi tiết trace'}</h1>
        <p className="break-all font-mono text-sm text-slate-600">{target?.id}</p>
      </header>
      {typeof result === 'string' ? (
        <Card className="p-5" role={result === 'loading' ? 'status' : 'alert'}>{messages[result]}</Card>
      ) : (
        <Card>
          <div className="flex flex-wrap items-center gap-3 border-b border-slate-200 p-4 text-sm">
            <strong>{ms(result.duration)}</strong>
            <Badge>{result.spans.length} span</Badge>
            <span className="text-slate-600 sm:ml-auto">{formatVietnamStamp(result.start / 1000, locale)}</span>
          </div>
          <ol className="divide-y divide-slate-200">
            {result.spans.map(span => (
              <li key={span.id}>
                <details className="group">
                  <summary className="cursor-pointer px-4 py-3 marker:text-slate-500 hover:bg-slate-50">
                    <strong className="break-all text-sm">{span.service}</strong>
                    {span.failed && <Badge className="ml-2" tone="critical">{isEn ? 'Error' : 'Lỗi'}</Badge>}
                    <div className="mt-1 flex items-baseline justify-between gap-3 text-sm">
                      <span className="break-all text-slate-700">{span.operation}</span>
                      <span className="shrink-0 font-mono">{ms(span.duration)}</span>
                    </div>
                    <svg aria-hidden="true" className="mt-2 h-2 w-full rounded bg-slate-100"
                      viewBox={`0 0 ${result.duration || 1} 1`} preserveAspectRatio="none">
                      <rect x={span.start - result.start} width={span.duration} height="1"
                        className={span.failed ? 'fill-red-600' : 'fill-brand-600'} />
                    </svg>
                  </summary>
                  <div className="space-y-1 break-all bg-slate-50 px-4 py-3 text-sm text-slate-700">
                    <p>{isEn ? 'Start offset' : 'Bắt đầu sau'} +{ms(span.start - result.start)}</p>
                    <p>Span ID · <code>{span.id}</code></p>
                    {span.parent && <p>{isEn ? 'Parent span' : 'Span cha'} · <code>{span.parent}</code></p>}
                  </div>
                </details>
              </li>
            ))}
          </ol>
        </Card>
      )}
    </main>
  );
}
