import test from 'node:test';
import assert from 'node:assert/strict';
import {IncidentClient} from '../../src/sentinelops/ui/assets/client.js';

test('context accepts optional RCA qualification and rejects malformed or contradictory assessment', async () => {
  const assessment = {abstained: true, reasons: ['insufficient-margin'], coverage: {'payment-service': .8}};
  for (const [value, valid] of [[undefined, true], [assessment, true],
    [{abstained: false, reasons: [], coverage: {}}, true],
    [null, false], [{...assessment, abstained: 'false'}, false],
    [{...assessment, reasons: []}, false], [{...assessment, coverage: []}, false],
    [{...assessment, coverage: {service: 2}}, false], [{...assessment, reasons: [3]}, false]]) {
    const body = {incident_id: 'INC-A', revision: 1,
      context: {availability: 'UNKNOWN', lifecycle_stage: 'ESCALATED', trigger_sources: [], source_refs: []},
      payload: {incident_id: 'INC-A', affected_services: [], evidence: [], service_signals: [], root_cause_ranking: []},
      timeline: {events: [], next_after_revision: null},
      ...(value === undefined ? {} : {rca_assessment: value})};
    const client = new IncidentClient('fixture', async () => new Response(JSON.stringify(body)));
    if (valid) assert.deepEqual((await client.context('INC-A', 1, 0)).rca_assessment, value);
    else await assert.rejects(client.context('INC-A', 1, 0), error => error.code === 'invalid_response');
  }
});
