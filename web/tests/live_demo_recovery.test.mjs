import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {createServer} from 'vite';
import {fileURLToPath} from 'node:url';

const require = createRequire(new URL('../package.json', import.meta.url));
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');
const server = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url)),
  optimizeDeps: {noDiscovery: true, include: []},
  server: {middlewareMode: true, hmr: false, watch: null},
  appType: 'custom',
  logLevel: 'error',
});
test.after(() => server.close());

const {verifiedSloOnset, warningLead, incidentTimeline} = await server.ssrLoadModule('/src/live/demoLogic.ts');
const {WarningLead} = await server.ssrLoadModule('/src/live/LiveApp.tsx');

const ONSET = '2026-12-07T13:20:00Z';
const DETECTED = '2026-12-07T13:24:32.063280Z';
const EPISODE = '2026-12-07T13:16:30Z';
const ev = (service, observedAt = ONSET) => ({
  id: `${service}-${observedAt}`,
  type: 'timeline',
  service,
  observed_at: observedAt,
  fact: `Verified SLO onset ${observedAt}; actual health decision clock ${DETECTED}`,
});

test('verifiedSloOnset reads evidence without first_anomaly_at and keeps the service that owns the onset', () => {
  assert.deepEqual(verifiedSloOnset([ev('payment-service')], 'payment-service'), {
    service: 'payment-service',
    observedAt: ONSET,
  });
  // Checkout owns the only recorded onset.
  assert.deepEqual(verifiedSloOnset([ev('checkout-service')], 'payment-service'), {
    service: 'checkout-service',
    observedAt: ONSET,
  });
  // Both present -> prefer ranked root service.
  assert.deepEqual(verifiedSloOnset([ev('checkout-service', '2026-12-07T13:19:00Z'), ev('payment-service')], 'payment-service'), {
    service: 'payment-service',
    observedAt: ONSET,
  });
  // Missing or malformed evidence stays null.
  assert.equal(verifiedSloOnset([{id: 'c', type: 'timeline', service: null, observed_at: DETECTED, fact: 'Actual local consumer'}], 'payment-service'), null);
  assert.equal(verifiedSloOnset([ev(null)], 'payment-service'), null);
  assert.equal(verifiedSloOnset([ev('payment-service', 'invalid')], 'payment-service'), null);
});

test('WarningLead names the onset service explicitly and stays empty without lead', () => {
  const lead = warningLead([EPISODE], ONSET);
  assert.equal(lead, 210);
  const steps = incidentTimeline({
    warning: new Date(Date.parse(ONSET) - lead * 1000).toISOString().replace('.000Z', 'Z'),
    breach: ONSET,
    incident: DETECTED,
  });
  assert.match(renderToStaticMarkup(React.createElement(WarningLead, {lead, steps, service: 'checkout-service', isEn: true})),
    /Warned 3m 30s before the checkout-service SLO breach\./);
  assert.match(renderToStaticMarkup(React.createElement(WarningLead, {lead, steps, service: 'checkout-service', isEn: false})),
    /Đã cảnh báo trước 3m 30s so với lúc checkout-service vi phạm SLO\./);
  assert.equal(renderToStaticMarkup(React.createElement(WarningLead, {lead: null, steps: [], isEn: true})), '');
});
