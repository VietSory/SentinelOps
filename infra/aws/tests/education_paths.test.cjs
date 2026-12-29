const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const hcl = fs.readFileSync(path.join(__dirname, '..', 'edge.tf'), 'utf8');
const match = hcl.match(/resource "aws_cloudfront_function" "education_paths"[\s\S]*?code\s*=\s*<<-JS\n([\s\S]*?)\n\s*JS/);
assert.ok(match, 'education_paths CloudFront function missing');
const context = vm.createContext({});
vm.runInContext(match[1], context);

for (const uri of ['/ui', '/ui/', '/ui/callback', '/ui/admin/', '/ui/assets/app.js',
  '/v1/admin/endpoints', '/v1/operations/external-incidents']) {
  test(`education allows ${uri}`, () => {
    const request = {method: 'GET', uri, querystring: {code: {value: 'a%2Bb'}}};
    assert.equal(context.handler({request}), request);
  });
}

for (const uri of ['/', '/v1', '/ui-other', '/ready', '/ready/incidents',
  '/grafana', '/grafana/', '/grafana/public/plugins/jaeger/module.js',
  '/docs', '/redoc', '/openapi.json', '/internal/faults', '/metrics',
  '/prometheus/', '/jaeger/', '/ui/../docs', '/ui//assets/app.js', '/%75i/', '/ui\\..\\docs']) {
  test(`education denies ${uri}`, () => {
    assert.equal(context.handler({request: {method: 'GET', uri}}).statusCode, 403);
  });
}
