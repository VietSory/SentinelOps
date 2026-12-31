import * as React from 'react';
import { Activity, RefreshCw } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { useLocale } from '@/i18n/LocaleContext';
import { formatNumber, formatVietnamStamp } from '@/lib/utils';
import type { ExternalRequestFn } from './ExternalIncidents';

const path = '/v1/operations/latency-signals';
type Endpoint = { adsketch_flag?: boolean; endpoint_id: string; name: string; method: string; route: string; revision: number };
type Signal = {
  source: 'prometheus'; mode: 'live-shadow'; actions_allowed: false;
  endpoint_id: string; revision: number; service: string; method: string; route: string;
  end_utc: string; minutes: number; required_minutes: number; mean_ms: number | null;
  next_bucket_at?: string;
  last_forecast?: {at: string; state: 'normal' | 'watch' | 'degrading'; score: number} | null;
  risk_expires_at: string; observed_at: string; status: 'ready' | 'insufficient';
  lane_b: { standalone_adsketch_threshold: number; component_thresholds: { median_mad: number; adsketch: null } };
  forecast_mean_latency_ms: number; horizon_seconds: number;
  prediction: null | {
    minute: number; if_percentile?: number; if_anomaly?: boolean; risk_state: 'normal' | 'watch' | 'degrading' | null; xgboost_score: number | null;
    lane_b: { adsketch: number; adsketch_flag: boolean; median_mad: number; combo_flag: boolean };
  };
};

export function parseLatencySignal(s: Signal, endpoint: Endpoint) {
  if (s.source !== 'prometheus' || s.mode !== 'live-shadow' || s.actions_allowed !== false ||
      s.endpoint_id !== endpoint.endpoint_id || s.revision !== endpoint.revision ||
      s.service !== endpoint.name || s.method !== endpoint.method || s.route !== endpoint.route ||
      !Number.isInteger(s.minutes) || s.minutes < 0 || s.minutes > 65 || s.required_minutes !== 10 ||
      !Number.isFinite(Date.parse(s.observed_at)) || Date.parse(s.observed_at) < Date.parse(s.end_utc) ||
      Date.parse(s.risk_expires_at) - Date.parse(s.end_utc) !== 60000 ||
      s.lane_b.component_thresholds.adsketch !== null || s.horizon_seconds !== 300 ||
      s.forecast_mean_latency_ms !== 750) throw new Error('Invalid signal scope');
  const last = s.last_forecast;
  if (s.next_bucket_at !== undefined && !(Date.parse(s.next_bucket_at) >= Date.parse(s.risk_expires_at) &&
      Date.parse(s.next_bucket_at) <= Date.parse(s.risk_expires_at) + 300000)) throw new Error('Invalid bucket');
  if (last && (!s.prediction || last.at !== s.end_utc || !['normal','watch','degrading'].includes(last.state) ||
      !Number.isFinite(last.score) || last.score < 0 || last.score > 1)) throw new Error('Invalid forecast');
  if (s.status === 'insufficient' && s.prediction === null) return s;
  const p = s.prediction;
  if (s.status !== 'ready' || !p || s.minutes < s.required_minutes || p.minute * 60000 !== Date.parse(s.end_utc) ||
      ![s.mean_ms, p.lane_b.adsketch, p.lane_b.median_mad, s.lane_b.standalone_adsketch_threshold,
        s.lane_b.component_thresholds.median_mad].every(v => typeof v === 'number' && Number.isFinite(v) && v >= 0) ||
      p.lane_b.adsketch_flag !== (p.lane_b.adsketch >= s.lane_b.standalone_adsketch_threshold) ||
      p.lane_b.combo_flag !== (p.lane_b.median_mad >= s.lane_b.component_thresholds.median_mad) ||
      (p.risk_state === null ? p.xgboost_score !== null :
        !['normal','watch','degrading'].includes(p.risk_state) || !Number.isFinite(p.xgboost_score) ||
        p.xgboost_score! < 0 || p.xgboost_score! > 1)) throw new Error('Invalid prediction');
  return s;
}

