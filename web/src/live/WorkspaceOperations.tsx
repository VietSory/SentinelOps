import * as React from 'react';
import { ArrowUpRight, Download, RefreshCw } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { useLocale } from '@/i18n/LocaleContext';
import { formatVietnamStamp } from '@/lib/utils';
import type { NavSection } from '@/types/sentinelops';
import {
  EXTERNAL_INCIDENTS_PATHS, loadExternalIncidents, parseExternalIncidentDetail,
  type ExternalIncidentSummary as Episode, type ExternalIncidentDetail, type ExternalRequestFn,
} from './ExternalIncidents';
import { ExternalInvestigation, evidenceKindLabel } from './ExternalInvestigation';
import { LatencySignals } from './LatencySignals';

export interface OperationsSource {
  request: ExternalRequestFn;
  signals: boolean;
}
type Minute = {
  end_at: string; requests: number; errors: number; p95_ms: number;
  error_rate_pct: number | null; outcome: string;
};
type Endpoint = {
  endpoint_id: string; name: string; method: string; route: string; revision: number;
  enabled: boolean; p95_ms: number; error_rate_pct: number; minutes: Minute[];
};
type Health = {
  items: Endpoint[]; total: number; metrics_enabled: boolean; observed_at: string;
  minimum_requests: number; maximum_lag_seconds: number;
};
const field = 'w-full min-w-0 rounded-lg border border-slate-300 bg-white p-2 text-sm';
const panel = 'min-w-0 space-y-4 p-4 sm:p-5';
const title = 'text-base font-semibold text-slate-900';

export function MonitoringLinks({workspace}: {workspace: 'education' | 'ecommerce'}) {
  const { isEn } = useLocale();
  const links = [
    ['Grafana', '/grafana/d/sentinelops-workspaces/'],
    ['Prometheus', '/grafana/d/sentinelops-' + workspace + '/'],
    ['Jaeger', '/grafana/d/sentinelops-' + workspace + '-traces/'],
  ];
  return <nav aria-label={isEn ? 'Observability' : 'Quan sát hệ thống'} className="mb-4 flex flex-wrap items-center gap-2">
    {links.map(([label, href]) => <a key={label} href={href} target="_blank" rel="noopener noreferrer"
      className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-semibold text-slate-700 hover:border-orange-400 focus-visible:ring-2 focus-visible:ring-orange-600">
      {label}<ArrowUpRight className="size-4" aria-hidden/>
    </a>)}
  </nav>;
}

async function readHealth(request: ExternalRequestFn, signal: AbortSignal) {
  const items: Endpoint[] = [];
  const seen = new Set<string>();
  let total: number | undefined;
  for (;;) {
    const r = await request('/v1/operations/endpoint-health?offset=' + items.length, {signal});
    if (!r.ok) throw new Error('health');
    const data: Health = await r.json();
    total ??= data.total;
    if (total !== data.total || !Number.isSafeInteger(total) || !Array.isArray(data.items) ||
        !Number.isFinite(Date.parse(data.observed_at)) || !Number.isFinite(data.maximum_lag_seconds)) throw new Error('health');
    for (const item of data.items) {
      if (!/^ep-[a-f0-9]{32}$/.test(item.endpoint_id) || !Array.isArray(item.minutes) || seen.has(item.endpoint_id)) throw new Error('page');
      seen.add(item.endpoint_id);
      items.push(item);
    }
    if (items.length === total) return {...data, items};
    if (!data.items.length || items.length > total) throw new Error('incomplete');
  }
}

function status(h: Health, ep: Endpoint, en: boolean) {
  const m = ep.minutes[0];
  if (!ep.enabled) return <Badge>{en ? 'Disabled' : 'Đã tắt'}</Badge>;
  if (!h.metrics_enabled) return <Badge>{en ? 'Source disabled' : 'Đã tắt nguồn'}</Badge>;
  if (!m) return <Badge>{en ? 'Awaiting data' : 'Chờ dữ liệu'}</Badge>;
  const lag = Date.parse(h.observed_at) - Date.parse(m.end_at);
  if (lag > h.maximum_lag_seconds * 1000 || m.outcome === 'stale_observation') return <Badge tone="medium">{en ? 'Stale' : 'Dữ liệu cũ'}</Badge>;
  if (m.outcome === 'breach') return <Badge tone="critical" dot>{en ? 'Breach' : 'Vi phạm'}</Badge>;
  if (m.outcome === 'healthy') return <Badge tone="success" dot>{en ? 'Within SLO' : 'Đạt SLO'}</Badge>;
  return <Badge tone="medium">{en ? 'Low traffic' : 'Ít lưu lượng'}</Badge>;
}

