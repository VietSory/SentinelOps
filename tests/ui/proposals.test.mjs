import test from 'node:test';
import assert from 'node:assert/strict';
import {IncidentClient, ApiFailure, validProposal, memoryReview, memoryRunbook} from '../../src/sentinelops/ui/assets/client.js';
import {Workspace, proposalRemaining} from '../../src/sentinelops/ui/assets/workspace.js';

const row = () => ({proposal:{proposal_version:'runbook-proposal/v1',proposal_id:'a'.repeat(64),
  incident_id:'INC-a&b',incident_revision:2,runbook_id:'rollback',score:.95,margin:.3,
  created_at:'2026-01-01T00:00:00Z',expires_at:'2099-01-01T00:15:00Z'},proposal_sha256:'b'.repeat(64),
  status:'pending',incident:{incident_id:'INC-a&b',severity:'high',root_cause_ranking:[]}});
const receipt = (value, decision, approvalMode) => ({...value,status:decision === 'reject' ? 'engineer' : 'approved',
  approval:{decision,approved_by:'server-operator',proposal_sha256:value.proposal_sha256,
    ...(approvalMode ? {approval_mode:approvalMode} : {})}});
const deferred = () => {let resolve; const promise = new Promise(r => {resolve=r;}); return {resolve,promise};};
const client = overrides => ({list:async () => ({items:[],next_cursor:null}),readiness:async () => ({}),
  context:async (id,revision) => ({incident_id:id,revision,payload:{evidence:[]}}),
  proposals:async () => [row()],...overrides});
const memoryRow = () => {
  const image = `registry.invalid/oom-demo@sha256:${'1'.repeat(64)}`;
  const value = row(); delete value.proposal.score; delete value.proposal.margin;
  Object.assign(value.proposal,{executor_runbook:memoryRunbook,cause:'OOMKilled',pod_uid:'failed-pod',
    current_image:image,resource_change:{memory_before:'64Mi',memory_after:'256Mi'},
    target:{namespace:'sentinelops-b-actions',deployment:'sentinelops-oom-demo',container:'oom-demo',image}});
  value.review_change={kind:'memory_limit',cause:'OOMKilled',pod_uid:'failed-pod',memory_before:'64Mi',
    memory_after:'256Mi',image,deployment:'sentinelops-oom-demo',container:'oom-demo'};
  value.recovery_change={kind:'memory_limit',memory_before:'64Mi',memory_after:'256Mi',image,
    namespace:'sentinelops-b-actions',deployment:'sentinelops-oom-demo',container:'oom-demo'};
  value.manual_recovery_available=true;
  value.current_revision=value.proposal.incident_revision;
  return value;
};
async function workspace(overrides={}) {
  const w = new Workspace(() => {},() => client(overrides));
  await w.connect('private-token'); await w.select('INC-a&b',2); await w.loadProposals(); return w;
}

test('proposal reads encode incident filter and pin selected revision',async () => {
  let path;
  const c = new IncidentClient('secret',async p => {path=p; return Response.json({items:[row(),
    {...row(),proposal:{...row().proposal,incident_revision:3}}],has_more:false});});
  assert.equal((await c.proposals('INC-a&b',2)).length,1);
  assert.equal(new URL(path,'http://local').searchParams.get('incident_id'),'INC-a&b');
});

test('OOM uses Kubernetes evidence without requiring ML scores and validates exact change',() => {
  const value=memoryRow(); assert.equal(validProposal(value),true); assert.ok(memoryReview(value));
  for (const mutate of [r => r.review_change.memory_after='512Mi',r => r.proposal.pod_uid='other',
    r => r.proposal.target.namespace='payment',r => r.proposal.current_image='mutable:tag']) {
    const broken=memoryRow(); mutate(broken);
    broken.review_images={current_image:'old',rollback_image:'older'};
    assert.equal(memoryReview(broken),null);
  }
});

test('OOM recovery remains visible on latest revision without weakening Payment revision pinning',async () => {
  const recovered={...memoryRow(),status:'recovered',current_revision:7};
  const payment={...row(),current_revision:7};
  const c=new IncidentClient('secret',async () => Response.json({items:[recovered,payment],has_more:false}));
  assert.deepEqual((await c.proposals('INC-a&b',7)).map(r => r.status),['recovered']);
  assert.equal((await c.proposals('INC-a&b',6)).length,0);
});

