import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, join, resolve } from 'node:path';
import { setTimeout } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { parseArgs, promisify } from 'node:util';
import { readHandoff } from '../../src/handoff.mjs';
import { createWorkbenchServer } from '../../src/server.mjs';
import { verifyCapabilityBrowser, verifyHistoricalBrowser } from './browser.mjs';

const t2 = fileURLToPath(new URL('../../', import.meta.url));
const root = resolve(t2, '../..');
const t3 = join(root, 'RegionAugmentationEngine/code');
const t4 = join(root, 'DatasetCurationPipeline/code');
const publicInput = join(t3, 'evidence/msd-colon-219/input');
const syntheticInput = join(t3, 'evidence/functional-stage/capability/review/inputs');
const runProcess = promisify(execFile);
const sha = (data) => createHash('sha256').update(data).digest('hex');
const readJson = async (path) => JSON.parse(await readFile(path, 'utf8'));
const writeJson = (path, value) => writeFile(path, `${JSON.stringify(value, null, 2)}\n`);
const runPath = (run) => `/api/tasks/${run.task_id}/runs/${run.id}`;
const reportPath = (run) => `${runPath(run)}/capability-reports`;
const handoffPath = (run, purpose) => `/api/tasks/${run.task_id}/handoffs/${run.id}?purpose=${purpose}`;
const candidateSearch = ['--method', 'mscea', '--seed', '11', '--budget', '60', '--population', '10', '--top-k', '1'];
const originalInterval = '同一病灶最大轴位长径为 79.0 至 81.0 毫米。';
const numericMeasurement = '同一病灶最大轴位长径以毫米为单位测量。';

function external(command, args, cwd) {
  return runProcess(command, args, {
    cwd, timeout: 150_000, maxBuffer: 2 * 1024 * 1024,
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1', OPENBLAS_NUM_THREADS: '1', OMP_NUM_THREADS: '1' },
  });
}

async function openServer(directory) {
  const { server } = createWorkbenchServer({
    database: join(directory, 'workbench.sqlite'),
    modelingOptions: { pi: false, artifactDirectory: join(directory, 'artifacts') },
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const origin = `http://127.0.0.1:${server.address().port}`;
  async function request(method, path, body, expected = 200) {
    const response = await fetch(origin + path, {
      method, signal: AbortSignal.timeout(20_000),
      body: Buffer.isBuffer(body) ? body : JSON.stringify(body),
      headers: body === undefined ? {} : { 'content-type': 'application/json' },
    });
    const bytes = Buffer.from(await response.arrayBuffer());
    const value = JSON.parse(bytes);
    const statuses = Array.isArray(expected) ? expected : [expected];
    assert.ok(statuses.includes(response.status), `${method} ${path} returned ${response.status} ${String(bytes).slice(0, 450)}`);
    return { bytes, value, status: response.status };
  }
  return { origin, request, close: () => new Promise((done, fail) => server.close(error => error ? fail(error) : done())) };
}

async function startRun(request, version, purpose, requestKey) {
  const path = `/api/tasks/${version.task.id}/runs`;
  let run = (await request('POST', path, { snapshot: version.snapshot, purpose, requestKey }, [200, 202])).value;
  for (let attempt = 0; run.status === 'running' && attempt < 100; attempt += 1) {
    await setTimeout(100);
    run = (await request('GET', `${path}/${run.id}`)).value;
  }
  assert.equal(run.status, 'completed', JSON.stringify(run.diagnostic));
  assert.equal(run.result.modelValid, true, JSON.stringify(run.result.diagnostics));
  assert.equal(run.result.capabilityStatus, 'pending');
  assert.equal(run.generation_ready, false);
  assert.equal(run.result.execution.mode, 'offline_deterministic');
  return run;
}

async function confirm(request, draft) {
  const path = `/api/tasks/${draft.task.id}`;
  const proposal = (await request('POST', `${path}/proposal`, { revision: draft.revision })).value;
  const edited = (await request('PUT', path, { revision: proposal.revision,
    config: { defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }] },
  })).value;
  return (await request('POST', `${path}/confirm`, { revision: edited.revision, acknowledge: true, actor: '本机开发接口验收' })).value;
}

