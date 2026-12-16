import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { setTimeout } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { parseArgs, promisify } from 'node:util';
import { createWorkbenchServer } from '../../../ConstraintModelingAgent/code/src/server.mjs';
import { readHandoff } from '../../../ConstraintModelingAgent/code/src/handoff.mjs';
import { buildApp } from '../../../FeatureExtractorAgent/code/apps/server/src/app.ts';
import { WorkbenchWorkflow } from '../../../FeatureExtractorAgent/code/apps/server/src/workflow.ts';
import { ExtractionStore } from '../../../FeatureExtractorAgent/code/packages/agent/src/extraction-store.ts';
import { RunStore } from '../../../FeatureExtractorAgent/code/packages/agent/src/store.ts';

const examples = dirname(fileURLToPath(import.meta.url));
const t5 = resolve(examples, '..');
const root = resolve(t5, '../..');
const t1 = join(root, 'FeatureExtractorAgent/code');
const publicInput = join(root, 'RegionAugmentationEngine/code/evidence/msd-colon-219/input');
const pythonHelper = join(examples, 'colon_development.py');
const exec = promisify(execFile);
const hash = (bytes) => createHash('sha256').update(bytes).digest('hex');
const readJson = async path => JSON.parse(await readFile(path));
const writeJson = (path, value) => writeFile(path, `${JSON.stringify(value, null, 2)}\n`);
const seconds = (start) => (performance.now() - start) / 1000;
const actor = '本机开发验收操作者';
const sourceText = '同一病灶最大轴位长径，毫米。';
const outputText = 'measurement';
const documentId = 'MED03';
const selection = {
  text_version: 's3v3-6e1961cd5ca78500bff2c384428b425d', physical_page: 3,
  fragments: [
    { block_id: 'fc4eb9d0723cbcb3b289-p0003-l000075', exact_quote: 'The "Report" section included data on lesion site, type,' },
    { block_id: 'fc4eb9d0723cbcb3b289-p0003-l000076', exact_quote: 'size,' },
  ],
};
const tasks = {
  open: { region: 'open', interval: [79.8, 81.3], target: 2, limit: 2, first: 1, controls: 8, margin: 6 },
  lesion_only: { region: 'lesion_only', interval: [79.30, 79.32], target: 1, limit: 2, first: 1, controls: 3, margin: 2 },
  bounded_one: { region: 'interpolation_window', interval: [79.30, 79.32], target: 1, limit: 4, first: 1, controls: 3, margin: 2 },
  bounded_replenish: { region: 'interpolation_window', interval: [79.30, 79.32], target: 2, limit: 6, first: 1, controls: 3, margin: 2 },
};
const expectedOutcomes = {
  open: ['pending_review', 1, 0], lesion_only: ['capability_incomplete', 0, 0],
  bounded_one: ['delivered', 1, 1], bounded_replenish: ['delivered', 3, 2],
};

async function request(origin, method, path, body, expected = [200]) {
  const response = await fetch(origin + path, { method, signal: AbortSignal.timeout(45_000),
    body: body === undefined ? undefined : JSON.stringify(body),
    headers: body === undefined ? {} : { 'content-type': 'application/json' } });
  const bytes = Buffer.from(await response.arrayBuffer());
  assert.ok(expected.includes(response.status), `${method} ${path} returned ${response.status}: ${bytes.toString().slice(0, 1200)}`);
  return { value: JSON.parse(bytes), bytes, status: response.status };
}

const child = (file, args, cwd = root) => exec(file, args, { cwd, encoding: 'utf8', timeout: 600_000,
  maxBuffer: 2 * 1024 * 1024, env: { ...process.env, OPENBLAS_NUM_THREADS: '1', OMP_NUM_THREADS: '1', PYTHONDONTWRITEBYTECODE: '1' } });

