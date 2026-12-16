import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile, readdir } from 'node:fs/promises';
import test from 'node:test';
import { validateT3CapabilityReport } from '../src/capability-validation.mjs';
import { makeManualTendency } from '../src/evidence-tendency.mjs';
import { makeSnapshot, packageHandoff, serializeHandoff } from '../src/handoff-format.mjs';
import { capabilityReportSummary } from '../src/handoff.mjs';
import { buildModel } from '../src/modeling.mjs';
import { digest, initialValues } from '../src/workbench-config.mjs';

const evidence = new URL('../../../RegionAugmentationEngine/code/evidence/functional-stage/', import.meta.url);
const sha = (bytes) => createHash('sha256').update(bytes).digest('hex');
const encode = (doc) => Buffer.from(`${JSON.stringify(doc, null, 2)}\n`);

async function archived(folder, source) {
  const base = new URL(folder, evidence);
  const file = (await readdir(base)).find((name) => /^capability-.+\.json$/u.test(name));
  const [reportBytes, sourceBytes] = await Promise.all([readFile(new URL(file, base)), readFile(new URL(source, base))]);
  return { reportBytes, sourceBytes, report: JSON.parse(reportBytes), originalBundle: JSON.parse(sourceBytes) };
}

const preflight = await archived('capability/preflight/', 'inputs/t2-preflight.json');
const review = await archived('capability/review/', 'inputs/t2-review.json');

test('archived T3 preflight and review reports keep their engineering findings, budgets and exact byte digests', () => {
  for (const record of [preflight, review]) {
    const summary = validateT3CapabilityReport(record);
    assert.equal(summary.reportDigest, sha(record.reportBytes));
    assert.equal(summary.sourceDigest, sha(record.sourceBytes));
    assert.equal(summary.disposition, 'engineering_only');
    assert.equal(summary.dispatchEligible, false);
    assert.equal(summary.coverage.required.length, 6);
    assert.deepEqual(summary.coverage.proven.map((row) => [row.referenceId, row.status, row.independentFindingReviewPending]), [
      ['preserve', 'candidate_pending_independent_review', true], ['strengthen', 'numeric_candidate_found', true],
    ]);
    assert.deepEqual(summary.report.outcomes, { candidate_pending_independent_review: 1, unavailable: 3,
      no_feasible_candidate_within_budget: 1, numeric_candidate_found: 1 });
    assert.deepEqual(record.originalBundle, JSON.parse(record.sourceBytes));
  }
});

test('archived real review rejections remain feedback with no capability coverage', async () => {
  for (const [folder, reason] of [
    ['unconfigured', 'automatic_localization_not_authorized'], ['rejected', 'automatic_localization_approval_invalid'],
  ]) {
    const record = await archived(`localization/runtime/capability/${folder}/`, '../t2-review.json');
    const summary = validateT3CapabilityReport(record);
    assert.equal(summary.disposition, 'unsupported');
    assert.equal(summary.dispatchEligible, false);
    assert.deepEqual(summary.coverage.proven, []);
    assert.deepEqual(summary.report.cases[0].reasons, [reason]);
  }
});

const firstSource = makeManualTendency({ sourceType: 'doctor', sourceRef: '校验单元测试病灶记录一',
  text: '同一病灶边界清楚。', modality: 'CT', diseaseOrLesion: 'colon' });
const secondSource = makeManualTendency({ sourceType: 'doctor', sourceRef: '校验单元测试病灶记录二',
  text: '同一病灶形态呈椭圆形。', modality: 'CT', diseaseOrLesion: 'colon' });
const autoSource = makeManualTendency({ sourceType: 'user', sourceRef: '校验单元测试自动定位记录',
  text: '同一病灶的最大轴位长径为 17 至 18 毫米。', modality: 'CT', diseaseOrLesion: 'colon' });

function reference(id, tendencyId, patch = {}) {
  return {
    id, imageRef: `ct://axial-slice/${id}`, annotationRef: `ct://annotation/${id}`, lesionRef: 'lesion-1', modality: 'CT',
    cancerType: 'colon', scope: '单张轴位 CT 切片', pixelSpacingMm: [0.84, 0.75], applicableTendencyIds: [tendencyId], ...patch,
  };
}

