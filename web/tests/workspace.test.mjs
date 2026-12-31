import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';

async function loadWorkspaceModule() {
  let src = fs.readFileSync(new URL('../src/live/workspace.ts', import.meta.url), 'utf8');
  src = src.replace(
    /import\s+\{[^}]+\}\s+from\s+['"]\.\/adminSession['"];/,
    'const ADMIN_PATH = "/ui/admin/"; const OPERATIONS_PATH = "/ui/";',
  );
  const js = stripTypeScriptTypes(src);
  return import(`data:text/javascript;base64,${Buffer.from(js).toString('base64')}`);
}

const ws = await loadWorkspaceModule();

const CLOUD_ECOM = {
  id: 'ecommerce',
  name: 'Shop Cloud',
  kind: 'ecommerce',
  port: 443,
  origin: 'https://d111aaa.cloudfront.net',
  revision: 1,
};

const CLOUD_EDU = {
  id: 'education',
  name: 'Campus Cloud',
  kind: 'education',
  port: 443,
  origin: 'https://d222bbb.cloudfront.net',
  revision: 2,
};

const LOCAL_ECOM = {
  id: 'ecommerce',
  name: 'Shop Local',
  kind: 'ecommerce',
  port: 18000,
  revision: 1,
};

const LOCAL_EDU = {
  id: 'education',
  name: 'Campus Local',
  kind: 'education',
  port: 18001,
  revision: 2,
};

test('isValidCloudOrigin enforces canonical HTTPS cloudfront.net origins on port 443', () => {
  assert.equal(ws.isValidCloudOrigin('https://d111aaa.cloudfront.net', 443), true);
  assert.equal(ws.isValidCloudOrigin('https://sub.d111aaa.cloudfront.net', 443), true);

  for (const [badOrigin, port] of [
    ['http://d111aaa.cloudfront.net', 443],
    ['https://d111aaa.cloudfront.net', 8443],
    ['https://d111aaa.cloudfront.net:443', 443],
    ['https://d111aaa.cloudfront.net:8443', 443],
    ['https://d111aaa.cloudfront.net/', 443],
    ['https://d111aaa.cloudfront.net/ui/', 443],
    ['https://d111aaa.cloudfront.net?lang=en', 443],
    ['https://d111aaa.cloudfront.net#frag', 443],
    ['https://user:pass@d111aaa.cloudfront.net', 443],
    ['https://D111AAA.CLOUDFRONT.NET', 443],
    ['https://cloudfront.net', 443],
    ['https://evilcloudfront.net', 443],
    ['https://d111aaa.cloudfront.net.evil.example', 443],
    ['https://127.0.0.1', 443],
    ['', 443],
    [null, 443],
  ]) {
    assert.equal(ws.isValidCloudOrigin(badOrigin, port), false, `should reject ${String(badOrigin)}:${port}`);
  }
});

test('parseWorkspaceConfig supports two CloudFront workspaces sharing port 443', () => {
  const cfg = ws.parseWorkspaceConfig(
    { workspace: CLOUD_ECOM, workspaces: [CLOUD_ECOM, CLOUD_EDU] },
    CLOUD_ECOM.origin,
  );
  assert.deepEqual(cfg.workspace, CLOUD_ECOM);
  assert.deepEqual(cfg.workspaces.map((item) => item.id), ['ecommerce', 'education']);
  assert.equal(ws.formatWorkspaceOrigin(CLOUD_ECOM), 'https://d111aaa.cloudfront.net');
  assert.equal(ws.formatWorkspaceOrigin(CLOUD_EDU).includes('127.0.0.1'), false);

  // Deduplicates duplicate origin even when ids differ.
  const dupOrigin = ws.parseWorkspaceConfig(
    {
      workspace: CLOUD_ECOM,
      workspaces: [CLOUD_ECOM, { ...CLOUD_EDU, origin: CLOUD_ECOM.origin }],
    },
    CLOUD_ECOM.origin,
  );
  assert.equal(dupOrigin.workspaces.length, 1);

  // Rejects mismatched current origin and HTTP downgrade.
  assert.equal(
    ws.parseWorkspaceConfig({ workspace: CLOUD_ECOM, workspaces: [CLOUD_ECOM, CLOUD_EDU] }, 'https://d999zzz.cloudfront.net').workspace,
    null,
  );
  assert.equal(
    ws.parseWorkspaceConfig({ workspace: CLOUD_ECOM, workspaces: [CLOUD_ECOM, CLOUD_EDU] }, 'http://d111aaa.cloudfront.net').workspace,
    null,
  );

  // Rejects mixing local HTTP entries into cloud HTTPS list (no downgrade).
  const mixed = ws.parseWorkspaceConfig(
    { workspace: CLOUD_ECOM, workspaces: [CLOUD_ECOM, LOCAL_EDU, CLOUD_EDU] },
    CLOUD_ECOM.origin,
  );
  assert.deepEqual(mixed.workspaces.map((item) => item.id), ['ecommerce', 'education']);

  // Rejects local config without origin when page is served over HTTPS.
  assert.equal(
    ws.parseWorkspaceConfig({ workspace: LOCAL_ECOM, workspaces: [LOCAL_ECOM, LOCAL_EDU] }, CLOUD_ECOM.origin).workspace,
    null,
  );
});