async function prepareEvidence(t1Origin, directory) {
  const begin = performance.now();
  const selected = await request(t1Origin, 'POST', `/api/workbench/papers/${documentId}/source-excerpts`, selection);
  assert.equal(selected.value.kind, 'located_source_excerpt');
  assert.equal(selected.value.source_glyph_check, 'checked_no_detected_gaps');
  assert.equal(selected.value.model_extraction_performed, false);
  const path = join(directory, 't1-med03-excerpt.json');
  await writeFile(path, selected.bytes);
  const pdf = JSON.parse((await child(join(t1, '.venv/bin/python'), ['-B', pythonHelper, 'page', path])).stdout);
  return { path, proof: { artifact: 't1-med03-excerpt.json', excerpt_sha256: hash(selected.bytes),
    supported_report_field: '结肠癌分期 CT 报告记录病灶大小',
    supplement_review: {
      uri: 'https://static-content.springer.com/esm/art%3A10.1007%2Fs11547-021-01418-9/MediaObjects/11547_2021_1418_MOESM1_ESM.docx',
      docx_sha256: 'b4d4d1a06cb093b3c41a2609e96b39466e176a993b2154ae5675c934e9483d87',
      fields: ['Longitudinal diameter (D1) (mm)', 'Wall thickness (D2) (mm)'],
      application: '本次仅采用正文的报告字段。附录的纵向径与壁厚条目未定义本例在选定轴位掩码上使用的二维像素中心配对算法。',
    },
    independent_pdf_check: pdf, extract_and_verify_seconds: seconds(begin) }, value: selected.value };
}