function Metric({label, value}: {label: string; value: string | number}) {
  return <Card className="space-y-1 p-4"><p className="text-sm text-slate-600">{label}</p>
    <p className="text-2xl font-bold tabular-nums">{value}</p></Card>;
}

type Trace = { trace_id: string; span_id: string; at: string; duration_ms: number; http_status: number | null };

function TraceSamples({endpoint, request}: {endpoint: Endpoint; request: ExternalRequestFn}) {
  const {isEn, locale} = useLocale();
  const [rows, setRows] = React.useState<Trace[] | null>();
  const [reload, setReload] = React.useState(0);
  const {endpoint_id, revision} = endpoint;
  React.useEffect(() => {
    if (!reload) return;
    const c = new AbortController();
    setRows(undefined);
    request('/v1/operations/endpoint-health/' + endpoint_id + '/traces?revision=' + revision, {signal: c.signal})
      .then(async r => {
        if (!r.ok) throw new Error('trace');
        const data = await r.json();
        if (data.endpoint_id !== endpoint_id || data.revision !== revision || !Array.isArray(data.items)) throw new Error('scope');
        if (!c.signal.aborted) setRows(data.items);
      }).catch(() => { if (!c.signal.aborted) setRows(null); });
    return () => c.abort();
  }, [endpoint_id, revision, request, reload]);
  return <div className="space-y-3 border-t pt-4">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className={title}>Jaeger · {isEn ? 'Recent server spans' : 'Span máy chủ trong giờ qua'}</h3>
      <Button size="sm" variant="secondary" disabled={reload > 0 && rows === undefined} onClick={()=>setReload(n=>n+1)}>
        {reload ? (isEn ? 'Refresh traces' : 'Tải lại trace') : (isEn ? 'Load traces' : 'Xem trace')}
      </Button>
    </div>
    {!reload ? null : rows === undefined ? <p role="status">{isEn?'Loading…':'Đang tải…'}</p> :
     rows === null ? <p role="alert">{isEn?'Trace source unavailable or disabled.':'Chưa đọc được Jaeger hoặc nguồn đã tắt.'}</p> :
     !rows.length ? <p>{isEn?'No matching trace in this window.':'Chưa có trace khớp trong khoảng này.'}</p> :
     rows.map(row=><div key={row.trace_id+row.span_id} className="grid gap-1 text-sm tabular-nums md:grid-cols-[1fr_2fr_1fr]">
       <span>{formatVietnamStamp(row.at,locale)}</span>
       <code className="break-all text-xs text-slate-600">{row.trace_id}</code>
       <span>HTTP {row.http_status ?? '—'} · {row.duration_ms} ms</span>
     </div>)}
  </div>;
}