test('parseWorkspaceConfig preserves local and legacy absent behavior', () => {
  assert.deepEqual(ws.parseWorkspaceConfig({ mode: 'oidc' }, undefined), { workspace: null, workspaces: [] });

  const localCfg = ws.parseWorkspaceConfig(
    { workspace: LOCAL_ECOM, workspaces: [LOCAL_ECOM, LOCAL_EDU, CLOUD_EDU] },
    'http://127.0.0.1:18000',
  );
  assert.equal(localCfg.workspace.id, 'ecommerce');
  assert.deepEqual(localCfg.workspaces.map((item) => item.id), ['ecommerce', 'education']);
  assert.equal(ws.formatWorkspaceOrigin(LOCAL_ECOM), '127.0.0.1:18000');

  const stale = ws.parseWorkspaceConfig(
    { workspace: { ...LOCAL_EDU, name: 'Updated', revision: 3 }, workspaces: [LOCAL_ECOM, LOCAL_EDU] },
    'http://127.0.0.1:18001',
  );
  assert.equal(stale.workspaces[1].name, 'Updated');
  assert.equal(stale.workspaces[1].revision, 3);
});

test('both workspace links stay on the catalog origin and retain only lang', () => {
  const storage = new Map();
  const tab = {setItem: (k, v) => storage.set(k, v)};
  for (const [shop, school, origin] of [
    [CLOUD_ECOM, CLOUD_EDU, CLOUD_ECOM.origin],
    [LOCAL_ECOM, LOCAL_EDU, 'http://127.0.0.1:18000'],
  ]) {
    const catalog = [shop, school];
    const location = {origin, search: '?lang=en&token=discard'};
    assert.equal(ws.workspaceDestination(school, catalog, 'operations', location, tab), origin + '/ui/?lang=en');
    assert.deepEqual([...storage.values()], ['education']);
    assert.equal(ws.workspaceDestination(shop, catalog, 'admin', {origin, search: ''}, tab), origin + '/ui/admin/');
    assert.deepEqual([...storage.values()], ['ecommerce']);
    for (const fake of [{...school, port: 8443}, {...school, origin: 'https://evil.cloudfront.net'}]) {
      assert.equal(ws.workspaceDestination(fake, catalog, 'admin', location, tab), null);
    }
    assert.equal(ws.workspaceDestination(school, catalog, 'admin', {origin: 'https://evil.cloudfront.net'}, tab), null);
  }
});

test('Education selection pins the API prefix and fails closed on client mismatch or outage', async t => {
  const primary = {mode: 'oidc', client_id: 'shop', workspace: CLOUD_ECOM, workspaces: [CLOUD_ECOM, CLOUD_EDU]};
  const education = {...primary, workspace: CLOUD_EDU, client_id: 'school', external_only: true, external_incidents_enabled: true};
  globalThis.location = {origin: CLOUD_ECOM.origin, hash: ''};
  globalThis.sessionStorage = {getItem: () => 'education'};
  t.after(() => { delete globalThis.location; delete globalThis.sessionStorage; });
  let response = education;
  const calls = [];
  t.mock.method(globalThis, 'fetch', async path => {
    calls.push(path);
    return path === '/ui/auth-config' ? Response.json(primary) : Response.json(response);
  });
  const session = await ws.loadWorkspaceSession();
  assert.equal(session.config.client_id, 'school');
  const request = ws.workspaceFetcher(session.prefix);
  await request('/v1/admin/workspace');
  assert.deepEqual(calls, ['/ui/auth-config', '/v1/workspaces/education/ui/auth-config',
    '/v1/workspaces/education/v1/admin/workspace']);
  assert.throws(() => request('/v1/incidents'));
  assert.throws(() => request('https://evil.example/v1/admin/workspace'));
  for (response of [primary, {...education, client_id: 'shop'}, {...education, external_only: false}, null]) {
    const failed = await ws.loadWorkspaceSession();
    assert.equal(failed.config.mode, 'unavailable');
    assert.equal(failed.workspace.id, 'education');
  }
});

test('workspace UI never hardcodes 127.0.0.1 and Education OIDC stays external_only', () => {
  const selector = fs.readFileSync(new URL('../src/components/WorkspaceSelector.tsx', import.meta.url), 'utf8');
  const panels = fs.readFileSync(new URL('../src/admin/WorkspacePanels.tsx', import.meta.url), 'utf8');
  const liveApp = fs.readFileSync(new URL('../src/live/LiveApp.tsx', import.meta.url), 'utf8');

  assert.equal(selector.includes('127.0.0.1'), false);
  assert.equal(panels.includes('127.0.0.1'), false);
  assert.equal(liveApp.includes('127.0.0.1'), false);
  assert.equal(selector.includes('aria-label={manageLabel}'), true);

  assert.equal(liveApp.includes("(mode==='manual'||mode==='oidc')&&externalIncidentsEnabled&&authConfig?.external_only===true"), true);
  assert.equal(liveApp.includes('}else if(configExternalOnly){'), true);
  assert.equal(liveApp.includes('if(externalOnlyRef.current){'), true);
});