async function modelTask(t2Origin, name, spec, evidence, materialDirectory) {
  const call = (method, path, body, expected) => request(t2Origin, method, path, body, expected);
  const [lower, upper] = spec.interval;
  const requestText = `候选同一病灶最大轴位长径为 ${lower} 至 ${upper} 毫米。目标交付 ${spec.target} 组图文对。累计候选上限 ${spec.limit}。`;
  const start = performance.now();
  const { value: created } = await call('POST', '/api/tasks', {
    taskType: `公开标注结肠 CT 本机开发验收 ${name}`, mode: 'real', requestText,
  }, [201]);
  const path = `/api/tasks/${created.task.id}`;
  const startImport = performance.now();
  const imported = (await call('POST', `${path}/imports/source-excerpts`, {
    revision: created.revision, documentId, selection, excerptSha256: evidence.proof.excerpt_sha256,
  })).value;
  const t1ImportSeconds = seconds(startImport);
  const [literature] = imported.background;
  assert.equal(literature.sourceType, 'literature');
  assert.equal(literature.originalText, evidence.value.original_text);
  assert.deepEqual(literature.originalFragments, evidence.value.fragments);
  assert.equal(literature.approval.medicalQualityApproved, false);
  const described = (await call('POST', `${path}/sources`, {
    revision: imported.revision, sourceType: 'user', text: sourceText,
    sourceRef: { locator: '公开 MSD Task10_Colon 样本 colon_219 的本机开发测量要求',
      submitted_by: actor, public_material_registry: 'https://registry.opendata.aws/msd/',
      measurement_definition: '同一轴位上的同一病灶轮廓前景像素中心按行列物理间距计算最远欧氏距离。',
      report_field_evidence_id: literature.id, report_field_excerpt_sha256: evidence.proof.excerpt_sha256 },
    modality: 'CT', diseaseOrLesion: '结肠肿瘤', sequenceOrPhase: '单张轴位切片',
  })).value;
  const [tendency] = described.tendencies;
  const [{ schema_version, materials: [original] }, provenance] = await Promise.all([
    readJson(join(publicInput, 'materials.json')), readJson(join(materialDirectory, 'source.json')),
  ]);
  const [lesion] = original.lesions;
  const label = provenance.slice.axial_index_zero_based;
  const imageRef = `msd://Task10_Colon/${provenance.case_id}/axial/${label}`;
  const annotationRef = `msd://Task10_Colon/${provenance.case_id}/label/${label}`;
  const reference = { id: original.id, imageRef, annotationRef, lesionRef: lesion.id, modality: 'CT',
    cancerType: '结肠肿瘤', scope: '单张轴位切片', npzSha256: provenance.slice.sha256,
    pixelSpacingMm: provenance.slice.spacing_mm_rc, applicableTendencyIds: [tendency.id] };
  const draft = (await call('PUT', path, { revision: described.revision, config: {
    readingInput: '公开单张轴位结肠 CT 及同层病灶标注', readingOutput: outputText,
    trainingModel: '本机开发用途，独立训练模型待指定', references: [reference],
  } })).value;
  const proposed = (await call('POST', `${path}/proposal`, { revision: draft.revision })).value;
  assert.deepEqual(proposed.proposalDiagnostics.filter(({ severity }) => severity === 'error'), []);
  assert.equal(proposed.config.targetCount, spec.target);
  assert.equal(proposed.config.candidateLimit, spec.limit);
  assert.equal(proposed.config.requirements[0].tendencyId, tendency.id);
  const prepared = (await call('PUT', path, { revision: proposed.revision,
    config: { defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }] },
  })).value;
  const version = (await call('POST', `${path}/confirm`, {
    revision: prepared.revision, acknowledge: true, actor,
  })).value;
  assert.equal(version.confirmation.actor, actor);
  const createAndConfirmSeconds = seconds(start);
  const beforeModeling = performance.now();
  let run = (await call('POST', `${path}/runs`, { snapshot: version.snapshot, purpose: 'modeling', requestKey: 'public-colon-development' }, [200, 202])).value;
  for (let attempts = 0; run.status === 'running' && attempts < 100; attempts += 1) {
    await setTimeout(100);
    run = (await call('GET', `${path}/runs/${run.id}`)).value;
  }
  const modelSeconds = seconds(beforeModeling);
  assert.equal(run.status, 'completed', JSON.stringify(run.diagnostic));
  assert.equal(run.result.modelValid, true, JSON.stringify(run.result.diagnostics));
  assert.equal(run.result.execution.mode, 'offline_deterministic');
  assert.equal(run.generation_ready, false);
  assert.deepEqual(run.snapshot.background, [literature]);
  const preCapability = await call('GET', `${path}/handoffs/${run.id}?purpose=dispatch`, undefined, [422]);
  assert.equal(preCapability.value.code, 'generation_not_ready');
  const manifest = join(materialDirectory, 'materials.json');
  await writeJson(manifest, { schema_version, materials: [{ ...original, t2_reference: {
    image_ref: imageRef, annotation_ref: annotationRef, cancer_type: reference.cancerType,
  }, lesions: [{ ...lesion, findings: { [tendency.id]: Object.values(lesion.findings)[0] } }] }] });
  const modelProof = { task_id: run.task_id, run_id: run.id, task_mode: run.snapshot.mode,
    request: requestText, measurement_definition: tendency.sourceRef.measurement_definition,
    measurement_source_type: tendency.sourceType, measurement_source_id: tendency.id,
    reference, t1_excerpt_id: literature.id, t1_excerpt_sha256: evidence.proof.excerpt_sha256,
    confirmation: version.confirmation, binding_before_capability: run.binding,
    t2_source_import_seconds: t1ImportSeconds, t2_create_and_confirm_seconds: createAndConfirmSeconds,
    t2_model_seconds: modelSeconds, dispatch_before_capability: preCapability.value.code };
  return { manifest, modelProof };
}

