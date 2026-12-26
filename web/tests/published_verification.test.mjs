import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  PUBLISHED_CASES,
  buildPublishedRecord,
  exportPublishedVerification,
  loadVerifiedManifest,
  sha256Hex,
} from '../scripts/export-published-verification.mjs';
import { renderVerificationHtml } from '../src/live/verificationExport.ts';

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const BUNDLE_DIR = path.join(REPO_ROOT, 'docs/reports/aws-demo-20261129');
const EXPORT_SCRIPT = path.join(REPO_ROOT, 'web/scripts/export-published-verification.mjs');

const factMap = (record) => new Map(record.actions[0]?.facts ?? []);

function assertSafeHtml(html) {
  assert.match(html, /default-src 'none'/);
  assert.doesNotMatch(html, /<script/i);
  assert.doesNotMatch(html, /https?:\/\//i);
}

test('manifest verifies all published receipts, rejects tamper, and avoids partial export', () => {
  const { manifest, byPath } = loadVerifiedManifest(BUNDLE_DIR);
  assert.equal(manifest.files.length, 11);
  for (const [rel, entry] of byPath.entries()) {
    const raw = fs.readFileSync(path.join(BUNDLE_DIR, rel));
    assert.equal(raw.length, entry.bytes, rel);
    assert.equal(sha256Hex(raw), entry.sha256, rel);
  }

  const tmpBundle = fs.mkdtempSync(path.join(os.tmpdir(), 'sentinelops-tamper-'));
  const tmpOut = path.join(tmpBundle, 'out');
  try {
    fs.copyFileSync(path.join(BUNDLE_DIR, 'evidence-manifest.json'), path.join(tmpBundle, 'evidence-manifest.json'));
    const rel = 'receipts/reject/final-receipt.json';
    fs.mkdirSync(path.dirname(path.join(tmpBundle, rel)), { recursive: true });
    fs.writeFileSync(path.join(tmpBundle, rel), `${fs.readFileSync(path.join(BUNDLE_DIR, rel), 'utf8')} `);
    assert.throws(() => exportPublishedVerification({ bundleDir: tmpBundle, outDir: tmpOut }), /Byte count mismatch|SHA-256 mismatch|ENOENT/);
    assert.equal(fs.existsSync(tmpOut), false);
  } finally {
    fs.rmSync(tmpBundle, { recursive: true, force: true });
  }
});

test('oom-normal record captures memory, probes, stable duration, decision=approve, and no fake fields', () => {
  const record = buildPublishedRecord('oom-normal', { locale: 'vi' });
  const f = factMap(record);
  assert.equal(record.sourceMode, 'published-receipt');
  assert.equal(record.incident.revision, null);
  assert.equal(record.proposals[0].decision, 'approve');
  assert.equal(record.proposals[0].approvedBy, null);
  assert.equal(record.actions[0].dispatches, 1);
  assert.equal(f.get('used_before.memory'), '64Mi');
  assert.equal(f.get('kubernetes.memory_limit'), '256Mi');
  assert.equal(f.get('state.successful_probes'), '16');
  assert.equal(f.get('stable_probe_seconds'), '31.07104');
  assert.equal(record.timings.mttrMin, null);
  assertSafeHtml(renderVerificationHtml(record));
});

test('reject record keeps decision=reject, exact 0 counts, observation window, and separates 0 from missing', () => {
  const record = buildPublishedRecord('reject', { locale: 'vi' });
  const f = factMap(record);
  assert.equal(record.incident.revision, null);
  assert.equal(record.proposals[0].decision, 'reject');
  assert.equal(record.proposals[0].approvedBy, null);
  assert.equal(record.actions[0].dispatches, 0);
  assert.equal(f.get('mutation_count'), '0');
  assert.equal(f.get('dispatch_delta'), '0');
  assert.equal(Number(f.get('observation_after_outcome_seconds')), 1202.157232);
  assert.equal(record.timings.mttrMin, null);
  assertSafeHtml(renderVerificationHtml(record));

  // Missing counts stay null/absent rather than coerced to 0
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'sentinelops-reject-missing-'));
  try {
    const rel = 'receipts/reject/final-receipt.json';
    const buf = Buffer.from(JSON.stringify({
      verdict: 'PASS_REJECT',
      proposal_id: 'prop-missing',
      incident_id: 'INC-missing',
      decision: 'reject',
      reject_at: '2026-11-29T11:11:22Z',
      completed_at: '2026-11-29T11:31:33Z',
    }), 'utf8');
    fs.mkdirSync(path.dirname(path.join(tmpDir, rel)), { recursive: true });
    fs.writeFileSync(path.join(tmpDir, rel), buf);
    fs.writeFileSync(path.join(tmpDir, 'evidence-manifest.json'), JSON.stringify({
      files: [{ published_path: rel, source_bytes: buf.length, source_sha256: sha256Hex(buf) }],
    }));
    const missing = buildPublishedRecord('reject', { bundleDir: tmpDir, locale: 'vi' });
    const mf = factMap(missing);
    assert.equal(missing.actions[0].dispatches, null);
    assert.equal(mf.has('mutation_count'), false);
    assert.equal(mf.has('dispatch_delta'), false);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('abrupt-retry record captures 1 dispatch, 3 SLO buckets, revision 2, and no fake timings', () => {
  const record = buildPublishedRecord('abrupt-retry', { locale: 'vi' });
  const f = factMap(record);
  assert.equal(record.incident.revision, 2);
  assert.equal(record.actions[0].dispatches, 1);
  assert.equal(f.get('telemetry.status'), 'telemetry_verified');
  assert.equal(f.get('telemetry.required_buckets'), '3');
  assert.equal(f.get('telemetry.support_bucket_count'), '3');
  assert.equal(record.timings.mttrMin, null);
  assert.equal(record.timings.warningLeadSec, null);
  assertSafeHtml(renderVerificationHtml(record));
});

test('gradual-reconstructed record uses short reconstruction title, 180s lead, and original FAIL provenance', () => {
  const vi = buildPublishedRecord('gradual-reconstructed', { locale: 'vi' });
  const en = buildPublishedRecord('gradual-reconstructed', { locale: 'en' });
  assert.equal(vi.incident.revision, 2);
  assert.equal(vi.timings.warningLeadSec, 180);
  assert.equal(vi.timings.mttrMin, null);
  assert.match(vi.incident.title, /^BẢN TÁI DỰNG/);
  assert.match(en.incident.title, /^RECONSTRUCTED/);
  assert.match(vi.sourceNote, /FAIL/);
  assert.equal(factMap(vi).get('fresh_native_producer'), 'false');
  assert.equal(vi.evidence.some((e) => e.category === 'original-fail'), true);
  assertSafeHtml(renderVerificationHtml(vi));
  assertSafeHtml(renderVerificationHtml(en));
});

test('CLI exports all 4 cases with --out and rejects unknown flags like --bundle', () => {
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'sentinelops-pub-export-'));
  try {
    const out = JSON.parse(execFileSync(process.execPath, [EXPORT_SCRIPT, '--out', outDir], { encoding: 'utf8' }));
    assert.equal(out.ok, true);
    assert.equal(out.count, 4);
    assert.deepEqual(out.files.map((f) => f.case), PUBLISHED_CASES);
    for (const file of out.files) {
      const buf = fs.readFileSync(file.outPath);
      assert.equal(buf.length, file.bytes);
      assert.equal(sha256Hex(buf), file.sha256);
    }
    assert.throws(() => execFileSync(process.execPath, [EXPORT_SCRIPT, '--out', outDir, '--bundle', '/tmp'], { stdio: 'pipe' }));
  } finally {
    fs.rmSync(outDir, { recursive: true, force: true });
  }
});