function material(reference, row) {
  const { id, imageRef, annotationRef, cancerType } = reference;
  return { ...row, id, t2_reference: { image_ref: imageRef, annotation_ref: annotationRef, cancer_type: cancerType } };
}

async function createEngineering(request, directory) {
  await mkdir(directory, { recursive: true });
  const draft = (await request('POST', '/api/tasks/example', undefined, 201)).value;
  const template = await readJson(join(syntheticInput, 'materials.json'));
  const source = template.materials[0];
  const target = source.lesions[0];
  const tendency = draft.tendencies[0];
  const edited = (await request('PUT', `/api/tasks/${draft.task.id}`, { revision: draft.revision,
    config: { references: [{ ...draft.config.references[0], lesionRef: target.id, pixelSpacingMm: [0.84, 0.75] }] },
  })).value;
  const version = await confirm(request, edited);
  const run = await startRun(request, version, 'preflight', 'capability-engineering');
  await copyFile(join(syntheticInput, source.slice), join(directory, source.slice));
  const manifest = join(directory, 'materials.json');
  await writeJson(manifest, { schema_version: template.schema_version, materials: [material(version.snapshot.confirmed_values.references[0], {
    ...source, lesions: [{ ...target, findings: { [tendency.id]: Object.values(target.findings)[0] } }, ...source.lesions.slice(1)],
  })] });
  return { run, manifest };
}

async function createPublic(request, directory, sourceText = originalInterval) {
  await mkdir(directory, { recursive: true });
  const provenance = await readJson(join(publicInput, 'source.json'));
  const template = await readJson(join(publicInput, 'materials.json'));
  const [materialRecord] = template.materials;
  const [lesion] = materialRecord.lesions;
  const taskType = sourceText === originalInterval ? '公开标注 CT 能力开发验收' : '公开标注 CT 能力开发验收（毫米量测）';
  const requestText = '候选同一病灶最大轴位长径为 79.8 至 81.3 毫米。目标交付 2 组图文对。累计候选上限 6。';
  const created = (await request('POST', '/api/tasks', { taskType, mode: 'real', requestText }, 201)).value;
  const path = `/api/tasks/${created.task.id}`;
  const draft = (await request('POST', `${path}/sources`, {
    revision: created.revision, sourceType: 'user', text: sourceText,
    sourceRef: { locator: '公开 MSD 标注上的开发测量要求', uri: 'https://registry.opendata.aws/msd/' },
    modality: 'CT', diseaseOrLesion: '结肠肿瘤', sequenceOrPhase: '单张轴位切片',
  })).value;
  const tendencyId = draft.tendencies[0].id;
  const reference = { id: materialRecord.id, imageRef: 'msd://Task10_Colon/colon_219/axial/42',
    annotationRef: 'msd://Task10_Colon/colon_219/label/42', lesionRef: lesion.id, modality: 'CT',
    cancerType: '结肠肿瘤', scope: '单张轴位切片', pixelSpacingMm: provenance.slice.spacing_mm_rc,
    applicableTendencyIds: [tendencyId],
  };
  const edited = (await request('PUT', path, { revision: draft.revision, config: {
    readingInput: '公开单张轴位 CT 及同层标注', readingOutput: '独立复测的最大轴位长径（mm）',
    trainingModel: '本机公开资料开发验收模型', references: [reference],
  } })).value;
  const version = await confirm(request, edited);
  assert.equal(version.snapshot.mode, 'real');
  assert.equal(Object.hasOwn(version.snapshot.confirmed_values.references[0], 'npzSha256'), false);
  const run = await startRun(request, version, 'modeling', 'capability-public');
  const slice = join(directory, materialRecord.slice);
  await copyFile(join(publicInput, materialRecord.slice), slice);
  await copyFile(join(publicInput, materialRecord.provenance), join(directory, materialRecord.provenance));
  await writeJson(join(directory, 'materials.json'), { schema_version: template.schema_version, materials: [material(reference, {
    ...materialRecord, lesions: [{ ...lesion, findings: { [tendencyId]: Object.values(lesion.findings)[0] } }],
  })] });
  const sliceHash = sha(await readFile(slice));
  assert.equal(sliceHash, provenance.slice.sha256);
  return { run, version, path, taskType, sourceText, slice, sliceHash, reference, tendencyId, manifest: join(directory, 'materials.json') };
}