const numeric = (id, tendencyId, lower, upper) => ({
  id, tendencyId, kind: 'measurement_range', label: id, metric: 'max_axial_diameter', lower, upper, unit: 'mm',
});
const strengthen = (id, threshold) => ({
  id, tendencyId: firstSource.id, kind: 'strengthen_finding', label: id,
  criterion: `候选图像同一病灶的最大轴位长径比原图至少增加 ${threshold} 毫米。`,
});
const share = (id, tendencyId) => ({ id, tendencyId, kind: 'batch_share', label: id, targetShare: 0.5, comparator: 'ge', unit: 'fraction' });

async function realSource({ tendencies, references, requirements, status = 'pending' }) {
  const task = { id: 'validation-task', task_type: '读片图文对数据增广', config_id: 'validation-config', mode: 'real' };
  const values = initialValues('目标交付 1 组图文对，累计候选上限 3。');
  Object.assign(values, {
    targetCount: 1, candidateLimit: 3, readingInput: '轴位 CT 单切片及其标注', readingOutput: '轴位 CT 图文对',
    trainingModel: '局部轴位增广', augmentationMode: 'preserve_finding', references, requirements,
    tendencyDecisions: tendencies.map(({ id, originalText }) => ({ tendencyId: id, selected: true, applyRewrite: false, text: originalText })),
  });
  Object.assign(values.defaults[0], { status: 'accepted', confirmedValue: 'preserve_finding' });
  const revision = { revision: 1, content: { values, tendencies, background: [], imports: [], feedbackReports: [] } };
  const draft = makeSnapshot(task, revision);
  const confirmation = { id: 'test-confirmation', type: 'confirmed', mode: 'real', task_id: task.id, config_id: task.config_id,
    config_revision: 1, config_digest: draft.config_digest, actor: '测试确认者', confirmed_at: '2026-11-24T09:00:00Z' };
  const snapshot = makeSnapshot(task, revision, confirmation);
  const result = await buildModel(snapshot, { pi: false, confirmationEvent: confirmation });
  assert.equal(result.modelValid, true, JSON.stringify(result.diagnostics));
  const originalBundle = packageHandoff({ id: 'validation-run', purpose: 'modeling', finished_at: confirmation.confirmed_at, snapshot,
    result: { ...result, capabilityStatus: status } }, confirmation, 'review');
  return { originalBundle, sourceBytes: serializeHandoff(originalBundle) };
}

function countOutcomes(cases) {
  const outcomes = {};
  for (const { status } of cases) outcomes[status] = (outcomes[status] ?? 0) + 1;
  return outcomes;
}

function reportFor(source, cases) {
  const { originalBundle: bundle, sourceBytes } = source;
  const report = structuredClone(preflight.report);
  Object.assign(report, {
    binding: { ...bundle.binding, bundle_digest: bundle.bundle_digest }, engineering_only: false,
    t2_handoff: { purpose: 'review', sha256: sha(sourceBytes), model_valid: bundle.artifacts.modelValid,
      capability_status: bundle.artifacts.capabilityStatus, generation_ready: false, diagnostics: bundle.artifacts.diagnostics },
    cases, outcomes: countOutcomes(cases),
  });
  return report;
}

