import { canonicalJson, isObject } from './workbench-config.mjs';
import { hasEngineeringEvidence, isEngineeringSource, readSourceHandoff, serializeHandoff } from './handoff-format.mjs';
import {
  axialSlice, CAPABILITY_OUTCOMES, check, ctModality, exactFields, hasText, isSha256, nonnegativeInteger, pair,
  positiveNumber, readJsonBytes, same, sha256, t3Float,
} from './capability-report-format.mjs';
import { probeRules, verifySettings, verifyTrial } from './capability-trial.mjs';

const REPORT_FIELDS = ['schema_version', 'producer', 'purpose', 'binding', 'engineering_only', 't2_handoff', 'materials', 'settings',
  'dispatch_authorized', 'counts_toward_candidate_limit', 'independent_finding_review_performed', 'outcomes', 'cases'];
const ANNOTATED = 'annotated_axial_ct';
const UNANNOTATED = 'unannotated_axial_ct';
const SYNTHETIC = 'synthetic';
const FIELD_MODEL = 'originalBundle.artifacts.model';
const FIELD_RULES = 'originalBundle.artifacts.rules';

function indexed(items, key, field) {
  check(Array.isArray(items) && items.every((item) => isObject(item) && hasText(item[key])), field);
  const lookup = new Map(items.map((item) => [item[key], item]));
  check(lookup.size === items.length, field);
  return lookup;
}

function sourceView(originalBundle, sourceBytes, sourceDigest) {
  check(isObject(originalBundle) && ['review', 'preflight'].includes(originalBundle.purpose), 'originalBundle');
  let view;
  try {
    view = readSourceHandoff(originalBundle, { consumer: 'T3', purpose: originalBundle.purpose });
  } catch {
    check(false, 'originalBundle');
  }
  if (sourceBytes !== undefined) {
    const { bytes, document } = readJsonBytes(sourceBytes, 'sourceBytes');
    check(same(document, originalBundle), 'sourceBytes');
    const actual = sha256(bytes);
    check(sourceDigest === undefined || sourceDigest === actual, 'sourceDigest');
    return { view, sourceDigest: actual };
  }
  const compactDigest = sha256(serializeHandoff(originalBundle));
  check(sourceDigest === undefined || sourceDigest === compactDigest
    || sourceDigest === sha256(serializeHandoff(originalBundle, true)), 'sourceDigest');
  return { view, sourceDigest: sourceDigest ?? compactDigest };
}

function verifyReportEnvelope(report, view, sourceDigest) {
  check(exactFields(report, REPORT_FIELDS) && report.schema_version === 't3-t2-capability-report-1'
    && report.producer === 'T3' && report.purpose === 't2_capability_probe', 'report');
  check(same(report.binding, view.binding), 'binding');
  check(report.engineering_only === view.engineeringOnly, 'engineering_only');
  for (const field of ['dispatch_authorized', 'counts_toward_candidate_limit', 'independent_finding_review_performed']) {
    check(report[field] === false, field);
  }
  check(typeof view.modelValid === 'boolean' && ['pending', 'unsupported', 'pass'].includes(view.capabilityStatus)
    && same(report.t2_handoff, { purpose: view.purpose, sha256: sourceDigest, model_valid: view.modelValid,
      capability_status: view.capabilityStatus, generation_ready: false, diagnostics: view.diagnostics }), 't2_handoff');
  check(exactFields(report.materials, ['manifest_sha256', 'manifest_and_source_digest'])
    && Object.values(report.materials).every(isSha256), 'materials');
  verifySettings(report.settings);
  check(Array.isArray(report.cases) && report.cases.length > 0, 'cases');
}

