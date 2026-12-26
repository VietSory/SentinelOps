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

const TEST_DIR = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(TEST_DIR, '../..');
const BUNDLE_DIR = path.join(REPO_ROOT, 'docs/reports/aws-demo-20261129');
const EXPORT_SCRIPT = path.join(REPO_ROOT, 'web/scripts/export-published-verification.mjs');

function assertOfflineSafe(html) {
  assert.match(html, /default-src 'none'/);
  assert.doesNotMatch(html, /<script/i);
  assert.doesNotMatch(html, /https?:\/\//i);
  assert.doesNotMatch(html, /"proposal_version"\s*:/);
  assert.doesNotMatch(html, /"source_runner_binding"\s*:/);
  assert.doesNotMatch(html, /"verification_version"\s*:/);
  assert.doesNotMatch(html, /"used_before"\s*:/);
}

test('manifest verifies bytes and sha256 for all referenced receipts and rejects tampered file', () => {
  const { manifest, byPath } = loadVerifiedManifest(BUNDLE_DIR);
  assert.equal(manifest.files.length, 11);
  for (const [relPath, entry] of byPath.entries()) {
    const raw = fs.readFileSync(path.join(BUNDLE_DIR, relPath));
    assert.equal(raw.length, entry.sourceBytes, `bytes mismatch for ${relPath}`);
    assert.equal(sha256Hex(raw), entry.sourceSha256, `sha256 mismatch for ${relPath}`);
  }

  // Tamper check on isolated temp copy
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'sentinelops-tamper-'));
  try {
    fs.copyFileSync(path.join(BUNDLE_DIR, 'evidence-manifest.json'), path.join(tmpDir, 'evidence-manifest.json'));
    const targetRel = 'receipts/reject/final-receipt.json';
    const targetAbs = path.join(tmpDir, targetRel);
    fs.mkdirSync(path.dirname(targetAbs), { recursive: true });
    const orig = fs.readFileSync(path.join(BUNDLE_DIR, targetRel), 'utf8');
    fs.writeFileSync(targetAbs, `${orig} `, 'utf8');
    assert.throws(() => buildPublishedRecord('reject', { bundleDir: tmpDir }), /Byte count mismatch|SHA-256 mismatch/);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('oom-normal covers 64Mi/256Mi, HTTP Ready, and avoids fabricated revision/MTTR/SLO/identity', () => {
  const record = buildPublishedRecord('oom-normal', { bundleDir: BUNDLE_DIR, locale: 'vi' });
  const html = renderVerificationHtml(record);
  assertOfflineSafe(html);
  assert.equal(record.sourceMode, 'published-receipt');
  assert.equal(record.incident.revision, null);
  assert.equal(record.timings.mttrMin, null);
  assert.equal(record.proposals[0].approvedBy, null);
  assert.match(html, /BIÊN NHẬN ĐÃ CÔNG BỐ/);
  assert.match(html, /64Mi/);
  assert.match(html, /256Mi/);
  assert.match(html, /stable-ready-pod-and-30s-http-success/);
  assert.match(html, /HTTP Ready/);
  assert.match(html, /<dt>Dispatches<\/dt><dd>1<\/dd>/);
  assert.match(html, /Chưa có revision/);
  assert.match(html, /Thiếu bằng chứng/);
  assert.match(html, /Chưa đo/);
  assert.match(html, /evidence-manifest\.json/);
  assert.match(html, /receipts\/oom-normal\/final-receipt\.json/);
  assert.doesNotMatch(html, /@example\.com|rev 1|rev 2/);
});

test('reject keeps reject decision, exact 0 counts, and distinguishes 0 from missing', () => {
  const record = buildPublishedRecord('reject', { bundleDir: BUNDLE_DIR, locale: 'vi' });
  const html = renderVerificationHtml(record);
  assertOfflineSafe(html);
  assert.equal(record.incident.revision, null);
  assert.equal(record.proposals[0].decision, 'reject');
  assert.equal(record.proposals[0].approvedBy, null);
  assert.equal(record.actions[0].dispatches, 0);
  assert.equal(record.timings.mttrMin, null);
  assert.match(html, /<dt>Quyết định<\/dt><dd>reject<\/dd>/);
  assert.match(html, /<dt>Dispatches<\/dt><dd>0<\/dd>/);
  assert.match(html, /<dt>mutation_count<\/dt><dd>0<\/dd>/);
  assert.match(html, /<dt>dispatch_delta<\/dt><dd>0<\/dd>/);
  assert.match(html, /Chưa có revision/);
  assert.match(html, /receipts\/reject\/final-receipt\.json/);

  // Verify missing counts stay distinct from 0 when omitted in a synthetic temp receipt
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'sentinelops-reject-missing-'));
  try {
    const rel = 'receipts/reject/final-receipt.json';
    const synthetic = JSON.stringify({
      verdict: 'PASS_REJECT',
      proposal_id: 'prop-missing',
      incident_id: 'INC-missing-counts',
      decision: 'reject',
      reject_at: '2026-11-29T11:11:22Z',
      completed_at: '2026-11-29T11:31:33Z',
    });
    const buf = Buffer.from(synthetic, 'utf8');
    fs.mkdirSync(path.dirname(path.join(tmpDir, rel)), { recursive: true });
    fs.writeFileSync(path.join(tmpDir, rel), buf);
    fs.writeFileSync(path.join(tmpDir, 'evidence-manifest.json'), JSON.stringify({
      files: [{
        published_path: rel,
        source_bytes: buf.length,
        source_sha256: sha256Hex(buf),
      }],
    }));
    const missingRecord = buildPublishedRecord('reject', { bundleDir: tmpDir, locale: 'vi' });
    const missingHtml = renderVerificationHtml(missingRecord);
    assert.equal(missingRecord.actions[0].dispatches, null);
    assert.match(missingHtml, /<dt>Dispatches<\/dt><dd>Chưa đo<\/dd>/);
    assert.match(missingHtml, /mutation_count=thiếu/);
    assert.match(missingHtml, /dispatch_delta=thiếu/);
    assert.doesNotMatch(missingHtml, /<dt>mutation_count<\/dt><dd>0<\/dd>/);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test('abrupt-retry covers post-rollback telemetry, bucket count, revision 2, and limits', () => {
  const record = buildPublishedRecord('abrupt-retry', { bundleDir: BUNDLE_DIR, locale: 'vi' });
  const html = renderVerificationHtml(record);
  assertOfflineSafe(html);
  assert.equal(record.incident.revision, 2);
  assert.equal(record.actions[0].dispatches, 1);
  assert.equal(record.timings.mttrMin, null);
  assert.equal(record.timings.warningLeadSec, null);
  assert.equal(record.proposals[0].approvedBy, null);
  assert.match(html, /rev 2/);
  assert.match(html, /telemetry_verified/);
  assert.match(html, /<dt>telemetry\.required_buckets<\/dt><dd>3<\/dd>/);
  assert.match(html, /<dt>telemetry\.support_bucket_count<\/dt><dd>3<\/dd>/);
  assert.match(html, /2026-11-29T13:36:00Z/);
  assert.match(html, /2026-11-29T13:37:00Z/);
  assert.match(html, /2026-11-29T13:38:00Z/);
  assert.match(html, /payment-service/);
  assert.match(html, /receipts\/abrupt-retry\/1\.json/);
  assert.match(html, /receipts\/abrupt-retry\/acceptance\.json/);
  assert.match(html, /Earlier abrupt FAIL preserved/);
});

test('gradual-reconstructed shows prominent reconstruction warning heading and preserves original FAIL', () => {
  const viRecord = buildPublishedRecord('gradual-reconstructed', { bundleDir: BUNDLE_DIR, locale: 'vi' });
  const viHtml = renderVerificationHtml(viRecord);
  assertOfflineSafe(viHtml);
  assert.equal(viRecord.incident.revision, 2);
  assert.equal(viRecord.timings.warningLeadSec, 180);
  assert.equal(viRecord.timings.mttrMin, null);
  assert.equal(viRecord.proposals[0].approvedBy, null);
  assert.match(viHtml, /<h1>\[TÁI DỰNG — KHÔNG PHẢI LẦN CHẠY MỚI\][^<]*<\/h1>/);
  assert.match(viHtml, /CẢNH BÁO TÁI DỰNG/);
  assert.match(viHtml, /3m 00s/);
  assert.match(viHtml, /FAIL: warning,lead_seconds,deploy_to_breach_seconds,notifications/);
  assert.match(viHtml, /PASS_RECONSTRUCTED_REVALIDATION_ONLY/);
  assert.match(viHtml, /receipts\/gradual\/reconstructed-round-1\.json/);
  assert.match(viHtml, /receipts\/gradual\/original-round-1\.json/);
  assert.match(viHtml, /receipts\/gradual\/reconstruction-provenance\.json/);

  const enRecord = buildPublishedRecord('gradual-reconstructed', { bundleDir: BUNDLE_DIR, locale: 'en' });
  const enHtml = renderVerificationHtml(enRecord);
  assertOfflineSafe(enHtml);
  assert.match(enHtml, /<h1>\[RECONSTRUCTED — NOT FRESH NATIVE\][^<]*<\/h1>/);
  assert.match(enHtml, /RECONSTRUCTION WARNING/);
});

test('single Node CLI exports all 4 cases to output directory', () => {
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'sentinelops-pub-export-'));
  try {
    const stdout = execFileSync(process.execPath, [EXPORT_SCRIPT, '--out', outDir, '--locale', 'vi'], {
      encoding: 'utf8',
    });
    const parsed = JSON.parse(stdout);
    assert.equal(parsed.ok, true);
    assert.equal(parsed.count, 4);
    assert.deepEqual(parsed.files.map((f) => f.case), PUBLISHED_CASES);
    for (const file of parsed.files) {
      assert.equal(fs.existsSync(file.outPath), true);
      const buf = fs.readFileSync(file.outPath);
      assert.equal(buf.length, file.bytes);
      assert.equal(sha256Hex(buf), file.sha256);
      assertOfflineSafe(buf.toString('utf8'));
    }

    // Export helper API also works directly
    const single = exportPublishedVerification({ bundleDir: BUNDLE_DIR, outDir, caseName: 'oom-normal', locale: 'en' });
    assert.equal(single.length, 1);
    assert.match(fs.readFileSync(single[0].outPath, 'utf8'), /<html lang="en">/);
  } finally {
    fs.rmSync(outDir, { recursive: true, force: true });
  }
});
