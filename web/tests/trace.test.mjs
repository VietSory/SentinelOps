import test from 'node:test';
import assert from 'node:assert/strict';
import { traceTarget, traceTimeline } from '../src/live/trace.ts';

const id = 'ab'.repeat(16);

test('trace links only select the matching Grafana workspace and one nonzero trace ID', () => {
  for (const workspace of ['ecommerce', 'education']) {
    const params = new URLSearchParams({ workspace, traceId: id.toUpperCase() });
    const target = traceTarget(params);
    assert.equal(target.path, `/grafana/api/datasources/proxy/uid/${workspace}-traces/api/traces/${id}`);
    assert.equal(target.dashboard, `/grafana/d/sentinelops-${workspace}-traces/`);
    params.append('workspace', 'education');
    assert.equal(traceTarget(params), null);
  }
  for (const traceId of ['', '0'.repeat(16), 'a'.repeat(20), id + '/other']) {
    assert.equal(traceTarget(new URLSearchParams({ workspace: 'education', traceId })), null);
  }
  assert.equal(traceTarget(new URLSearchParams({ workspace: '../other', traceId: id })), null);
});

test('trace timeline orders spans, measures elapsed time and rejects unrelated data', () => {
  const root = { spanID: '1'.repeat(16), traceID: id, processID: 'p1', operationName: 'GET /courses',
    startTime: 1000, duration: 300, tags: [], references: [] };
  const child = { ...root, spanID: '2'.repeat(16), startTime: 1050, duration: 100,
    tags: [{ key: 'error', value: true }], references: [{ refType: 'CHILD_OF', spanID: root.spanID }] };
  const trace = { traceID: id, processes: { p1: { serviceName: 'student-api' } }, spans: [child, root] };
  const body = { data: [trace] };
  const timeline = traceTimeline(body, id);
  assert.equal(timeline.duration, 300);
  assert.equal(timeline.spans[0].id, root.spanID);
  assert.equal(timeline.spans[1].failed, true);
  assert.equal(timeline.spans[1].parent, root.spanID);
  assert.throws(() => traceTimeline(body, 'cd'.repeat(16)));
  assert.throws(() => traceTimeline({ data: [] }, id));
  child.traceID = 'cd'.repeat(16);
  assert.throws(() => traceTimeline(body, id));
});
