import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { packageHandoff as packageLegacyHandoff } from '../src/handoff-format.mjs';
import { readHandoff, serializeHandoff } from '../src/handoff.mjs';
import { createWorkbenchServer } from '../src/server.mjs';
import { WorkbenchStore } from '../src/store.mjs';

const stageEvidence = new URL('../../../RegionAugmentationEngine/code/evidence/functional-stage/', import.meta.url);
const fixtureSource = 'capability/preflight/inputs/t2-preflight.json';
const fixtureReport = 'capability/preflight/capability-a9529a7b9ad4a6a43cb6386732158ef5b2a6c5f0bb11b43798a00454770a08f2.json';
const realSource = 'localization/runtime/capability/t2-review.json';
const realReport = 'localization/runtime/capability/unconfigured/capability-d99444c9be0a870d1f92b019d4bba8041b4535948acacfdeabc1593ab6cbf1b1.json';
const hash = (bytes) => createHash('sha256').update(bytes).digest('hex');
const readEvidence = (name) => readFile(new URL(name, stageEvidence));

function seedRun(store, source, result = source.artifacts) {
  const { snapshot, confirmation, run } = source;
  const id = snapshot.task_id;
  const draft = {
    values: snapshot.confirmed_values, tendencies: [...snapshot.tendencies, ...snapshot.unselected_tendencies],
    background: snapshot.background, imports: snapshot.imports, feedbackReports: snapshot.feedback_reports,
  };
  store.transaction(() => {
    store.createTask({
      id, config_id: snapshot.config_id, task_type: snapshot.task_type, mode: snapshot.mode, created_at: confirmation.confirmed_at,
    }, draft);
    for (let revision = 1; revision < snapshot.config_revision; revision++) {
      store.revise(id, revision, draft, confirmation.confirmed_at);
    }
    store.confirm(confirmation);
    store.startRun({
      id: run.id, task_id: id, snapshot, purpose: run.purpose, request_key: 'archive',
      request_digest: 'archive', restart_run_id: null, started_at: confirmation.confirmed_at,
    });
    store.finishRun(id, run.id, 'completed', result, null, run.finished_at);
  });
  return `/api/tasks/${id}/runs/${run.id}`;
}