async function runExample(t1Origin, t2Origin, name, spec, output, python) {
  const directory = join(output, name);
  await mkdir(directory);
  const materialDirectory = join(directory, 'materials');
  await mkdir(materialDirectory);
  const startedAt = new Date().toISOString();
  const started = performance.now();
  const evidence = await prepareEvidence(t1Origin, directory);
  const beforePrepare = performance.now();
  const prep = JSON.parse((await child(python, ['-B', pythonHelper, 'material', materialDirectory, spec.region])).stdout);
  const prepSeconds = seconds(beforePrepare);
  const { manifest, modelProof } = await modelTask(t2Origin, name, spec, evidence, materialDirectory);
  const description = { started_at: startedAt, configuration: spec, literature: evidence.proof,
    material: prep, material_prepare_seconds: prepSeconds, model: modelProof };
  await writeJson(join(directory, 'input-proof.json'), description);

  const runDirectory = join(directory, 'run');
  const begin = performance.now();
  const args = ['-B', join(t5, 'run_task.py'), '--t2-url', t2Origin, '--task-id', modelProof.task_id, '--run-id', modelProof.run_id,
    '--materials', manifest, '--out', runDirectory, '--method', 'mscea', '--seed', '11', '--budget', '60', '--population', '10',
    '--first-count', String(spec.first), '--controls', String(spec.controls), '--margin-px', String(spec.margin), '--max-displacement-px', '3'];
  let exitCode = 0;
  try { await child(python, args); }
  catch (error) {
    if (error.code !== 1) throw new Error(error.stderr?.trim() || error.message, { cause: error });
    exitCode = error.code;
  }
  const cliSeconds = seconds(begin);
  const report = await readJson(join(runDirectory, 'run-report.json'));
  const runSummary = { exit_code: exitCode, status: report.status, reason: report.reason, rounds: report.rounds,
    qualified_pairs: report.qualified_pairs, report: `${name}/run/run-report.json`, counts: report.counts ?? null,
    stop_reason: report.stop_reason ?? null, metrics: report.metrics ?? null,
    cli_seconds_measured: cliSeconds };
  const probe = await readFile(join(runDirectory, report.probe.path));
  const archived = await readFile(join(runDirectory, report.capability.report.path));
  const archivedSource = await readFile(join(runDirectory, report.capability.source.path));
  assert.deepEqual(archived, probe);
  assert.equal(hash(archived), report.capability.sha256);
  assert.equal(hash(archivedSource), report.capability.source_sha256);
  const capability = JSON.parse(archived);
  assert.equal(capability.dispatch_authorized, false);
  assert.equal(capability.counts_toward_candidate_limit, false);
  assert.equal(capability.cases[0].material.slice_sha256, prep.bound_slice_sha256);
  const [trial] = capability.cases;
  runSummary.capability = {
    ...report.capability, rearchived_probe_byte_identical: true, counts_toward_candidate_limit: false,
    status: trial.status, reasons: trial.reasons, evaluations: trial.trial.evaluations,
  };
  if (report.batch_result) {
    const batch = await readJson(join(runDirectory, report.batch_result));
    runSummary.round_results = batch.round_evidence.map(({ round_id, generated_candidate_count, new_pair_count, t3_feedback_received }) =>
      ({ round_id, generated_candidate_count, new_pair_count, t3_feedback_received }));
  }
  if (report.t4_report && !report.delivery_zip) {
    const screeningPath = join(runDirectory, report.t4_report);
    const screeningBytes = await readFile(screeningPath);
    const screening = JSON.parse(screeningBytes);
    runSummary.pending_screen = { report_sha256: hash(screeningBytes), counts: screening.review_counts,
      candidates: screening.reviews.map(({ candidate_id, status, reasons, facts }) => ({ candidate_id, status, reasons,
        changed_image_pixels: facts.changed_image_pixels, changed_permitted_neighbor_pixels: facts.changed_permitted_neighbor_pixels,
        measured_diameter_mm: facts.candidate_diameter_mm })) };
  }
  if (report.dispatch) {
    const dispatchPath = join(runDirectory, report.dispatch.path);
    const bytes = await readFile(dispatchPath);
    const packet = JSON.parse(bytes);
    const scoped = readHandoff(bytes, { consumer: 'T4', purpose: 'dispatch' });
    assert.equal(scoped.generationReady, true);
    assert.equal(packet.snapshot.background[0].id, modelProof.t1_excerpt_id);
    assert.equal(packet.snapshot.background[0].sourceRef.excerptSha256, evidence.proof.excerpt_sha256);
    assert.equal(packet.snapshot.tendencies[0].id, modelProof.measurement_source_id);
    assert.equal(hash(bytes), report.dispatch.sha256);
    runSummary.dispatch_sha256 = hash(bytes);
    if (report.delivery_zip) {
      const verifyStart = performance.now();
      const verified = JSON.parse((await child(python, ['-B', pythonHelper, 'delivery', join(runDirectory, report.delivery_zip),
        dispatchPath, evidence.path, join(materialDirectory, 'source.json')])).stdout);
      assert.equal(verified.pairs.length, report.qualified_pairs);
      runSummary.delivery = { ...verified, path: `${name}/run/${report.delivery_zip}`, readback_seconds: seconds(verifyStart) };
    }
  }
  const elapsed = seconds(started);
  return { ...description, finished_at: new Date().toISOString(), status: report.status, run: runSummary,
    elapsed_seconds: elapsed, qualified_pairs_per_second: runSummary.delivery ? runSummary.qualified_pairs / elapsed : null };
}

