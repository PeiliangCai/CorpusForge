import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { existsSync } from 'node:fs';
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { startIntake } from '../workbench/intake.mjs';
import { startWorkflowWorkbench } from '../workbench/server.mjs';

const root = fileURLToPath(new URL('../../..', import.meta.url));
const t1Code = join(root, 'FeatureExtractorAgent/code');
const t1Runtime = join(t1Code, 'runtime-data');
const originalMaterial = join(root, 'RegionAugmentationEngine/code/evidence/msd-colon-219/input');
const configuredPython = fileURLToPath(new URL('../workbench/runtime-data/python/bin/python', import.meta.url));
const python = process.env.CORPUSFORGE_PYTHON || (existsSync(configuredPython) ? configuredPython : 'python3');
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
const cleanEnvironment = { ...process.env, T1_WORKBENCH_MODEL_ENABLED: 'false', CORPUSFORGE_T1_ORIGIN: undefined };

async function request(origin, method, path, input, status = 200) {
  const response = await fetch(origin + path, { method, ...(input === undefined ? {} : {
    headers: { 'content-type': 'application/json' }, body: JSON.stringify(input),
  }) });
  const text = await response.text();
  assert.equal(response.status, status, `${method} ${path} returned ${response.status}: ${text.slice(0, 800)}`);
  return JSON.parse(text);
}

async function externalRegistry(directory) {
  const materialDirectory = join(directory, 'operator-material');
  await mkdir(materialDirectory);
  const manifest = JSON.parse(await readFile(join(originalMaterial, 'materials.json'), 'utf8'));
  const [record] = manifest.materials;
  record.t2_reference = { image_ref: 'msd://Task10_Colon/colon_219/axial/42',
    annotation_ref: 'msd://Task10_Colon/colon_219/label/42', cancer_type: '结肠肿瘤' };
  const [lesion] = record.lesions;
  lesion.findings = { 'source-mask': lesion.findings['example-size'] };
  await Promise.all(['slice.npz', 'source.json'].map(name => copyFile(join(originalMaterial, name), join(materialDirectory, name))));
  await writeFile(join(materialDirectory, 'materials.json'), JSON.stringify(manifest));
  const registry = join(directory, 'registry.json');
  await writeFile(registry, JSON.stringify({ schema_version: 'corpusforge-workbench-material-registry-1', materials: [
    { id: 'operator_case', label: '操作者登记的原始 CT', manifest: 'operator-material/materials.json', defaults: { seed: 13, controls: 3 } },
    { id: 'outside', label: '无效相对路径', manifest: '../materials.json' },
  ] }));
  return registry;
}