// Rebind the archived trial shape to isolated T2 configurations for validator unit tests.
// These generated test reports model the wire contract and aren't T3 runs on real CT.
function trialCase(source, tendencyId, referenceId, { quantitative = true, localization } = {}) {
  const bundle = source.originalBundle;
  const settings = preflight.report.settings;
  const templateId = quantitative ? 'strengthen' : 'preserve';
  const row = structuredClone(preflight.report.cases.find(({ reference_id }) => reference_id === templateId));
  const authority = bundle.artifacts.model.tendencies.find(({ tendencyId: id }) => id === tendencyId);
  const tendency = bundle.snapshot.tendencies.find(({ id }) => id === tendencyId);
  const ref = bundle.snapshot.confirmed_values.references.find(({ id }) => id === referenceId);
  const rules = bundle.artifacts.rules.filter(({ tendencyId: id }) => id === tendencyId);
  const visualIds = rules.filter(({ kind }) => ['preserve_finding', 'strengthen_finding'].includes(kind)).map(({ id }) => id);
  const batchIds = rules.filter(({ kind }) => kind === 'batch_share').map(({ id }) => id);
  Object.assign(row, {
    tendency: { id: tendencyId, version: authority.tendencyVersion, source: tendency, original_text: tendency.originalText,
      adopted_text: authority.adoptedText, rules, t4_review_rule_ids: rules.filter(({ kind }) => kind !== 'measurement_range').map(({ id }) => id) },
    reference_id: referenceId, t2_reference: ref, t2_reference_check: authority.referenceChecks.find(({ id }) => id === referenceId),
    independent_finding_review_pending: visualIds.length > 0,
  });
  Object.assign(row.material, {
    kind: localization ? 'unannotated_axial_ct' : 'annotated_axial_ct', provenance: null,
    annotation_source: localization ? null : '已配对标注',
    t2_reference: { image_ref: ref.imageRef, annotation_ref: ref.annotationRef, cancer_type: ref.cancerType },
    ...(localization && { automatic_localization: localization }),
  });
  row.source_lesion = { id: ref.lesionRef, label: 1, observation: localization
    ? { status: 'model_localized', basis: localization.annotation_ref, evidence_kind: 'automatic_localization' }
    : { status: 'present', basis: '已定位本次引用的同一病灶。' } };
  const { method, seed, ...parameters } = settings;
  const trial = row.trial;
  trial.run_id = digest({ binding: { ...bundle.binding, bundle_digest: bundle.bundle_digest }, material: referenceId,
    source: row.material.slice_sha256, tendency: authority.tendencyVersion, lesion: ref.lesionRef, method, seed, settings: parameters,
    batch_id: null, round_id: null, ...(localization && { localization_prediction_sha256: localization.prediction_sha256 }) });
  const candidate = trial.independent_readback[0];
  Object.assign(candidate, { candidate_id: digest({ run: trial.run_id, positions: candidate.candidate_controls_rc }),
    tendency_id: tendencyId, unresolved_visual_rule_ids: visualIds, batch_rule_ids_for_t4: batchIds });
  if (localization) candidate.automatic_localization = { ...localization, raw_slice: { sha256: localization.source_sha256 },
    label_artifact: { sha256: 'a'.repeat(64) } };
  if (quantitative) {
    const strengthening = rules.filter(({ kind }) => kind === 'strengthen_finding');
    const intervals = rules.filter(({ kind }) => kind === 'measurement_range').map(({ interval }) => interval);
    trial.interval_mm = [Math.max(...intervals.map(({ lower }) => lower)), Math.min(...intervals.map(({ upper }) => upper))];
    trial.proposal_counts.target_interval_failed = strengthening.length ? 1 : 9;
    if (strengthening.length) {
      Object.assign(trial.objective, { maximize: 'negative_absolute_distance_from_interval_midpoint_mm',
        violation: 'maximum_of_interval_and_long_diameter_increase_shortfalls_mm' });
      candidate.strengthening_measurements = strengthening.map(({ id, review }) => ({
        rule_id: id, required_minimum_delta_mm: Number(/ ([0-9.]+) 毫米/u.exec(review.criterion)[1]), passes: true,
      }));
    } else {
      delete trial.objective;
      delete trial.proposal_counts.strengthening_failed;
      delete candidate.strengthening_measurements;
      delete candidate.source_finding_observation_recorded;
    }
  }
  return row;
}

const references = [reference('annotated-a', firstSource.id, { npzSha256: preflight.report.cases[0].material.slice_sha256 }),
  reference('annotated-b', secondSource.id)];
const source = await realSource({ tendencies: [firstSource, secondSource], references, requirements: [
  numeric('wide-diameter', firstSource.id, 16, 19), numeric('narrow-diameter', firstSource.id, 17, 18),
  strengthen('increase-03', 0.3), strengthen('increase-08', 0.8), share('batch-membership', firstSource.id),
] });
const rows = [trialCase(source, firstSource.id, 'annotated-a'), trialCase(source, secondSource.id, 'annotated-b', { quantitative: false })];
const fullReport = reportFor(source, rows);

function validate(report = fullReport, bound = source) {
  return validateT3CapabilityReport({ ...bound, reportBytes: encode(report) });
}

function rejects(change, field) {
  const report = structuredClone(fullReport);
  change(report);
  assert.throws(() => validate(report), { code: 'invalid_capability_report', details: { field } });
}

