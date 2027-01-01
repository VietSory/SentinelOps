import {rcaReasonLabel} from './verificationExport';
import {formatNumber, formatVietnamClock, formatVietnamStamp} from '@/lib/utils';
import type {AiExplanation, Incident, RemediationProposal, RemediationStep, ServiceHealthOverview, ServiceName, TraceRecord, TraceSpan} from '@/types/sentinelops';
import {memoryIncident} from './demoLogic';
type Row=Record<string,any>;
export const number=(v:any):number=>typeof v==='number'&&Number.isFinite(v)?v:Number.NaN;
const names:Record<string,ServiceName>={'checkout-service':'Checkout','payment-service':'Payment','inventory-service':'Inventory'};
const when=(at:number)=>formatVietnamClock(at*1000);

export type ExplanationLoad =
  | {aiExplanationStatus:'loading'}
  | {aiExplanationStatus:'ready'; aiExplanation:AiExplanation}
  | {aiExplanationStatus:'error'; aiExplanationError:string};

export const explanationKey=(id:string,revision:number)=>JSON.stringify([id,revision]);

export function mapExplanation(response:Row|null|undefined):AiExplanation {
  const payload=response?.payload;
  const root=payload?.root_cause;
  if (!response || payload?.schema_version!=='2.0' || !root ||
      typeof response.fallback!=='boolean' || typeof response.provider!=='string' || !response.provider ||
      typeof response.generated_at!=='string' || !Number.isFinite(Date.parse(response.generated_at)) ||
      !Number.isSafeInteger(response.revision) || response.revision<1 ||
      (root.service!==null && typeof root.service!=='string') ||
      (root.score!=null && (!Number.isFinite(root.score) || root.score<0 || root.score>1)) ||
      typeof root.explanation!=='string' || typeof payload.summary!=='string' ||
      !Array.isArray(root.evidence_refs) || root.evidence_refs.some((ref:unknown)=>typeof ref!=='string')) {
    throw new Error('Invalid RCA explanation response');
  }
  return {
    state:response.fallback?'fallback':root.service===null?'abstained':'ai',
    provider:response.provider,generatedAt:response.generated_at,revision:response.revision,
    service:root.service,score:root.score??null,narrative:root.explanation,
    summary:payload.summary,evidenceRefs:root.evidence_refs,
  };
}