async function start(t, store) {
  const { server } = createWorkbenchServer({ database: ':memory:', store });
  t.after(async () => {
    await new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
    store.close();
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  return (path, options) => fetch(`http://127.0.0.1:${server.address().port}${path}`, options);
}

const upload = (request, runPath, bytes) => request(`${runPath}/capability-reports`, {
  method: 'POST', headers: { 'content-type': 'application/json' }, body: bytes,
});
const responseBytes = async (response) => Buffer.from(await response.arrayBuffer());
const post = (request, path, body) => request(path, {
  method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
});

test('migrates an old SQLite schema and archives the original engineering report and source exactly once', async (t) => {
  const [sourceBytes, reportBytes] = await Promise.all([readEvidence(fixtureSource), readEvidence(fixtureReport)]);
  const source = JSON.parse(sourceBytes);
  const directory = await mkdtemp(join(tmpdir(), 't2-capability-flow-'));
  const database = join(directory, 'workbench.sqlite');
  t.after(() => rm(directory, { recursive: true, force: true }));
  const beforeMigration = new WorkbenchStore(database);
  const runPath = seedRun(beforeMigration, source);
  beforeMigration.db.exec('DROP TABLE t5_batches; DROP TABLE capability_dispatches; DROP TABLE capability_reports;');
  beforeMigration.close();

  const request = await start(t, new WorkbenchStore(database));
  const other = await start(t, new WorkbenchStore(database));
  const handoffPath = `${runPath.replace('/runs/', '/handoffs/')}?purpose=preflight`;
  const originalDownload = await responseBytes(await request(handoffPath));
  assert.deepEqual(originalDownload, serializeHandoff(source));
  const receipts = await Promise.all([request, other, request].map(async (client) => {
    const response = await upload(client, runPath, reportBytes);
    const receipt = await response.json();
    assert.equal(response.status, 200, JSON.stringify(receipt));
    return receipt;
  }));
  const { report, run } = receipts[0];
  for (const receipt of receipts) assert.deepEqual(receipt, receipts[0]);
  assert.equal(report.sha256, hash(reportBytes));
  assert.equal(report.source_sha256, hash(sourceBytes));
  assert.equal(report.disposition, 'engineering_only');
  assert.deepEqual(report.binding, { ...source.binding, bundle_digest: source.bundle_digest });
  assert.equal(run.generation_ready, false);
  assert.equal(run.current_capability_report_sha256, null);
  assert.equal(run.capability_reports.length, 1);
  assert.deepEqual(run.result, source.artifacts);
  assert.deepEqual(await responseBytes(await other(handoffPath)), originalDownload);

  const archivePath = `${runPath}/capability-reports/${report.sha256}`;
  assert.deepEqual(await responseBytes(await other(archivePath)), reportBytes);
  assert.deepEqual(await responseBytes(await request(`${archivePath}/source`)), sourceBytes);
  assert.equal((await request(`${runPath.replace('/runs/', '/handoffs/')}?purpose=dispatch`)).status, 422);
  assert.deepEqual(await (await request(`${runPath}/t5-batch`)).json(), { batch: null });
  const denied = await post(request, `${runPath}/t5-batch`, { batchId: 'fixture', outputRef: '/tmp/fixture',
    operationId: 'a'.repeat(64), dispatchDigest: 'b'.repeat(64), inputsDigest: 'c'.repeat(64) });
  assert.equal(denied.status, 422);
  assert.equal((await denied.json()).code, 'generation_not_ready');
});

test('a valid negative report and a re-encoded retry retain the current decision and reject cross-version input', async (t) => {
  const [sourceBytes, reportBytes] = await Promise.all([readEvidence(realSource), readEvidence(realReport)]);
  const source = JSON.parse(sourceBytes);
  const report = JSON.parse(reportBytes);
  const store = new WorkbenchStore(':memory:');
  const runPath = seedRun(store, source);
  const request = await start(t, store);
  const initiallyInvalid = structuredClone(report);
  initiallyInvalid.binding.run_id = 'other-run';
  const invalid = await upload(request, runPath, Buffer.from(JSON.stringify(initiallyInvalid)));
  assert.equal(invalid.status, 422);
  assert.equal((await invalid.json()).code, 'invalid_capability_report');
  assert.deepEqual((await (await request(runPath)).json()).capability_reports, []);

  const reviewPath = `${runPath.replace('/runs/', '/handoffs/')}?purpose=review`;
  const review = await responseBytes(await request(reviewPath));
  report.t2_handoff.sha256 = hash(review);
  const compactSourceReport = Buffer.from(`${JSON.stringify(report, null, 2)}\n`);
  const received = await upload(request, runPath, compactSourceReport);
  const receipt = await received.json();
  assert.equal(received.status, 200, JSON.stringify(receipt));
  assert.equal(receipt.report.disposition, 'unsupported');
  assert.equal(receipt.run.current_capability_report_sha256, hash(compactSourceReport));
  assert.equal(receipt.run.generation_ready, false);

  const reencoded = Buffer.from(JSON.stringify(report));
  const retried = await upload(request, runPath, reencoded);
  const retry = await retried.json();
  assert.equal(retried.status, 200, JSON.stringify(retry));
  assert.equal(retry.run.current_capability_report_sha256, hash(compactSourceReport));
  assert.equal(retry.run.capability_reports.length, 2);
  assert.deepEqual(retry.run.result, source.artifacts);
  assert.deepEqual(await responseBytes(await request(reviewPath)), review);

  const taskPath = runPath.slice(0, runPath.indexOf('/runs/'));
  const next = await request(taskPath, { method: 'PUT', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ revision: source.snapshot.config_revision, config: { requestText: '修订后的读片需求' } }),
  });
  assert.equal(next.status, 200);
  // Same bytes still find their receipt. A new historical upload must pass the current revision check.
  assert.equal((await upload(request, runPath, reencoded)).status, 200);
  const stale = await upload(request, runPath, reportBytes);
  assert.equal(stale.status, 409);
  assert.equal((await stale.json()).code, 'stale_revision');
  assert.deepEqual(await responseBytes(await request(reviewPath)), review);
});

test('a legacy native pass remains readable but requires bound evidence for a new dispatch', async (t) => {
  const source = JSON.parse(await readEvidence(realSource));
  const historicalResult = { ...source.artifacts, capabilityStatus: 'pass' };
  const store = new WorkbenchStore(':memory:');
  const runPath = seedRun(store, source, historicalResult);
  const request = await start(t, store);
  const run = await (await request(runPath)).json();
  assert.equal(run.result.capabilityStatus, 'pass');
  assert.equal(run.capability_status, 'pending');
  assert.equal(run.generation_ready, false);
  assert.equal((await request(`${runPath.replace('/runs/', '/handoffs/')}?purpose=dispatch`)).status, 422);

  const historical = packageLegacyHandoff({ ...source.run, snapshot: source.snapshot, result: historicalResult }, source.confirmation, 'dispatch');
  const oldRead = readHandoff(historical, { purpose: 'dispatch', consumer: 'T4' });
  assert.equal(oldRead.capabilityStatus, 'pass');
  assert.equal(oldRead.generationReady, true);
  assert.equal(oldRead.dispatchScope, undefined);
});