test('same-candidate evidence covers multiple ranges, strengthening, qualitative and deferred batch checks', () => {
  const summary = validate();
  assert.equal(summary.disposition, 'pass');
  assert.equal(summary.dispatchEligible, true);
  assert.deepEqual(summary.coverage.missing, []);
  assert.deepEqual(summary.coverage.proven.map(({ referenceId, status, independentFindingReviewPending }) => ({
    referenceId, status, independentFindingReviewPending,
  })), [
    { referenceId: 'annotated-a', status: 'numeric_candidate_found', independentFindingReviewPending: true },
    { referenceId: 'annotated-b', status: 'candidate_pending_independent_review', independentFindingReviewPending: true },
  ]);
  const metric = summary.coverage.proven[0];
  assert.equal(metric.lesionId, 'lesion-1');
  assert.equal(metric.lesionLabel, 1);
  assert.equal(metric.sliceSha256, rows[0].material.slice_sha256);
  const handoff = capabilityReportSummary(summary, '2026-11-24T09:02:00Z');
  assert.deepEqual(handoff.scope.cases[0], { tendencyId: firstSource.id, referenceId: 'annotated-a', sliceSha256: metric.sliceSha256,
    lesionId: 'lesion-1', lesionLabel: 1 });
  assert.equal(metric.candidateId, rows[0].trial.independent_readback[0].candidate_id);
  assert.deepEqual(metric.batchRuleIdsForT4, rows[0].trial.independent_readback[0].batch_rule_ids_for_t4);
  assert.equal(summary.report.independent_finding_review_performed, false);
  assert.equal(summary.report.counts_toward_candidate_limit, false);
  assert.equal(summary.report.dispatch_authorized, false);
});

test('a filtered report and an unbound selected tendency remain partial', async () => {
  const partial = validate(reportFor(source, [rows[0]]));
  assert.equal(partial.disposition, 'partial');
  assert.equal(partial.dispatchEligible, false);
  assert.deepEqual(partial.coverage.missing, [{ tendencyId: secondSource.id, referenceId: 'annotated-b' }]);

  const { requirements } = source.originalBundle.snapshot.confirmed_values;
  const missingRef = await realSource({ tendencies: [firstSource, secondSource], requirements, references: [references[0]] });
  const summary = validate(reportFor(missingRef, [trialCase(missingRef, firstSource.id, 'annotated-a')]), missingRef);
  assert.equal(summary.disposition, 'partial');
  assert.deepEqual(summary.coverage.missing, [{ tendencyId: secondSource.id, referenceId: null }]);
});

test('existing native pass still needs new report evidence from the exact original review', async () => {
  const { requirements } = source.originalBundle.snapshot.confirmed_values;
  const legacy = await realSource({ tendencies: [firstSource, secondSource], requirements, references, status: 'pass' });
  const first = trialCase(legacy, firstSource.id, 'annotated-a');
  const second = trialCase(legacy, secondSource.id, 'annotated-b', { quantitative: false });
  assert.equal(validate(reportFor(legacy, [first]), legacy).disposition, 'partial');
  assert.equal(validate(reportFor(legacy, [first, second]), legacy).dispatchEligible, true);
});

test('bound byte hashes are verified rather than chosen by report fields', () => {
  assert.throws(() => validateT3CapabilityReport({ ...source, sourceBytes: encode(source.originalBundle), reportBytes: encode(fullReport) }),
    { code: 'invalid_capability_report', details: { field: 't2_handoff' } });
  assert.throws(() => validateT3CapabilityReport({ ...source, sourceBytes: review.sourceBytes, reportBytes: encode(fullReport) }),
    { code: 'invalid_capability_report', details: { field: 'sourceBytes' } });
  const forged = structuredClone(fullReport);
  const digestOverride = 'f'.repeat(64);
  forged.t2_handoff.sha256 = digestOverride;
  assert.throws(() => validateT3CapabilityReport({ originalBundle: source.originalBundle, sourceDigest: digestOverride, reportBytes: encode(forged) }),
    { code: 'invalid_capability_report', details: { field: 'sourceDigest' } });
  const prettyDigest = sha(serializeHandoff(review.originalBundle, true));
  assert.equal(validateT3CapabilityReport({ originalBundle: review.originalBundle, sourceDigest: prettyDigest, reportBytes: review.reportBytes })
    .disposition, 'engineering_only');
});

test('producer, purpose, full version binding, source, rule coverage and recorded references are mandatory', () => {
  for (const field of ['dispatch_authorized', 'counts_toward_candidate_limit', 'independent_finding_review_performed']) {
    rejects((report) => { report[field] = true; }, field);
  }
  rejects((report) => { report.producer = 'T2'; }, 'report');
  rejects((report) => { report.purpose = 'dispatch'; }, 'report');
  rejects((report) => { report.capabilityStatus = 'pass'; }, 'report');
  rejects((report) => { delete report.binding.bundle_digest; }, 'binding');
  rejects((report) => { report.cases[0].tendency.version = 'e'.repeat(64); }, 'cases[0].tendency');
  rejects((report) => { report.cases[0].tendency.source.originalText += ' 修改。'; }, 'cases[0].tendency');
  rejects((report) => { report.cases[0].tendency.rules.splice(1, 1); }, 'cases[0].tendency');
  rejects((report) => { report.cases[0].t2_reference.annotationRef += '-other'; }, 'cases[0].t2_reference');
  rejects((report) => { report.cases[0].t2_reference_check.status = 'unsupported'; }, 'cases[0].t2_reference_check');
  rejects((report) => { report.cases[0].reference_id = 'made-up'; }, 'cases[0].reference_id');
  rejects((report) => { report.cases.push(report.cases[0]); }, 'cases[2].reference_id');
  rejects((report) => { report.outcomes.numeric_candidate_found += 1; }, 'outcomes');
});