async function download(request, run, purpose, directory) {
  const response = await request('GET', handoffPath(run, purpose));
  const path = join(directory, `t2-${purpose}.json`);
  await writeFile(path, response.bytes);
  return { ...response, path };
}

async function probe(python, source, materials, directory, search) {
  const cli = await external(python, ['-m', 'region_augmentation', 'capability', '--t2-handoff', source.path,
    '--t2-purpose', source.value.purpose, '--materials', materials, '--out', directory, ...search], t3);
  const path = cli.stdout.trim();
  const bytes = await readFile(path);
  const sidecar = await readFile(path.replace(/\.json$/u, '.sha256'), 'utf8');
  const digest = sha(bytes);
  assert.equal(sidecar, `${digest}  ${basename(path)}\n`);
  const official = await external(process.execPath, [join(t3, 'examples/check_t2_capability.mjs'), path, source.path, materials], t3);
  const proof = JSON.parse(official.stdout);
  assert.equal(proof.official_t2_reader_verified, true);
  assert.equal(proof.report_sha256, digest);
  const value = JSON.parse(bytes);
  assert.equal(value.dispatch_authorized, false);
  assert.equal(value.counts_toward_candidate_limit, false);
  assert.equal(value.t2_handoff.sha256, sha(source.bytes));
  return { bytes, path, digest, value, proof };
}

async function upload(request, run, report, expected) {
  return request('POST', `${reportPath(run)}?revision=${run.config_revision}`, report.bytes, expected);
}

async function assertArchive(request, run, report, source) {
  const base = `${reportPath(run)}/${report.digest}`;
  assert.deepEqual((await request('GET', base)).bytes, report.bytes);
  assert.deepEqual((await request('GET', `${base}/source`)).bytes, source.bytes);
  assert.deepEqual((await request('GET', handoffPath(run, source.value.purpose))).bytes, source.bytes);
}

async function verifyEngineering(request, python, directory) {
  const { run, manifest } = await createEngineering(request, directory);
  const source = await download(request, run, 'preflight', directory);
  const report = await probe(python, source, manifest, join(directory, 'report'), ['--budget', '12', '--top-k', '1']);
  assert.equal(report.value.engineering_only, true);
  assert.equal(report.value.outcomes.candidate_pending_independent_review, 1, JSON.stringify(report.value.outcomes));
  const { value: accepted } = await upload(request, run, report);
  assert.equal(accepted.report.disposition, 'engineering_only');
  assert.equal(accepted.run.generation_ready, false);
  assert.equal(accepted.report.coverage.proven[0].independentFindingReviewPending, true);
  const denied = await request('GET', handoffPath(run, 'dispatch'), undefined, 422);
  assert.equal(denied.value.code, 'generation_not_ready');
  await assertArchive(request, run, report, source);
  return { run, checks: { binding: report.proof.binding, sha256: report.digest, sourceSha256: sha(source.bytes), outcomes: report.value.outcomes,
    disposition: accepted.report.disposition, pendingT4: true, dispatchHttp: denied.status, originalBytesReadBack: true } };
}

