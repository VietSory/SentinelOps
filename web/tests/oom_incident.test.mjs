import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {createServer} from 'vite';
import {fileURLToPath} from 'node:url';

const require = createRequire(new URL('../package.json',import.meta.url));
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');
const {MotionConfig} = await import('framer-motion');
// Exercise the actual TSX with the existing Vite loader; middleware mode opens no HTTP port.
const server = await createServer({
  root:fileURLToPath(new URL('../',import.meta.url)),
  configFile:fileURLToPath(new URL('../vite.config.ts',import.meta.url)),
  server:{middlewareMode:true,hmr:false,watch:null},appType:'custom',logLevel:'error',
});
test.after(async()=>{ await server.close(); });

const {dataset} = await server.ssrLoadModule('/src/live/adapters.ts');
const {LocaleProvider} = await server.ssrLoadModule('/src/i18n/LocaleContext.tsx');
const {IncidentDetailView} = await server.ssrLoadModule('/src/views/IncidentDetailView.tsx');
const {RcaView} = await server.ssrLoadModule('/src/views/RcaView.tsx');
const {Proposal} = await server.ssrLoadModule('/src/live/LiveApp.tsx');
const {memoryReview,memoryRecoveryReview} = await import('../../src/sentinelops/ui/assets/client.js');
const detected='2026-11-29T10:00:00Z';
const at=Date.parse(detected)/1000;
const oomFact='Kubernetes observed OOMKilled (exit 137) in the bounded memory demo. Proposed memory limit: 64Mi -> 256Mi; image unchanged.';
const manualFact='Bounded manual memory recovery: 64Mi -> 256Mi; image unchanged. OOM cause and failed-pod evidence are not established by this recovery approval.';
const evidence=(id,fact)=>({id,type:'log',service:'sentinelops-oom-demo',fact,
  observed_at:detected,source_ref:'artifact://observations/example.json'});
const payload={schema_version:'1.0',incident_id:'INC-OOM-EXAMPLE',detected_at:detected,
  severity:'high',state:'incident',affected_services:['sentinelops-oom-demo'],service_signals:[],
  root_cause_ranking:[{service:'sentinelops-oom-demo',score:.9,evidence_refs:['kubernetes-oom']}],
  evidence:[evidence('kubernetes-oom',oomFact)]};

function incident(body,isEn) {
  const row={...body,revision:1};
  const contexts={[body.incident_id]:{incident_id:body.incident_id,revision:1,payload:body,
    timeline:{events:[]}}};
  const overview={environment:'dev',as_of:detected,services:[],series:{p95_ms:{
    'payment-service':[[at-60,100],[at,900]]},error_pct:{'payment-service':[[at,10]]}}};
  return dataset([row],contexts,overview,{},[],[],isEn).incidents[0];
}

function render(view,record,isEn) {
  const previous=globalThis.window;
  globalThis.window={location:{search:isEn?'?lang=en':'?lang=vi'}};
  try {
    const props=view===Proposal?{...record,isEn}:view===IncidentDetailView?{incident:record,onBack(){},onNavigate(){}}
      : {incidents:[record],selectedIncidentId:record.id,onSelectIncident(){},onNavigate(){}};
    return renderToStaticMarkup(React.createElement(MotionConfig,{isStatic:true},
      React.createElement(LocaleProvider,null,React.createElement(view,props))));
  } finally {
    if(previous===undefined)delete globalThis.window;else globalThis.window=previous;
  }
}