test('trial and independent readback reject altered material, constraints, counts or evidence of actual change', () => {
  const readback = (report) => report.cases[0].trial.independent_readback[0];
  rejects((report) => { report.cases[0].material.slice_sha256 = 'e'.repeat(64); }, 'cases[0].material');
  rejects((report) => { report.cases[0].material.pixel_spacing_mm.reverse(); }, 'cases[0].material');
  rejects((report) => { report.cases[0].material.modality = 'MR'; }, 'cases[0].material');
  rejects((report) => { report.cases[0].source_lesion.id = 'lesion-2'; }, 'cases[0].source_lesion');
  rejects((report) => { report.settings.method = 'hybrid'; }, 'cases[0].trial');
  rejects((report) => { report.cases[0].trial.evaluations -= 1; }, 'cases[0].trial.evaluations');
  rejects((report) => { report.cases[0].trial.independent_readback.length = 0; }, 'cases[0].trial');
  rejects((report) => { readback(report).candidate_diameter_mm = 18.1; readback(report).delta_mm = 18.1 - 16.5; },
    'cases[0].trial.independent_readback[0].numeric');
  rejects((report) => { readback(report).candidate_diameter_mm = 17.2; readback(report).delta_mm = 17.2 - 16.5; },
    'cases[0].trial.independent_readback[0].numeric');
  rejects((report) => { readback(report).changed_image_pixels = 0; }, 'cases[0].trial.independent_readback[0]');
  rejects((report) => { readback(report).outside_allowed_image_pixels = 1; }, 'cases[0].trial.independent_readback[0]');
  rejects((report) => { readback(report).candidate_controls_rc[0][0] = 0; }, 'cases[0].trial.independent_readback[0]');
  rejects((report) => { readback(report).unresolved_visual_rule_ids = []; }, 'cases[0].trial.independent_readback[0]');
  rejects((report) => { report.cases[0].independent_finding_review_pending = false; }, 'cases[0].independent_finding_review_pending');
});

test('failed spatial readback, invalid source geometry and no changed candidate can be retained as negative evidence', () => {
  const failed = structuredClone(rows[0]);
  delete failed.independent_finding_review_pending;
  Object.assign(failed, { status: 'unavailable', reasons: ['independent_probe_readback_failed'] });
  Object.assign(failed.trial.independent_readback[0], { outside_allowed_image_pixels: 1, spatial_checks_pass: false });
  const result = validate(reportFor(source, [failed, rows[1]]));
  assert.equal(result.disposition, 'partial');
  assert.deepEqual(result.report.cases[0].reasons, ['independent_probe_readback_failed']);

  const zero = structuredClone(failed);
  Object.assign(zero, { decision_variable: null, reasons: ['invalid_source_geometry'] });
  zero.trial = { run_id: zero.trial.run_id, interval_mm: zero.trial.interval_mm, evaluations: 0, objective: zero.trial.objective,
    candidate_count: 0, changed_candidate_count: 0, diagnostic: 'protected_mask overlaps the target lesion', independent_readback: [] };
  assert.equal(validate(reportFor(source, [zero])).disposition, 'unsupported');

  const exhausted = structuredClone(rows[1]);
  delete exhausted.independent_finding_review_pending;
  Object.assign(exhausted, { status: 'no_feasible_candidate_within_budget', reasons: ['budget_without_changed_candidate'] });
  Object.assign(exhausted.trial, { candidate_count: 0, changed_candidate_count: 0, independent_readback: [] });
  Object.assign(exhausted.trial.proposal_counts, { unchanged_image: 10, engineering_feasible: 0 });
  assert.equal(validate(reportFor(source, [exhausted])).dispatchEligible, false);
  exhausted.status = 'candidate_pending_independent_review';
  exhausted.reasons = [];
  exhausted.independent_finding_review_pending = true;
  assert.throws(() => validate(reportFor(source, [exhausted])), { code: 'invalid_capability_report', details: { field: 'cases[0].status' } });
});