async function verifyPublic(request, python, directory) {
  const item = await createPublic(request, directory);
  const { run, version, manifest } = item;
  const other = await startRun(request, version, 'modeling', 'capability-public-other-run');
  assert.notEqual(run.id, other.id);
  const source = await download(request, run, 'review', directory);
  const partial = await probe(python, source, manifest, join(directory, 'one-evaluation'), ['--budget', '1']);
  assert.equal(partial.value.outcomes.no_feasible_candidate_within_budget, 1, JSON.stringify(partial.value.outcomes));
  const { value: accepted } = await upload(request, run, partial);
  assert.equal(accepted.report.disposition, 'unsupported');
  assert.deepEqual(accepted.report.coverage.missing, [{ tendencyId: item.tendencyId, referenceId: item.reference.id }]);
  assert.equal(accepted.run.generation_ready, false);
  assert.equal((await request('GET', handoffPath(run, 'dispatch'), undefined, 422)).value.code, 'generation_not_ready');
  await assertArchive(request, run, partial, source);
  const report = await probe(python, source, manifest, join(directory, 'full-search'), candidateSearch);
  assert.equal(report.value.outcomes.numeric_candidate_found, 1, JSON.stringify(report.value.outcomes));
  const wrong = await upload(request, other, report, 422);
  assert.equal(wrong.value.code, 'invalid_capability_report');
  assert.deepEqual((await request('GET', runPath(other))).value.capability_reports, []);
  return { ...item, other, source, report, partial, attemptChecks: { insufficient: { sha256: partial.digest, outcomes: partial.value.outcomes,
    missing: accepted.report.coverage.missing, dispatchHttp: 422 }, wrongRunHttp: wrong.status } };
}

async function assertRejectedProcess(promise, reason) {
  await assert.rejects(promise, (error) => Number.isInteger(error.code) && reason.test(error.stderr));
}