for(const isEn of [false,true]) {
  const locale=isEn?'en':'vi';
  test(`${locale}: OOM approval and manual recovery are separate explicit controls and rendering sends no decision`,()=>{
    const image='registry.invalid/oom@sha256:'+'1'.repeat(64);
    const proposal={proposal_version:'runbook-proposal/v2',approval_policy:'pending-until-decision/v1',
      proposal_id:'a'.repeat(64),incident_id:'INC-OOM',incident_revision:1,runbook_id:'pod-memory-limit-demo/v1',
      executor_runbook:'pod-memory-limit-demo/v1',created_at:detected,cause:'OOMKilled',pod_uid:'failed-pod',
      current_image:image,resource_change:{memory_before:'64Mi',memory_after:'256Mi'},
      target:{namespace:'sentinelops-b-actions',deployment:'sentinelops-oom-demo',container:'oom-demo',image}};
    const row={proposal,status:'pending',proposal_sha256:'b'.repeat(64),current_revision:1,manual_recovery_available:true,
      review_change:{kind:'memory_limit',cause:'OOMKilled',pod_uid:'failed-pod',memory_before:'64Mi',memory_after:'256Mi',
        image,deployment:'sentinelops-oom-demo',container:'oom-demo'},
      recovery_change:{kind:'memory_limit',memory_before:'64Mi',memory_after:'256Mi',image,
        namespace:'sentinelops-b-actions',deployment:'sentinelops-oom-demo',container:'oom-demo'}};
    let decisions=0;
    const html=render(Proposal,{row,state:{canApprove:true},engine:{decideProposal(){decisions++;}},
      now:Date.now(),memoryReview,memoryRecoveryReview},isEn);
    assert.ok(html.includes(isEn?'>Approve<':'>Duyệt<'));
    assert.ok(html.includes(isEn?'>Reject<':'>Từ chối<'));
    assert.ok(html.includes(isEn?'>Manual memory recovery<':'>Khôi phục RAM thủ công<'));
    assert.ok(html.includes(isEn?'Manual memory recovery is a separate choice':'Khôi phục RAM thủ công là lựa chọn riêng'));
    assert.equal(decisions,0);
  });
  test(`${locale}: real OOM renders fixed rule score and recorded resource facts, without fake HTTP metrics`,()=>{
    const record=incident(payload,isEn);
    assert.equal(record.resourceEvidence.verifiedOOM,true);
    assert.equal(Number.isNaN(record.metricsSnapshot.p95LatencyMs),true);
    const html=render(IncidentDetailView,record,isEn);
    const text=html.replace(/<[^>]+>/g,'');
    assert.match(html,/data-source="rule"/);
    assert.ok(text.includes(isEn?'fixed rule score 0-1':'điểm quy tắc cố định 0-1'));
    assert.ok(text.includes(isEn?'0.90':'0,90'));
    assert.match(text,/OOMKilled \(exit 137\)/);
    assert.ok(text.includes('64Mi')&&text.includes('256Mi'));
    assert.doesNotMatch(text,/90(?:[.,]0)?%|—%|— ms|Latency p95|SLO Health|Affected Requests/);
    const rca=render(RcaView,record,isEn).replace(/<[^>]+>/g,'');
    assert.ok(rca.includes(isEn?'not an ML probability':'không phải xác suất ML'));
    assert.doesNotMatch(rca,/90(?:[.,]0)?%|≥ 75%/);
  });

  test(`${locale}: manual-only recovery does not claim OOM or a rule score`,()=>{
    const record=incident({...payload,root_cause_ranking:[],evidence:[evidence('manual-memory-recovery',manualFact)]},isEn);
    const html=render(IncidentDetailView,record,isEn);
    assert.equal(record.resourceEvidence.verifiedOOM,false);
    assert.match(html,/data-testid="resource-impact"/);
    assert.doesNotMatch(html,/data-source="rule"/);
    assert.ok(html.includes(isEn?'OOM RCA not established':'chưa xác lập RCA OOM'));
    const rca=render(RcaView,record,isEn);
    assert.doesNotMatch(rca,/data-source="rule"/);
    assert.ok(rca.includes(isEn?'does not establish an OOM cause':'không xác lập nguyên nhân OOM'));
  });

  test(`${locale}: manual recovery retains prior genuine OOM evidence without rewriting its origin`,()=>{
    const record=incident({...payload,state:'recovered',evidence:[evidence('manual-memory-recovery',manualFact),...payload.evidence]},isEn);
    const html=render(IncidentDetailView,record,isEn);
    assert.equal(record.resourceEvidence.verifiedOOM,true);
    assert.ok(record.resourceEvidence.facts.includes(manualFact));
    assert.ok(record.resourceEvidence.facts.includes(oomFact));
    assert.match(html,/data-source="rule"/);
    assert.ok(html.includes('this recovery approval'));
  });

  test(`${locale}: no-evidence and normal HTTP incidents preserve unknowns and actual HTTP measurements`,()=>{
    const empty=incident({...payload,root_cause_ranking:[],evidence:[]},isEn);
    assert.equal(empty.resourceEvidence,undefined);
    const emptyHtml=render(IncidentDetailView,empty,isEn);
    assert.doesNotMatch(emptyHtml,/data-source="rule"|—%|— ms/);
    assert.ok(emptyHtml.includes(isEn?'Not measured':'Chưa đo'));
    const normal=incident({...payload,incident_id:'INC-HTTP',affected_services:['payment-service'],
      rca_coverage:.85,root_cause_ranking:[{service:'payment-service',score:.82,evidence_refs:['http-p95']}],
      evidence:[{...evidence('http-p95','Observed Payment latency'),type:'metric',service:'payment-service'}]},isEn);
    const html=render(IncidentDetailView,normal,isEn);
    assert.equal(normal.resourceEvidence,undefined);
    assert.equal(normal.metricsSnapshot.p95LatencyMs,900);
    assert.equal(normal.metricsSnapshot.errorRatePct,10);
    assert.ok(html.includes('900 ms'));
    assert.ok(html.includes('10%'));
    assert.doesNotMatch(html,/data-testid="resource-impact"|data-source="rule"/);
  });
}