const { values: options } = parseArgs({ options: { out: { type: 'string' }, python: { type: 'string', default: 'python3' },
  case: { type: 'string', multiple: true } } });
if (!options.out) throw new Error('Pass --out <new output directory>.');
const selected = options.case ?? Object.keys(tasks);
assert.ok(selected.length > 0 && new Set(selected).size === selected.length && selected.every(name => Object.hasOwn(tasks, name)), 'Choose distinct known --case names.');
const output = resolve(options.out);
await mkdir(output);
const isolated = await mkdtemp(join(tmpdir(), 'corpusforge-colon-development-'));
const t1RuntimeRoot = join(t1, 'runtime-data');
await mkdir(t1RuntimeRoot, { recursive: true });
const t1Runtime = await mkdtemp(join(t1RuntimeRoot, 'colon-development-'));
const t1Store = new RunStore();
const t1Extraction = new ExtractionStore(':memory:');
const t1App = buildApp(t1Store, undefined, new WorkbenchWorkflow(t1Extraction, { directory: t1Runtime, sources: false }));
let t2Server;
const started = performance.now();
const report = { schema_version: 't5-public-colon-development-1', started_at: new Date().toISOString(), cases: {},
  scope: '公开单张标注 CT、本机开发验收、离线确定性建模。临床读片、医学批准、独立训练和医用可接受性等待正式验收。',
  environment: { node: process.version, external_model_calls: 0, numeric_threads: 1, t2_database: 'temporary SQLite',
    t1_workbench: 'workflow with registered source excerpt route and memory SQLite', clinical_operator_participated: false },
  timing: { clock: 'local monotonic wall clock', t1: 'starts at request for registered source excerpts, includes independent physical PDF page check',
    per_case: 'each task starts immediately before its own T1 request; includes preparation, T2 confirmation and model, T5 entry and ZIP pair source/pixel readback',
    excluded: 'dependency installation, local server start, original public CT retrieval, external publisher/supplement lookup and exploratory parameter selection',
    t5: 'run_task reported wall clock from confirmed T2 run acceptance through verified delivery; local CLI timer also includes subprocess startup' },
};
try {
  const t1Origin = await t1App.listen({ host: '127.0.0.1', port: 0 });
  const { server } = createWorkbenchServer({ database: join(isolated, 'workbench.sqlite'), t1SourceOrigin: t1Origin,
    modelingOptions: { pi: false, artifactDirectory: join(isolated, 'artifacts') } });
  t2Server = server;
  t2Server.listen(0, '127.0.0.1');
  await once(t2Server, 'listening');
  const t2Origin = `http://127.0.0.1:${t2Server.address().port}`;
  for (const name of selected) {
    console.error(`运行 ${name}`);
    const result = await runExample(t1Origin, t2Origin, name, tasks[name], output, options.python);
    report.cases[name] = result;
    assert.deepEqual([result.status, result.run.rounds, result.run.qualified_pairs], expectedOutcomes[name], name);
    if (name === 'bounded_replenish') assert.deepEqual(result.run.round_results.map(row => row.new_pair_count), [1, 0, 1]);
  }
} catch (error) {
  report.failure = error.message;
  throw error;
} finally {
  if (t2Server) await new Promise((done, fail) => t2Server.close(error => error ? fail(error) : done()));
  await t1App.close();
  t1Extraction.close();
  t1Store.close();
  await rm(isolated, { recursive: true, force: true });
  await rm(t1Runtime, { recursive: true, force: true });
  report.local_elapsed_seconds = seconds(started);
  report.finished_at = new Date().toISOString();
  await writeJson(join(output, 'development-report.json'), report);
}
console.log(join(output, 'development-report.json'));