test('the persisted T5 batch is shared across duplicate modeling runs of one confirmation', async (t) => {
  const source = JSON.parse(await readEvidence(realSource));
  const store = new WorkbenchStore(':memory:');
  const runPath = seedRun(store, source);
  const taskPath = runPath.slice(0, runPath.indexOf('/runs/'));
  const alternate = 'alternate-model';
  store.startRun({ id: alternate, task_id: source.binding.task_id, snapshot: source.snapshot, purpose: 'modeling',
    request_key: 'alternate', request_digest: 'alternate', restart_run_id: null, started_at: source.run.finished_at });
  store.finishRun(source.binding.task_id, alternate, 'completed', source.artifacts, null, source.run.finished_at);
  const body = { batchId: 'already-dispatched', outputRef: '/tmp/confirmed-batch', operationId: 'a'.repeat(64),
    dispatchDigest: 'b'.repeat(64), inputsDigest: 'c'.repeat(64) };
  const record = { batch_id: body.batchId, output_ref: body.outputRef, operation_id: body.operationId,
    dispatch_digest: body.dispatchDigest, inputs_digest: body.inputsDigest, binding: source.binding };
  store.saveT5Batch(source.run.id, record);
  const request = await start(t, store);
  const alternatePath = `${taskPath}/runs/${alternate}/t5-batch`;
  assert.deepEqual(await (await request(alternatePath)).json(), { batch: record });
  assert.deepEqual(await (await post(request, `${runPath}/t5-batch`, body)).json(), { batch: record });
  for (const [path, change] of [[alternatePath, {}], [`${runPath}/t5-batch`, { outputRef: '/tmp/other' }]]) {
    const rejected = await post(request, path, { ...body, ...change });
    assert.equal(rejected.status, 409);
    const conflict = await rejected.json();
    assert.equal(conflict.code, 't5_batch_already_bound');
    assert.equal(conflict.details.runId, source.run.id);
    assert.equal(conflict.details.outputRef, body.outputRef);
  }
});

test('same-version T4 feedback is atomic and replays without making a second draft', async (t) => {
  const source = JSON.parse(await readEvidence(fixtureSource));
  const store = new WorkbenchStore(':memory:');
  const runPath = seedRun(store, source);
  const taskPath = runPath.slice(0, runPath.indexOf('/runs/'));
  const request = await start(t, store);
  const [tendency] = source.snapshot.tendencies;
  const revision = source.binding.config_revision;
  const reports = ['first', 'second'].map((ref) => ({
    revision, generationRunId: source.run.id, reviewedRunId: source.run.id, tendencyId: tendency.id,
    rulesVersion: source.binding.rules_version, originalText: tendency.originalText,
    candidateRef: `candidate:${ref}`, reportRef: `t4:${ref}`, difference: '完整规则遗漏独立核验项。',
  }));
  const path = `${taskPath}/feedback/batch`;
  const invalid = await post(request, path, { revision, reports: [reports[0], { ...reports[1], originalText: '不对应的原句' }] });
  assert.equal(invalid.status, 422);
  let task = await (await request(taskPath)).json();
  assert.equal(task.revision, revision);
  assert.deepEqual(task.feedback, []);

  const replies = await Promise.all([post(request, path, { revision, reports }), post(request, path, { revision, reports })]);
  assert.ok(replies.every((response) => response.status === 200));
  const [saved, replay] = await Promise.all(replies.map((response) => response.json()));
  assert.deepEqual(saved, replay);
  assert.equal(saved.reports.length, 2);
  assert.ok(saved.reports.every((item) => item.draft_revision === revision + 1 && item.intake_status === 'hold_requested'));
  task = await (await request(taskPath)).json();
  assert.equal(task.revision, revision + 1);
  assert.equal(task.snapshot, null);
  assert.equal(task.feedback.length, 2);
  const old = await (await request(`${taskPath}?revision=${revision}`)).json();
  assert.deepEqual(old.confirmation, source.confirmation);
});