function Observations({health, detailed, request}: {health: Health; detailed: boolean; request: ExternalRequestFn}) {
  const {isEn, locale} = useLocale();
  const [id, setId] = React.useState('');
  const ep = health.items.find(e => e.endpoint_id === id) ?? health.items[0];
  const fmt = (n?: number | null, unit = '') => n == null ? '—' : n.toLocaleString(locale, {maximumFractionDigits: 2}) + unit;
  return <Card className={panel}>
    <h2 className={title}>{detailed ? (isEn ? 'Minute evidence' : 'Bằng chứng theo phút') : (isEn ? 'Endpoint health' : 'Sức khỏe endpoint')}</h2>
    {!health.metrics_enabled && <p>{isEn ? 'Metrics disabled in Admin.' : 'Nguồn số liệu đã tắt trong Admin.'}</p>}
    {!ep ? <p>{isEn ? 'No endpoints configured. Add a route in Admin.' : 'Chưa có endpoint. Thêm đường dẫn trong Admin.'}</p> :
      detailed ? <>
        <select className={field} aria-label="Endpoint" value={ep.endpoint_id} onChange={e => setId(e.target.value)}>
          {health.items.map(e => <option key={e.endpoint_id} value={e.endpoint_id}>{e.name} · {e.method} {e.route} · r{e.revision}</option>)}
        </select>
        {status(health,ep,isEn)}
        {ep.minutes.length > 0 && <div className="max-h-80 overflow-auto">
          <table className="w-full whitespace-nowrap text-left text-sm tabular-nums">
            <thead className="sticky top-0 bg-slate-50"><tr>{[isEn?'Minute':'Phút',isEn?'Requests':'Yêu cầu',isEn?'Errors':'Lỗi','p95',isEn?'Outcome':'Kết quả'].map(h=><th key={h} className="p-2">{h}</th>)}</tr></thead>
            <tbody>{ep.minutes.map(m=><tr key={m.end_at} className="border-t">
              <td className="p-2">{formatVietnamStamp(m.end_at,locale)}</td><td>{m.requests}</td><td>{m.errors}</td>
              <td>{fmt(m.p95_ms,' ms')}</td><td>{evidenceKindLabel(m.outcome,isEn)}</td>
            </tr>)}</tbody>
          </table>
        </div>}
        {ep.enabled && <TraceSamples key={ep.endpoint_id+ep.revision} endpoint={ep} request={request}/>}
      </> : <div className="divide-y">
        {health.items.map(e=>{
          const m=e.minutes[0];
          const max=Math.max(e.p95_ms,...e.minutes.map(v=>v.p95_ms));
          const byMinute = new Map(e.minutes.map(v=>[Math.floor(Date.parse(v.end_at)/60000),v]));
          const last = Math.floor(Date.parse(health.observed_at)/60000);
          return <div key={e.endpoint_id} className="grid items-center gap-3 py-4 text-sm lg:grid-cols-[2fr_1fr_1fr_1fr]">
            <div className="min-w-0 break-words"><strong>{e.name}</strong> · r{e.revision}
              <p className="mt-1 break-all font-mono text-xs text-slate-600">{e.method} {e.route}</p>
              {m && <p className="mt-1 text-xs text-slate-500">{formatVietnamStamp(m.end_at,locale)} · {m.requests} {isEn?'requests':'yêu cầu'}</p>}
            </div>
            <div><p>p95 <b>{fmt(m?.p95_ms,' ms')}</b></p><p className="text-xs text-slate-500">SLO ≤ {e.p95_ms} ms</p></div>
            <div><p>{isEn?'Errors':'Lỗi'} <b>{fmt(m?.error_rate_pct,'%')}</b></p><p className="text-xs text-slate-500">SLO ≤ {e.error_rate_pct}%</p></div>
            <div>{status(health,e,isEn)}
              <div className="mt-2 flex h-7 items-end gap-px" aria-hidden>{Array.from({length:60},(_,i)=>{
                const v=byMinute.get(last-59+i);
                return <span key={i} className={'flex-1 rounded-sm '+(!v?'bg-slate-200':v.outcome==='breach'?'bg-red-500':v.outcome==='healthy'?'bg-emerald-600':'bg-amber-500')}
                  style={{height:v?Math.max(8,100*v.p95_ms/max)+'%':'2px'}}/>;
              })}</div>
            </div>
          </div>;
        })}
      </div>}
    <p className="text-xs text-slate-500">{isEn?'SLO evaluation requires at least ':'Đánh giá SLO cần ít nhất '}{health.minimum_requests}
      {isEn?' requests/min. Missing minutes are excluded.':' yêu cầu/phút. Phút thiếu dữ liệu không được tính.'}</p>
  </Card>;
}