function authorities(view) {
  const { model, snapshot, rules } = view;
  const variables = model?.decisionVariables;
  check(model?.schemaVersion === 't2-dynamic-model-1' && model.augmentation?.scope === 'annotated_single_axial_slice'
    && Array.isArray(variables) && variables.length === 1 && variables[0]?.kind === 'T3_local_spatial_deformation', FIELD_MODEL);
  const variable = variables[0];
  const symbols = [variable.symbolId, variable.coordinateCountSymbolId, variable.lowerSymbolId, variable.upperSymbolId];
  check(symbols.every(hasText) && new Set(symbols).size === symbols.length && variable.domain === 'real', FIELD_MODEL);

  const values = snapshot.confirmed_values;
  const references = indexed(values.references, 'id', 'originalBundle.snapshot.confirmed_values.references');
  check(same(snapshot.input_references?.reference_images, values.references)
    && values.references.every((reference) => Array.isArray(reference.applicableTendencyIds)), 'originalBundle.snapshot.input_references');
  const sources = indexed(snapshot.tendencies, 'id', 'originalBundle.snapshot.tendencies');
  const modelTendencies = indexed(model.tendencies, 'tendencyId', FIELD_MODEL);
  const decisions = indexed(values.tendencyDecisions.filter(({ selected }) => selected === true), 'tendencyId', FIELD_MODEL);
  check(sources.size > 0 && sources.size === modelTendencies.size && sources.size === decisions.size, FIELD_MODEL);
  indexed(rules, 'id', FIELD_RULES);
  check(rules.every((rule) => rule.schemaVersion === 't2-verification-rule-1'
    && (rule.tendencyId == null || sources.has(rule.tendencyId))), FIELD_RULES);
  const taskRules = rules.filter(({ tendencyId }) => tendencyId == null);
  const counts = taskRules[0];
  check(taskRules.length === 1 && counts.kind === 'task_counts' && counts.targetCount === values.targetCount && counts.candidateLimit === values.candidateLimit
    && same(counts.unchangedImage, { candidates: 1, newSamples: 0 })
    && counts.candidateCountBasis === 'all_candidates_across_all_rounds_including_unchanged'
    && counts.selectionCountBasis === 'unique_newly_selected_qualified_image_text_pairs_across_rounds', FIELD_RULES);

  const tendencies = new Map();
  const required = [];
  for (const [id, source] of sources) {
    const entry = modelTendencies.get(id);
    const tendencyRules = rules.filter(({ tendencyId }) => tendencyId === id);
    check(isObject(entry) && hasText(entry.tendencyVersion) && hasText(source.originalText) && hasText(entry.adoptedText)
      && Boolean(source.sourceRef) && entry.originalText === source.originalText && entry.adoptedText === decisions.get(id)?.text
      && same(entry.sourceRef, source.sourceRef) && Array.isArray(entry.ruleIds) && entry.ruleIds.length === tendencyRules.length
      && new Set(entry.ruleIds).size === tendencyRules.length && tendencyRules.every(({ id }) => entry.ruleIds.includes(id)), FIELD_MODEL);
    check(tendencyRules.every((rule) => rule.tendencyVersion === entry.tendencyVersion && rule.originalText === source.originalText
      && rule.adoptedText === entry.adoptedText && same(rule.sourceRef, source.sourceRef)
      && Array.isArray(rule.applicability?.referenceIds) && rule.applicability.referenceIds.every((refId) => references.has(refId))), FIELD_RULES);
    const referenceChecks = indexed(entry.referenceChecks ?? [], 'id', FIELD_MODEL);
    const semantics = probeRules(tendencyRules);
    const review = new Set([...semantics.visualIds, ...semantics.batchIds]);
    const expected = {
      id, version: entry.tendencyVersion, source, original_text: source.originalText, adopted_text: entry.adoptedText,
      rules: tendencyRules, t4_review_rule_ids: tendencyRules.filter(({ id }) => review.has(id)).map(({ id }) => id),
    };
    const configured = values.references.filter((reference) => reference.applicableTendencyIds.includes(id)).map(({ id }) => id);
    const applicable = configured.filter((refId) => referenceChecks.has(refId) && referenceChecks.get(refId).status !== 'unsupported'
      && tendencyRules.every((rule) => rule.kind === 'batch_share' || rule.applicability.referenceIds.includes(refId)));
    const requiredIds = applicable.length ? applicable : configured.length ? configured : [null];
    required.push(...requiredIds.map((referenceId) => ({ tendencyId: id, referenceId })));
    tendencies.set(id, { expected, configured, applicable, referenceChecks, semantics, status: entry.status });
  }
  return { references, required, tendencies, variable };
}