test('explicit engineering material metadata never qualifies a real review for dispatch', () => {
  const report = structuredClone(fullReport);
  report.cases[0].material.provenance = { kind: 'synthetic_fixture' };
  const summary = validate(report);
  assert.equal(summary.disposition, 'partial');
  assert.equal(summary.dispatchEligible, false);
  assert.deepEqual(summary.coverage.missing, [{ tendencyId: firstSource.id, referenceId: 'annotated-a' }]);
});

test('duplicate JSON keys and invalid UTF-8 are rejected before interpreting evidence', () => {
  const duplicate = encode(fullReport).toString().replace('"producer": "T3"', '"producer": "T2", "produ\\u0063er": "T3"');
  for (const reportBytes of [duplicate, Uint8Array.of(0xff), '{"hi":1e400}']) {
    assert.throws(() => validateT3CapabilityReport({ ...source, reportBytes }), { code: 'invalid_capability_report', details: { field: 'report' } });
  }
});

function localizationFor(dataset) {
  const material = preflight.report.cases[0].material;
  const evidence = { material_id: 'raw-ct', source_id: 'colon-test', source_sha256: material.slice_sha256,
    grid_shape_rc: material.shape_rc, spacing_mm: material.pixel_spacing_mm, lesion_labels_sha256: 'b'.repeat(64),
    model: { id: 'localization-test', version: '1', adapter: 'msd_colon_2d_v1', adapter_sha256: 'c'.repeat(64), artifact_sha256: 'd'.repeat(64),
      manifest_sha256: 'e'.repeat(64), scope: { dataset, cancer_type: 'colon', modality: 'CT', scope: 'single_axial_slice' } } };
  const prediction = digest(evidence);
  return { ...evidence, status: 'localized', purpose: 'dispatch', prediction_sha256: prediction,
    image_ref: `t3-ct://slice/${evidence.source_sha256}`, annotation_ref: `t3-automatic://prediction/${prediction}`,
    approval_sha256: 'f'.repeat(64), evaluation_sha256: 'e'.repeat(64), review_record_ref: 'localization-review-test' };
}

test('approved automatic-localization receipts bind source, predicted annotation, independent readback and audit scope', async () => {
  const localization = localizationFor('msd-task10-colon');
  const bound = await realSource({ tendencies: [autoSource], requirements: [numeric('auto-diameter', autoSource.id, 17, 18)],
    references: [reference('raw-ct', autoSource.id, { imageRef: localization.image_ref, annotationRef: localization.annotation_ref,
      lesionRef: 'auto-1', localizationApprovalSha256: localization.approval_sha256 })] });
  const report = reportFor(bound, [trialCase(bound, autoSource.id, 'raw-ct', { localization })]);
  assert.deepEqual(validate(report, bound).coverage.proven[0].localization, {
    approvalSha256: localization.approval_sha256, evaluationSha256: localization.evaluation_sha256,
    predictionSha256: localization.prediction_sha256, reviewRecordRef: localization.review_record_ref,
  });
  const broken = structuredClone(report);
  broken.cases[0].trial.independent_readback[0].automatic_localization.raw_slice.sha256 = 'a'.repeat(64);
  assert.throws(() => validate(broken, bound), { code: 'invalid_capability_report',
    details: { field: 'cases[0].trial.independent_readback.automatic_localization' } });
  report.cases[0].material.automatic_localization.approval_sha256 = 'a'.repeat(64);
  assert.throws(() => validate(report, bound), { code: 'invalid_capability_report', details: { field: 'cases[0].material.automatic_localization' } });
});

test('synthetic automatic-localization study scope is archived without formal coverage', async () => {
  const localization = localizationFor('controlled-axial-colon');
  const bound = await realSource({ tendencies: [autoSource], requirements: [numeric('auto-diameter', autoSource.id, 17, 18)],
    references: [reference('raw-ct', autoSource.id, { imageRef: localization.image_ref, annotationRef: localization.annotation_ref,
      lesionRef: 'auto-1' })] });
  const summary = validate(reportFor(bound, [trialCase(bound, autoSource.id, 'raw-ct', { localization })]), bound);
  assert.equal(summary.report.cases[0].status, 'numeric_candidate_found');
  assert.equal(summary.disposition, 'unsupported');
  assert.equal(summary.dispatchEligible, false);
});