export function LatencySignals({request}: {request: ExternalRequestFn}) {
  const {isEn, locale} = useLocale();
  const tr = (vi: string, en: string) => isEn ? en : vi;
  const [endpoints, setEndpoints] = React.useState<Endpoint[]>([]);
  const [id, setId] = React.useState('');
  const [signal, setSignal] = React.useState<Signal | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState('');
  const [expired, setExpired] = React.useState(false);
  React.useEffect(() => { setSignal(null); }, [request]);
  React.useEffect(() => {
    if (!signal) return;
    const remaining = Date.parse(signal.risk_expires_at) - Math.max(Date.now(), Date.parse(signal.observed_at));
    if (remaining <= 0) return;
    const expiry = window.setTimeout(() => setExpired(true), remaining);
    return () => window.clearTimeout(expiry);
  }, [signal]);
  const [refresh, reload] = React.useReducer((n: number) => n + 1, 0);

  React.useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    let timer: number | undefined;
    let nextBucket: number | undefined;
    async function load() {
      setLoading(true);
      setError('');
      try {
        const list = await request(path, {signal});
        if (!list.ok) throw new Error('list');
        const {items}: {items: Endpoint[]} = await list.json();
        if (signal.aborted) return;
        if (!Array.isArray(items) || items.some(e => !/^ep-[0-9a-f]{32}$/.test(e.endpoint_id))) throw new Error('list');
        setEndpoints(items);
        const selected = id ? items.find(e => e.endpoint_id === id) : items[0];
        if (!selected) {
          setSignal(null);
          if (id) throw new Error('changed');
          return;
        }
        const response = await request(path + '/' + selected.endpoint_id, {signal});
        const body = await response.json();
        if (signal.aborted) return;
        if (response.status === 409 && body.code === 'anchor_changed') nextBucket = Date.now();
        if (!response.ok) throw new Error(body.code);
        const result = parseLatencySignal(body, selected);
        if (result.next_bucket_at) nextBucket = Date.parse(result.next_bucket_at);
        const remaining = Date.parse(result.risk_expires_at) - Math.max(Date.now(), Date.parse(result.observed_at));
        setExpired(remaining <= 0);
        setSignal(result);
      } catch (err) {
        if (!signal.aborted) setError(err instanceof Error ? err.message : 'unavailable');
      } finally {
        if (!signal.aborted) {
          setLoading(false);
          // Older servers don't advertise the next Prometheus collection time.
          const now = Date.now();
          const delay = nextBucket === undefined ? 60000 - ((now + 28000) % 60000)
            : Math.max(1500, Math.min(60000, nextBucket + 500 - now));
          timer = window.setTimeout(reload, delay);
        }
      }
    }
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [request, refresh, id]);

  const selected = endpoints.find(e => e.endpoint_id === id) ?? (!id ? endpoints[0] : undefined);
  const flagged = endpoints.filter(e => e.adsketch_flag === true);
  const p = signal?.prediction;
  const flag = (hit: boolean) => <Badge tone={hit ? 'medium' : 'neutral'}>
    {hit ? tr('Bất thường', 'Anomalous') : tr('Không bật cờ', 'No flag')}
  </Badge>;
  const fmt = (v: number) => formatNumber(v, 4, locale);
  const risk = !expired && signal && Date.now() < Date.parse(signal.risk_expires_at) && p?.risk_state;
  const last = signal?.last_forecast;
  const riskLabel = (state: string) => state === 'normal' ? tr('Bình thường','Normal')
    : state === 'watch' ? tr('Theo dõi','Watch') : tr('Suy giảm','Degrading');
  return <section data-testid="latency-signals" className="space-y-3 rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm text-slate-800">
    <div className="flex flex-wrap items-center gap-2">
      <Activity className="size-4 text-slate-600" aria-hidden="true"/>
      <h4 className="font-semibold">{tr('Phát hiện bất thường độ trễ', 'Latency anomaly detection')}</h4>
      <Badge tone="neutral">Prometheus · {tr('Chỉ đọc', 'Read only')}</Badge>
      {flagged.length > 0 && !error && <Badge tone="medium">{flagged.length} {tr('endpoint có cờ ADSketch','flagged by ADSketch')}</Badge>}
      <Button className="ml-auto" variant="secondary" size="sm" onClick={reload} disabled={loading}>
        <RefreshCw className="size-4" aria-hidden="true"/>{tr('Đọc lại', 'Refresh signals')}
      </Button>
    </div>
    {(endpoints.length > 0 || id) && <select aria-label={tr('Endpoint phân tích','Endpoint to analyze')}
        className="w-full min-w-0 rounded-lg border border-slate-300 bg-white p-2 text-sm"
        value={id || endpoints[0]?.endpoint_id} onChange={e => { setSignal(null); setId(e.target.value); }}>
      {id && !endpoints.some(e => e.endpoint_id === id) && <option value={id} disabled>{tr('Endpoint đã tắt','Disabled endpoint')}</option>}
      {endpoints.map(e => <option key={e.endpoint_id} value={e.endpoint_id}>{e.adsketch_flag ? tr('[Bất thường] ', '[Anomaly] ') : ''}{e.name} · {e.method} {e.route} · r{e.revision}</option>)}
    </select>}
    {selected && <p className="text-xs text-slate-600 break-all sm:hidden">{selected.name} · {selected.method} {selected.route} · r{selected.revision}</p>}
    <div aria-live="polite" className="space-y-2">
      {loading && !signal ? <p>{tr('Đang đọc số liệu…','Reading measurements…')}</p> :
       error ? <p role="alert" className="text-red-800">{error === 'model_unavailable'
         ? tr('Không nạp được model đã xác minh.', 'Verified model unavailable.')
         : tr('Chưa đọc được tín hiệu. Kiểm tra endpoint và nguồn dữ liệu.', 'Signal unavailable. Check the endpoint and data source.')}</p> :
       !signal ? <p>{tr('Chưa có endpoint đang bật.', 'No enabled endpoints.')}</p> :
       !p ? <p>{tr('Chưa đủ dữ liệu liên tiếp', 'Insufficient consecutive data')} · {signal.minutes}/{signal.required_minutes} {tr('phút', 'minutes')}
         <span className="mt-1 block text-sm text-slate-600">{tr('Mỗi phút cần ít nhất 30 yêu cầu và 80% mẫu thu thập. Phút bị thiếu sẽ ngắt chuỗi.', 'Each minute needs at least 30 requests and 80% scrape coverage. A missing minute resets the streak.')}</span></p> :
       <>
         <p className="text-xs text-slate-600">{formatVietnamStamp(signal.end_utc, locale)} · {tr('Trung bình phút cuối','Last minute mean')} {fmt(signal.mean_ms!)} ms · {signal.minutes} {tr('phút dữ liệu','minutes of history')}</p>
         <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
           {Number.isFinite(p.if_percentile) && typeof p.if_anomaly === 'boolean' &&
             <div className="space-y-2 rounded-lg border border-slate-200 bg-white p-3">
               <h5 className="font-semibold">Isolation Forest</h5>
               {flag(p.if_anomaly)}
               <p className="text-xs">{tr('Phân vị','Percentile')} {fmt(p.if_percentile! * 100)}%</p>
             </div>}
           <div className="space-y-2 rounded-lg border border-slate-200 bg-white p-3">
             <h5 className="font-semibold">{tr('ADSketch độc lập','Standalone ADSketch')}</h5>
             {flag(p.lane_b.adsketch_flag)}
             <p className="text-xs">{tr('Điểm / ngưỡng','Score / threshold')} · {fmt(p.lane_b.adsketch)} / {fmt(signal.lane_b.standalone_adsketch_threshold)}</p>
           </div>
           <div className="space-y-2 rounded-lg border border-slate-200 bg-white p-3">
             <h5 className="font-semibold">Lane B v17 · MAD</h5>
             {flag(p.lane_b.combo_flag)}
             <p className="text-xs">{tr('Điểm / ngưỡng','Score / threshold')} · {fmt(p.lane_b.median_mad)} / {fmt(signal.lane_b.component_thresholds.median_mad)}</p>
           </div>
           <div className="space-y-2 rounded-lg border border-slate-200 bg-white p-3">
             <h5 className="font-semibold">XGBoost · 5 {tr('phút','minutes')}</h5>
             {risk ? <Badge tone={risk === 'normal' ? 'neutral' : 'medium'}>{riskLabel(risk)}</Badge>
               : <div data-testid="forecast-history" className="space-y-1 text-xs text-slate-600">
                   {last && <p>{tr('Dự báo lúc','Forecast at')} {formatVietnamStamp(last.at, locale)} · {riskLabel(last.state)} ({fmt(last.score)})</p>}
                   <p>{tr('Đang chờ dữ liệu phút tiếp theo','Waiting for the next minute of data')}
                     {signal.next_bucket_at && <> · {formatVietnamStamp(signal.next_bucket_at, locale)}</>}</p>
                 </div>}
             <p className="text-xs">{risk && p.xgboost_score !== null && <>{tr('Điểm','Score')} {fmt(p.xgboost_score)} · </>}{tr('Ngưỡng trung bình','Mean threshold')} {signal.forecast_mean_latency_ms} ms</p>
           </div>
         </div>
         <p className="text-xs text-slate-600">{tr('Tổ hợp v17 chỉ dùng ngưỡng MAD. Cờ từng phút không tự mở sự cố SLO.', 'The v17 combination uses only the MAD threshold. A per-minute flag does not open an SLO incident.')}</p>
       </>}
    </div>
  </section>;
}
