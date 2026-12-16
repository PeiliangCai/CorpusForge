import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { mkdtemp, readFile, rename, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, delimiter, dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { isDeepStrictEqual, parseArgs, promisify } from 'node:util';
import { readHandoff } from '../../ConstraintModelingAgent/code/src/handoff.mjs';
import { createWorkbenchServer } from '../../ConstraintModelingAgent/code/src/server.mjs';

const repo = fileURLToPath(new URL('../../', import.meta.url));
const t1Root = join(repo, 'FeatureExtractorAgent/code');
const t3Root = join(repo, 'RegionAugmentationEngine/code');
const t4Root = join(repo, 'DatasetCurationPipeline/code');
const reexportRecord = 'ConstraintModelingAgent/code/fixtures/evidence/development-reexport-verification.json';
const defaults = {
  single: join(repo, 'IntegrationAndEvaluation/code/fixtures/t1-development-single.tar.gz'),
  batch: join(repo, 'IntegrationAndEvaluation/code/fixtures/t1-development-batch.tar.gz'),
  handoff: join(repo, 'ConstraintModelingAgent/code/acceptance/a02-engineering/handoff.json'),
};
const run = promisify(execFile);
const sha256 = (data) => createHash('sha256').update(data).digest('hex');
const readJson = async (path) => JSON.parse(await readFile(path, 'utf8'));

function check(condition, message) {
  if (!condition) throw new Error(message);
}

function same(actual, expected, message) {
  check(isDeepStrictEqual(actual, expected), message);
}

function counts(items) {
  return Object.fromEntries(Object.entries(Object.groupBy(items, (item) => item)).map(([key, rows]) => [key, rows.length]));
}

function inputLocation(kind, path) {
  return path === defaults[kind] ? relative(repo, path) : 'cli_override';
}

async function readPinned(path, digest) {
  const bytes = await readFile(join(t1Root, path));
  check(sha256(bytes) === digest, `T1 pinned artifact digest differs (${path})`);
  return bytes;
}

async function publicSources(reference) {
  const binding = JSON.parse(await readPinned(reference.t1.output_binding, reference.t1.output_binding_sha256));
  const plan = JSON.parse(await readPinned(binding.plan_path, binding.plan_sha256));
  return new Map(await Promise.all(binding.jobs.map(async (job) => {
    const paper = plan.papers.find(({ document_id }) => document_id === job.document_id);
    const [ir, result, delivery] = await Promise.all([
      readPinned(paper.ir_path, paper.ir_sha256),
      readPinned(job.result_path, job.result_sha256),
      readPinned(job.candidate_export.delivery_path, job.candidate_export.delivery_sha256),
      readPinned(paper.pdf_path, paper.pdf_sha256),
      readPinned(paper.figure_catalog_path, paper.figure_catalog_sha256),
    ]);
    const { document } = JSON.parse(ir);
    const output = JSON.parse(result);
    const { records, background_records = [] } = JSON.parse(delivery);
    same([document.document_id, document.file_sha256, document.text_version, output.document_id],
      [paper.document_id, paper.pdf_sha256, paper.text_version, paper.document_id], 'T1 public source version differs');
    return [output.run_id, {
      paper, blocks: new Map(document.blocks.map((block) => [block.block_id, block])),
      records: new Map(output.records.map((entry) => [entry.record.record_id, entry])),
      roles: new Map([
        ...records.map(({ record_id }) => [record_id, 'primary_candidate']),
        ...background_records.map(({ record_id }) => [record_id, 'background_suggestion']),
      ]),
    }];
  })));
}

function checkPublicDocument(document, records, source) {
  const { paper, blocks } = source;
  const label = `T1 public source ${paper.document_id}`;
  check(document.documentId === paper.document_id, `${label} document differs`);
  if (document.status === 'empty') {
    check(source.records.size === 0 && source.roles.size === 0 && document.originalFilename === basename(paper.pdf_path),
      `${label} zero-retention member differs from the pinned result`);
    return 0;
  }
  same([document.fileSha256, document.sourceIrSha256, document.figureCatalogSha256, document.textVersion],
    [paper.pdf_sha256, paper.ir_sha256, paper.figure_catalog_sha256, paper.text_version], `${label} PDF, IR, or figure catalog differs`);
  let fragmentCount = 0;
  for (const record of records) {
    const ref = record.sourceRef;
    const original = source.records.get(ref.recordId);
    check(original?.version === ref.recordVersion && record.role === source.roles.get(ref.recordId),
      `${label} source record version or evidence role differs`);
    const bound = original.record;
    check(ref.sourceRecordSha256 === sha256(JSON.stringify(bound)) && record.originalText === bound.original_quote,
      `${label} original quote or source record digest differs`);
    same(ref.bibliographicIdentity, bound.bibliographic_identity, `${label} bibliographic identity differs`);
    same(record.originalFragments, bound.quote_span.segments, `${label} original quote spans differ`);
    same(record.context.fragments, bound.context.fragments, `${label} context spans differ`);
    same(record.context.sourceAttribution, bound.context.source_attribution, `${label} source attribution differs`);
    for (const fragment of [...record.originalFragments, ...record.context.fragments, ...record.context.sourceAttribution.evidence]) {
      const block = blocks.get(fragment.block_id);
      check(block?.text_version === fragment.text_version && block.page === fragment.physical_page
        && Array.from(block.text).slice(fragment.start, fragment.end).join('') === fragment.exact_quote
        && isDeepStrictEqual(block.bbox, fragment.bbox), `${label} fragment differs from its versioned T1 IR location`);
      fragmentCount++;
    }
  }
  return fragmentCount;
}

async function request(origin, method, path, body, status = 200) {
  const raw = Buffer.isBuffer(body);
  const response = await fetch(origin + path, {
    method, body: raw ? body : JSON.stringify(body),
    headers: body === undefined ? {} : { 'content-type': raw ? 'application/gzip' : 'application/json' },
    signal: AbortSignal.timeout(30_000),
  });
  const result = await response.json();
  const details = Array.isArray(result.details) ? result.details.map(({ code }) => code).join(', ') : '';
  check(response.status === status, `${method} ${response.status} ${result.code ?? 'unexpected_status'}${details ? ` (${details})` : ''}`);
  return result;
}

async function checkImport(origin, kind, filename, reference, sources) {
  const bytes = await readFile(filename);
  const archiveSha256 = sha256(bytes);
  const pinned = kind === 'single' ? reference.l07 : reference.batch;
  const publicDevelopment = archiveSha256 === pinned.observed_archive_sha256;
  check(filename !== defaults[kind] || publicDevelopment, `T1 default ${kind} archive digest differs from its re-export record`);

  const draft = await request(origin, 'POST', '/api/tasks', { taskType: `T5 ${kind} T1 intake`, mode: 'real' }, 201);
  const path = `/api/tasks/${draft.task.id}`;
  const query = new URLSearchParams({ revision: String(draft.revision), name: basename(filename) });
  const imported = await request(origin, 'POST', `${path}/imports?${query}`, bytes);
  const saved = await request(origin, 'GET', `${path}?revision=${imported.revision}`);
  same(saved, imported, 'The T2 import differs from the saved revision');
  check(saved.revision > draft.revision && saved.task.mode === 'real' && saved.snapshot === null && saved.runs.length === 0,
    'The T2 evidence intake must be a saved, unconfirmed real-mode draft');
  const { tendencies, background, imports } = saved;
  const [summary] = imports;
  check(imports.length === 1 && summary.source_digest === archiveSha256 && summary.engineeringOnly === false,
    'The saved import is not bound to the submitted literature archive');
  check(kind === 'batch' ? Boolean(summary.batchId) : summary.batchId === null && summary.documents.length === 1,
    `T1 ${kind} input has the wrong archive format`);
  const errors = summary.diagnostics.filter(({ severity }) => severity === 'error');
  check(errors.length === 0, `T1 ${kind} import diagnostics (${errors.map(({ code }) => code).join(', ')})`);

  const rowsByRun = new Map();
  for (const [role, rows] of [['primary_candidate', tendencies], ['background_suggestion', background]]) {
    for (const row of rows) {
      check(row.role === role && row.sourceType === 'literature' && row.provenance.engineeringOnly === false
        && row.retention.status === 'kept' && row.retention.reviewStatus === 'retained_unconfirmed'
        && row.approval.medicalQualityApproved === false,
        'T1 record lost its literature, evidence role, or medical review status during intake');
      const runId = row.sourceRef.runId;
      if (!rowsByRun.has(runId)) rowsByRun.set(runId, []);
      rowsByRun.get(runId).push(row);
    }
  }
  const documents = summary.documents.map((document) => {
    const { documentId, runId, status, importedCount, emptyReason, coverage } = document;
    const records = rowsByRun.get(runId) ?? [];
    rowsByRun.delete(runId);
    check(importedCount === records.length && records.every(({ sourceRef }) => sourceRef.documentId === documentId),
      'Saved records differ from their T1 member or its imported count');
    if (status === 'empty') {
      check(kind === 'batch' && emptyReason === 'no_retained_records' && records.length === 0
        && summary.diagnostics.some((item) => item.runId === runId && item.code === emptyReason && item.severity === 'info'),
        'T1 zero-retention member lacks its explicit intake status');
    } else {
      check(status === 'imported' && records.length > 0 && document.fullRecallClaimed === false
        && document.medicalQualityApproved === false, 'T1 member intake is incomplete or overstates its source approval');
    }
    const source = sources.get(runId);
    const fragmentCount = source ? checkPublicDocument(document, records, source) : null;
    const primary = records.filter(({ role }) => role === 'primary_candidate').length;
    return {
      document_id: documentId, run_id: runId, status, primary, background: records.length - primary,
      source_check: source ? 'pinned_t1_artifacts' : 'retained_archive_bindings',
      ...((source || status !== 'empty') && { pdf_sha256: source?.paper.pdf_sha256 ?? document.fileSha256 }),
      ...(status === 'empty' ? { empty_reason: emptyReason } : {
        ir_sha256: document.sourceIrSha256, text_version: document.textVersion,
        source_origin: document.origin, source_state: coverage.state,
        source_block_processing_complete: coverage.source_block_processing_complete ?? null,
        verified_ir_fragments: fragmentCount,
        bibliographic_identity_statuses: counts(records.map(({ sourceRef }) => sourceRef.bibliographicIdentity.identity_status ?? 'unspecified')),
        attribution_origins: counts(records.map(({ context }) => context.sourceAttribution.origin ?? 'unspecified')),
        figure_pairing: counts(records.map(({ figures }) => figures.status)),
      }),
    };
  }).sort((left, right) => left.document_id.localeCompare(right.document_id));
  check(rowsByRun.size === 0, 'Saved T2 literature records are missing their T1 member');
  if (publicDevelopment) {
    const expected = kind === 'batch' ? reference.batch.members : [{
      document_id: 'L07', primary_count: pinned.import.primary_count, background_count: pinned.import.background_count,
    }];
    same(documents.map(({ document_id, primary, background, empty_reason }) => ({
      document_id, primary_count: primary, background_count: background, ...(empty_reason && { empty_reason }),
    })), expected, `T1 public ${kind} membership or evidence counts differ`);
    check(documents.every(({ source_check }) => source_check === 'pinned_t1_artifacts')
      && (kind === 'batch' ? summary.batchId === pinned.batch_id : documents[0].run_id === pinned.run_id),
      `T1 public ${kind} archive cannot be traced to the pinned development runs`);
  }
  return {
    archive: inputLocation(kind, filename), archive_sha256: archiveSha256,
    input_scope: publicDevelopment ? 'public_development_reexport' : 'custom_retained_archive',
    batch_id: summary.batchId, saved_revision: saved.revision, primary: tendencies.length, background: background.length,
    documents, diagnostics: counts(summary.diagnostics.map(({ code }) => code)), medical_quality_approved: false,
  };
}

async function checkT1Intake(directory, single, batch) {
  const reference = await readJson(join(repo, reexportRecord));
  const sources = await publicSources(reference);
  const { server } = createWorkbenchServer({
    database: join(directory, 'workbench.sqlite'), modelingOptions: { artifactDirectory: join(directory, 'artifacts') },
  });
  try {
    server.listen(0, '127.0.0.1');
    await once(server, 'listening');
    const origin = `http://127.0.0.1:${server.address().port}`;
    return {
      status: 'passed', entry_point: 'T2 workbench HTTP import and revision readback', task_scope: 'real_mode_evidence_draft',
      reexport_record: reexportRecord,
      single: await checkImport(origin, 'single', single, reference, sources),
      batch: await checkImport(origin, 'batch', batch, reference, sources),
    };
  } finally {
    await new Promise((done) => server.close(done));
  }
}

async function readDownstreamPreflight(directory, bytes, binding) {
  const bundle = join(directory, 't2-preflight.json');
  const expected = join(directory, 't2-expected-binding.json');
  const t3Output = join(directory, 't3-readback.json');
  const t4Output = join(directory, 't4-readback.json');
  await writeFile(bundle, bytes);
  await writeFile(expected, JSON.stringify(binding));
  const shared = ['--t2-handoff', bundle, '--expected-binding', expected];
  const options = {
    timeout: 30_000,
    env: {
      ...process.env,
      PATH: [dirname(process.execPath), process.env.PATH].filter(Boolean).join(delimiter),
      PYTHONPATH: [t3Root, process.env.PYTHONPATH].filter(Boolean).join(delimiter),
    },
  };
  await run('python3', ['-B', '-m', 'region_augmentation', 'preflight', ...shared, '--out', t3Output], { ...options, cwd: t3Root });
  await run('python3', ['-B', '-m', 'dataset_curation', 'read-t2', ...shared, '--purpose', 'preflight', '--out', t4Output],
    { ...options, cwd: t4Root });
  return [await readJson(t3Output), await readJson(t4Output)];
}

async function checkEngineeringHandoff(directory, filename, expectedBinding) {
  const bytes = await readFile(filename);
  const t3 = readHandoff(bytes, { consumer: 'T3', purpose: 'preflight', expectedBinding });
  const [engine, t4] = await readDownstreamPreflight(directory, bytes, t3.binding);
  check(t3.consumer === 'T3' && t4.consumer === 'T4', 'The readback used a different consumer');
  for (const field of ['binding', 'snapshot', 'model', 'rules', 'capabilityStatus']) {
    same(t3[field], t4[field], `T3 and T4 read different ${field}`);
  }
  check([t3, t4].every((view) => view.purpose === 'preflight' && view.engineeringOnly && !view.generationReady && view.modelValid),
    'The handoff must be a valid engineering preflight with generation_ready=false');

  const { confirmation, generation_ready } = JSON.parse(bytes);
  check(generation_ready === false && confirmation.type === 'fixture_preflight_confirmed', 'The package lacks the engineering confirmation boundary');
  same(t3.snapshot.confirmation_event_refs, [confirmation.id], 'The readback lacks the package confirmation event');
  const { task_id, config_id, config_revision, config_digest } = t3.binding;
  same(t3.model.binding, { taskId: task_id, configId: config_id, revision: config_revision, digest: config_digest },
    'The model is not bound to the confirmed revision');

  same(engine.binding, t3.binding, 'T3 preflight loaded a different version');
  check(engine.engineering_only === t3.engineeringOnly && engine.generation_ready === t3.generationReady
    && engine.model_valid === t3.modelValid && engine.t2_capability_status === t3.capabilityStatus,
    'T3 preflight read different engineering or model states');
  const byId = (left, right) => left.id.localeCompare(right.id);
  same(engine.tendencies.map(({ source }) => source).sort(byId), [...t3.snapshot.tendencies].sort(byId),
    'T3 preflight loaded different confirmed evidence');
  same(engine.tendencies.flatMap(({ rules }) => rules).sort(byId), t3.rules.filter(({ tendencyId }) => tendencyId !== null).sort(byId),
    'T3 preflight loaded different tendency rules');
  same([engine.target_count, engine.candidate_limit], [t3.snapshot.confirmed_values.targetCount, t3.snapshot.confirmed_values.candidateLimit],
    'T3 preflight loaded different confirmed task counts');

  const dispatchRejections = {};
  for (const consumer of [t3.consumer, t4.consumer]) {
    try {
      readHandoff(bytes, { consumer, purpose: 'dispatch', expectedBinding: t3.binding });
    } catch (error) {
      if (error.code !== 'handoff_purpose_mismatch') throw error;
      dispatchRejections[consumer] = error.code;
    }
    check(dispatchRejections[consumer], `${consumer} incorrectly accepted engineering preflight for dispatch`);
  }
  return {
    status: 'passed', archive: inputLocation('handoff', filename), archive_sha256: sha256(bytes),
    purpose: t3.purpose, engineering_only: t3.engineeringOnly, generation_ready,
    readers: { T3: 'python3 -m region_augmentation preflight', T4: 'python3 -m dataset_curation read-t2 --purpose preflight' },
    binding: t3.binding, confirmation_event_id: confirmation.id, confirmation_type: confirmation.type,
    model_valid: t3.modelValid, capability_status: t3.capabilityStatus, rule_kinds: t3.rules.map(({ kind }) => kind),
    official_reader_dispatch_rejections: dispatchRejections,
  };
}

export async function checkHandoffs({ single = defaults.single, batch = defaults.batch, handoff = defaults.handoff, expectedBinding } = {}) {
  if (expectedBinding !== undefined) {
    check(expectedBinding && typeof expectedBinding === 'object' && !Array.isArray(expectedBinding)
      && Object.keys(expectedBinding).length > 0, 'Expected binding must contain one or more version fields');
  }
  const directory = await mkdtemp(join(tmpdir(), 'corpusforge-t5-handoffs-'));
  try {
    const t1_to_t2 = await checkT1Intake(directory, resolve(single), resolve(batch));
    const t2_to_t3_and_t4 = await checkEngineeringHandoff(directory, resolve(handoff), expectedBinding);
    return {
      schema_version: 't5-handoff-check-1', observed_at_utc: new Date().toISOString(), node: process.version, status: 'passed',
      t1_to_t2, t2_to_t3_and_t4,
      not_run: ['new_t1_extraction', 'new_t2_modeling_run', 'A01_clinical_acceptance', 'A02_clinical_acceptance', 'formal_generation_dispatch',
        'T3_candidate_generation', 'T4_independent_image_assessment', 'T3_to_T4', 'T4_to_T2', 'T4_to_T3', 'T4_to_T5'],
    };
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
}

async function main() {
  const { values } = parseArgs({ options: {
    single: { type: 'string' }, batch: { type: 'string' }, handoff: { type: 'string' },
    'expected-binding': { type: 'string' }, out: { type: 'string' }, help: { type: 'boolean' },
  } });
  if (values.help) {
    console.log('Usage: node check_handoffs.mjs [--single FILE] [--batch FILE] [--handoff FILE] [--expected-binding FILE] [--out FILE|-]');
    return;
  }
  const expectedBinding = values['expected-binding'] === undefined ? undefined : await readJson(values['expected-binding']);
  const output = values.out && values.out !== '-' ? resolve(values.out) : null;
  check(!output || ![values.single ?? defaults.single, values.batch ?? defaults.batch, values.handoff ?? defaults.handoff,
    values['expected-binding']].filter(Boolean).some((path) => resolve(path) === output), 'Report output must differ from its inputs');
  const result = await checkHandoffs({ ...values, expectedBinding });
  const json = JSON.stringify(result, null, 2) + '\n';
  if (!output) {
    process.stdout.write(json);
    return;
  }
  const outputTemp = await mkdtemp(join(dirname(output), '.t5-handoffs-'));
  try {
    const staged = join(outputTemp, 'report.json');
    await writeFile(staged, json);
    await rename(staged, output);
  } finally {
    await rm(outputTemp, { recursive: true, force: true });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    await main();
  } catch (error) {
    console.error(`${error.code ? `${error.code}: ` : ''}${error.message}`);
    process.exitCode = 1;
  }
}