function isFixtureMaterial(material) {
  const origins = ['fixture', 'synthetic', 'synthetic_fixture', 'controlled_fixture', 'engineering_example'];
  const provenance = material.provenance;
  const model = material.automatic_localization?.model;
  return material.kind === SYNTHETIC || isEngineeringSource(material) || origins.includes(provenance?.kind)
    || origins.includes(provenance?.cohort_kind) || (typeof provenance === 'string' && /^(?:fixture|synthetic|example|controlled):\/\//iu.test(provenance))
    || model?.scope?.dataset === 'controlled-axial-colon' || model?.id === 'controlled-image-signal';
}

function verifyLocalizedMaterial(row, reference, field) {
  const { material, source_lesion: lesion } = row;
  const localization = material.automatic_localization;
  const model = localization?.model;
  const scope = model?.scope;
  const digestFields = ['source_sha256', 'lesion_labels_sha256', 'prediction_sha256', 'approval_sha256', 'evaluation_sha256'];
  const modelDigests = ['adapter_sha256', 'artifact_sha256', 'manifest_sha256'];
  check(isObject(localization) && localization.status === 'localized' && localization.purpose === 'dispatch'
    && localization.material_id === reference.id && hasText(localization.source_id) && localization.source_sha256 === material.slice_sha256
    && digestFields.every((key) => isSha256(localization[key])) && hasText(localization.review_record_ref)
    && modelDigests.every((key) => isSha256(model?.[key])) && ['id', 'version', 'adapter'].every((key) => hasText(model?.[key]))
    && hasText(scope?.dataset) && scope.cancer_type === reference.cancerType && scope.modality === 'CT' && scope.scope === 'single_axial_slice'
    && same(localization.grid_shape_rc, material.shape_rc) && same(localization.spacing_mm, material.pixel_spacing_mm)
    && localization.image_ref === `t3-ct://slice/${localization.source_sha256}`
    && localization.annotation_ref === `t3-automatic://prediction/${localization.prediction_sha256}`
    && reference.annotationRef === localization.annotation_ref
    && (reference.imageRef === localization.image_ref || reference.npzSha256 === localization.source_sha256)
    && lesion.id === `auto-${lesion.label}` && same(lesion.observation, { status: 'model_localized', basis: localization.annotation_ref,
      evidence_kind: 'automatic_localization' }), field);
  const prediction = Object.fromEntries(['material_id', 'source_id', 'source_sha256', 'grid_shape_rc', 'spacing_mm', 'lesion_labels_sha256', 'model']
    .map((key) => [key, localization[key]]));
  const spacing = localization.spacing_mm.map(t3Float).join(',');
  const predictionBytes = canonicalJson({ ...prediction, spacing_mm: null }).replace('"spacing_mm":null', `"spacing_mm":[${spacing}]`);
  check(sha256(predictionBytes) === localization.prediction_sha256, field);
  for (const [pin, source] of Object.entries({ localizationApprovalSha256: 'approval_sha256', localizationEvaluationSha256: 'evaluation_sha256',
    localizationPredictionSha256: 'prediction_sha256', localizationReviewRecordRef: 'review_record_ref' })) {
    check(reference[pin] === undefined || reference[pin] === localization[source], field);
  }
  return localization;
}

function verifyMaterial(row, reference, rules, engineeringOnly, field) {
  const { material, source_lesion: lesion } = row;
  const identity = material?.t2_reference;
  check(isObject(material) && [ANNOTATED, UNANNOTATED, SYNTHETIC].includes(material.kind) && isSha256(material.slice_sha256)
    && axialSlice(material.scope) && axialSlice(reference.scope) && ctModality(material.modality) && ctModality(reference.modality)
    && pair(material.shape_rc, (value) => nonnegativeInteger(value) && value >= 3)
    && Number.isSafeInteger(material.shape_rc[0] * material.shape_rc[1])
    && (material.pixel_spacing_mm === null || pair(material.pixel_spacing_mm, positiveNumber))
    && (reference.pixelSpacingMm == null || same(material.pixel_spacing_mm, reference.pixelSpacingMm))
    && (!rules.numeric || pair(reference.pixelSpacingMm, positiveNumber) && same(material.pixel_spacing_mm, reference.pixelSpacingMm))
    && (reference.npzSha256 == null || reference.npzSha256 === material.slice_sha256)
    && isObject(identity) && hasText(reference.imageRef) && hasText(reference.annotationRef) && hasText(reference.cancerType)
    && identity.image_ref === reference.imageRef && identity.annotation_ref === reference.annotationRef && identity.cancer_type === reference.cancerType,
  `${field}.material`);
  check(isObject(lesion) && hasText(reference.lesionRef) && lesion.id === reference.lesionRef && nonnegativeInteger(lesion.label)
    && lesion.label > 0 && isObject(lesion.observation) && hasText(lesion.observation.basis), `${field}.source_lesion`);
  if (material.kind === UNANNOTATED) {
    check(!engineeringOnly && rules.ranges.length > 0 && rules.visualIds.length === 0 && material.annotation_source === null,
      `${field}.material.automatic_localization`);
    return verifyLocalizedMaterial(row, reference, `${field}.material.automatic_localization`);
  }
  check(material.kind === (engineeringOnly ? SYNTHETIC : ANNOTATED) && lesion.observation.status === 'present'
    && !Object.hasOwn(material, 'automatic_localization'), `${field}.material`);
  return null;
}

function verifyCase(row, authority, reference, report, view, variable, field) {
  const { status, reference_id: referenceId } = row;
  const referenceCheck = authority.referenceChecks.get(referenceId) ?? null;
  check(same(row.tendency, authority.expected), `${field}.tendency`);
  check(same(row.t2_reference, reference), `${field}.t2_reference`);
  check(same(row.t2_reference_check, referenceCheck), `${field}.t2_reference_check`);
  check(CAPABILITY_OUTCOMES.includes(status) && Array.isArray(row.reasons) && row.reasons.every(hasText)
    && (CAPABILITY_OUTCOMES.indexOf(status) < 2 ? row.reasons.length === 0 : row.reasons.length > 0), `${field}.status`);
  check(row.material === null || isObject(row.material) && isSha256(row.material.slice_sha256)
    && [ANNOTATED, UNANNOTATED, SYNTHETIC].includes(row.material.kind), `${field}.material`);
  if (row.trial === null) {
    check(status === 'unavailable' && row.source_lesion === null && row.decision_variable === null
      && !Object.hasOwn(row, 'independent_finding_review_pending'), `${field}.trial`);
    return null;
  }

  const rules = authority.semantics;
  check(reference !== null && view.modelValid === true && authority.status === 'rules_available' && rules.supported
    && referenceCheck?.status === 'unverified' && authority.applicable.includes(referenceId), `${field}.trial`);
  const localization = verifyMaterial(row, reference, rules, view.engineeringOnly, field);
  const localizationCheck = (candidate) => {
    const expected = candidate.automatic_localization;
    const readbackField = `${field}.trial.independent_readback.automatic_localization`;
    if (!localization) {
      check(expected === undefined, readbackField);
      return;
    }
    check(isObject(expected), readbackField);
    const { raw_slice: raw, label_artifact: labels, ...evidence } = expected;
    check(same(evidence, localization) && exactFields(raw, ['sha256']) && raw.sha256 === localization.source_sha256
      && exactFields(labels, ['sha256']) && isSha256(labels.sha256), readbackField);
  };
  const proof = verifyTrial(row, { binding: view.binding, rules, settings: report.settings, variable, localization, localizationCheck }, field);
  if (!proof) {
    check(!Object.hasOwn(row, 'independent_finding_review_pending'), `${field}.independent_finding_review_pending`);
    return null;
  }
  if (!view.engineeringOnly && isFixtureMaterial(row.material)) return null;
  return {
    tendencyId: authority.expected.id, referenceId, lesionId: row.source_lesion.id, lesionLabel: row.source_lesion.label,
    sliceSha256: row.material.slice_sha256,
    status, candidateId: proof.candidate_id, independentFindingReviewPending: row.independent_finding_review_pending,
    batchRuleIdsForT4: rules.batchIds,
    ...(localization && { localization: { approvalSha256: localization.approval_sha256, evaluationSha256: localization.evaluation_sha256,
      predictionSha256: localization.prediction_sha256, reviewRecordRef: localization.review_record_ref } }),
  };
}

const coverageKey = (tendencyId, referenceId) => JSON.stringify([tendencyId, referenceId]);

export function validateT3CapabilityReport({ originalBundle, reportBytes, sourceBytes, sourceDigest } = {}) {
  const { bytes, document: report } = readJsonBytes(reportBytes, 'report');
  const source = sourceView(originalBundle, sourceBytes, sourceDigest);
  const { view } = source;
  verifyReportEnvelope(report, view, source.sourceDigest);
  const { tendencies, required, references, variable } = authorities(view);
  const observed = new Set();
  const verified = new Map();
  const materialById = new Map();
  const outcomes = {};
  for (const [index, row] of report.cases.entries()) {
    const field = `cases[${index}]`;
    check(isObject(row) && tendencies.has(row.tendency?.id), `${field}.tendency`);
    const authority = tendencies.get(row.tendency.id);
    const referenceId = row.reference_id;
    check(referenceId === null ? authority.configured.length === 0 : references.has(referenceId), `${field}.reference_id`);
    const key = coverageKey(row.tendency.id, referenceId);
    check(!observed.has(key), `${field}.reference_id`);
    observed.add(key);
    const reference = references.get(referenceId) ?? null;
    const proof = verifyCase(row, authority, reference, report, view, variable, field);
    if (proof) verified.set(key, proof);
    if (materialById.has(referenceId)) check(same(materialById.get(referenceId), row.material), `${field}.material`);
    materialById.set(referenceId, row.material);
    outcomes[row.status] = (outcomes[row.status] ?? 0) + 1;
  }
  check(same(report.outcomes, outcomes), 'outcomes');
  const proven = [];
  const missing = [];
  for (const item of required) {
    const proof = verified.get(coverageKey(item.tendencyId, item.referenceId));
    if (proof) proven.push(proof);
    else missing.push(item);
  }
  const engineering = view.engineeringOnly || hasEngineeringEvidence(view.snapshot) || isEngineeringSource(originalBundle.artifacts);
  const dispatchEligible = !engineering && view.purpose === 'review' && originalBundle.run.purpose === 'modeling'
    && view.modelValid && ['pending', 'pass'].includes(view.capabilityStatus) && proven.length > 0 && missing.length === 0;
  const disposition = engineering ? 'engineering_only' : dispatchEligible ? 'pass' : proven.length ? 'partial' : 'unsupported';
  return { report, reportDigest: sha256(bytes), sourceDigest: source.sourceDigest, disposition,
    coverage: { required, proven, missing }, dispatchEligible };
}