test('the dedicated T1 reads genuine sources and imports them into the current T2 draft', async t => {
  await mkdir(t1Runtime, { recursive: true });
  const directory = await mkdtemp(join(tmpdir(), 'corpusforge-intake-test-'));
  const t1DataDir = await mkdtemp(join(t1Runtime, 'unified-intake-test-'));
  const materialRegistry = await externalRegistry(directory);
  let connector;
  const options = { port: 0, dataDir: directory, python, openIntake: async values => connector = await startIntake({ ...values,
    t1DataDir, materialRegistry, environment: cleanEnvironment }) };
  let host = await startWorkflowWorkbench(options);
  t.after(async () => {
    await host?.close();
    await Promise.all([rm(directory, { recursive: true, force: true }), rm(t1DataDir, { recursive: true, force: true })]);
  });
  const api = (...args) => request(host.origin, ...args);
  const intake = '/api/workflow/intake', t1 = '/api/workflow/t1';
  const task = async requestText => (await api('POST', '/api/tasks', { mode: 'real', taskType: '轴位 CT', requestText }, 201));
  const intakeTask = (detail, action) => `${intake}/tasks/${detail.task.id}/${action}`;
  const nativeTask = detail => `/api/tasks/${detail.task.id}`;

  const catalog = await api('GET', intake);
  assert.equal(catalog.t1.available, true);
  assert.equal(catalog.t1.capabilities.paper_upload, true);
  assert.equal(catalog.t1.capabilities.extraction_start, false);
  assert.equal(catalog.t1.capabilities.extraction_unavailable_reason, 'server_model_not_enabled');
  assert.equal(catalog.presets[0].physicalPage, 3);
  assert.equal(catalog.presets[0].printedPage, 23);
  assert.equal(catalog.materials.find(material => material.id === 'outside').available, false);
  assert.equal(catalog.materials.find(material => material.id === 'outside').reason, 'invalid_material_file');
  const publicMaterial = catalog.materials.find(material => material.id === 'colon_219');
  const externalMaterial = catalog.materials.find(material => material.id === 'operator_case');
  assert.equal(publicMaterial.available, true);
  assert.equal(externalMaterial.available, true);
  assert.notEqual(publicMaterial.reference.npzSha256, externalMaterial.reference.npzSha256);

  const known = await api('GET', `${t1}/papers/MED03/source-lines?page=3`);
  assert.ok(known.lines.some(line => line.exact_quote.includes('included data on lesion site, type,')));
  assert.equal(known.physical_page, 3);
  assert.equal(known.citation.doi, '10.1007/s11547-021-01418-9');
  const directPdf = await fetch(host.origin + `${t1}/papers/MED03/pdf`);
  assert.equal(directPdf.status, 200);
  assert.equal(sha256(Buffer.from(await directPdf.arrayBuffer())), catalog.presets[0].fileSha256);
  const pathAttempt = await api('GET', `${t1}/papers/MED03%2Fpdf`, undefined, 404);
  assert.equal(pathAttempt.code, 't1_route_not_found');
  const queryAttempt = await api('GET', `${t1}/papers?origin=http://127.0.0.1:43`, undefined, 422);
  assert.equal(queryAttempt.code, 'invalid_t1_query');

  let original = await task('');
  const input = { revision: original.revision, presetId: 'med03-report-size' };
  const excerptPath = intakeTask(original, 'excerpt');
  const [excerpt, duplicatedExcerpt] = await Promise.all([api('POST', excerptPath, input), api('POST', excerptPath, input)]);
  assert.equal(duplicatedExcerpt.revision, excerpt.revision);
  assert.equal(excerpt.background.length, 1);
  assert.equal(excerpt.background[0].sourceRef.excerptSha256, '25fbfe3868fe7a135698b74f8df7d1a161f13eebfe20e709461f4c399781198c');
  assert.equal(excerpt.background[0].approval.medicalQualityApproved, false);
  const prepare = { revision: excerpt.revision, materialId: 'colon_219', actor: '登记回归操作者', sourceId: excerpt.background[0].id };
  const prepared = await api('POST', intakeTask(excerpt, 'prepare'), prepare);
  const retry = await api('POST', intakeTask(excerpt, 'prepare'), prepare);
  assert.equal(retry.revision, prepared.revision);
  assert.equal(prepared.confirmation, null);
  assert.equal(prepared.config.defaults[0].status, 'pending');
  assert.equal(prepared.config.targetCount, 2);
  assert.equal(prepared.config.candidateLimit, 6);
  assert.equal(prepared.config.references[0].npzSha256, publicMaterial.reference.npzSha256);
  assert.equal(prepared.tendencies[0].sourceRef.report_field_evidence_id, excerpt.background[0].id);
  assert.equal(prepared.tendencies[0].sourceType, 'user');
  assert.equal(prepared.tendencies[0].sourceRef.measurement_specification.lower, 79.3);
  assert.equal(prepared.background[0].sourceType, 'literature');
  const missingConfirmation = await api('POST', `${nativeTask(prepared)}/confirm`, { revision: prepared.revision, actor: '登记回归操作者', acknowledge: true }, 422);
  assert.equal(missingConfirmation.code, 'configuration_incomplete');
  const completedDraft = await api('PUT', nativeTask(prepared), { revision: prepared.revision, config: {
    defaultDecisions: [{ id: 'augmentation-mode', status: 'accepted' }],
  } });
  const confirmed = await api('POST', `${nativeTask(prepared)}/confirm`, { revision: completedDraft.revision, actor: '登记回归操作者', acknowledge: true });
  const replacing = await api('POST', intakeTask(excerpt, 'prepare'), { ...prepare, revision: confirmed.revision, candidateLimit: 7 }, 409);
  assert.equal(replacing.code, 'public_draft_existing_configuration');
  const stillConfirmed = await api('POST', intakeTask(excerpt, 'prepare'), prepare);
  assert.deepEqual(stillConfirmed.confirmation, confirmed.confirmation);
  original = await task('保留我的既有要求');
  original = await api('POST', intakeTask(original, 'excerpt'), { ...input, revision: original.revision });
  const conflict = await api('POST', intakeTask(original, 'prepare'), { ...prepare, revision: original.revision }, 409);
  assert.equal(conflict.code, 'public_draft_existing_configuration');
  assert.equal((await api('GET', nativeTask(original))).config.requestText, '保留我的既有要求');

  const runs = (await api('GET', `${t1}/runs`)).runs;
  const savedRun = runs.find(run => run.document_id === 'L07' && run.candidate_count > 0);
  assert.ok(savedRun);
  const result = await api('GET', `${t1}/runs/${encodeURIComponent(savedRun.run_id)}`);
  assert.equal(result.output.origin, 'historical_compatibility_replay');
  assert.ok(result.output.records.length > 0);
  const retainedResponse = await fetch(host.origin + `${t1}/runs/${encodeURIComponent(savedRun.run_id)}/exports/retained_package`);
  assert.equal(retainedResponse.status, 200);
  assert.equal(Buffer.from(await retainedResponse.arrayBuffer()).subarray(0, 2).toString('hex'), '1f8b');
  const retainedTarget = await task('已有自定义要求');
  const retainedInput = { revision: retainedTarget.revision, runId: savedRun.run_id };
  const retained = await api('POST', intakeTask(retainedTarget, 'retained-package'), retainedInput);
  const retainedRetry = await api('POST', intakeTask(retainedTarget, 'retained-package'), retainedInput);
  assert.equal(retained.revision, retainedRetry.revision);
  assert.equal(retainedRetry.imports.length, 1);
  assert.ok(retained.tendencies.length + retained.background.length > 0);
  assert.equal(retained.config.requestText, '已有自定义要求');
  const historicalRegistry = JSON.parse(await readFile(join(t1Code, 'config/pi-web-workbench.json'), 'utf8'));
  for (const paper of historicalRegistry.papers) {
    const missingOutputs = paper.outputs.filter(output => !existsSync(join(t1Code, output.result.path)));
    if (!missingOutputs.length) continue;
    const available = await api('GET', `${t1}/papers/${paper.id}`);
    assert.ok(!available.outputs.some(result => missingOutputs.some(output => result.id === output.id)));
    assert.equal(available.source_verified, true);
  }

  const anotherPage = await api('GET', `${t1}/papers/L07/source-lines?page=1&text_version=${result.text_version}`);
  const originalLine = anotherPage.lines.find(line => /rectal cancer lexicon/iu.test(line.exact_quote));
  assert.ok(originalLine, 'L07 first page contains the document title');
  const selection = { physical_page: 1, text_version: anotherPage.text_version, fragments: [
    { block_id: originalLine.block_id, exact_quote: originalLine.exact_quote, occurrence: originalLine.occurrence },
  ] };
  const manuallyLocated = await api('POST', intakeTask(retained, 'excerpt'), { revision: retained.revision, paperId: 'L07', selection });
  const selectedBackground = manuallyLocated.background.find(item => item.provenance.origin === 't1_source_excerpt');
  assert.equal(selectedBackground.originalText, originalLine.exact_quote);
  assert.equal(selectedBackground.sourceRef.citationStatus, 'not_registered');
  assert.equal(selectedBackground.sourceRef.uri, null);

  const withTendency = await api('POST', `${nativeTask(manuallyLocated)}/sources`, {
    revision: manuallyLocated.revision, sourceType: 'doctor', text: '既有同一病灶为结肠原发肿瘤。',
    sourceRef: { locator: '操作者登记 CT 的同一轴位病灶' }, modality: 'CT', diseaseOrLesion: '结肠肿瘤', sequenceOrPhase: '单张轴位切片',
  });
  const doctor = withTendency.tendencies.find(item => item.sourceType === 'doctor');
  const { id: referenceId, lesions: [{ id: lesionId }] } = externalMaterial.reference;
  const binding = { revision: withTendency.revision, materialId: externalMaterial.id,
    bindings: [{ referenceId, lesionId, findingKey: 'source-mask', tendencyId: doctor.id }] };
  const bound = await api('POST', intakeTask(withTendency, 'bind'), binding);
  const bindingRetry = await api('POST', intakeTask(withTendency, 'bind'), binding);
  assert.equal(bindingRetry.revision, bound.revision);
  const [ref] = bound.config.references;
  assert.equal(ref.materialRegistryId, externalMaterial.id);
  assert.equal(ref.materialFindingKeys[doctor.id], 'source-mask');
  assert.equal(ref.npzSha256, externalMaterial.reference.npzSha256);
  assert.equal(ref.lesionRef, lesionId);
  assert.equal(bound.config.requestText, '已有自定义要求');
  const fixtureSnapshot = { mode: 'real', confirmed_values: { references: [ref] }, tendencies: [doctor] };
  const fixtureRun = { id: 'external-material-regression', snapshot: fixtureSnapshot };
  const usable = await connector.resolveMaterial(externalMaterial.id, { run: fixtureRun });
  const usableRetry = await connector.resolveMaterial(externalMaterial.id, { run: fixtureRun });
  assert.deepEqual(usableRetry, usable);
  assert.equal(usable.defaults.seed, 13);
  const copied = JSON.parse(await readFile(usable.manifestPath, 'utf8')).materials[0];
  assert.deepEqual(copied.lesions[0].findings, { [doctor.id]: { status: 'present', basis: externalMaterial.reference.lesions[0].findings[0].basis } });
  assert.equal(copied.provenance.case_id, 'colon_219');
  await assert.rejects(connector.resolveMaterial(publicMaterial.id, { run: fixtureRun }), { code: 'material_not_bound' });

  const sourcePdf = await readFile(join(root, 'doc/Positive_Data_Augmentation_Based_on_Manifold_Heuristic_Optimization_for_Image_Classification.pdf'));
  const uploadHeaders = { 'content-type': 'application/pdf', 'x-t1-filename': encodeURIComponent('新上传论文.pdf'), 'x-t1-request-id': 'intake-test-upload' };
  const upload = await fetch(host.origin + `${t1}/papers`, { method: 'POST', headers: uploadHeaders, body: sourcePdf });
  assert.equal(upload.status, 201);
  const { paper } = await upload.json();
  const repeated = await fetch(host.origin + `${t1}/papers`, { method: 'POST', headers: uploadHeaders, body: sourcePdf });
  assert.equal(repeated.status, 200);
  assert.equal((await repeated.json()).paper.id, paper.id);
  assert.equal(paper.sha256, sha256(sourcePdf));
  const scope = (await api('GET', `${t1}/catalog`)).default_scope;
  const unconfigured = await api('POST', `${t1}/papers/${paper.id}/runs`, { scope }, 400);
  assert.equal(unconfigured.error, 'server_model_not_enabled');
  assert.equal((await api('GET', `${t1}/papers/${paper.id}`)).source_status, 'not_parsed');
  await host.close();
  host = await startWorkflowWorkbench({ ...options, openIntake: values => startIntake({ ...values, t1DataDir, materialRegistry,
    environment: { ...cleanEnvironment, T1_WORKBENCH_MODEL_ENABLED: 'true', T1_MODEL_PROVIDER: '' } }) });
  assert.equal((await api('GET', intake)).t1.capabilities.extraction_unavailable_reason, 'server_model_configuration_invalid');
  const persisted = await api('GET', `${t1}/papers/${paper.id}`);
  assert.equal(persisted.paper.sha256, paper.sha256);
  assert.equal(persisted.pdf_url, `${t1}/papers/${paper.id}/pdf`);
  assert.equal((await api('GET', nativeTask(bound))).config.references[0].materialRegistryId, externalMaterial.id);
});
