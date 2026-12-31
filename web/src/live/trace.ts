export function traceTarget(params: URLSearchParams) {
  const workspace = params.get('workspace');
  const id = params.get('traceId')?.toLowerCase();
  if ((workspace !== 'education' && workspace !== 'ecommerce') || !id ||
      !/^[a-f0-9]{16}(?:[a-f0-9]{16})?$/.test(id) || /^0+$/.test(id) ||
      params.getAll('workspace').length !== 1 || params.getAll('traceId').length !== 1) return null;
  return {
    workspace, id,
    dashboard: `/grafana/d/sentinelops-${workspace}-traces/`,
    path: `/grafana/api/datasources/proxy/uid/${workspace}-traces/api/traces/${id}`,
  };
}

type Span = {
  traceID: string;
  spanID: string;
  processID: string;
  operationName: string;
  startTime: number;
  duration: number;
  tags: {key: string; value: unknown}[];
  references: {refType: string; spanID: string}[];
};
type Trace = { traceID: string; spans: Span[]; processes: Record<string, {serviceName: string}> };

export function traceTimeline(body: {data: Trace[]}, id: string) {
  const trace = body.data[0];
  if (body.data.length !== 1 || trace.traceID !== id || !trace.spans.length) throw Error('Invalid trace');
  const spans = trace.spans.map(span => {
    const service = trace.processes[span.processID]?.serviceName;
    if (span.traceID !== id || typeof service !== 'string' || typeof span.operationName !== 'string' ||
        !/^[a-f0-9]{16}$/.test(span.spanID) || !Number.isSafeInteger(span.startTime) ||
        !Number.isSafeInteger(span.duration) || span.duration < 0) throw Error('Invalid span');
    const parent = span.references.find(ref => ref.refType === 'CHILD_OF')?.spanID;
    const failed = span.tags.some(tag => tag.key === 'error' && tag.value === true);
    return { id: span.spanID, operation: span.operationName, service, failed, parent,
      start: span.startTime, duration: span.duration };
  }).sort((a, b) => a.start - b.start || b.duration - a.duration);
  const start = spans[0].start;
  const end = spans.reduce((latest, span) => Math.max(latest, span.start + span.duration), start);
  return { start, duration: end - start, spans };
}