test('OOM decisions accept a raced controller result with the original immutable receipt',async () => {
  for (const status of ['dispatching','verifying','recovered','blocked','escalated']) {
    const value=memoryRow(), result={...receipt(value,'approve'),status};
    const c=new IncidentClient('secret',async () => Response.json(result,{status:201}));
    assert.equal((await c.decideProposal(value,'approve','reviewed')).status,status);
  }
  assert.equal(validProposal({...row(),status:'recovered'}),false);
});

test('OOM Approve is normal unless the operator explicitly chooses manual memory recovery',async () => {
  for (const approvalMode of [undefined,'manual_memory_recovery']) {
    let request;
    const value=memoryRow();
    const c=new IncidentClient('secret',async (path,options)=>{
      request=JSON.parse(options.body);
      return Response.json(receipt(value,'approve',approvalMode),{status:201});
    });
    await c.decideProposal(value,'approve','reviewed',undefined,approvalMode);
    assert.deepEqual(request,{decision:'approve',reason:'reviewed',
      ...(approvalMode?{approval_mode:approvalMode}:{})});
  }
  let request;
  const value=memoryRow();
  const c=new IncidentClient('secret',async (path,options)=>{
    request=JSON.parse(options.body);return Response.json(receipt(value,'reject'));
  });
  await c.decideProposal(value,'reject','rejected');
  assert.deepEqual(request,{decision:'reject',reason:'rejected'});
});

test('manual mode is allowlisted and cannot be inferred from a response or used for Reject',async () => {
  let sent=0;
  const value=memoryRow();
  const c=new IncidentClient('secret',async ()=>{sent++;return Response.json(receipt(value,'approve','manual_memory_recovery'));});
  for(const [candidate,choice,mode] of [
    [value,'approve','unknown'],[value,'reject','manual_memory_recovery'],
    [row(),'approve','manual_memory_recovery'],[{...value,manual_recovery_available:false},'approve','manual_memory_recovery'],
  ]) await assert.rejects(()=>c.decideProposal(candidate,choice,'reviewed',undefined,mode),e=>e.code==='invalid_response');
  assert.equal(sent,0);
  await assert.rejects(()=>c.decideProposal(value,'approve','reviewed'),e=>e.code==='invalid_response');
  assert.equal(sent,1);
});

test('Workspace forwards only the explicitly chosen mode and never upgrades an expired normal approval',async () => {
  for(const approvalMode of [undefined,'manual_memory_recovery']) {
    const value=memoryRow();let args;
    const w=await workspace({proposals:async()=>[value],decideProposal:async(...input)=>{
      args=input;return receipt(value,'approve',input[4]);
    }});
    await w.decideProposal(value.proposal.proposal_id,'approve','reviewed',approvalMode);
    assert.equal(args[4],approvalMode);
  }
  const value=memoryRow();value.proposal.expires_at='2020-01-01T00:00:00Z';value.status='expired';
  let sent=0;
  const w=await workspace({proposals:async()=>[value],decideProposal:async(...args)=>{
    sent++;return receipt(value,'approve',args[4]);
  }});
  await w.decideProposal(value.proposal.proposal_id,'approve','reviewed');
  assert.equal(sent,0);
  await w.decideProposal(value.proposal.proposal_id,'approve','reviewed','manual_memory_recovery');
  assert.equal(sent,1);
});

test('approve/reject POST carries exact If-Match and only decision/reason, with bearer kept private',async () => {
  for (const decision of ['approve','reject']) {
    let request;
    const c = new IncidentClient('private-token',async (path,options) => {
      request={path,options}; return Response.json(receipt(row(),decision),{status:201});
    });
    assert.equal((await c.decideProposal(row(),decision,' reviewed ')).approval.approved_by,'server-operator');
    assert.equal(request.path,`/v1/runbook-proposals/${'a'.repeat(64)}/decision`);
    assert.equal(request.options.method,'POST');
    assert.equal(request.options.headers['If-Match'],`"${'b'.repeat(64)}"`);
    assert.equal(request.options.headers.Authorization,'Bearer private-token');
    assert.equal(request.options.credentials,'omit');
    assert.deepEqual(JSON.parse(request.options.body),{decision,reason:'reviewed'});
    assert.equal(JSON.stringify(c).includes('private-token'),false);
  }
});