async function verifyBatch(python, item, dispatch, directory, dispatchBinding) {
  const output = join(directory, 'batch');
  const replacement = join(directory, 'replaced-material');
  await mkdir(replacement);
  const { manifest, slice } = item;
  const before = await readFile(manifest);
  await writeFile(join(replacement, basename(manifest)), before);
  await copyFile(join(directory, 'source.json'), join(replacement, 'source.json'));
  const replacedSlice = join(replacement, basename(slice));
  await external(python, ['-c', `import sys
import numpy as np
with np.load(sys.argv[1], allow_pickle=False) as source:
    arrays = {name: source[name] for name in source.files}
arrays['image'][0, 0] += 1
np.savez_compressed(sys.argv[2], **arrays)
`, slice, replacedSlice], t3);
  const replacementSha256 = sha(await readFile(replacedSlice));
  assert.notEqual(replacementSha256, item.sliceHash);
  const args = ['-m', 'region_augmentation', 'batch', '--t2-handoff', dispatch.path, '--t2-purpose', 'dispatch',
    '--out', output, '--batch-id', 't2-capability-public-development', '--count', '1'];
  const batch = (round, inputs, settings = candidateSearch) => external(python, [...args, '--round-id', round, '--materials', inputs, ...settings], t3);
  const replacementError = /(?:dispatch|capability).*(?:scope|material|slice|origin)|(?:scope|material|slice|origin).*(?:dispatch|capability)/iu;
  const methodError = /(?:dispatch|capability).*method|method.*(?:dispatch|capability)/iu;
  const wrongMethod = candidateSearch.map(key => key === 'mscea' ? 'mhoa' : key);
  const paths = ['ledger.sqlite', 'status.json'].map(name => join(output, name));
  await assertRejectedProcess(batch('wrong-source-before', join(replacement, basename(manifest))), replacementError);
  await assertRejectedProcess(batch('wrong-method-before', manifest, wrongMethod), methodError);
  for (const path of paths) await assert.rejects(readFile(path), { code: 'ENOENT' });
  const cli = await batch('initial', manifest, candidateSearch.slice(2));
  const batchManifest = cli.stdout.trim();
  assert.equal((await readJson(batchManifest)).runs[0].method, 'mscea');
  const statusPath = join(output, 'status.json');
  const status = await readJson(statusPath);
  assert.equal(status.generated_candidate_count, 1, JSON.stringify(status));
  assert.equal(status.rounds.length, 1);
  const saved = await Promise.all(paths.map(path => readFile(path)));
  await assertRejectedProcess(batch('wrong-source-after', join(replacement, basename(manifest))), replacementError);
  await assertRejectedProcess(batch('wrong-method-after', manifest, wrongMethod), methodError);
  assert.deepEqual(await Promise.all(paths.map(path => readFile(path))), saved);
  const t4Screen = join(directory, 't4-screen.json');
  await external(python, ['-m', 'dataset_curation', 'screen', '--manifest', batchManifest, '--t3-status', statusPath, '--out', t4Screen], t4);
  const screened = await readJson(t4Screen);
  assert.deepEqual(screened.binding, dispatchBinding);
  assert.equal(screened.candidate_count, 1);
  const [review] = screened.reviews;
  const measurement = review.facts.rule_checks.find(check => check.kind === 'measurement_range');
  assert.equal(measurement?.status, 'pass', JSON.stringify(review.reasons));
  const feedbackRequest = screened.rule_feedback[0]?.t2_request;
  if (item.sourceText === originalInterval) {
    assert.equal(review.status, 'rule_gap');
    assert.ok(review.reasons.includes('original_diameter_interval_omitted'));
    assert.equal(feedbackRequest?.originalText, originalInterval);
  } else {
    assert.ok(['passed', 'pending_review'].includes(review.status), JSON.stringify(review.reasons));
    assert.equal(feedbackRequest, undefined);
  }
  return { inheritedSearchMethod: 'mscea', changedPixelInReplacement: true, replacementSha256,
    sameNameReplacedSourceRejected: true, differentMethodRejected: true,
    rejectionBeforeLedgerAndAfterNoMutation: true, candidateCount: status.generated_candidate_count, ledgerRounds: status.rounds.length,
    t4Screening: { originalText: item.sourceText, counts: screened.review_counts, measurement, reasons: review.reasons,
      ruleDifferences: review.rule_differences, feedbackRequest } };
}

async function verifyDispatch(request, python, item, directory, browserBytes) {
  const { run, source, report } = item;
  const current = (await request('GET', runPath(run))).value;
  assert.equal(current.result.capabilityStatus, 'pending');
  assert.equal(current.capability_status, 'pass');
  assert.equal(current.current_capability_report_sha256, report.digest);
  assert.equal(current.generation_ready, true);
  const archived = current.capability_reports.find(entry => entry.sha256 === report.digest);
  assert.equal(archived.disposition, 'pass');
  assert.equal(archived.coverage.proven.find(entry => entry.referenceId === item.reference.id).sliceSha256, item.sliceHash);
  assert.deepEqual(archived.coverage.missing, []);
  const retry = await upload(request, run, report);
  assert.deepEqual(retry.value.report, archived);
  assert.equal(retry.value.run.capability_reports.length, 2);
  await assertArchive(request, run, report, source);
  const dispatch = await download(request, run, 'dispatch', directory);
  if (browserBytes) assert.deepEqual(dispatch.bytes, browserBytes);
  const expected = join(directory, 'expected-binding.json');
  await writeJson(expected, run.binding);
  const t3View = readHandoff(dispatch.bytes, { consumer: 'T3', purpose: 'dispatch', expectedBinding: run.binding });
  const t4Read = await external(python, ['-m', 'dataset_curation', 'read-t2', '--t2-handoff', dispatch.path,
    '--purpose', 'dispatch', '--expected-binding', expected], t4);
  const t4View = JSON.parse(t4Read.stdout);
  assert.equal(t4View.consumer, 'T4');
  assert.equal(t4View.generationReady, true);
  assert.deepEqual(t4View.binding, t3View.binding);
  assert.deepEqual(t4View.dispatchScope, t3View.dispatchScope);
  assert.deepEqual(t4View.rules, t3View.rules);
  assert.equal(t3View.dispatchScope.method, 'mscea');
  assert.equal(t3View.dispatchScope.cases[0].sliceSha256, item.sliceHash);
  assert.equal(t3View.dispatchScope.cases[0].lesionId, item.reference.lesionRef);
  assert.equal(t3View.dispatchScope.cases[0].lesionLabel, 1);
  const batch = await verifyBatch(python, item, dispatch, directory, t3View.binding);
  return { binding: run.binding, reportSha256: report.digest, reviewSha256: sha(source.bytes), dispatchSha256: sha(dispatch.bytes),
    sourceSliceSha256: item.sliceHash, sourceWasConfirmedWithoutSliceSha256: true, sameRevision: true, sameRules: true, sameDispatchScope: true,
    originalReportAndReviewBytesReadBack: true, replayPreservesReceipt: true, originalModelStatus: current.result.capabilityStatus,
    effectiveStatus: current.capability_status, t4Readback: t4View.purpose, batch };
}

