import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { copyFile, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { checkHandoffs } from '../check_handoffs.mjs';

const repo = new URL('../../../', import.meta.url);
const script = fileURLToPath(new URL('../check_handoffs.mjs', import.meta.url));
const sample = new URL('ConstraintModelingAgent/code/acceptance/a02-engineering/handoff.json', repo);
const exec = promisify(execFile);

async function temporary(t) {
  const directory = await mkdtemp(join(tmpdir(), 't5-handoffs-test-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  return directory;
}

function cli(directory, ...args) {
  return exec(process.execPath, [script, ...args], { cwd: directory, timeout: 30_000 });
}

test('public single and batch archives persist with pinned T1 sources and both downstream readers load one engineering version', async () => {
  const report = await checkHandoffs();
  assert.equal(report.status, 'passed');
  assert.equal(report.t1_to_t2.task_scope, 'real_mode_evidence_draft');
  const { single, batch } = report.t1_to_t2;
  assert.deepEqual([single.primary, single.background, batch.primary, batch.background], [22, 4, 24, 4]);
  assert.deepEqual(batch.documents.map(({ document_id, status }) => [document_id, status]),
    [['L01', 'imported'], ['L05', 'empty'], ['L07', 'imported']]);
  assert.equal(batch.documents[1].empty_reason, 'no_retained_records');
  assert.ok(batch.documents.every(({ source_check }) => source_check === 'pinned_t1_artifacts'));
  assert.equal(batch.documents[0].attribution_origins.cited_research, 1);
  assert.ok(single.documents[0].verified_ir_fragments >= 26);
  assert.equal(single.documents[0].source_block_processing_complete, false);
  assert.deepEqual([single.medical_quality_approved, batch.medical_quality_approved], [false, false]);

  const { readers, purpose, binding, confirmation_event_id, model_valid, generation_ready, official_reader_dispatch_rejections }
    = report.t2_to_t3_and_t4;
  const original = JSON.parse(await readFile(sample));
  assert.deepEqual(readers, {
    T3: 'python3 -m region_augmentation preflight', T4: 'python3 -m dataset_curation read-t2 --purpose preflight',
  });
  assert.equal(purpose, 'preflight');
  assert.deepEqual(binding, { ...original.binding, bundle_digest: original.bundle_digest });
  assert.equal(confirmation_event_id, original.confirmation.id);
  assert.equal(model_valid, true);
  assert.equal(generation_ready, false);
  assert.deepEqual(official_reader_dispatch_rejections, { T3: 'handoff_purpose_mismatch', T4: 'handoff_purpose_mismatch' });
  assert.ok(report.not_run.includes('A01_clinical_acceptance') && report.not_run.includes('A02_clinical_acceptance'));
});

test('CLI accepts archive overrides and a different preflight at its expected revision', async (t) => {
  const directory = await temporary(t);
  const single = join(directory, 'single.tar.gz');
  const batch = join(directory, 'batch.tar.gz');
  const expected = join(directory, 'expected.json');
  const output = join(directory, 'report.json');
  const alternate = new URL('RegionAugmentationEngine/code/evidence/engineering-2026-11-24/t2/preflight-bundle.json', repo);
  const bundle = JSON.parse(await readFile(alternate));
  await Promise.all([
    copyFile(new URL('../fixtures/t1-development-single.tar.gz', import.meta.url), single),
    copyFile(new URL('../fixtures/t1-development-batch.tar.gz', import.meta.url), batch),
    writeFile(expected, JSON.stringify({ rules_version: bundle.binding.rules_version })),
  ]);
  const { stdout } = await cli(directory, '--single', single, '--batch', batch, '--handoff', fileURLToPath(alternate),
    '--expected-binding', expected, '--out', output);
  assert.equal(stdout, '');
  const report = JSON.parse(await readFile(output));
  assert.equal(report.t1_to_t2.single.archive, 'cli_override');
  assert.equal(report.t1_to_t2.batch.archive, 'cli_override');
  assert.equal(report.t2_to_t3_and_t4.archive, 'cli_override');
  assert.equal(report.t2_to_t3_and_t4.binding.bundle_digest, bundle.bundle_digest);
  assert.ok(!JSON.stringify(report).includes(directory));
});

test('CLI rejects a corrupt T1 archive through the real HTTP importer', async (t) => {
  const directory = await temporary(t);
  const source = join(directory, 'broken.tar.gz');
  const output = join(directory, 'report.json');
  await writeFile(source, 'truncated T1 archive');
  await assert.rejects(cli(directory, '--single', source, '--out', output), (error) => {
    assert.equal(error.code, 1);
    assert.match(error.stderr, /POST 422 empty_retained_package \(invalid_archive\)/u);
    return true;
  });
  await assert.rejects(readFile(output), { code: 'ENOENT' });
});

test('CLI rejects an expected rules version inconsistent with an otherwise valid bundle', async (t) => {
  const directory = await temporary(t);
  const expected = join(directory, 'different-version.json');
  await writeFile(expected, JSON.stringify({ rules_version: '0'.repeat(64) }));
  await assert.rejects(cli(directory, '--expected-binding', expected), (error) => {
    assert.equal(error.code, 1);
    assert.equal(error.stdout, '');
    assert.match(error.stderr, /handoff_binding_mismatch/u);
    return true;
  });
});

test('CLI rejects a T2 bundle with rules changed after packaging', async (t) => {
  const directory = await temporary(t);
  const input = join(directory, 'changed.json');
  const bundle = JSON.parse(await readFile(sample));
  bundle.artifacts.rules.pop();
  await writeFile(input, JSON.stringify(bundle));
  await assert.rejects(cli(directory, '--handoff', input), (error) => {
    assert.equal(error.code, 1);
    assert.equal(error.stdout, '');
    assert.match(error.stderr, /invalid_handoff/u);
    return true;
  });
});

test('CLI rejects a review-only engineering handoff for preflight', async (t) => {
  const directory = await temporary(t);
  const review = new URL('RegionAugmentationEngine/code/evidence/functional-stage/capability/review/inputs/t2-review.json', repo);
  await assert.rejects(cli(directory, '--handoff', fileURLToPath(review)), (error) => {
    assert.equal(error.code, 1);
    assert.equal(error.stdout, '');
    assert.match(error.stderr, /handoff_purpose_mismatch/u);
    return true;
  });
});
