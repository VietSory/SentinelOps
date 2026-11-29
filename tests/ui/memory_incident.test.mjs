import test from 'node:test';
import assert from 'node:assert/strict';
import {memoryIncident} from '../../web/src/live/demoLogic.ts';

const oom = {
  affected_services:['sentinelops-oom-demo'],
  root_cause_ranking:[{service:'sentinelops-oom-demo',score:.9,evidence_refs:['kubernetes-oom']}],
  evidence:[{id:'kubernetes-oom',type:'log',service:'sentinelops-oom-demo',
    fact:'Kubernetes observed OOMKilled (exit 137). Proposed memory limit: 64Mi -> 256Mi; image unchanged.'}],
};
const manual = {id:'manual-memory-recovery',type:'log',service:'sentinelops-oom-demo',
  fact:'Bounded manual memory recovery: 64Mi -> 256Mi; image unchanged. OOM cause and failed-pod evidence are not established by this recovery approval.'};

test('OOM display requires the recorded Kubernetes evidence and its ranking reference', () => {
  assert.deepEqual(memoryIncident(oom),{verifiedOOM:true,facts:[oom.evidence[0].fact]});
  for (const patch of [
    {root_cause_ranking:[]},
    {root_cause_ranking:[{service:'sentinelops-oom-demo',score:.9,evidence_refs:[]}]},
    {root_cause_ranking:[{service:'payment-service',score:.9,evidence_refs:['kubernetes-oom']}]},
  ]) assert.equal(memoryIncident({...oom,...patch}).verifiedOOM,false);
  assert.equal(memoryIncident({...oom,evidence:[]}),undefined);
  assert.equal(memoryIncident({affected_services:['sentinelops-oom-demo']}),undefined);
});

test('manual-only recovery does not acquire an OOM cause or a fixed rule score', () => {
  assert.deepEqual(memoryIncident({...oom,root_cause_ranking:[],evidence:[manual]}),
    {verifiedOOM:false,facts:[manual.fact]});
});

test('manual recovery preserves prior referenced OOM proof without making the new approval proof', () => {
  const resource = memoryIncident({...oom,evidence:[manual,...oom.evidence]});
  assert.equal(resource.verifiedOOM,true);
  assert.deepEqual(resource.facts,[manual.fact,oom.evidence[0].fact]);
  assert.equal(memoryIncident({...oom,evidence:[manual]}).verifiedOOM,false);
});

test('normal HTTP incidents and unrelated evidence do not become resource incidents', () => {
  assert.equal(memoryIncident({affected_services:['payment-service'],
    root_cause_ranking:[{service:'payment-service',score:.9,evidence_refs:['http-p95']}],
    evidence:[{id:'http-p95',type:'metric',service:'payment-service',fact:'p95 latency 900ms'}]}),undefined);
  assert.equal(memoryIncident({...oom,evidence:[{...oom.evidence[0],service:'payment-service'}]}),undefined);
  assert.equal(memoryIncident(null),undefined);
});