export function incidentTime(detectedAt:string,startedAt?:string):number {
  const detected=Date.parse(detectedAt);
  const started=Date.parse(startedAt??'');
  if (Number.isFinite(detected)) return detected;
  return Number.isFinite(started)?started:Number.NEGATIVE_INFINITY;
}
// Lifecycle timings in minutes from recorded clocks only. MTTD runs from the verified SLO onset to the
// incident opening, MTTI from opening to RCA_READY and MTTR from opening to RECOVERED. An escalated incident
// that recovers naturally goes straight to CLOSED with state recovered, so that CLOSED clock ends MTTR.
// A missing clock stays NaN (MTTR null), so no value is inferred.
export function incidentTimings(detectedAt:string,state:string,evidence:Row[],events:Row[]):{mttd:number;mtti:number;mttr:number|null} {
  const earliest=(values:number[])=>{const finite=values.filter(Number.isFinite);return finite.length?Math.min(...finite):Number.NaN;};
  const onset=earliest(evidence.filter(e=>e?.type==='timeline'&&typeof e.fact==='string'&&e.fact.startsWith('Verified SLO onset '))
    .map(e=>Date.parse(e.observed_at)));
  const stage=(name:string)=>earliest(events.filter(e=>e?.lifecycle_stage===name).map(e=>Date.parse(e.recorded_at)));
  const span=(from:number,to:number)=>Number.isFinite(from)&&Number.isFinite(to)&&to>=from?(to-from)/60000:Number.NaN;
  const recovered=stage('RECOVERED'),closed=state==='recovered'?stage('CLOSED'):Number.NaN;
  const detected=Date.parse(detectedAt),resolved=span(detected,Number.isFinite(recovered)?recovered:closed);
  return {mttd:span(onset,detected),mtti:span(detected,stage('RCA_READY')),mttr:Number.isFinite(resolved)?resolved:null};
}
// Rows whose context (evidence, lifecycle events, trigger signals) still has to load: the newest `limit`
// rows and every unrecovered one. List rows already carry an RCA ranking, but MTTD/MTTI/MTTR and the
// alert count need the context, so a ranking does not exempt a row.
export function contextsToHydrate(rows:Row[],contexts:Record<string,Row>,requested:Set<string>,limit:number):Row[] {
  return [...rows].sort((left,right)=>
    incidentTime(right.detected_at,right.started_at)-incidentTime(left.detected_at,left.started_at)||
    left.incident_id.localeCompare(right.incident_id))
    .filter((row,index)=>(index<limit||row.state!=='recovered')
      &&!(contexts[row.incident_id]?.revision>=row.revision)
      &&!requested.has(explanationKey(row.incident_id,row.revision)));
}
export function traceRecord(trace:Row,association:string,isEn:boolean):TraceRecord {
  const raw:Row[]=trace.spans||[];if(!Array.isArray(raw)||!raw.length||raw.length>2000||raw.some(s=>!Number.isFinite(s.startTime)||!Number.isFinite(s.duration)||s.duration<0))throw new Error('Invalid recorded spans');const start=Math.min(...raw.map(s=>s.startTime));
  const lookup=new Map<string,Row>(raw.map(s=>[s.spanID,s]));
  const depth=(span:Row,seen=new Set<string>()):number=>{
    const parent=span.references?.find((r:Row)=>r.refType==='CHILD_OF'&&r.traceID===trace.traceID)?.spanID;
    if(!parent||seen.has(parent)||!lookup.has(parent))return 0;
    seen.add(parent);return 1+depth(lookup.get(parent)!,seen);
  };
  const spans:TraceSpan[]=raw.map((s):TraceSpan=>{
    const tags=Object.fromEntries((s.tags||[]).map((t:Row)=>[t.key,String(t.value)]));
    const rawCode=tags['http.response.status_code']||tags['http.status_code'];const code=Number(rawCode)>=100&&Number(rawCode)<=599?rawCode:'—';
    const error=tags.error==='true'||Number(code)>=500;
    return {id:s.spanID,parentId:s.references?.find((r:Row)=>r.refType==='CHILD_OF')?.spanID,
      service:trace.processes?.[s.processID]?.serviceName||'unknown',operation:s.operationName,
      offsetMs:(s.startTime-start)/1000,durationMs:s.duration/1000,statusCode:code,
      status:error?'error':s.duration>750000?'slow':'ok',depth:depth(s),tags};
  }).sort((a,b)=>a.offsetMs-b.offsetMs||a.depth-b.depth);
  const children=new Map<string,TraceSpan[]>();spans.forEach(s=>{if(s.parentId)children.set(s.parentId,[...(children.get(s.parentId)||[]),s]);});const ordered:TraceSpan[]=[],visited=new Set<string>();const walk=(span:TraceSpan)=>{if(visited.has(span.id))return;visited.add(span.id);ordered.push(span);(children.get(span.id)||[]).forEach(walk);};spans.filter(s=>!s.parentId||!lookup.has(s.parentId)).forEach(walk);spans.forEach(walk);
  const errors=spans.filter(s=>s.status==='error').length;
  return {id:trace.traceID,label:`${association==='recorded'?(isEn?'Recorded':'Đã ghi nhận'):association==='recent'?(isEn?'Recent · independent window':'Gần đây · cửa sổ riêng'):(isEn?'Incident window':'Cửa sổ sự cố')} · ${trace.traceID.slice(0,8)}`,
    capturedAt:new Date(start/1000).toISOString(),totalDurationMs:Math.max(0,...spans.map(s=>s.offsetMs+s.durationMs)),
    isAnomalous:spans.some(s=>s.status!=='ok'),source:'live',association,
    summaryVi:isEn?`${spans.length} observed spans, ${errors} with recorded errors. Edges follow captured parent references.`:`${spans.length} span đã ghi nhận, ${errors} span có lỗi. Cạnh đi theo parent reference thực tế.`,spans:ordered};
}
const historyStepStatus=(phase:unknown,index:number,history:Row[],currentPhase:unknown):RemediationStep['status']=>{
  if(phase==='blocked'||phase==='escalated')return 'failed';
  if((phase==='dispatching'||phase==='verifying')&&index===history.length-1&&phase===currentPhase)return 'running';
  return 'done';
};
export function dataset(rows:Row[],contexts:Record<string,Row>,overview:Row|null,traces:Record<string,TraceRecord[]>,proposals:Row[],actions:Row[],isEn:boolean,explanations:Record<string,ExplanationLoad>={}){
  const services:ServiceHealthOverview[]=['checkout-service','payment-service','inventory-service'].map(service=>{
    const row=overview?.services?.find((s:Row)=>s.service===service),p95=number(row?.p95_ms),error=number(row?.error_pct);
    const status=!Number.isFinite(p95)||!Number.isFinite(error)?'unknown':error>5?'critical':p95>750?'degraded':'healthy';
    return {name:names[service],status,statusLabelVi:status==='unknown'?(isEn?'Unknown':'Chưa đọc được'):status,
      p95LatencyMs:p95,errorRatePct:error,sloSuccessPct:number(row?.success_pct),rps:number(row?.rps),sloLatencyTargetMs:750,
      activeIncidents:rows.filter(r=>r.affected_services?.includes(service)&&r.state!=='recovered').length,
      version:'—',noteVi:overview?`${isEn?'Observed':'Đo lúc'} ${formatVietnamStamp(overview.as_of,isEn?'en':'vi')}`:(isEn?'Waiting for Prometheus':'Đang chờ Prometheus')};
  });
  const remediations:RemediationProposal[]=proposals.map(row=>{
    const p=row.proposal, memory=p.executor_runbook==='pod-memory-limit-demo/v1';
    const action=memory?row.memory_action:actions.find(a=>a.incident_id===p.incident_id&&a.incident_revision===p.incident_revision);
    const attempted=memory?action?.dispatches===1:(action?.history||[]).some((event:Row)=>['dispatching','verifying','recovered'].includes(event.phase));
    const executionOutcome=attempted?(action.phase==='recovered'?'success':action.phase==='escalated'||action.phase==='blocked'?'failed':'running'):null;
    const target=p.target?.deployment??(p.target==null&&p.executor_runbook==='payment-rollback-known-good/v1'?'payment-service':undefined);
    const service=names[target]??(target==='sentinelops-oom-demo'?target:'Unknown');
    const verification=action?.verification;
    const locale=isEn?'en':'vi';
    const verified=!memory && action?.phase==='recovered' && verification?.status==='telemetry_verified';
    const reading=(value:unknown,unit:string)=>Number.isFinite(number(value))
      ? `${formatNumber(number(value),2,locale)}${unit}` : '—';
    const checks=verified&&Number.isFinite(verification.p95_latency_ms)&&Number.isFinite(verification.error_rate)?[
      {metric:isEn?'Payment p95 latency':'Độ trễ p95 Payment',before:reading(p.symptoms?.root_p95_ms,' ms'),
        after:reading(verification.p95_latency_ms,' ms'),target:isEn?'Verified SLO':'SLO đã xác minh',passed:true},
      {metric:isEn?'Payment error rate':'Tỷ lệ lỗi Payment',before:reading(number(p.symptoms?.root_error_rate)*100,'%'),
        after:reading(verification.error_rate*100,'%'),target:isEn?'Verified SLO':'SLO đã xác minh',passed:true},
    ]:[];
    let status=row.status;
    if(action?.phase==='recovered')status='success';else if(action?.phase==='blocked'||action?.phase==='escalated')status='engineer';
    else if(action?.phase==='dispatching'||action?.phase==='verifying')status='running';
    if(row.approval?.decision==='reject')status='rejected';
    return {id:p.proposal_id,incidentId:p.incident_id,incidentTitle:p.incident_id,service,executionOutcome,
      runbookId:p.runbook_id,runbookName:p.runbook_id,summaryVi:row.outcome?.reason||p.reasons?.join(', ')||p.runbook_id,
      riskLevel:'unknown',status,confidence:Number.isFinite(number(p.score))?Math.round(number(p.score)*100):Number.NaN,createdAt:p.created_at,expiresAt:p.expires_at??null,
      currentImage:row.review_images?.current_image,rollbackImage:row.review_images?.rollback_image,
      approvedBy:row.approval?.approved_by,approvedAt:row.approval?.approved_at,decisionReason:row.approval?.reason,
      steps:(action?.history||[]).map((event:Row,i:number,history:Row[])=>({order:i+1,title:event.phase,command:event.reason||'',status:historyStepStatus(event.phase,i,history,action?.phase)})),
      verificationChecks:checks,verificationSummaryVi:verified
        ? (isEn?'Verified across 3 post-rollback buckets. After shows the highest value in those buckets.':'Đã xác minh 3 bucket sau rollback. Cột Sau xử lý hiển thị giá trị cao nhất trong 3 bucket.')
        : row.outcome?.reason||action?.reason};
  });
  const incidents=rows.map((row):Incident=>{
    const storedContext=contexts[row.incident_id];
    const context=storedContext?.revision>=row.revision?storedContext:undefined;
    const revision=context?.revision??row.revision;
    const payload=context?.payload??row;
    const listRca=revision===row.revision?row:undefined;
    const ranking:Row[]=context?.payload?.root_cause_ranking??listRca?.root_cause_ranking??[];
    const resourceEvidence=memoryIncident(payload);
    const assessment=context?.rca_assessment;
    const rcaAbstained=typeof assessment?.abstained==='boolean'?assessment.abstained
      :resourceEvidence?.verifiedOOM?false:null;
    const detectedAt=payload.detected_at??row.detected_at;
    const startedAt=payload.started_at??row.started_at??detectedAt;
    const rawPrimary=ranking[0]?.service,primary=names[rawPrimary]||'Unknown';
    const metricService=names[rawPrimary]?rawPrimary:payload.affected_services.find((service:string)=>Boolean(names[service]));
    const detected=incidentTime(detectedAt,startedAt),history:Row[]=context?.timeline?.events||[];
    const allSeries: [number,number|null][]=overview?.series?.p95_ms?.[metricService]||[];
    const points=allSeries.filter(([t])=>t*1000>=detected-600000&&t*1000<=detected+1200000);
    const errors=new Map<number,number>(overview?.series?.error_pct?.[metricService]||[]);
    const prior=allSeries.filter(([t,v])=>t*1000<detected&&t*1000>=detected-600000&&Number.isFinite(number(v)));
    const baseline=prior.length?prior.reduce((sum,[,v])=>sum+number(v),0)/prior.length:NaN;
    const peakValues=points.map(([,v])=>number(v)).filter(Number.isFinite);
    const errorValues=points.map(([t])=>number(errors.get(t))).filter(Number.isFinite);
    const peak=peakValues.length?Math.max(...peakValues):NaN;
    const errorRate=errorValues.length?Math.max(...errorValues):NaN;
    const linked=remediations.find(r=>r.incidentId===row.incident_id);
    const title=payload.summary||`${row.affected_services.join(' / ')} · ${payload.state}`;
    return {id:row.incident_id,revision,title,shortSummaryVi:context?.reason||title,
      impactVi:payload.affected_services.join(', '),severity:payload.severity,status:payload.state,
      services:payload.affected_services.map((s:string)=>names[s]).filter(Boolean),primaryService:primary,
      environment:overview?.environment||'Unknown',startedAt,detectedAt,
      suspectedRootCause:(rcaAbstained===false&&rawPrimary)||(isEn?'Not yet concluded':'Chưa có kết luận'),rcaConfidence:number(ranking[0]?.score)*100,
      rcaCoverage:number(assessment?.coverage?.[rawPrimary]??context?.rca_coverage?.[rawPrimary]??payload.rca_coverage)*100,rcaAbstained,
      resourceEvidence,
      rcaAbstainReasonVi:rcaAbstained===null
        ?(isEn?'RCA qualification has not been verified for this revision.':'Chưa xác minh điều kiện kết luận RCA cho revision này.')
        :(assessment?.reasons||[]).map((code:string)=>rcaReasonLabel(code,isEn)??code).join(' ')||context?.reason|| (isEn?'Insufficient recorded RCA evidence':'Chưa đủ bằng chứng RCA được ghi nhận'),
      ...explanations[explanationKey(row.incident_id,revision)],
      hasRemediation:Boolean(linked),remediationId:linked?.id,
      metricService:names[metricService],metricsSnapshot:{p95LatencyMs:peak,baselineLatencyMs:baseline,errorRatePct:errorRate,sloHealthPct:100-errorRate,affectedRequestsPct:NaN},
      metricSeries:points.map(([t,v])=>({time:when(t),p95Ms:number(v),baselineMs:baseline,errorRate:number(errors.get(t))})),
      evidence:(payload.evidence||[]).map((e:Row)=>({id:e.id,category:({metric:'metrics',log:'logs',trace:'traces',change:'deployments',deployment:'deployments',model:'signals',timeline:'signals'} as Record<string,string>)[e.type]||'signals',
        service:names[e.service]||e.service,title:e.type+' · '+e.service,annotationVi:e.fact,detail:e.fact,
        severity:'normal',observedAt:e.observed_at,sourceRef:e.source_ref,highlight:ranking[0]?.evidence_refs?.includes(e.id)})),
      traces:traces[row.incident_id]||[],hypotheses:ranking.map((r:Row,i:number)=>({id:r.service,rank:i+1,service:r.service,title:r.service,
        descriptionVi:(isEn?'Recorded RCA hypothesis: ':'Giả thuyết RCA đã ghi nhận: ')+r.service,
        confidence:number(r.score)*100,score:r.score,coverage:number(assessment?.coverage?.[r.service]??context?.rca_coverage?.[r.service]??r.coverage)*100,isPrimary:i===0,
        supportingEvidenceIds:r.evidence_refs||[],signalsUsed:[]})),
      reasoningTimeline:history.map((e:Row,i:number)=>({step:i+1,time:e.recorded_at,stage:e.lifecycle_stage,summaryVi:e.reason,status:e.lifecycle_stage==='ESCALATED'?'warning':'verified'})),
      updateHistory:history.map(e=>({id:e.event_id,revision:e.revision,stage:e.lifecycle_stage,time:e.recorded_at,actor:e.actor,summaryVi:e.reason})),
      timingsMin:incidentTimings(detectedAt,payload.state,payload.evidence||[],history),
      alertCount:Array.isArray(context?.context?.trigger_sources)?context.context.trigger_sources.length:Number.NaN,source:'live'};
  }).sort((left,right)=>incidentTime(right.detectedAt,right.startedAt)-incidentTime(left.detectedAt,left.startedAt)||left.id.localeCompare(right.id));
  const bins=new Map<number,any>();
  const end=Date.now(),start=end-86400000;
  for(let i=0;i<24;i++){const t=Math.floor((start+i*3600000)/3600000)*3600000;bins.set(t,{slot:when(t/1000),incidents:0,latencyMs:null});}
  rows.forEach(r=>{const t=Math.floor(Date.parse(r.detected_at)/3600000)*3600000;if(bins.has(t))bins.get(t).incidents++;});
  Object.values(overview?.series?.p95_ms||{}).forEach((series:any)=>{if(!Array.isArray(series))return;series.forEach(([t,v]:[number,number|null])=>{const bin=bins.get(Math.floor(t/3600)*3600000);if(bin&&Number.isFinite(v))bin.latencyMs=Math.max(bin.latencyMs??0,v as number);});});
  return {incidents,remediations,services,trend:[...bins.values()]};
}
