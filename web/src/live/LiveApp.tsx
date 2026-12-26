import * as React from 'react';
import {LogIn,LogOut} from 'lucide-react';
import App from '@/App';
import {contextsToHydrate,dataset,explanationKey,incidentTime,mapExplanation,traceRecord,type ExplanationLoad} from './adapters';
import {incidentTimeline,proposalStatusLabel,proposalTiming,riskCards,scoreLabel,verifiedSloOnset,warningLead,type RiskCard} from './demoLogic';
import {
  recordFromIncident,
  type VerificationCompleteness,
  type VerificationCompletenessState,
} from './verificationRecord';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { useLocale } from '@/i18n/LocaleContext';
import { cn, formatVietnamStamp } from '@/lib/utils';

// The server serves the existing, tested PKCE and revision-aware API clients.
// Tokens stay in their private instances; React receives only incident state.
const clientPath = '/ui/assets/client.js';
const workspacePath = '/ui/assets/workspace.js';
const MAX_INCIDENT_PAGES = 20;
const MAX_ACTION_PAGES = 10;
const CONTEXT_HYDRATE_LIMIT = 60;
const CONTEXT_HYDRATE_CONCURRENCY = 6;
type Row = Record<string, any>;
type MemoryReview = (row: Row) => Row | null;
type ExplanationSession = {controller:AbortController; seen:Set<string>; requested:Set<string>; hasFeed:boolean};
type HydrationSession = {controller:AbortController; inFlight:Set<string>};
const initial = {session:false, rows:[], filters:{state:'',service:''}};
const stamp = formatVietnamStamp;
const text = (v: any) => v === null || v === undefined ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v);
function mergeIncidentRows(base: Row[], extra: Row[]): Row[] {
  const byId = new Map<string, Row>();
  for (const row of [...base, ...extra]) {
    const existing = byId.get(row.incident_id);
    if (!existing || row.revision >= existing.revision) byId.set(row.incident_id, row);
  }
  return [...byId.values()];
}
function validIncidentPage(body: any): boolean {
  return Boolean(
    body &&
    Array.isArray(body.items) &&
    (body.next_cursor === null || typeof body.next_cursor === 'string') &&
    !body.items.some((row: Row) => !row?.incident_id || !Number.isSafeInteger(row.revision) || row.revision < 1),
  );
}
function Facts({items}: {items: [string, any][]}) {
  return <dl className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">{items.map(([k,v]) => <div key={k} className="min-w-0"><dt className="text-xs text-slate-500 mb-1">{k}</dt><dd className="text-sm font-medium break-words [overflow-wrap:anywhere]">{text(v)}</dd></div>)}</dl>;
}
function Raw({value}: {value:any}) {return <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-50 border border-slate-200 p-3 text-xs">{JSON.stringify(value,null,2)}</pre>;}
function Notice({children,error=false}: {children:React.ReactNode,error?:boolean}) {return <div role={error?'alert':'status'} className={cn('min-w-0 rounded-xl border p-4 text-sm break-words [overflow-wrap:anywhere]',error?'border-red-200 bg-red-50 text-red-800':'border-orange-200 bg-orange-50 text-orange-900')}>{children}</div>;}

export function RiskBanner({cards,isEn,loading=false,unavailable=false}:{cards:RiskCard[],isEn:boolean,loading?:boolean,unavailable?:boolean}) {
  if(unavailable||loading||!cards.length)return <div role="status" data-testid="forecast-status" className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-sm text-slate-700">
    <strong>{unavailable?(isEn?'Forecast unavailable':'Không đọc được dự báo'):loading?(isEn?'Loading forecast…':'Đang tải dự báo…'):(isEn?'Forecast normal':'Dự báo bình thường')}</strong>
    {unavailable&&<p className="mt-1">{isEn?'Could not read a current forecast. Retrying automatically; check the connection if this continues.':'Không đọc được dự báo hiện tại. Hệ thống tự thử lại; kiểm tra kết nối nếu lỗi tiếp diễn.'}</p>}
  </div>;
  const label=(state:string)=>state==='degrading'?(isEn?'Likely SLO breach':'Sắp vi phạm SLO'):state==='watch'?(isEn?'Watch':'Theo dõi'):(isEn?'Forecast unavailable':'Không đọc được dự báo');
  return <div className="space-y-2" data-testid="early-warning">{cards.map(card=>{
    const width=(value:number|null)=>`${Math.max(0,Math.min(100,(value??0)*100))}%`;
    return <div key={card.service} role="status" className={cn('min-w-0 rounded-xl border p-4 text-sm break-words',card.muted?'border-slate-200 bg-slate-50 text-slate-500':card.state==='degrading'?'border-red-300 bg-red-50 text-red-900':'border-amber-200 bg-amber-50 text-amber-900')}>
      <div className="flex flex-wrap items-center justify-between gap-2"><strong>{isEn?'Early warning':'Cảnh báo sớm'} · {card.service}</strong><Badge tone={card.state==='degrading'?'critical':card.muted?'neutral':'medium'}>{label(card.state)}</Badge></div>
      {!card.muted&&<p className="mt-1">{isEn?'Forecast: risk of an SLO breach within about 5 minutes. This is a prediction, not an incident; no action is taken.':'Dự báo: có nguy cơ vi phạm SLO trong khoảng 5 phút tới. Đây là dự báo, chưa phải sự cố; hệ thống chưa thực hiện hành động nào.'}{card.startedAt?` ${isEn?'Since':'Từ'} ${formatVietnamStamp(card.startedAt)}.`:''}</p>}
      {card.muted&&<p className="mt-1">{isEn?'A current forecast is unavailable. Check the source or allow the model history to warm up.':'Chưa có dự báo hiện tại. Kiểm tra nguồn dữ liệu hoặc chờ đủ lịch sử cho model.'}</p>}
      {card.lastScoredAt&&<p className="mt-1 text-xs">{isEn?'Last scored':'Chấm lần cuối'}: {stamp(card.lastScoredAt,isEn?'en':'vi')}</p>}
      {card.score!==null&&<div className="mt-2"><div className="relative h-2 w-full rounded-full bg-white/70 overflow-hidden" aria-label={`${isEn?'Risk score':'Điểm rủi ro'} ${card.score.toFixed(2)}`}>
        <div className={cn('h-full rounded-full',card.state==='degrading'?'bg-red-500':'bg-amber-500')} style={{width:width(card.score)}}/>
        {card.thresholds.watch!==null&&<div className="absolute top-0 h-2 w-0.5 bg-amber-700" style={{left:width(card.thresholds.watch)}}/>}
        {card.thresholds.degrading!==null&&<div className="absolute top-0 h-2 w-0.5 bg-red-700" style={{left:width(card.thresholds.degrading)}}/>}
      </div><p className="mt-1 text-xs">{isEn?'Risk score':'Điểm rủi ro'} {card.score.toFixed(2)} · {isEn?'thresholds':'ngưỡng'} {card.thresholds.watch?.toFixed(2)??'—'} / {card.thresholds.degrading?.toFixed(2)??'—'}</p></div>}
    </div>;})}</div>;
}

export function WarningLead({lead,steps,service,isEn}:{lead:number|null,steps:{key:string,at:string,secondsFromPrevious:number|null}[],service?:string|null,isEn:boolean}) {
  if(lead===null&&steps.length<2)return null;
  const breachLabel=service?(isEn?`${service} SLO breach`:`Vi phạm SLO (${service})`):(isEn?'SLO breach':'Vi phạm SLO');
  const names:Record<string,[string,string]>={warning:['Cảnh báo sớm','Early warning'],breach:[breachLabel,breachLabel],incident:['Mở sự cố','Incident opened'],approved:['Người trực duyệt','On-call approved'],recovered:['Đã hồi phục','Recovered']};
  const gap=(s:number)=>`${Math.floor(s/60)}m ${String(s%60).padStart(2,'0')}s`;
  const headline=lead!==null&&(service
    ?(isEn?`Warned ${gap(lead)} before the ${service} SLO breach.`:`Đã cảnh báo trước ${gap(lead)} so với lúc ${service} vi phạm SLO.`)
    :(isEn?`Warned ${gap(lead)} before the SLO breach.`:`Đã cảnh báo trước ${gap(lead)} so với lúc vi phạm SLO.`));
  return <div role="status" data-testid="warning-lead" className="min-w-0 rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-900 break-words">
    {headline&&<p className="font-semibold">{headline}</p>}
    {steps.length>1&&<ol className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">{steps.map(step=><li key={step.key}>{names[step.key]?.[isEn?1:0]??step.key} · {formatVietnamStamp(step.at)}{step.secondsFromPrevious!==null?` (+${gap(step.secondsFromPrevious)})`:''}</li>)}</ol>}
  </div>;
}

export function Proposal({row,state,engine,now,isEn,memoryReview,memoryRecoveryReview,onDecided}: {row:Row,state:Row,engine:any,now:number,isEn:boolean,memoryReview:MemoryReview,memoryRecoveryReview:MemoryReview,onDecided?:()=>void}) {
  const [reason,setReason] = React.useState('');
  const p=row.proposal, images=row.review_images;
  const evidence=memoryReview(row), recovery=memoryRecoveryReview(row), memory=evidence||recovery, isMemory=p.executor_runbook==='pod-memory-limit-demo/v1';
  const timing=proposalTiming(row,now), remaining=timing.remaining??0;
  const current = row.current_revision === p.incident_revision;
  const pending=timing.reviewable && current;
  const canDecide=pending && state.canApprove && !state.decisionLoading;
  const canManual=isMemory && row.manual_recovery_available===true && Boolean(recovery) && state.canApprove && !state.decisionLoading;
  const complete=isMemory?Boolean(evidence):Boolean(images?.current_image && images?.rollback_image);
  const decision=async (choice:string,manual=false) => {
    if (!reason.trim() || (manual ? choice!=='approve'||!canManual : !canDecide||choice==='approve'&&!complete)) return;
    const mode = manual ? (isEn?'MANUAL MEMORY RECOVERY':'KHÔI PHỤC RAM THỦ CÔNG') : choice;
    const question = `${isEn?'Confirm':'Xác nhận'} ${mode}: ${p.runbook_id}\n${p.incident_id} / r${p.incident_revision}\n${reason.trim()}`
      + (manual ? (isEn?'\nApprove only the pinned 64Mi → 256Mi change. This does not establish fresh OOM evidence or its cause.'
        :'\nChỉ duyệt thay đổi đã ghim 64Mi → 256Mi. Không xác lập bằng chứng OOM mới hoặc nguyên nhân OOM.') : '');
    if (!window.confirm(question)) return;
    await engine.decideProposal(p.proposal_id,choice,reason.trim(),manual?'manual_memory_recovery':undefined);
    onDecided?.();
  };
  const items: [string, any][]=[[isEn?'Incident / revision':'Sự cố / revision',`${p.incident_id} / r${p.incident_revision}`]];
  if(isMemory)items.push(
    [isEn?'Kubernetes failure':'Nguyên nhân Kubernetes',evidence?.cause||'—'],
    [isEn?'Failed pod UID':'Pod gặp lỗi (UID)',evidence?.pod_uid],
    [isEn?'Memory limit':'Giới hạn RAM',memory?`${memory.memory_before} → ${memory.memory_after}`:'—'],
    [isEn?'Deployment / container':'Deployment / container',memory?`${memory.deployment} / ${memory.container}`:'—'],[isEn?'Image unchanged':'Image giữ nguyên',memory?.image],
    [isEn?'Recovery checks':'Điều kiện hồi phục',isEn?'Replacement ready, zero restarts, HTTP healthy for 30 seconds':'Pod mới Ready, không restart, HTTP ổn định 30 giây']);
  else items.push([isEn?'Runbook match / margin':'Mức khớp runbook / margin',`${scoreLabel('runbook',p.score,isEn?'en':'vi')} / ${p.margin}`],
    [isEn?'Current image':'Image hiện tại',images?.current_image],[isEn?'Rollback image':'Image rollback',images?.rollback_image]);
  items.push(timing.waiting?[isEn?'Waiting since':'Chờ duyệt từ',stamp(p.created_at,isEn?'en':'vi')]:[isEn?'Approval deadline':'Hạn duyệt',stamp(p.expires_at,isEn?'en':'vi')],['SHA-256',row.proposal_sha256]);
  return <Card className="p-5 space-y-4" accent={pending?'orange':'none'} data-testid="live-proposal">
    <div className="flex flex-wrap justify-between gap-3"><h3 className="font-semibold break-all">{p.runbook_id}</h3><Badge tone={row.status==='recovered'?'success':pending?'high':'neutral'}>{proposalStatusLabel(row.status,isEn?'en':'vi')}</Badge></div>
    <Facts items={items}/>
    {pending&&!timing.waiting&&<p className="text-sm font-semibold text-orange-700">{isEn?'Time remaining':'Thời gian còn lại'}: {Math.floor(remaining/60)}:{String(remaining%60).padStart(2,'0')}</p>}
    {pending&&timing.waiting&&<p className="text-sm font-semibold text-orange-700">{isEn?'Waiting for your decision · no deadline. The controller rechecks the evidence when you approve.':'Đang chờ bạn quyết định · không có hạn giờ. Khi bạn duyệt, controller kiểm tra lại bằng chứng trước khi thực thi.'}</p>}
    {row.status==='obsolete'&&<Notice>{isEn?'Closed without action: the incident or deployment changed before a decision.':'Đã đóng, không thực thi: sự cố hoặc bản triển khai đã thay đổi trước khi có quyết định.'}{row.outcome?.reason?` (${row.outcome.reason})`:''}</Notice>}
    {!current&&<Notice>{isEn?'Incident revision advanced. Reload the current incident.':'Incident đã có revision mới. Hãy tải lại incident hiện tại.'}</Notice>}
    {!complete&&<Notice>{isMemory?(isEn?'Complete pinned memory change evidence is required before approval.':'Cần đủ bằng chứng thay đổi bộ nhớ được ghim trong đề xuất trước khi duyệt.'):(isEn?'Both pinned image digests are required before approval.':'Cần đủ hai image digest được ghim trong đề xuất trước khi duyệt.')}</Notice>}
    {!state.canApprove&&<Notice>{isEn?'Read-only session: remediation.approve permission is required.':'Phiên chỉ đọc: cần quyền remediation.approve để quyết định.'}</Notice>}
    {row.approval&&<Raw value={row.approval}/>}
    {row.memory_action&&<Notice error={['blocked','escalated'].includes(row.memory_action.phase)}>{isEn?'Recovery: ':'Hồi phục: '}{row.memory_action.phase} · {row.memory_action.reason}</Notice>}
    {row.outcome&&!row.memory_action&&row.outcome.phase!=='obsolete'&&<Notice error={row.outcome.phase!=='recovered'}>{row.outcome.phase}: {row.outcome.reason}</Notice>}
    <p className="text-xs text-slate-500">{isMemory?
      (isEn?'Approve uses the normal OOM evidence policy, including freshness checks. Manual memory recovery is a separate choice and does not establish OOM cause or fresh failed-pod evidence.':'Duyệt dùng policy OOM thông thường, gồm kiểm tra tuổi bằng chứng. Khôi phục RAM thủ công là lựa chọn riêng, không xác lập nguyên nhân OOM hoặc bằng chứng Pod gặp lỗi mới.'):
      (isEn?'Approval records a human decision. The controller still checks evidence freshness, target, quarantine and recovery telemetry.':'Duyệt ghi nhận quyết định của người trực. Controller tiếp tục kiểm tra tuổi bằng chứng, target, quarantine và telemetry hồi phục.')}</p>
    <form onSubmit={e=>e.preventDefault()} className="space-y-3"><label className="block text-sm font-medium">{isEn?'Decision reason':'Lý do quyết định'}<textarea aria-label={isEn?'Decision reason':'Lý do quyết định'} value={reason} onChange={e=>setReason(e.target.value)} maxLength={2000} rows={2} className="block w-full mt-2 rounded-lg border border-slate-300 p-3"/></label><div className="flex flex-wrap gap-3"><Button disabled={!canDecide||!complete||!reason.trim()} onClick={()=>void decision('approve')}>{isEn?'Approve':'Duyệt'}</Button><Button variant="secondary" disabled={!canDecide||!reason.trim()} onClick={()=>void decision('reject')}>{isEn?'Reject':'Từ chối'}</Button>{isMemory&&row.manual_recovery_available===true&&<Button variant="secondary" disabled={!canManual||!reason.trim()} onClick={()=>void decision('approve',true)}>{isEn?'Manual memory recovery':'Khôi phục RAM thủ công'}</Button>}</div></form>
  </Card>;
}

export default function LiveApp() {
  const {locale,setLocale,isEn}=useLocale();
  const [state,setState]=React.useState<Row>(initial), [mode,setMode]=React.useState('loading');
  const [error,setError]=React.useState('');
  const [linkedIncidentId,setLinkedIncidentId]=React.useState<string|null>(null);
  const [loadedRows,setLoadedRows]=React.useState<Row[]>([]);
  const [feedReady,setFeedReady]=React.useState(false);
  const [feedUpdatedAt,setFeedUpdatedAt]=React.useState<string|null>(null);
  const [pagesLoading,setPagesLoading]=React.useState(false);
  const [pagesError,setPagesError]=React.useState('');
  const [remainingCursor,setRemainingCursor]=React.useState<string|null>(null);
  const loadedRowsRef=React.useRef<Row[]>([]);
  loadedRowsRef.current=loadedRows;
  const lastDrainedRowsRef=React.useRef<Row[]|null>(null);
  const activeDrainRef=React.useRef<AbortController|null>(null);
  const [contexts,setContexts]=React.useState<Record<string,Row>>({});
  const contextsRef=React.useRef<Record<string,Row>>({});
  contextsRef.current=contexts;
  const hydrationSessionRef=React.useRef<HydrationSession|null>(null);
  const [explanations,setExplanations]=React.useState<Record<string,ExplanationLoad>>({});
  const explanationSession=React.useRef<ExplanationSession|null>(null);
  const [overview,setOverview]=React.useState<Row|null>(null),[telemetryError,setTelemetryError]=React.useState('');
  const [risk,setRisk]=React.useState<Row|null>(null),[episodes,setEpisodes]=React.useState<{key:string,values:string[]}|null>(null);
  const [riskError,setRiskError]=React.useState(false);
  const [traceData,setTraceData]=React.useState<Record<string,Row>>({}),[traceError,setTraceError]=React.useState('');
  const traceRun=React.useRef(0);
  const [allProposals,setAllProposals]=React.useState<Row|null>(null), [watchError,setWatchError]=React.useState('');
  const actionFeedRef=React.useRef<Record<string,Row[]>>({});
  const [proposalActions,setProposalActions]=React.useState<Row[]>([]);
  const [exportHistory,setExportHistory]=React.useState<{
    key:string;
    proposals:Row[]|null;
    proposalsStatus:VerificationCompletenessState;
    actions:Row[]|null;
    actionsStatus:VerificationCompletenessState;
  }|null>(null);
  const [now,setNow]=React.useState(Date.now());
  const engine=React.useRef<any>(null), login=React.useRef<any>(null), client=React.useRef<any>(null);
  const validProposal=React.useRef<(row:Row)=>boolean>(()=>false);
  const memoryReview=React.useRef<MemoryReview>(()=>null);
  const memoryRecoveryReview=React.useRef<MemoryReview>(()=>null);
  const tokenInput=React.useRef<HTMLInputElement>(null);
  const tr=(vi:string,en:string)=>isEn?en:vi;
  const disconnect=React.useCallback(()=>{
    activeDrainRef.current?.abort();activeDrainRef.current=null;
    hydrationSessionRef.current?.controller.abort();hydrationSessionRef.current=null;
    contextsRef.current={};
    lastDrainedRowsRef.current=null;
    client.current=null; login.current?.clear();engine.current?.disconnect();
    setLoadedRows([]);setFeedReady(false);setFeedUpdatedAt(null);setPagesLoading(false);setPagesError('');setRemainingCursor(null);
    setContexts({});setEpisodes(null);
    setAllProposals(null);setLinkedIncidentId(null);
    actionFeedRef.current={};setProposalActions([]);
    setExportHistory(null);
  },[]);
  React.useEffect(()=>{
    let disposed=false;
    const callback=window.location.pathname==='/ui/callback'?window.location.href:null;
    if(callback) window.history.replaceState(null,'','/ui/');
    async function boot(){
      try{
        const [api,workspace]=await Promise.all([import(/* @vite-ignore */ clientPath),import(/* @vite-ignore */ workspacePath)]);
        if(disposed)return;
        validProposal.current=api.validProposal;
        memoryReview.current=typeof api.memoryReview==='function'?api.memoryReview:()=>null;
        memoryRecoveryReview.current=typeof api.memoryRecoveryReview==='function'?api.memoryRecoveryReview:()=>null;
        engine.current=new workspace.Workspace((s:Row)=>{if(!disposed)setState({...s});},(token:string)=>{client.current=new api.IncidentClient(token);return client.current;});
        const response=await fetch('/ui/auth-config',{cache:'no-store',credentials:'omit'});
        if(!response.ok)throw new Error('Sign-in configuration unavailable');
        const config=await response.json();if(disposed)return;
        setMode(config.mode);
        if(config.mode==='oidc'){
          login.current=new api.CognitoLogin(config);
          if(callback){
            const session=await login.current.complete(callback);if(disposed)return;
            setLinkedIncidentId(session.incidentId??null);
            await engine.current.connect(session.accessToken,{canApprove:session.canApprove,incidentId:session.incidentId});
            login.current.expireAt(session.expiresAt,disconnect);
          }
        }else if(callback)throw new Error('Invalid sign-in callback');
      }catch(e){if(!disposed)setError(e instanceof Error?e.message:'Sign-in unavailable');}
    }
    // A redirect to Cognito must retain the one-use PKCE transaction. Only the
    // explicit Disconnect/expiry path removes it; pagehide clears private data.
    const hide=()=>{client.current=null;login.current?.suspend();engine.current?.disconnect();setAllProposals(null);};
    void boot();window.addEventListener('pagehide',hide);
    return()=>{disposed=true;window.removeEventListener('pagehide',hide);disconnect();};
  },[disconnect]);
  React.useEffect(()=>{const timer=window.setInterval(()=>setNow(Date.now()),1000);return()=>clearInterval(timer);},[]);

  const readProposals=React.useCallback(async(signal?:AbortSignal)=>{
    const activeClient=client.current;
    if(!activeClient)return;
    try{
      const body=await activeClient.get('/v1/runbook-proposals?limit=100',signal);
      if(signal?.aborted || activeClient!==client.current)return;
      if(!Array.isArray(body.items)||typeof body.has_more!=='boolean'||body.items.some((row:Row)=>!validProposal.current(row)))throw new Error('Invalid proposal feed');
      setAllProposals(body);setWatchError('');
    }catch(e:any){
      if(signal?.aborted || e?.name==='AbortError' || activeClient!==client.current)return;
      if(e.status===401||e.status===403)disconnect();else setWatchError(e.message);
    }
  },[disconnect]);

  React.useEffect(()=>{
    if(!state.session){client.current=null;setAllProposals(null);setWatchError('');return;}
    const controller=new AbortController();
    void readProposals(controller.signal);
    const poll=setInterval(()=>void readProposals(controller.signal),10000);
    const listPoll=setInterval(()=>void engine.current?.loadList(),30000);
    return()=>{controller.abort();clearInterval(poll);clearInterval(listPoll);};
  },[state.session,readProposals]);

  React.useEffect(()=>{
    const activeClient=client.current;
    if(!state.session||!activeClient||!allProposals)return;
    const controller=new AbortController();
    const pending=new Map<string,Row>();
    for(const row of allProposals.items){
      const proposal=row.proposal;
      if(proposal.executor_runbook!=='payment-rollback-known-good/v1'||!['approved','consumed','engineer'].includes(row.status)
        ||row.approval?.decision!=='approve')continue;
      const key=explanationKey(proposal.incident_id,proposal.incident_revision);
      if(!actionFeedRef.current[key]?.some(action=>['recovered','blocked','escalated'].includes(action.phase))){
        pending.set(key,proposal);
      }
    }
    const entries=[...pending.entries()];
    async function collect(){
      for(let offset=0;offset<entries.length;offset+=4){
        if(controller.signal.aborted||activeClient!==client.current)return;
        const batch=entries.slice(offset,offset+4);
        const responses=await Promise.allSettled(batch.map(([,p])=>
          activeClient.actions(p.incident_id,p.incident_revision,null,controller.signal)));
        if(controller.signal.aborted||activeClient!==client.current)return;
        responses.forEach((response,index)=>{
          if(response.status==='fulfilled'){
            const [key,proposal]=batch[index];
            actionFeedRef.current[key]=response.value.items.filter((item:Row)=>item.incident_revision===proposal.incident_revision);
          }
        });
        setProposalActions(Object.values(actionFeedRef.current).flat());
      }
    }
    void collect();
    return()=>controller.abort();
  },[allProposals,state.session]);

  // Drain all remaining pages from GET /v1/incidents (which returns rows in ascending
  // created_at order) before exposing the merged dataset so newest incidents are never missed.
  React.useEffect(()=>{
    if(!state.session){
      activeDrainRef.current?.abort();activeDrainRef.current=null;
      lastDrainedRowsRef.current=null;
      setLoadedRows([]);setFeedReady(false);setFeedUpdatedAt(null);setPagesLoading(false);setPagesError('');setRemainingCursor(null);
      return;
    }
    const wsState=engine.current?.state;
    if(!wsState || state.listLoading || state.listError || !state.updatedAt) return;
    if(wsState.rows === lastDrainedRowsRef.current) return;
    lastDrainedRowsRef.current=wsState.rows;
    const activeClient=client.current;
    if(!activeClient) return;
    const firstRows:Row[]=wsState.rows||[];
    const initialCursor:string|null=wsState.nextCursor??null;
    const updatedAt:string=state.updatedAt;
    const filters:Row=wsState.filters||{};
    activeDrainRef.current?.abort();
    if(!initialCursor){
      activeDrainRef.current=null;
      setLoadedRows(mergeIncidentRows(firstRows,[]));
      setRemainingCursor(null);
      setPagesError('');
      setPagesLoading(false);
      setFeedReady(true);
      setFeedUpdatedAt(updatedAt);
      return;
    }
    const controller=new AbortController();
    activeDrainRef.current=controller;
    setPagesLoading(true);
    setPagesError('');
    const drain=async()=>{
      const collected:Row[]=[...firstRows];
      const seenCursors=new Set<string>();
      let cursor:string|null=initialCursor;
      let pageCount=1;
      try{
        while(cursor && pageCount<MAX_INCIDENT_PAGES && !seenCursors.has(cursor)){
          seenCursors.add(cursor);
          const query: URLSearchParams=new URLSearchParams({limit:'100',cursor});
          if(filters.state) query.set('state',filters.state);
          if(filters.service) query.set('service',filters.service);
          const body: Row=await activeClient.get(`/v1/incidents?${query}`,controller.signal);
          if(controller.signal.aborted || activeClient!==client.current) return;
          if(!validIncidentPage(body)) throw new Error('Invalid incident page response');
          collected.push(...body.items);
          cursor=body.next_cursor;
          pageCount+=1;
        }
        if(controller.signal.aborted || activeClient!==client.current) return;
        setLoadedRows(mergeIncidentRows(collected,[]));
        setRemainingCursor(cursor && !seenCursors.has(cursor) ? cursor : null);
        setPagesError('');
        setFeedReady(true);
        setFeedUpdatedAt(updatedAt);
      }catch(e:any){
        if(controller.signal.aborted || e?.name==='AbortError' || activeClient!==client.current) return;
        if(e.status===401 || (e.status===403 && e.code==='insufficient_scope')){disconnect();return;}
        setLoadedRows(mergeIncidentRows(collected,[]));
        setRemainingCursor(cursor);
        setPagesError(e.message||'Could not load all incident pages');
        setFeedReady(true);
        setFeedUpdatedAt(updatedAt);
      }finally{
        if(activeDrainRef.current===controller){activeDrainRef.current=null;setPagesLoading(false);}
      }
    };
    void drain();
  },[state.session,state.listLoading,state.listError,state.updatedAt,state.rows,state.nextCursor,disconnect]);

  const loadMorePages=React.useCallback(async()=>{
    const activeClient=client.current;
    const startCursor=remainingCursor;
    if(!activeClient || !startCursor || pagesLoading) return;
    const filters:Row=engine.current?.state.filters||{};
    activeDrainRef.current?.abort();
    const controller=new AbortController();
    activeDrainRef.current=controller;
    setPagesLoading(true);
    setPagesError('');
    const collected:Row[]=[];
    const seenCursors=new Set<string>();
    let cursor:string|null=startCursor;
    let pageCount=0;
    try{
      while(cursor && pageCount<MAX_INCIDENT_PAGES && !seenCursors.has(cursor)){
        seenCursors.add(cursor);
        const query: URLSearchParams=new URLSearchParams({limit:'100',cursor});
        if(filters.state) query.set('state',filters.state);
        if(filters.service) query.set('service',filters.service);
        const body: Row=await activeClient.get(`/v1/incidents?${query}`,controller.signal);
        if(controller.signal.aborted || activeClient!==client.current) return;
        if(!validIncidentPage(body)) throw new Error('Invalid incident page response');
        collected.push(...body.items);
        cursor=body.next_cursor;
        pageCount+=1;
      }
      if(controller.signal.aborted || activeClient!==client.current) return;
      setLoadedRows(old=>mergeIncidentRows(old,collected));
      setRemainingCursor(cursor && !seenCursors.has(cursor) ? cursor : null);
      setPagesError('');
    }catch(e:any){
      if(controller.signal.aborted || e?.name==='AbortError' || activeClient!==client.current) return;
      if(e.status===401 || (e.status===403 && e.code==='insufficient_scope')){disconnect();return;}
      if(collected.length) setLoadedRows(old=>mergeIncidentRows(old,collected));
      setRemainingCursor(cursor);
      setPagesError(e.message||'Could not load additional incident pages');
    }finally{
      if(activeDrainRef.current===controller){activeDrainRef.current=null;setPagesLoading(false);}
    }
  },[remainingCursor,pagesLoading,disconnect]);

  // Hydrate incident contexts in the background so list rows display recorded root_cause_ranking
  // scores and suspected services instead of falling back to abstained/unconcluded placeholders.
  React.useEffect(()=>{
    if(!state.session){
      hydrationSessionRef.current?.controller.abort();
      hydrationSessionRef.current=null;
      return;
    }
    const session={controller:new AbortController(),inFlight:new Set<string>()};
    hydrationSessionRef.current=session;
    return()=>{
      session.controller.abort();
      if(hydrationSessionRef.current===session) hydrationSessionRef.current=null;
    };
  },[state.session]);

  React.useEffect(()=>{
    const activeClient=client.current;
    const session=hydrationSessionRef.current;
    if(!state.session || !activeClient || !session || !loadedRows.length) return;
    const pending=contextsToHydrate(loadedRows,contextsRef.current,session.inFlight,CONTEXT_HYDRATE_LIMIT);
    if(!pending.length) return;
    const pendingKeys=pending.map(row=>explanationKey(row.incident_id,row.revision));
    pendingKeys.forEach(key=>session.inFlight.add(key));
    const {controller:{signal},inFlight}=session;
    const isCurrent=()=>!signal.aborted && hydrationSessionRef.current===session && activeClient===client.current;
    let cursorIndex=0;
    const worker=async()=>{
      while(isCurrent()){
        const index=cursorIndex++;
        const row=pending[index];
        if(!row) return;
        const key=pendingKeys[index];
        let keepBlocked=false;
        try{
          const envelope=await activeClient.context(row.incident_id,row.revision,0,signal);
          if(!isCurrent()) return;
          if(envelope?.incident_id && Number.isSafeInteger(envelope.revision) && envelope.revision>=1
            && !(contextsRef.current[envelope.incident_id]?.revision>=envelope.revision)){
            contextsRef.current={...contextsRef.current,[envelope.incident_id]:envelope};
            setContexts(old=>old[envelope.incident_id]?.revision>=envelope.revision?old:{...old,[envelope.incident_id]:envelope});
          }
        }catch(e:any){
          if(!isCurrent() || e?.name==='AbortError') return;
          if(e?.status===401 || (e?.status===403 && e?.code==='insufficient_scope')){disconnect();return;}
          const retryable=e?.status===undefined || e?.status===0 || e?.status===429 || e?.status>=500;
          if(!retryable) keepBlocked=true;
        }finally{
          if(!keepBlocked) inFlight.delete(key);
        }
      }
    };
    const count=Math.min(CONTEXT_HYDRATE_CONCURRENCY,pending.length);
    void Promise.all(Array.from({length:count},()=>worker())).finally(()=>{
      for(let i=cursorIndex;i<pendingKeys.length;i++) inFlight.delete(pendingKeys[i]);
    });
  },[state.session,loadedRows,feedUpdatedAt,disconnect]);

  React.useEffect(()=>{
    if (!state.session) {
      setExplanations({});
      return;
    }
    const session={controller:new AbortController(),seen:new Set<string>(),requested:new Set<string>(),hasFeed:false};
    explanationSession.current=session;
    return ()=>{
      session.controller.abort();
      explanationSession.current=null;
    };
  },[state.session]);

  const loadExplanation=React.useCallback(async(id:string,revision:number,detail?:Row)=>{
    const activeClient=client.current;
    const session=explanationSession.current;
    const key=explanationKey(id,revision);
    const isRecovered=()=>loadedRowsRef.current.find((row:Row)=>row.incident_id===id)?.state==='recovered';
    if (!activeClient || !session || session.requested.has(key) || isRecovered() || detail?.payload?.state==='recovered') return;

    const signal=session.controller.signal;
    const current=()=>!signal.aborted && activeClient===client.current && engine.current?.state.session;
    session.requested.add(key);
    setExplanations(previous=>({...previous,[key]:{aiExplanationStatus:'loading'}}));
    try {
      const cached=contextsRef.current[id];
      const context=detail??(cached?.revision===revision?cached:await activeClient.context(id,revision,0,signal));
      if (!current()) return;
      setContexts(old=>old[id]?.revision>=context.revision?old:{...old,[id]:context});
      if (context.payload?.state==='recovered' || isRecovered()) {
        session.requested.delete(key);
        setExplanations(previous=>{
          const next={...previous};
          delete next[key];
          return next;
        });
        return;
      }
      const evidenceIds=(context.payload?.evidence||[]).map((item:Row)=>item.id);
      const response=await activeClient.explanation(id,revision,evidenceIds,signal);
      if (!current()) return;
      const aiExplanation=mapExplanation(response);
      setExplanations(previous=>({...previous,[key]:{aiExplanationStatus:'ready',aiExplanation}}));
    } catch (failure) {
      if (!current()) return;
      const error=failure as Error & {status?:number;code?:string};
      if (error.status===401 || (error.status===403 && error.code==='insufficient_scope')) {
        engine.current.disconnect(error.message);
        return;
      }
      setExplanations(previous=>({...previous,[key]:{aiExplanationStatus:'error',aiExplanationError:error.message}}));
    }
  },[]);

  const detail=state.detail, selectedId=detail?.incident_id, revision=detail?.revision;
  React.useEffect(()=>{
    if (!selectedId || !revision) return;
    void engine.current.loadProposals();
    void engine.current.loadActions();
    void loadExplanation(selectedId,revision,engine.current.state.detail);
  },[selectedId,revision,loadExplanation]);

  // Read-only incident-scoped proposal & action history for offline verification export
  // (retains earlier revisions <= current revision without mutating server or workspace state).
  React.useEffect(()=>{
    const activeClient=client.current;
    if(!state.session||!activeClient||!selectedId||!revision){
      setExportHistory(null);
      return;
    }
    const key=explanationKey(selectedId,revision);
    const controller=new AbortController();
    const isCurrent=()=>!controller.signal.aborted&&activeClient===client.current
      &&engine.current?.state.detail?.incident_id===selectedId
      &&engine.current?.state.detail?.revision===revision;
    setExportHistory({key,proposals:null,proposalsStatus:'loading',actions:null,actionsStatus:'loading'});

    const loadExportProposals=async()=>{
      try{
        const body=await activeClient.get(`/v1/runbook-proposals?incident_id=${encodeURIComponent(selectedId)}&limit=100`,controller.signal);
        if(!isCurrent())return;
        if(!Array.isArray(body?.items)||typeof body.has_more!=='boolean'
          ||body.items.some((row:Row)=>!validProposal.current(row)||row.proposal.incident_id!==selectedId)){
          throw new Error('Invalid proposal history');
        }
        const scoped=body.items.filter((row:Row)=>
          Number.isSafeInteger(row.proposal.incident_revision)
          &&row.proposal.incident_revision>=1
          &&row.proposal.incident_revision<=revision);
        setExportHistory(prev=>prev?.key===key?{...prev,proposals:scoped,proposalsStatus:body.has_more?'partial':'complete'}:prev);
      }catch(e:any){
        if(!isCurrent()||e?.name==='AbortError')return;
        if(e?.status===401||(e?.status===403&&e?.code==='insufficient_scope')){disconnect();return;}
        setExportHistory(prev=>prev?.key===key?{...prev,proposals:null,proposalsStatus:'unavailable'}:prev);
      }
    };

    const loadExportActions=async()=>{
      const byId=new Map<string,Row>();
      const seenCursors=new Set<string>();
      let cursor:string|null=null;
      let pages=0;
      try{
        do{
          if(cursor){
            if(seenCursors.has(cursor))break;
            seenCursors.add(cursor);
          }
          const body: Row=await activeClient.actions(selectedId,revision,cursor,controller.signal);
          if(!isCurrent())return;
          for(const item of body.items){
            if(item?.incident_id!==selectedId)continue;
            const existing=byId.get(item.action_id);
            if(!existing||existing.action_revision<=item.action_revision)byId.set(item.action_id,item);
          }
          cursor=body.next_cursor;
          pages+=1;
        }while(cursor&&pages<MAX_ACTION_PAGES&&!seenCursors.has(cursor));
        if(!isCurrent())return;
        setExportHistory(prev=>prev?.key===key?{...prev,actions:[...byId.values()],actionsStatus:cursor?'partial':'complete'}:prev);
      }catch(e:any){
        if(!isCurrent()||e?.name==='AbortError')return;
        if(e?.status===401||(e?.status===403&&e?.code==='insufficient_scope')){disconnect();return;}
        setExportHistory(prev=>prev?.key===key?{
          ...prev,
          actions:byId.size?[...byId.values()]:null,
          actionsStatus:byId.size?'partial':'unavailable',
        }:prev);
      }
    };

    void loadExportProposals();
    void loadExportActions();
    return()=>controller.abort();
  },[state.session,selectedId,revision,disconnect]);

  React.useEffect(()=>{
    if (!state.session || !selectedId || !revision || state.detailLoading || state.decisionLoading) return;
    const latest=loadedRows.find((row:Row)=>row.incident_id===selectedId);
    if (latest && latest.revision>revision) void engine.current?.select(selectedId);
  },[state.session,selectedId,revision,state.detailLoading,state.decisionLoading,loadedRows]);

  React.useEffect(()=>{
    if (!state.session || !selectedId || !revision || state.proposals===null || state.proposalsLoading || state.decisionLoading || state.proposalsError) return;
    const known=new Set((state.proposals||[]).map((row:Row)=>row.proposal.proposal_id));
    const hasMissing=(allProposals?.items||[]).some((row:Row)=>
      row.proposal.incident_id===selectedId && row.proposal.incident_revision===revision && !known.has(row.proposal.proposal_id));
    if (hasMissing) void engine.current?.loadProposals();
  },[state.session,selectedId,revision,state.proposals,state.proposalsLoading,state.decisionLoading,state.proposalsError,allProposals]);

  React.useEffect(()=>{
    const session=explanationSession.current;
    if (!session || !feedReady || pagesLoading || state.listLoading || state.listError || !feedUpdatedAt) return;
    const rows:Row[]=loadedRows;
    const unseen=rows.filter(row=>!session.seen.has(row.incident_id));
    rows.forEach(row=>session.seen.add(row.incident_id));
    if (!session.hasFeed) {
      session.hasFeed=true;
      return;
    }
    const newest=unseen.filter(row=>row.state!=='recovered').sort((left,right)=>
      incidentTime(right.detected_at,right.started_at)-incidentTime(left.detected_at,left.started_at)||
      left.incident_id.localeCompare(right.incident_id))[0];
    if (newest) void loadExplanation(newest.incident_id,newest.revision);
  },[loadedRows,feedReady,pagesLoading,state.listLoading,state.listError,feedUpdatedAt,loadExplanation]);

  React.useEffect(()=>{
    if(!state.session){setContexts({});setOverview(null);setTelemetryError('');setTraceData({});setTraceError('');traceRun.current++;return;}
    let cancelled=false;const abort=new AbortController();const activeClient=client.current;
    const read=async()=>{
      try{const value=await activeClient.get('/v1/observability/overview',abort.signal,{timeoutMs:30000});if(value.schema_version!=='live-observability/v1'||!Array.isArray(value.services))throw new Error('Invalid telemetry response');if(!cancelled){setOverview(value);setTelemetryError(value.unavailable?.length?'Some telemetry sources are unavailable':'');}}
      catch(e:any){if(cancelled)return;if(e.status===401||e.status===403)disconnect();else{setOverview(null);setTelemetryError(e.message);}}
    };
    void read();const timer=setInterval(()=>void read(),30000);
    return()=>{cancelled=true;abort.abort();clearInterval(timer);};
  },[state.session,disconnect]);
  React.useEffect(()=>{
    // Early warning: keep source failures distinct from a normal forecast.
    if(!state.session){setRisk(null);setRiskError(false);return;}
    let cancelled=false;const abort=new AbortController();const activeClient=client.current;
    const read=async()=>{
      try{
        const value=await activeClient.get('/v1/observability/risk',abort.signal,{timeoutMs:15000});
        if(cancelled||activeClient!==client.current)return;
        if(value?.schema_version!=='live-risk/v1'||!value.services||typeof value.services!=='object'||Array.isArray(value.services))throw new Error('Invalid forecast response');
        setRisk(value);setRiskError(false);
      }catch(e:any){
        if(cancelled||activeClient!==client.current)return;
        if(e.status===401||e.status===403){disconnect();return;}
        setRisk(null);setRiskError(true);
      }
    };
    void read();const timer=setInterval(()=>void read(),15000);
    return()=>{cancelled=true;abort.abort();clearInterval(timer);};
  },[state.session,disconnect]);
  const detailPayload=state.detail?.payload;
  const leadService=detailPayload?.root_cause_ranking?.[0]?.service as string|undefined;
  // Verified SLO onset evidence from the incident worker (never detected_at, first_anomaly_at or risk score).
  const onsetRecord=state.detail?verifiedSloOnset(detailPayload?.evidence,leadService):null;
  const episodeKey=state.session&&selectedId&&onsetRecord?JSON.stringify([selectedId,onsetRecord.service,onsetRecord.observedAt]):null;
  React.useEffect(()=>{
    if(!state.session||!episodeKey||!onsetRecord){setEpisodes(null);return;}
    const activeClient=client.current;
    if(!activeClient){setEpisodes(null);return;}
    const {service,observedAt}=onsetRecord;
    const onset=Math.floor(Date.parse(observedAt)/1000);
    setEpisodes(previous=>previous?.key===episodeKey?previous:null);
    let cancelled=false;const abort=new AbortController();
    const query=new URLSearchParams({service,start:String(Math.max(0,onset-1800)),end:String(onset)});
    activeClient.get('/v1/observability/risk/episodes?'+query,abort.signal,{timeoutMs:15000})
      .then((value:Row)=>{
        if(cancelled||abort.signal.aborted||activeClient!==client.current)return;
        if(value?.service!==undefined&&value.service!==service){setEpisodes(null);return;}
        setEpisodes({key:episodeKey,values:Array.isArray(value?.episodes)?value.episodes:[]});
      })
      .catch(()=>{if(!cancelled&&!abort.signal.aborted&&activeClient===client.current)setEpisodes(null);});
    return()=>{cancelled=true;abort.abort();};
  },[state.session,episodeKey]);
  const loadTraces=React.useCallback(async(recent=false)=>{
    const value=engine.current?.state.detail,active=client.current;if(!value||!active)return;
    const run=++traceRun.current,id=value.incident_id,rev=value.revision;
    const current=()=>run===traceRun.current&&active===client.current&&engine.current?.state.detail?.incident_id===id&&engine.current?.state.detail?.revision===rev;
    try{
      // The incident worker keeps an immutable copy of each trace (source_ref); Jaeger only holds recent ones.
      const refs=new Map<string,string>();(value.payload.evidence||[]).filter((e:Row)=>e.type==='trace').forEach((e:Row)=>{const trace=/^Trace ([0-9a-f]{32}): /.exec(e.fact)?.[1];if(trace&&!refs.get(trace))refs.set(trace,typeof e.source_ref==='string'&&/^artifact:\/\/raw\/[0-9a-f]{64}\.json$/.test(e.source_ref)?e.source_ref:'');});
      const ids=[...refs.keys()].slice(0,3);
      let result:Row={items:[],association:'recorded'};
      if(!recent&&ids.length){
        const replies=await Promise.allSettled(ids.map(trace=>active.get('/v1/observability/traces/'+trace+(refs.get(trace)?'?ref='+encodeURIComponent(refs.get(trace)!):''))));
        result.items=replies.flatMap(r=>r.status==='fulfilled'?r.value.items:[]);
      }
      if(!result.items.length){
        const query=new URLSearchParams({service:'checkout-service'});
        if(!recent){const at=Date.parse(value.payload.detected_at);query.set('start',String(Math.max(0,(at-600000)*1000)));query.set('end',String(Math.min(Date.now(),at+1200000)*1000));}
        result=await active.get('/v1/observability/trace-search?'+query);
      }
      if(!Array.isArray(result.items))throw new Error('Invalid trace response');result.items.forEach((item:Row)=>traceRecord(item,result.association,false));
      if(current()){setTraceData(old=>({...old,[id]:result}));setTraceError(result.items.length?'':'No trace data retained for this time window');}
    }catch(e:any){if(current()){setTraceError(e.message);setTraceData(old=>({...old,[id]:{items:[],association:recent?'recent':'window'}}));}}
  },[]);
  React.useEffect(()=>{if(!detail)return;setContexts(old=>({...old,[detail.incident_id]:detail}));void loadTraces();return()=>{traceRun.current++;};},[selectedId,revision,loadTraces]);
  const traces=React.useMemo(()=>Object.fromEntries(Object.entries(traceData).map(([id,result])=>[id,result.items.map((item:Row)=>traceRecord(item,result.association,isEn))])),[traceData,isEn]);
  const proposals=React.useMemo(()=>[...new Map([...(allProposals?.items||[]),...(state.proposals||[])].map((row:Row)=>[row.proposal.proposal_id,row])).values()] as Row[],[allProposals,state.proposals]);
  const actions=React.useMemo(()=>{
    const latest=new Map<string,Row>();
    for(const action of [...proposalActions,...(state.actions?.items||[])]){
      if(!latest.has(action.action_id)||latest.get(action.action_id)!.action_revision<=action.action_revision){
        latest.set(action.action_id,action);
      }
    }
    return [...latest.values()];
  },[proposalActions,state.actions]);
  const data=React.useMemo(()=>{
    const rows=detail && !loadedRows.some(row=>row.incident_id===detail.incident_id)
      ? [...loadedRows,{...detail.payload,revision:detail.revision}]
      : loadedRows;
    return dataset(rows,contexts,overview,traces,proposals,actions,isEn,explanations);
  },[loadedRows,detail,contexts,overview,traces,proposals,actions,isEn,explanations]);
  const selectedExplanation=selectedId&&revision?explanations[explanationKey(selectedId,revision)]:undefined;
  const select=React.useCallback((id:string)=>{
    const wsState=engine.current?.state;
    const latest=loadedRowsRef.current.find((row:Row)=>row.incident_id===id);
    const staleDetail=Boolean(latest && wsState?.detail && wsState.detail.revision<latest.revision);
    if(wsState?.selected!==id||!wsState?.detail||staleDetail)void engine.current?.select(id);
  },[]);
  const incidentFromLink=new URLSearchParams(window.location.hash.slice(1)).get('incident');
  const requestedIncidentId=incidentFromLink && incidentFromLink.length<=256 ? incidentFromLink : null;
  const gate=<Card className="p-6 sm:p-10 max-w-2xl mx-auto mt-8 space-y-5"><h2 className="text-xl font-semibold">{tr('Kết nối workspace vận hành','Connect to your operator workspace')}</h2><p className="text-sm text-slate-500">{tr('Đăng nhập để xem dashboard, trace waterfall và service map bằng dữ liệu thật.','Sign in for live dashboards, trace waterfalls and the service map.')}</p>{mode==='oidc'&&<Button onClick={async()=>{try{setLocale(locale);window.location.assign(await login.current.begin(requestedIncidentId));}catch(e:any){setError(e.message);}}}><LogIn className="h-4 w-4"/>{tr('Đăng nhập Cognito','Sign in with Cognito')}</Button>}{mode==='manual'&&<form className="flex flex-wrap gap-3" onSubmit={async e=>{e.preventDefault();const input=tokenInput.current;if(!input?.value)return;const value=input.value;input.value='';setLinkedIncidentId(requestedIncidentId);await engine.current.connect(value,{incidentId:requestedIncidentId});}}><input ref={tokenInput} type="password" autoComplete="off" aria-label="API access token" className="rounded-lg border px-3 py-2"/><Button type="submit">{tr('Kết nối','Connect')}</Button></form>}{mode==='loading'&&<p role="status">{tr('Đang kiểm tra đăng nhập…','Checking sign-in…')}</p>}{mode==='unavailable'&&<Notice error>{tr('Đăng nhập chưa được cấu hình.','Sign-in is not configured.')}</Notice>}<a href="/ui/demo/" className="text-sm text-orange-700 underline block">{tr('Mở giao diện mô phỏng gốc','Open the original simulation')}</a></Card>;
  const review=<div className="min-w-0 space-y-4"><div className="flex flex-wrap gap-3 justify-between"><h2 className="font-semibold">{tr('Duyệt proposal theo revision thật','Review the actual revision-bound proposal')}</h2><Button size="sm" variant="secondary" disabled={state.proposalsLoading||state.decisionLoading||!detail} onClick={()=>void engine.current.loadProposals()}>{tr('Tải lại đề xuất','Reload proposals')}</Button></div>{state.proposalsError&&<Notice error>{state.proposalsError.message} · {tr('Tải lại để xác minh kết quả trước khi quyết định tiếp.','Reload to verify the outcome before another decision.')}</Notice>}{state.proposalsLoading&&<p>{tr('Đang tải…','Loading…')}</p>}{state.proposals?.length===0&&<Notice>{tr('Revision này không có proposal để duyệt.','No proposal for this revision.')}</Notice>}{state.proposals?.map((row:Row)=><Proposal key={row.proposal.proposal_id} row={row} state={state} engine={engine.current} now={now} isEn={isEn} memoryReview={memoryReview.current} memoryRecoveryReview={memoryRecoveryReview.current} onDecided={()=>void readProposals()}/>)}</div>;
  const journal=<Card className="p-5 space-y-3"><h3 className="font-semibold">{tr('Nhật ký thực thi / Giải thích','Execution journal / Explanation')}</h3>{state.actionsError&&<Notice error>{state.actionsError.message}</Notice>}{state.actions?.items.map((item:Row)=><details key={item.action_id}><summary className="min-w-0 cursor-pointer text-sm break-all">{item.phase} · {item.action_id}</summary><Raw value={item}/></details>)}{selectedExplanation?.aiExplanationStatus==='ready'&&<p className="min-w-0 whitespace-pre-wrap text-sm break-words [overflow-wrap:anywhere]">{selectedExplanation.aiExplanation.summary}</p>}{selectedExplanation?.aiExplanationStatus==='error'&&<Notice error>{selectedExplanation.aiExplanationError}</Notice>}</Card>;
  const lead=episodeKey&&episodes?.key===episodeKey&&onsetRecord?warningLead(episodes.values,onsetRecord.observedAt):null;
  const recoveredAt=(state.proposals??[]).map((r:Row)=>r.final?.phase==='recovered'?r.final.recorded_at:null).find(Boolean)??null;
  const approvedAt=(state.proposals??[]).map((r:Row)=>r.approval?.decision==='approve'?r.approval.approved_at:null).find(Boolean)??null;
  const steps=state.detail&&lead!==null&&onsetRecord?incidentTimeline({warning:new Date(Date.parse(onsetRecord.observedAt)-lead*1000).toISOString().replace('.000Z','Z'),
    breach:onsetRecord.observedAt,incident:detailPayload?.detected_at??null,approved:approvedAt,recovered:recoveredAt}):[];
  const notices=<div className="space-y-3 mb-5">{state.session&&<RiskBanner cards={riskCards(risk,now)} isEn={isEn} loading={risk===null&&!riskError} unavailable={riskError}/>}{state.detail&&<WarningLead lead={lead} steps={steps} service={onsetRecord?.service} isEn={isEn}/>}{error&&<Notice error>{error}</Notice>}{state.notice&&<Notice error>{state.notice}</Notice>}{state.listError&&<Notice error>{state.listError.message}</Notice>}{pagesError&&<Notice error>{pagesError}</Notice>}{watchError&&<Notice error>{watchError}</Notice>}{telemetryError&&<Notice error>{telemetryError}</Notice>}{traceError&&state.session&&<Notice>{tr('Trace: ','Trace: ')}{traceError}</Notice>}{state.session&&<p className="text-xs text-slate-500">{tr('Telemetry từ Prometheus; incident trong feed đã tải. Cạnh trace theo span đã ghi nhận.','Telemetry from Prometheus; incidents from loaded feed. Trace edges follow recorded spans.')} {overview?.as_of&&`${tr('Đo lúc','Observed')} ${stamp(overview.as_of,locale)}`}{pagesLoading&&` · ${tr('Đang tải toàn bộ incident…','Loading all incidents…')}`}{remainingCursor&&!pagesLoading&&<Button size="sm" variant="ghost" onClick={()=>void loadMorePages()}>{tr('Tải thêm incident','Load more incidents')}</Button>}</p>}</div>;
  const activeExportKey=selectedId&&revision?explanationKey(selectedId,revision):null;
  const activeExportHistory=activeExportKey&&exportHistory?.key===activeExportKey?exportHistory:null;
  const verificationCompleteness:VerificationCompleteness=React.useMemo(()=>{
    const detailStatus:VerificationCompletenessState=state.detailLoading?'loading':selectedId&&revision?'complete':'unavailable';
    if(!selectedId||!revision||detailStatus!=='complete'){
      return {detail:detailStatus,proposals:detailStatus==='loading'?'loading':'unavailable',actions:detailStatus==='loading'?'loading':'unavailable'};
    }
    return {
      detail:'complete',
      proposals:activeExportHistory?.proposalsStatus??'loading',
      actions:activeExportHistory?.actionsStatus??'loading',
    };
  },[state.detailLoading,selectedId,revision,activeExportHistory]);
  return <App live={{...data,connected:state.session,selectedId:state.selected||'',linkedIncidentId,onSelect:select,gate,
    header:state.session?<Button size="sm" variant="ghost" onClick={disconnect}><LogOut className="h-4 w-4"/>{tr('Ngắt kết nối','Disconnect')}</Button>:null,
    notice:notices,reviewPanel:review,journal,trend:data.trend,
    onRefresh:()=>{void engine.current?.loadList();void readProposals();if(detail)void engine.current.select(detail.incident_id);},onRecentTraces:()=>void loadTraces(true),
    verificationCompleteness,
    buildVerificationRecord:(incident,remediation)=>{
      const key=explanationKey(incident.id,incident.revision);
      const exactDetail=detail?.incident_id===incident.id&&detail?.revision===incident.revision?detail:null;
      const history=exportHistory?.key===key?exportHistory:null;
      const detailStatus:VerificationCompletenessState=state.detailLoading&&state.selected===incident.id
        ?'loading'
        :exactDetail?'complete':'unavailable';
      const completeness:VerificationCompleteness={
        detail:detailStatus,
        proposals:exactDetail?(history?.proposalsStatus??'unavailable'):detailStatus==='loading'?'loading':'unavailable',
        actions:exactDetail?(history?.actionsStatus??'unavailable'):detailStatus==='loading'?'loading':'unavailable',
      };
      return recordFromIncident({
        sourceMode:'live',
        locale:isEn?'en':'vi',
        incident,
        remediation,
        detail:exactDetail,
        proposals:history?.proposals??null,
        actions:history?.actions??null,
        completeness,
        environment:overview?.environment,
        warningLeadSec:lead,
        warningService:onsetRecord?.service,
      }) as any;
    }}}/>;
}
