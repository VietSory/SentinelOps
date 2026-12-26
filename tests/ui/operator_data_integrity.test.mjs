import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {mount as mountProposalwatch} from '../../src/sentinelops/ui/assets/proposalwatch.js';

const appSource = readFileSync(new URL('../../src/sentinelops/ui/assets/app.js', import.meta.url), 'utf8');

function dom() {
  class El {
    constructor(tag, text = '') {
      this.tagName = tag.toUpperCase(); this.ownerDocument = doc; this.children = []; this.parentNode = null;
      this.dataset = {}; this.textContent = text; this.hidden = false; this.disabled = false;
    }
    get firstElementChild() { return this.children[0] || null; }
    get nextElementSibling() { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] || null; }
    append(...nodes) { for (const n of nodes) { if (n?.parentNode) n.remove(); n.parentNode = this; this.children.push(n); } }
    insertBefore(n, ref) {
      if (n.parentNode) n.remove(); n.parentNode = this;
      const i = ref ? this.children.indexOf(ref) : -1;
      i >= 0 ? this.children.splice(i, 0, n) : this.children.push(n);
    }
    replaceChildren(...nodes) { for (const n of this.children) n.parentNode = null; this.children = []; this.append(...nodes); }
    remove() { const i = this.parentNode?.children.indexOf(this) ?? -1; if (i >= 0) this.parentNode.children.splice(i, 1); this.parentNode = null; }
    setAttribute() {} addEventListener() {} removeEventListener() {} focus() {} scrollIntoView() {}
  }
  const win = {isSecureContext: false, setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {}, addEventListener() {}, removeEventListener() {}};
  const doc = {visibilityState: 'visible', defaultView: win, createElement: tag => new El(tag), createTextNode: text => new El('#text', String(text)), addEventListener() {}, removeEventListener() {}};
  const text = el => [el.textContent, ...el.children.map(text)].join(' ');
  const cards = el => el.tagName === 'ARTICLE' ? [el] : el.children.flatMap(cards);
  return {doc, text, cards};
}

const pastIso = offsetMs => new Date(Date.now() + offsetMs).toISOString();
const row = (id, status, {version = 'runbook-proposal/v1', runbook = 'pod-memory-limit-demo/v1', expiresOffset = -60_000} = {}) => ({
  proposal: {
    proposal_version: version, proposal_id: id.padStart(64, '0'), incident_id: `INC-${id}`, incident_revision: 1,
    runbook_id: 'increase-memory-limit', executor_runbook: runbook, created_at: pastIso(-900_000),
    ...(version === 'runbook-proposal/v2' ? {approval_policy: 'pending-until-decision/v1'} : {expires_at: pastIso(expiresOffset)}),
  },
  proposal_sha256: 'a'.repeat(64), current_revision: 1, status,
});

async function mountWatch(items) {
  const {doc, text, cards} = dom();
  const root = doc.createElement('div');
  const handle = mountProposalwatch(root, {client: {get: async () => ({items, has_more: false})}, pollMs: 60000});
  await new Promise(resolve => setImmediate(resolve));
  const summary = {rootText: text(root), cards: cards(root).map(c => ({status: c.dataset.status, text: text(c)}))};
  handle.destroy();
  return summary;
}

test('proposalwatch preserves v1 OOM executing statuses past TTL alongside pending proposals', async () => {
  const pending = row('3', 'pending', {expiresOffset: 300_000});
  for (const status of ['dispatching', 'verifying']) {
    const out = await mountWatch([row('1', status), pending]);
    assert.doesNotMatch(out.rootText, /Proposal status unknown/);
    assert.equal(out.cards.length, 2);
    assert.equal(out.cards[0].status, status);
    assert.match(out.cards[0].text, status === 'dispatching' ? /Dispatching/ : /Verifying/);
    assert.match(out.cards[0].text, /Execution is (dispatching|verifying)/);
    assert.doesNotMatch(out.cards[0].text, /TTL has ended|RCA evidence reached/);
    assert.equal(out.cards[1].status, 'pending');
  }
});

test('proposalwatch supports v2 OOM statuses and rejects them for non-memory runbooks', async () => {
  const items = ['dispatching', 'verifying', 'recovered', 'blocked', 'escalated', 'rejected']
    .map((status, i) => row(String(i + 1), status, {version: 'runbook-proposal/v2'}));
  const out = await mountWatch([...items, row('9', 'pending', {version: 'runbook-proposal/v2'})]);
  assert.doesNotMatch(out.rootText, /Proposal status unknown/);
  const byStatus = new Map(out.cards.map(card => [card.status, card.text]));
  assert.equal(out.cards.length, 7);
  assert.ok(byStatus.has('pending'));
  assert.match(byStatus.get('dispatching'), /Dispatching.*Execution is dispatching/);
  assert.match(byStatus.get('verifying'), /Verifying.*Execution is verifying/);
  assert.match(byStatus.get('recovered'), /Recovered.*Execution completed/);
  assert.match(byStatus.get('blocked'), /Blocked.*blocked by a safeguard/);
  assert.match(byStatus.get('escalated'), /Escalated.*engineer review/);
  assert.match(byStatus.get('rejected'), /Rejected.*execution was skipped/);

  const rejected = await mountWatch([row('a', 'recovered', {runbook: 'other-runbook/v1'})]);
  assert.match(rejected.rootText, /Proposal status unknown/);
});

test('overview renders rca_assessment abstention/coverage and nullable degradation_risk preserving 0', () => {
  const {doc, text} = dom();
  const helpers = appSource.slice(appSource.indexOf('const node ='), appSource.indexOf('function status(container,'));
  const views = appSource.slice(appSource.indexOf('function fact(label, value)'), appSource.indexOf('function evidence(detail)'));
  const ctx = vm.createContext({document: doc, Date, Number, String, Array, Object, Set, Map, tab: 'overview', highlightedEvidence: null, workspace: {state: {}}, renderDetail() {}});
  const overview = vm.runInContext(`${helpers}\n${views}\noverview;`, ctx);
  const base = {
    incident_id: 'INC-1', revision: 1, recorded_at: '2026-01-01T00:00:00Z',
    context: {lifecycle_stage: 'INCIDENT', availability: 'UNKNOWN', recovery_source: null, trigger_sources: []},
    payload: {
      incident_id: 'INC-1', evidence: [], root_cause_ranking: [],
      service_signals: [{service: 'payment-service', anomaly_score: 0, degradation_risk: null}],
    },
  };
  const abstained = text(overview({...base, rca_assessment: {abstained: true, reasons: ['insufficient-margin'], coverage: {'payment-service': 0, 'checkout-service': 0.8}}}));
  assert.match(abstained, /RCA abstained/);
  assert.match(abstained, /insufficient-margin/);
  assert.match(abstained, /payment-service: 0\.000/);
  assert.match(abstained, /Anomaly 0\.000/);
  assert.match(abstained, /Risk Unavailable/);

  const qualified = text(overview({...base, rca_assessment: {abstained: false, reasons: [], coverage: {'payment-service': 1}}}));
  assert.match(qualified, /RCA qualification recorded/);
});
