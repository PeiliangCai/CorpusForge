import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { request as httpRequest } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout } from 'node:timers/promises';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { createWorkbenchServer } from '../../../ConstraintModelingAgent/code/src/server.mjs';
import { startWorkflowWorkbench } from '../workbench/server.mjs';

const exec = promisify(execFile);
const source = fileURLToPath(new URL('../../../RegionAugmentationEngine/code/evidence/msd-colon-219/input/', import.meta.url));
const prepare = fileURLToPath(new URL('../examples/colon_development.py', import.meta.url));
const python = process.env.CORPUSFORGE_PYTHON || 'python3';
const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex');
const readJson = async (path) => JSON.parse(await readFile(path));

async function http(origin, path, { method = 'GET', body, status = 200, headers = {} } = {}) {
  const response = await fetch(origin + path, {
    method, headers: body === undefined ? headers : { 'content-type': 'application/json', ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(45_000),
  });
  if (response.status !== status) {
    assert.fail(`${method} ${path} received ${response.status}, expected ${status}: ${(await response.text()).slice(0, 2000)}`);
  }
  return response;
}

const json = async (origin, path, options) => (await http(origin, path, options)).json();
const post = (origin, path, body, status = 200) => json(origin, path, { method: 'POST', body, status });
const put = (origin, path, body) => json(origin, path, { method: 'PUT', body });

async function rawRequest(origin, path, headers) {
  const response = await new Promise((resolve, reject) => {
    httpRequest(origin + path, { headers }, resolve).once('error', reject).end();
  });
  const chunks = [];
  for await (const chunk of response) chunks.push(chunk);
  return { status: response.statusCode, body: Buffer.concat(chunks) };
}

async function temp(t) {
  const dir = await mkdtemp(join(tmpdir(), 'corpusforge-workflow-http-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  return dir;
}

function testIntake(resolveMaterial = async () => null) {
  return async () => ({
    close: async () => {},
    resolveMaterial,
    async handle(_request, response, url, { t2Origin }) {
      if (url.pathname !== '/api/workflow/test-origin') return false;
      response.writeHead(200, { 'content-type': 'application/json' });
      response.end(JSON.stringify({ t2Origin }));
      return true;
    },
  });
}

test('unified origin serves the page and retained T2 API and can open a specified existing T2 database', async (t) => {
  const directory = await temp(t);
  const database = join(directory, 'existing-t2.sqlite');
  const standalone = createWorkbenchServer({ database });
  standalone.server.listen(0, '127.0.0.1');
  await once(standalone.server, 'listening');
  const standaloneOrigin = `http://127.0.0.1:${standalone.server.address().port}`;
  const existing = await post(standaloneOrigin, '/api/tasks', {
    taskType: '历史任务', mode: 'real',
  }, 201);
  await new Promise((resolve) => standalone.server.close(resolve));

  const service = await startWorkflowWorkbench({ port: 0, dataDir: join(directory, 'unified'), database, openIntake: testIntake() });
  t.after(service.close);
  const { origin } = service;
  const page = await (await http(origin, '/')).text();
  assert.match(page, /CorpusForge/);
  assert.equal(await (await http(origin, '/workflow')).text(), page);
  const font = await http(origin, '/fonts/noto-cjk.woff2', { method: 'HEAD' });
  assert.equal(font.headers.get('content-type'), 'font/woff2');
  const tasks = await json(origin, '/api/tasks');
  assert.deepEqual(tasks.map(({ id }) => id), [existing.task.id]);
  await http(origin, '/api/tasks', { headers: { origin: 'https://external.invalid' }, status: 403 });
  assert.equal((await rawRequest(origin, '/', { host: 'external.invalid' })).status, 403);
  const proxied = await rawRequest(origin, '/api/workflow/test-origin', {
    host: '127.0.0.1:64719', origin: 'http://127.0.0.1:64719',
  });
  assert.equal(proxied.status, 200);
  assert.equal(JSON.parse(proxied.body).t2Origin, origin);
  assert.equal((await json(origin, '/api/workflow/tasks/other/runs/other/job', { status: 404 })).code, 'workflow_job_not_found');
});

async function confirmedModel(origin, path, version, key = 'ready') {
  let run = await post(origin, path + '/runs', { snapshot: version.snapshot, purpose: 'modeling', requestKey: key });
  for (let retries = 0; run.status === 'running' && retries < 100; retries += 1) {
    await setTimeout(50);
    run = await json(origin, path + '/runs/' + run.id);
  }
  assert.equal(run.status, 'completed', JSON.stringify(run.diagnostic));
  assert.equal(run.result.modelValid, true, JSON.stringify(run.result.diagnostics));
  return run;
}

async function createModel(origin, template, materialDir, { open = false } = {}) {
  const metadata = await readJson(join(materialDir, template.provenance));
  const [lesion] = template.lesions;
  const [lower, upper] = open ? [79.8, 81.3] : [79.3, 79.32];
  const description = open ? '同一病灶最大轴位长径为 79.0 至 81.0 毫米。' : '同一病灶最大轴位长径以毫米为单位测量。';
  const created = await post(origin, '/api/tasks', {
    taskType: '公开 CT 工作台回归', mode: 'real',
    requestText: `候选同一病灶最大轴位长径为 ${lower} 至 ${upper} 毫米。目标交付 2 组图文对。累计候选上限 6。`,
  }, 201);
  const path = `/api/tasks/${created.task.id}`;
  const draft = await post(origin, path + '/sources', {
    revision: created.revision, sourceType: 'user', text: description,
    sourceRef: { locator: '独立工程操作者的测量规则', uri: 'https://registry.opendata.aws/msd/' },
    modality: 'CT', diseaseOrLesion: '结肠肿瘤', sequenceOrPhase: '单张轴位切片',
  });
  const tendencyId = draft.tendencies[0].id;
  const ref = `msd://Task10_Colon/${metadata.case_id}`;
  const axial = metadata.slice.axial_index_zero_based;
  const reference = {
    id: template.id, lesionRef: lesion.id, modality: 'CT', cancerType: '结肠肿瘤', scope: '单张轴位切片',
    imageRef: `${ref}/axial/${axial}`, annotationRef: `${ref}/label/${axial}`, npzSha256: metadata.slice.sha256,
    pixelSpacingMm: metadata.slice.spacing_mm_rc, applicableTendencyIds: [tendencyId],
  };
  const configured = await put(origin, path, {
    revision: draft.revision,
    config: {
      readingInput: '公开 CT 轴位切片和标注', readingOutput: 'measurement', trainingModel: '开发回归',
      targetCount: 2, candidateLimit: 6, references: [reference],
      requirements: [{ id: 'diameter', label: '同灶最大轴位长径', kind: 'measurement_range', tendencyId,
        metric: 'max_axial_diameter', lower, upper, unit: 'mm' }],
      defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }],
    },
  });
  const version = await post(origin, path + '/confirm', { revision: configured.revision, acknowledge: true, actor: '统一工作台回归' });
  const run = await confirmedModel(origin, path, version);
  return { path, run, version, jobPath: `/api/workflow/tasks/${run.task_id}/runs/${run.id}/job` };
}

async function waitJob(origin, path) {
  const deadline = Date.now() + 45_000;
  while (Date.now() < deadline) {
    const job = await json(origin, path);
    if (!job.active) return job;
    await setTimeout(250);
  }
  assert.fail('T5 worker did not finish in time');
}

test('real T5 batches preserve quota, verify previews and survive same-port restarts and a failed recheck launch', { timeout: 120_000 }, async (t) => {
  const dataDir = await temp(t);
  const bounded = join(dataDir, 'bounded-ct');
  await mkdir(bounded);
  await exec(python, ['-B', prepare, 'material', bounded, 'interpolation_window']);
  const open = join(dataDir, 'open-ct');
  await mkdir(open);
  await exec(python, ['-B', prepare, 'material', open, 'open']);
  const { materials: [template] } = await readJson(join(source, 'materials.json'));
  const fixtures = { public: bounded, registered: open };
  const openIntake = testIntake(async (id, { run: { id: runId, snapshot } }) => {
    const input = fixtures[id];
    if (!input) return null;
    const [reference] = snapshot.confirmed_values.references;
    const [tendency] = snapshot.tendencies;
    const [lesion] = template.lesions;
    const manifestPath = join(input, `materials-${runId}.json`);
    const finding = id === 'public' ? Object.values(lesion.findings)[0]
      : { status: 'present', basis: '公开病灶标注的轴位长径位于原句区间。' };
    await writeFile(manifestPath, JSON.stringify({ schema_version: 't3-materials-1', materials: [{
      ...template,
      t2_reference: { image_ref: reference.imageRef, annotation_ref: reference.annotationRef, cancer_type: reference.cancerType },
      lesions: [{ ...lesion, findings: { [tendency.id]: finding } }],
    }] }));
    return { manifestPath, defaults: id === 'public' ? { controls: 3, marginPx: 2 } : {} };
  });
  let service = await startWorkflowWorkbench({ port: 0, dataDir, python, openIntake });
  t.after(() => service.close());
  const { origin } = service;
  const port = service.server.address().port;
  const publicCase = await createModel(origin, template, bounded);
  const unstarted = await json(origin, publicCase.jobPath, { status: 404 });
  assert.equal(unstarted.code, 'workflow_job_not_found');
  await post(origin, publicCase.jobPath, { materialId: 'public', firstCount: 7 }, 422);
  await post(origin, publicCase.jobPath, { materialId: 'public', out: '/tmp/untrusted' }, 422);
  const requested = { materialId: 'public', firstCount: 1 };
  const [first, raced] = await Promise.all([
    post(origin, publicCase.jobPath, requested, 202),
    post(origin, publicCase.jobPath, requested, 202),
  ]);
  assert.equal(first.attemptId, raced.attemptId);
  await service.close();
  service = await startWorkflowWorkbench({ port, dataDir, python, openIntake });
  const stopped = await json(origin, publicCase.jobPath);
  assert.equal(stopped.status, 'interrupted');
  assert.equal(stopped.attemptId, first.attemptId);
  assert.deepEqual(stopped.downloads, { zip: null, evidence: null, report: null });
  const resumed = await post(origin, publicCase.jobPath, requested, 202);
  assert.notEqual(resumed.attemptId, first.attemptId);
  const initial = await waitJob(origin, publicCase.jobPath);
  assert.equal(initial.status, 'delivered', JSON.stringify(initial.reason));
  assert.deepEqual(initial.counts, { target: 2, limit: 6, generated: 3, selected: 2, missing: 0, remaining: 3 });
  assert.deepEqual(initial.rounds.map(({ generated, selected }) => [generated, selected]), [[1, 1], [1, 0], [1, 1]]);
  assert.equal(initial.phases.t5.status, 'completed');
  const selected = initial.samples.filter(({ selected: picked }) => picked);
  assert.equal(selected.length, 2);
  const [sample] = selected;
  assert.match(sample.caption, /79\.31 mm/u);
  assert.equal(sample.captionBasis.method, 'verified_measurement');
  assert.equal(sample.source.reference.locator, '独立工程操作者的测量规则');
  const pixels = [];
  for (const url of [sample.originalUrl, sample.candidateUrl]) {
    const response = await http(origin, url);
    assert.equal(response.headers.get('content-type'), 'image/png');
    const bytes = Buffer.from(await response.arrayBuffer());
    assert.equal(bytes.subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
    pixels.push(sha256(bytes));
  }
  assert.notEqual(...pixels);
  const verified = await json(origin, initial.downloads.report);
  assert.equal(verified.t2_url, origin);
  const archive = Buffer.from(await (await http(origin, initial.downloads.zip)).arrayBuffer());
  assert.equal(sha256(archive), verified.delivery_sha256);
  const jobDir = join(dataDir, 'jobs', publicCase.run.task_id, publicCase.run.id);
  const delivery = join(jobDir, verified.delivery_zip);
  assert.equal((await readdir(jobDir)).filter((name) => /^worker-.*\.log$/u.test(name)).length, 2);
  assert.equal((await post(origin, publicCase.jobPath, requested)).attemptId, resumed.attemptId);
  const duplicate = await confirmedModel(origin, publicCase.path, publicCase.version, 'same-revision-new-modeling');
  const duplicatePath = `/api/workflow/tasks/${duplicate.task_id}/runs/${duplicate.id}/job`;
  const denied = await post(origin, duplicatePath, requested, 409);
  assert.equal(denied.details.runId, publicCase.run.id);
  assert.equal((await json(origin, duplicatePath, { status: 404 })).code, 'workflow_job_not_found');

  await writeFile(delivery, Buffer.concat([archive, Buffer.from('changed')]));
  const changed = await json(origin, publicCase.jobPath);
  assert.equal(changed.status, 'failed');
  assert.equal(changed.reason.code, 'workflow_evidence_changed');
  assert.deepEqual(changed.downloads, { zip: null, evidence: null, report: null });
  await http(origin, initial.downloads.zip, { status: 409 });
  await writeFile(delivery, archive);
  const reportPath = join(jobDir, 'run-report.json');
  const reportBytes = await readFile(reportPath);
  const incomplete = { ...verified };
  delete incomplete.evidence_zip;
  await writeFile(reportPath, JSON.stringify(incomplete));
  const invalidReport = await json(origin, publicCase.jobPath);
  assert.equal(invalidReport.reason.code, 'workflow_evidence_changed');
  assert.deepEqual(invalidReport.downloads, { zip: null, evidence: null, report: null });
  await writeFile(reportPath, reportBytes);

  const own = await createModel(origin, template, open, { open: true });
  const foreign = publicCase.jobPath.replace(publicCase.run.task_id, own.run.task_id);
  await http(origin, foreign + '/download', { status: 404 });
  await http(origin, foreign + '/samples/' + sample.id + '/candidate', { status: 404 });
  await post(origin, own.jobPath, { materialId: 'registered' }, 202);
  const held = await waitJob(origin, own.jobPath);
  assert.equal(held.status, 'waiting_confirmation', JSON.stringify(held.reason));
  assert.equal(held.reason.code, 'rule_review_required');
  assert.deepEqual(held.rounds.map(({ generated, selected }) => [generated, selected]), [[1, 0]]);
  assert.equal(held.downloads.zip, null);
  assert.ok(held.downloads.evidence);
  assert.equal(held.samples[0].status, 'rule_gap');
  const [receipt] = held.feedback.map(({ receipt: item }) => item);
  const draft = await json(origin, own.path);
  const revision = await put(origin, own.path, { revision: draft.revision, config: {
    requirements: [...draft.config.requirements, {
      id: 'source-interval', label: '原句的同灶长径闭区间', kind: 'measurement_range',
      tendencyId: receipt.tendency_id, metric: 'max_axial_diameter', lower: 79, upper: 81, unit: 'mm',
    }],
    feedbackResolutions: [{ feedbackId: receipt.id, text: '补录原句的同灶最大轴位长径 79–81 mm。' }],
  } });
  const confirmed = await post(origin, own.path + '/confirm', { revision: revision.revision, acknowledge: true, actor: '统一工作台回归' });
  const revised = await confirmedModel(origin, own.path, confirmed, 'revised');

  await service.close();
  service = await startWorkflowWorkbench({ port, dataDir, database: join(dataDir, 'separate-t2.sqlite'), python, openIntake });
  await http(origin, initial.downloads.zip, { status: 404 });

  await service.close();
  service = await startWorkflowWorkbench({ port, dataDir, python: join(dataDir, 'missing-python'), openIntake });
  assert.equal(service.origin, origin);
  const preserved = await json(origin, publicCase.jobPath);
  assert.equal(preserved.status, 'delivered');
  assert.equal(preserved.previewUnavailable, true);
  await http(origin, preserved.downloads.zip, { method: 'HEAD' });
  const failingResponse = await fetch(origin + own.jobPath, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ reviewRunId: revised.id }),
  });
  assert.ok([200, 202].includes(failingResponse.status));
  await failingResponse.json();
  const failed = await waitJob(origin, own.jobPath);
  assert.equal(failed.status, 'failed');
  assert.equal(failed.reason.code, 'workflow_worker_failed');
  assert.deepEqual(failed.downloads, { zip: null, evidence: null, report: null });
  await http(origin, held.downloads.evidence, { status: 404 });
  await http(origin, held.downloads.report, { status: 404 });

  await service.close();
  service = await startWorkflowWorkbench({ port, dataDir, python, openIntake });
  assert.equal((await json(origin, publicCase.jobPath)).attemptId, resumed.attemptId);
  const readback = Buffer.from(await (await http(origin, initial.downloads.zip)).arrayBuffer());
  assert.deepEqual(readback, archive);
  await post(origin, own.jobPath, { reviewRunId: revised.id }, 202);
  const rechecked = await waitJob(origin, own.jobPath);
  assert.equal(rechecked.status, 'rule_recheck_completed', JSON.stringify(rechecked.reason));
  assert.deepEqual(rechecked.counts, held.counts);
  assert.equal(rechecked.rechecks[0].candidate_id, held.samples[0].id);
  assert.equal(rechecked.rechecks[0].receipt.outcome, 'needs_review');
  assert.equal(rechecked.phases.t4.status, 'blocked');
  assert.equal((await json(origin, own.path + '/runs/' + revised.id + '/t5-batch')).batch, null);
  assert.equal((await post(origin, own.jobPath, { reviewRunId: revised.id })).attemptId, rechecked.attemptId);
});
