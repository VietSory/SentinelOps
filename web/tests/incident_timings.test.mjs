import test from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'vite';
import {fileURLToPath} from 'node:url';

const server = await createServer({
  root:fileURLToPath(new URL('../',import.meta.url)),
  configFile:fileURLToPath(new URL('../vite.config.ts',import.meta.url)),
  server:{middlewareMode:true,hmr:false,watch:null},appType:'custom',logLevel:'error',
});
test.after(async()=>{ await server.close(); });
const {contextsToHydrate,dataset,incidentTimings} = await server.ssrLoadModule('/src/live/adapters.ts');

// Clocks shaped like a recorded gradual Payment incident on EKS dev.
const detected='2026-12-07T13:24:32.063280Z';
const onset={id:'onset',type:'timeline',service:'payment-service',observed_at:'2026-12-07T13:20:00Z',
  fact:'Verified SLO onset 2026-12-07T13:20:00Z; actual health decision clock 2026-12-07T13:24:31Z'};
const clock={id:'clock',type:'timeline',service:null,observed_at:detected,
  fact:'Actual local consumer intent-preparation clock; original source onset/evaluation clocks remain separate'};
const events=[['OPEN','2026-12-07T13:24:32.102290Z'],['RCA_READY','2026-12-07T13:24:37.363847Z'],
  ['VERIFYING','2026-12-07T13:31:35.348438Z'],['RECOVERED','2026-12-07T13:31:42.113664Z'],
  ['CLOSED','2026-12-07T13:31:46.085837Z']].map(([lifecycle_stage,recorded_at],i)=>({revision:i+1,lifecycle_stage,recorded_at}));
const minutes=(from,to)=>(Date.parse(to)-Date.parse(from))/60000;

test('timings come from the recorded onset, opening, RCA_READY and RECOVERED clocks', ()=>{
  const value=incidentTimings(detected,'recovered',[clock,onset],events);
  assert.equal(value.mttd,minutes(onset.observed_at,detected));
  assert.equal(value.mtti,minutes(detected,events[1].recorded_at));
  assert.equal(value.mttr,minutes(detected,events[3].recorded_at));
});

test('missing clocks stay unavailable instead of being inferred', ()=>{
  const open=incidentTimings(detected,'incident',[clock],events.slice(0,2));
  assert.ok(Number.isNaN(open.mttd));
  assert.equal(open.mttr,null);
  const empty=incidentTimings(detected,'incident',[],[]);
  assert.ok(Number.isNaN(empty.mttd) && Number.isNaN(empty.mtti) && empty.mttr===null);
  const backwards=incidentTimings(detected,'incident',[{...onset,observed_at:'2026-12-07T13:30:00Z'}],[]);
  assert.ok(Number.isNaN(backwards.mttd));
});

test('an escalated incident closed as recovered ends MTTR at CLOSED', ()=>{
  const escalated=[['OPEN','2026-12-06T17:45:31.023790Z'],['RCA_READY','2026-12-06T17:45:35.560362Z'],
    ['ESCALATED','2026-12-06T17:45:39.105325Z'],['CLOSED','2026-12-06T17:52:33.858617Z']]
    .map(([lifecycle_stage,recorded_at],i)=>({revision:i+1,lifecycle_stage,recorded_at}));
  const opened='2026-12-06T17:45:31.000000Z';
  assert.equal(incidentTimings(opened,'recovered',[],escalated).mttr,minutes(opened,escalated[3].recorded_at));
  // Closed without recovery (for example escalated and closed by an operator) is not a resolution time.
  assert.equal(incidentTimings(opened,'escalated',[],escalated).mttr,null);
});

test('live dataset exposes the timings of a hydrated incident', ()=>{
  const payload={schema_version:'1.0',incident_id:'INC-TIMINGS',detected_at:detected,severity:'high',
    state:'recovered',affected_services:['payment-service'],service_signals:[],root_cause_ranking:[],evidence:[onset,clock]};
  const row={...payload,revision:5};
  const contexts={'INC-TIMINGS':{incident_id:'INC-TIMINGS',revision:5,payload,timeline:{events}}};
  const {incidents}=dataset([row],contexts,null,{},[],[],true);
  assert.equal(incidents[0].timingsMin.mttr,minutes(detected,events[3].recorded_at));
  // List rows carry no evidence or lifecycle events until the context is hydrated.
  const {evidence:_omitted,...listRow}=row;
  const listOnly=dataset([listRow],{},null,{},[],[],true).incidents[0].timingsMin;
  assert.ok(Number.isNaN(listOnly.mttd) && listOnly.mttr===null);
});

test('live incidents count their recorded trigger signals as alerts', ()=>{
  const payload={schema_version:'1.0',incident_id:'INC-ALERTS',detected_at:detected,severity:'high',
    state:'recovered',affected_services:['checkout-service','payment-service'],service_signals:[],root_cause_ranking:[],evidence:[]};
  const trigger=service=>({source:'slo',signal_id:service,emitted_at:detected,source_ref:'artifact://signals/'+service+'.json'});
  const contexts={'INC-ALERTS':{incident_id:'INC-ALERTS',revision:2,payload,timeline:{events:[]},
    context:{lifecycle_stage:'RCA_READY',trigger_sources:[trigger('checkout'),trigger('payment')]}}};
  const row={incident_id:'INC-ALERTS',revision:2,state:'recovered',severity:'high',detected_at:detected,
    affected_services:payload.affected_services,root_cause_ranking:[]};
  assert.equal(dataset([row],contexts,null,{},[],[],true).incidents[0].alertCount,2);
  // Until the context loads the count is unknown, never zero.
  assert.ok(Number.isNaN(dataset([row],{},null,{},[],[],true).incidents[0].alertCount));
});

test('contexts load for recent incidents even when the list row already has an RCA ranking', ()=>{
  const row=(id,at,state='recovered')=>({incident_id:id,revision:2,state,detected_at:at,
    root_cause_ranking:[{service:'payment-service',score:.8,evidence_refs:[]}]});
  const rows=[row('INC-OLD','2026-12-01T00:00:00Z'),row('INC-NEW','2026-12-08T03:30:00Z'),
    row('INC-MID','2026-12-07T13:24:00Z'),row('INC-OPEN','2026-11-30T00:00:00Z','incident')];
  const ids=list=>list.map(r=>r.incident_id);
  assert.deepEqual(ids(contextsToHydrate(rows,{},new Set(),2)),['INC-NEW','INC-MID','INC-OPEN']);
  const loaded={'INC-NEW':{revision:2}};
  const requested=new Set([JSON.stringify(['INC-MID',2])]);
  assert.deepEqual(ids(contextsToHydrate(rows,loaded,requested,2)),['INC-OPEN']);
  // A newer revision than the loaded context is fetched again.
  assert.deepEqual(ids(contextsToHydrate([{...rows[1],revision:3}],loaded,new Set(),2)),['INC-NEW']);
});