function Summary({episodes, reports}: {episodes: Episode[]; reports: boolean}) {
  const {isEn,locale}=useLocale();
  const recovered = episodes.filter(e=>e.status==='recovered' && e.recovered_at);
  const mean = (items: Episode[], end: (e: Episode)=>string) => {
    if (!items.length) return '—';
    const seconds = items.reduce((sum,e)=>sum+Date.parse(end(e))-Date.parse(e.started_at),0)/items.length/1000;
    return Number.isFinite(seconds) ? Math.round(seconds) + ' s' : '—';
  };
  const exportReport = () => {
    const fields = ['incident_id','service','method','route','status','started_at','confirmed_at','recovered_at','peak_p95_ms','peak_error_rate_pct'] as const;
    const rows = episodes.map(e=>fields.map(f=>e[f]));
    const csv = [fields,...rows].map(row=>row.map(v=>{
      const s=String(v??'');
      return '"' + (/^\s*[=+@-]/.test(s)?"'":'') + s.replaceAll('"','""') + '"';
    }).join(',')).join('\r\n');
    const link = document.createElement('a');
    link.download = 'sentinelops-slo.csv';
    link.href = URL.createObjectURL(new Blob(['\uFEFF',csv],{type:'text/csv;charset=utf-8'}));
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),1000);
  };
  return <>
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Metric label={isEn?'Open incidents':'Sự cố đang mở'} value={episodes.length-recovered.length}/>
      <Metric label={isEn?'Recovered':'Đã hồi phục'} value={recovered.length}/>
      <Metric label={isEn?'Mean detection time':'Phát hiện trung bình'} value={mean(episodes,e=>e.confirmed_at)}/>
      <Metric label={isEn?'Mean recovery time':'Phục hồi trung bình'} value={mean(recovered,e=>e.recovered_at!)}/>
    </div>
    {reports && <Card className={panel}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className={title}>{isEn?'Incident history':'Lịch sử sự cố'} ({episodes.length})</h2>
        <Button variant="secondary" size="sm" disabled={!episodes.length} onClick={exportReport}>
          <Download aria-hidden className="size-4"/>{isEn?'Export CSV':'Xuất CSV'}
        </Button>
      </div>
      {!episodes.length && <p>{isEn?'No recorded incidents in this workspace.':'Workspace chưa ghi nhận sự cố.'}</p>}
      {episodes.map(e=><div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3 text-sm" key={e.incident_id}>
        <div className="break-all"><b>{e.service}</b> · {e.method} {e.route}
          <p className="text-xs text-slate-500">{e.incident_id} · p95 {e.peak_p95_ms} ms · {e.peak_error_rate_pct}%</p></div>
        <span>{formatVietnamStamp(e.started_at,locale)} → {e.recovered_at?formatVietnamStamp(e.recovered_at,locale):(isEn?'Open':'Đang mở')}</span>
      </div>)}
    </Card>}
  </>;
}

function RecoveryChecklist({episode}: {episode: Episode}) {
  const {isEn,locale}=useLocale();
  const latency=episode.peak_p95_ms>episode.thresholds.p95_ms;
  return <div className="space-y-4">
    <h3 className={title}>{isEn?'Manual runbook':'Runbook xử lý thủ công'} · {episode.service}</h3>
    <ol className="list-decimal space-y-2 pl-5 text-sm">
      <li>{latency ? (isEn?'Compare slow spans with the downstream timeout budget.':'Đối chiếu các span chậm với giới hạn chờ của dịch vụ phụ thuộc.')
        : (isEn?'Locate the first failing span and inspect its HTTP status.':'Tìm span lỗi đầu tiên và kiểm tra mã phản hồi HTTP.')}</li>
      <li>{isEn?'Check recent releases and dependencies before deciding on a corrective action.':'Kiểm tra bản phát hành gần nhất và các dịch vụ phụ thuộc trước khi quyết định cách xử lý.'}</li>
      <li>{isEn?'Verify recovery using new minutes of traffic.':'Kiểm tra phục hồi trên các phút có lưu lượng mới.'} p95 ≤ {episode.thresholds.p95_ms} ms · {isEn?'errors':'lỗi'} ≤ {episode.thresholds.error_rate_pct}%</li>
    </ol>
    {episode.recovered_at ?
      <Badge tone="success">{isEn?'Recovered':'Đã phục hồi'} · {formatVietnamStamp(episode.recovered_at,locale)}</Badge> :
      <Badge tone="medium">{isEn?'Awaiting SLO recovery':'Chờ SLO xác nhận phục hồi'}</Badge>}
  </div>;
}