async function verifyRevocation(request, python, item, directory) {
  const { run, report, source } = item;
  const empty = join(directory, 'materials-unavailable.json');
  await writeJson(empty, { schema_version: 't3-materials-1', materials: [] });
  const unavailable = await probe(python, source, empty, join(directory, 'unavailable'), []);
  assert.equal(unavailable.value.outcomes.unavailable, 1);
  const { value: archived } = await upload(request, run, unavailable);
  assert.equal(archived.run.generation_ready, false);
  assert.equal(archived.run.current_capability_report_sha256, unavailable.digest);
  assert.equal((await request('GET', handoffPath(run, 'dispatch'), undefined, 422)).value.code, 'generation_not_ready');
  const replay = await upload(request, run, report);
  assert.equal(replay.value.run.generation_ready, false);
  assert.equal(replay.value.run.current_capability_report_sha256, unavailable.digest);
  assert.equal(replay.value.run.capability_reports.length, 3);
  const t4Read = await external(python, ['-m', 'dataset_curation', 'read-t2', '--t2-handoff', join(directory, 't2-dispatch.json'),
    '--purpose', 'dispatch', '--expected-binding', join(directory, 'expected-binding.json')], t4);
  assert.equal(JSON.parse(t4Read.stdout).generationReady, true);
  await assertArchive(request, run, unavailable, source);
  return { unavailable, checks: { reportSha256: unavailable.digest, outcomes: unavailable.value.outcomes, dispatchHttp: 422,
    sameReportRetryDidNotRestoreDispatch: true, existingFileReadableByT4: true } };
}

async function verifyRuleFeedback(request, item, body) {
  const { value: feedback, status } = await request('POST', `${item.path}/feedback`, body);
  assert.equal(feedback.intake_status, 'hold_requested');
  assert.equal(feedback.draft_revision, item.run.config_revision + 1);
  assert.equal(feedback.original_text, originalInterval);
  assert.deepEqual(feedback.generation_binding, item.run.binding);
  return { http: status, outcome: feedback.intake_status, draftRevision: feedback.draft_revision, originalText: feedback.original_text };
}

async function verifyNumericConfirmation(request, python, directory) {
  const item = await createPublic(request, directory, numericMeasurement);
  const source = await download(request, item.run, 'review', directory);
  const report = await probe(python, source, item.manifest, join(directory, 'full-search'), candidateSearch);
  const receipt = await upload(request, item.run, report);
  assert.equal(receipt.value.report.disposition, 'pass');
  const dispatch = await download(request, item.run, 'dispatch', directory);
  const view = readHandoff(dispatch.bytes, { consumer: 'T3', purpose: 'dispatch' });
  const result = await verifyBatch(python, item, dispatch, directory, view.binding);
  return { binding: item.run.binding, reportSha256: report.digest, t4Screening: result.t4Screening };
}