test('foreign proposal/hash/decision receipts and incomplete list fail validation',async () => {
  for (const mutate of [r => r.proposal.proposal_id='c'.repeat(64),r => r.proposal_sha256='d'.repeat(64),
    r => r.approval.decision='reject',r => delete r.approval.approved_by]) {
    const result = receipt(row(),'approve'); mutate(result);
    const c = new IncidentClient('secret',async () => Response.json(result));
    await assert.rejects(() => c.decideProposal(row(),'approve','reviewed'),e => e.code === 'invalid_response');
  }
  const c = new IncidentClient('secret',async () => Response.json({items:[row()],has_more:true}));
  await assert.rejects(() => c.proposals('INC-a&b',2),e => e.code === 'invalid_response');
});

test('a controller consuming or escalating an approval before the reply keeps the verified receipt',async () => {
  for (const status of ['consumed','engineer']) {
    const result = {...receipt(row(),'approve'),status};
    const c = new IncidentClient('secret',async () => Response.json(result,{status:201}));
    assert.equal((await c.decideProposal(row(),'approve','reviewed')).status,status);
  }
});

test('countdown reaches zero at expiry and prevents an expired decision',async () => {
  const r = row(), expiry = Date.parse(r.proposal.expires_at);
  assert.equal(proposalRemaining(r,expiry-61000),61);
  assert.equal(proposalRemaining(r,expiry),0); assert.equal(proposalRemaining(r,expiry+1000),0);
  let sent = 0;
  const w = await workspace({decideProposal:async () => {sent++;}});
  w.state.proposals[0].proposal.expires_at='2020-01-01T00:00:00Z';
  await w.decideProposal(r.proposal.proposal_id,'approve','reviewed'); assert.equal(sent,0);
});

test('duplicate clicks send one decision; rejection displays engineer and cannot be approved again',async () => {
  const pending = deferred(); let sent = 0;
  const w = await workspace({decideProposal:() => {sent++; return pending.promise;}});
  const a = w.decideProposal(row().proposal.proposal_id,'reject','needs engineer');
  await w.decideProposal(row().proposal.proposal_id,'approve','reviewed'); assert.equal(sent,1);
  pending.resolve(receipt(row(),'reject')); await a;
  assert.equal(w.state.proposals[0].status,'engineer');
  await w.decideProposal(row().proposal.proposal_id,'approve','reviewed'); assert.equal(sent,1);
});

test('lost response or CAS failure clears decision controls until a fresh read',async () => {
  for (const status of [0,409,412]) {
    const w = await workspace({decideProposal:async () => {throw new ApiFailure(status,'proposal_changed');}});
    await w.decideProposal(row().proposal.proposal_id,'approve','reviewed');
    assert.equal(w.state.proposals,null); assert.equal(w.state.decisionLoading,false);
    assert.equal(w.state.proposalsError.status,status);
    await w.loadProposals(); assert.equal(w.state.proposals[0].status,'pending');
  }
});

test('late proposals and decisions cannot cross incidents or resurrect logout',async () => {
  const read = deferred(), write = deferred();
  const w = await workspace({decideProposal:() => write.promise});
  const decision = w.decideProposal(row().proposal.proposal_id,'approve','reviewed');
  await w.select('other',3); write.resolve(receipt(row(),'approve')); await decision;
  assert.equal(w.state.proposals,null); assert.equal(w.state.detail.incident_id,'other');
  const w2 = new Workspace(() => {},() => client({proposals:() => read.promise}));
  await w2.connect('secret'); await w2.select('INC-a&b',2);
  const loading = w2.loadProposals(); w2.disconnect(); read.resolve([row()]); await loading;
  assert.equal(w2.state.session,false); assert.equal(w2.state.proposals,null);
});