function CasePanel({episodes,source,section}: {episodes:Episode[];source:OperationsSource;section:NavSection}) {
  const {isEn,locale}=useLocale();
  const [id,setId]=React.useState('');
  const episode=episodes.find(e=>e.incident_id===id) ?? episodes.find(e=>e.status==='open') ?? episodes[0];
  const [detail,setDetail]=React.useState<ExternalIncidentDetail>();
  const [failed,setFailed]=React.useState(false);
  const [retry,setRetry]=React.useState(0);
  const key=episode?.incident_id;
  React.useEffect(()=>{
    setFailed(false);
    setDetail(undefined);
    if(!key || section==='remediation') return;
    const c=new AbortController();
    source.request(EXTERNAL_INCIDENTS_PATHS.detail(key),{signal:c.signal}).then(async r=>{
      if(!r.ok) throw new Error('detail');
      const data=parseExternalIncidentDetail(await r.json(),key);
      if(!c.signal.aborted) setDetail(data);
    }).catch(()=>{if(!c.signal.aborted) setFailed(true);});
    return ()=>c.abort();
  },[key,episode?.updated_at,section,source.request,retry]);
  return <Card className={panel}>
    <h2 className={title}>{isEn?'Incident record':'Hồ sơ sự cố'}</h2>
    {!episode ? <p className="text-sm text-slate-600">{isEn?'No SLO incident recorded yet.':'Chưa ghi nhận sự cố SLO trong workspace.'}</p> : <>
      <select className={field} value={key} aria-label={isEn?'Incident':'Sự cố'} onChange={e=>setId(e.target.value)}>
        {episodes.map(e=><option key={e.incident_id} value={e.incident_id}>
          {e.status==='open'?(isEn?'Open':'Đang mở'):(isEn?'Recovered':'Đã hồi phục')} · {e.service} {e.method} {e.route} · {formatVietnamStamp(e.started_at,locale)}
        </option>)}
      </select>
      <p className="text-sm">{episode.incident_id} · {isEn?'Peak':'Đỉnh'} p95 {episode.peak_p95_ms} ms / {episode.thresholds.p95_ms} ms · {isEn?'Errors':'Lỗi'} {episode.peak_error_rate_pct}% / {episode.thresholds.error_rate_pct}%</p>
      {section==='remediation' ? <RecoveryChecklist episode={episode}/> :
        failed ? <Button variant="secondary" onClick={()=>setRetry(n=>n+1)}>{isEn?'Retry loading evidence':'Thử tải lại bằng chứng'}</Button> :
        detail?.incident_id===key && <ExternalInvestigation key={key} detail={detail} request={source.request} isEn={isEn}/>}
    </>}
  </Card>;
}

export function WorkspaceOperations({source,section,navigate}: {
  source: OperationsSource; section: NavSection; navigate: (section:NavSection)=>void;
}) {
  const {isEn}=useLocale();
  const [health,setHealth]=React.useState<Health|null>();
  const [episodes,setEpisodes]=React.useState<Episode[]|null>();
  const [busy,setBusy]=React.useState(true);
  const [reload,setReload]=React.useState(0);
  const {request}=source;
  React.useEffect(()=>{
    const c=new AbortController();
    setBusy(true);
    const timer=window.setTimeout(()=>setReload(n=>n+1),60000);
    Promise.allSettled([readHealth(request,c.signal),loadExternalIncidents(request,c.signal,isEn)] as const)
      .then(([h,i])=>{
        if(c.signal.aborted) return;
        setHealth(h.status==='fulfilled'?h.value:null);
        setEpisodes(i.status==='fulfilled'?i.value:null);
        setBusy(false);
      });
    return ()=>{c.abort();clearTimeout(timer);};
  },[request,reload,isEn]);
  return <div className="min-w-0 space-y-5" data-testid="workspace-operations">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <Button size="sm" variant="secondary" disabled={busy} onClick={()=>setReload(n=>n+1)}>
        <RefreshCw className="size-4" aria-hidden/>{isEn?'Refresh':'Làm mới'}
      </Button>
      <Button variant="link" size="sm" onClick={()=>navigate('incidents')}>{isEn?'View incidents':'Xem sự cố'} →</Button>
    </div>
    {busy && !episodes && <p role="status">{isEn?'Loading workspace…':'Đang tải workspace…'}</p>}
    {episodes===null && <p role="alert">{isEn?'Incident history unavailable.':'Chưa đọc được lịch sử sự cố.'}</p>}
    {health===null && <p role="alert">{isEn?'Endpoint telemetry unavailable.':'Chưa đọc được số liệu endpoint.'}</p>}
    {episodes && (section==='dashboard'||section==='reports') && <Summary episodes={episodes} reports={section==='reports'}/>}
    {health && (section==='dashboard'||section==='evidence'||section==='remediation') && <Observations request={request} health={health} detailed={section==='evidence'}/>}
    {episodes && ['evidence','rca','remediation'].includes(section) && <CasePanel episodes={episodes} source={source} section={section}/>}
    {source.signals && (section==='dashboard'||section==='rca') && <LatencySignals request={request}/>}
  </div>;
}