async function verifyHistory(request, python, item, directory) {
  const { run, report, source, path } = item;
  const current = (await request('GET', path)).value;
  if (current.revision === run.config_revision) {
    await request('PUT', path, { revision: current.revision, config: { readingOutput: `${current.config.readingOutput}（下一修订）` } });
  }
  const historical = (await request('GET', `${path}?revision=${run.config_revision}`)).value;
  assert.equal(historical.readOnly, true);
  const old = (await request('GET', runPath(run))).value;
  assert.equal(old.generation_ready, false);
  assert.equal(old.capability_reports.some(entry => entry.sha256 === report.digest), true);
  const denied = await request('GET', handoffPath(run, 'dispatch'), undefined, 409);
  assert.equal(denied.value.code, 'stale_revision');
  const newReport = await probe(python, source, item.manifest, join(directory, 'new-report-for-old-revision'), ['--budget', '1', '--seed', '21']);
  assert.equal((await upload(request, run, newReport, 409)).value.code, 'stale_revision');
  await assertArchive(request, run, report, source);
  return { revision: historical.revision, readOnly: true, oldDispatchHttp: denied.status, newReportToOldRevisionHttp: 409, archiveUnchanged: true };
}

const { values: options } = parseArgs({ options: { python: { type: 'string', default: 'python3' }, 'browser-prefix': { type: 'string' } } });
const workspace = await mkdtemp(join(tmpdir(), 't2-capability-acceptance-'));
let app;
try {
  app = await openServer(workspace);
  const engineering = await verifyEngineering(app.request, options.python, join(workspace, 'engineering'));
  const publicDirectory = join(workspace, 'public');
  const publicTest = await verifyPublic(app.request, options.python, publicDirectory);
  const browser = options['browser-prefix'] ? await verifyCapabilityBrowser(app.origin, options['browser-prefix'], { engineering, publicTest }) : undefined;
  if (!browser) await upload(app.request, publicTest.run, publicTest.report);
  const dispatch = await verifyDispatch(app.request, options.python, publicTest, publicDirectory, browser?.dispatchBytes);
  const revocation = await verifyRevocation(app.request, options.python, publicTest, publicDirectory);
  const ruleFeedback = await verifyRuleFeedback(app.request, publicTest, dispatch.batch.t4Screening.feedbackRequest);
  if (browser) browser.checks.history = await verifyHistoricalBrowser(app.origin, options['browser-prefix'], publicTest);
  const history = await verifyHistory(app.request, options.python, publicTest, publicDirectory);
  const separateNumericConfirmation = await verifyNumericConfirmation(app.request, options.python, join(workspace, 'public-numeric'));
  await app.close();
  app = undefined;
  app = await openServer(workspace);
  await assertArchive(app.request, publicTest.run, publicTest.report, publicTest.source);
  await assertArchive(app.request, publicTest.run, publicTest.partial, publicTest.source);
  await assertArchive(app.request, publicTest.run, revocation.unavailable, publicTest.source);
  assert.equal((await app.request('GET', runPath(publicTest.run))).value.capability_reports.length, 3);
  console.log(JSON.stringify({
    scope: '合成工程切片和公开 MSD Task10_Colon 标注 CT 的本机开发接口验收。无临床授权或外部 Pi 调用。',
    observedAtUtc: new Date().toISOString(), node: process.version, workbench: 'loopback HTTP / temporary SQLite / deterministic modeling',
    engineering: engineering.checks, publicAttempts: publicTest.attemptChecks, dispatch, revocation: revocation.checks, ruleFeedback,
    separateNumericConfirmation,
    history: { ...history, persistedAfterRestart: true }, browser: browser?.checks,
  }, null, 2));
} finally {
  if (app?.close) await app.close();
  await rm(workspace, { recursive: true, force: true });
}
