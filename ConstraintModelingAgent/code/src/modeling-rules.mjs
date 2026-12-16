import { hasEngineeringEvidence, matchingConfirmation, snapshotDigest, SNAPSHOT_SCHEMA } from './handoff.mjs';
import { canonicalJson, configurationIssues, digest, isObject } from './workbench-config.mjs';
import { suggestLocation } from './evidence-tendency.mjs';
import {
  analyzeRequest, diagnostic, diameterMetric, DIAMETER_METRIC, findingReview, hasText, millimetre, shareComparator,
} from './modeling-request.mjs';

const RULE_VERSION = 't2-verification-rule-1';
const integer = (value) => Number.isSafeInteger(value) && value >= 0;
const fraction = (value) => Number.isFinite(value) && value >= 0 && value <= 1;
const same = (left, right) => canonicalJson(left) === canonicalJson(right);

export function verifiedSnapshot(input, { confirmationEvent, mode, purpose } = {}) {
  const invalid = (code, message) => ({ snapshot: null, diagnostics: [diagnostic(code, message)] });
  if (!isObject(input)) return invalid('confirmed_snapshot_required', '需提供已确认的配置快照。');
  const { revision, digest: aliasDigest, confirmedValues, ...snapshot } = structuredClone(input);
  snapshot.config_revision ??= revision;
  snapshot.config_digest ??= aliasDigest;
  snapshot.confirmed_values ??= confirmedValues;
  const { task_id, task_type, config_id, config_revision, config_digest, confirmed_values } = snapshot;
  if (![task_id, task_type, config_id].every(hasText) || !integer(config_revision) || config_revision < 1
    || !isObject(confirmed_values) || !isObject(snapshot.input_references)
    || ((snapshot.mode === 'real' || snapshot.schema_version !== undefined) && snapshot.schema_version !== SNAPSHOT_SCHEMA)
    || !Array.isArray(snapshot.confirmation_event_refs) || snapshot.confirmation_event_refs.length !== 1
    || !hasText(snapshot.confirmation_event_refs[0])) {
    return invalid('confirmed_snapshot_required', '任务、配置修订、确认事件或输入引用未完整绑定。');
  }
  if ((revision !== undefined && revision !== config_revision) || (aliasDigest !== undefined && aliasDigest !== config_digest)
    || (confirmedValues !== undefined && !same(confirmedValues, confirmed_values)) || config_digest !== snapshotDigest(snapshot)) {
    return invalid('config_digest_mismatch', '已确认值、配置修订与摘要不一致。');
  }
  if (!['real', 'fixture'].includes(snapshot.mode) || (mode && snapshot.mode !== mode)
    || (purpose && purpose !== (snapshot.mode === 'fixture' ? 'preflight' : 'modeling'))) {
    return invalid('modeling_mode_mismatch', '已确认任务与本次建模用途不一致。');
  }
  if (snapshot.mode === 'real' && !confirmationEvent) {
    return invalid('confirmation_event_required', '正式建模需由后端提供与配置对应的实际确认事件。');
  }
  if (confirmationEvent && (!matchingConfirmation(snapshot, confirmationEvent) || !hasText(confirmationEvent.actor)
    || !hasText(confirmationEvent.confirmed_at) || !Number.isFinite(Date.parse(confirmationEvent.confirmed_at)))) {
    return invalid('confirmation_event_mismatch', '实际确认事件与任务、配置修订和摘要不一致。');
  }
  for (const [owner, fields] of [
    [snapshot, ['tendencies', 'background', 'imports']],
    [confirmed_values, ['defaults', 'tendencyDecisions', 'references', 'requirements']],
  ]) {
    if (fields.some((key) => !Array.isArray(owner[key]) || owner[key].some((entry) => !isObject(entry)))) {
      return invalid('invalid_snapshot_fields', '快照中的来源、指标、参考影像或默认项结构不完整。');
    }
  }
  if ((snapshot.unselected_tendencies !== undefined && (!Array.isArray(snapshot.unselected_tendencies)
      || snapshot.unselected_tendencies.some((entry) => !isObject(entry))))
    || snapshot.imports.some(({ documents }) => documents !== undefined && !Array.isArray(documents))) {
    return invalid('invalid_snapshot_fields', '快照的未选来源或导入记录结构无效。');
  }
  const engineeringReference = confirmed_values.references.some((ref) => ref.fixture === true || ref.engineeringOnly === true
    || [ref.imageRef, ref.annotationRef].some((value) => hasText(value) && /^(?:fixture|example|synthetic|controlled):\/\//iu.test(value)));
  if (snapshot.mode === 'real' && (hasEngineeringEvidence(snapshot) || engineeringReference)) {
    return invalid('engineering_source', '工程来源只能用于工程预检。');
  }
  const references = snapshot.input_references;
  if (Object.hasOwn(references, 'reference_images') && !same(references.reference_images, confirmed_values.references)
    || Object.hasOwn(references, 'reading_input') && references.reading_input !== confirmed_values.readingInput
    || Object.hasOwn(references, 'reading_output') && references.reading_output !== confirmed_values.readingOutput) {
    return invalid('input_reference_mismatch', '输入引用与已确认的影像或读片输入、输出不一致。');
  }
  let issues;
  try {
    issues = configurationIssues(confirmed_values);
  } catch {
    return invalid('invalid_config_defaults', '已确认的默认项缺少适用字段或有效的取值。');
  }
  return { snapshot, diagnostics: issues.map(({ code, message, ...details }) => diagnostic(code, message, details)) };
}

function sourceBound(source) {
  if (!hasText(source?.id) || !['literature', 'doctor', 'user'].includes(source?.sourceType) || !hasText(source?.originalText)) return false;
  const ref = source.sourceRef;
  return hasText(ref) || isObject(ref) && Object.values(ref).some(hasText);
}

function adoptedTendencies(snapshot, diagnostics) {
  const decisions = snapshot.confirmed_values.tendencyDecisions;
  const selected = new Map(decisions.filter(({ selected }) => selected === true).map((choice) => [choice.tendencyId, choice]));
  const byId = new Map();
  if (decisions.length !== new Set(decisions.map(({ tendencyId }) => tendencyId)).size) {
    diagnostics.push(diagnostic('duplicate_tendency_decision', '已确认的倾向决定存在重复编号。'));
  }
  for (const source of snapshot.tendencies) {
    const choice = selected.get(source.id);
    if (!sourceBound(source) || !choice || byId.has(source.id)) {
      diagnostics.push(diagnostic('invalid_tendency_source', '采用的倾向缺少明确出处、完整原句或有效的确认选择。', { tendencyId: source.id }));
      continue;
    }
    const rewrite = source.locationSuggestion;
    const verified = choice.applyRewrite === true && suggestLocation(source.originalText, {
      ...source.context, fragments: Array.isArray(source.context?.fragments) ? source.context.fragments : [],
    });
    const rewriteValid = rewrite?.status === 'proposed' && verified?.status === 'proposed' && rewrite.suggestedText === verified.suggestedText
      && (!rewrite.originalText || rewrite.originalText === source.originalText);
    const adoptedText = choice.applyRewrite === true && rewriteValid ? rewrite.suggestedText : source.originalText;
    if (choice.text !== adoptedText || choice.applyRewrite === true && !rewriteValid) {
      diagnostics.push(diagnostic('tendency_rewrite_mismatch', '采用的表述需与原句或本次明确选用的病例位置建议一致。', { tendencyId: source.id }));
    }
    byId.set(source.id, {
      source, adoptedText, rewriteApplied: choice.applyRewrite === true && rewriteValid,
      tendencyVersion: digest({ source, adoptedText, rewriteApplied: choice.applyRewrite === true && rewriteValid }),
    });
    selected.delete(source.id);
  }
  for (const tendencyId of selected.keys()) {
    diagnostics.push(diagnostic('missing_tendency_source', '已确认的倾向找不到绑定的完整原句及出处。', { tendencyId }));
  }
  return byId;
}

function requirementRows(values, diagnostics) {
  const requirements = values.requirements.slice();
  const distribution = values.distribution;
  if (distribution != null) {
    if (!isObject(distribution)) {
      diagnostics.push(diagnostic('unresolved_distribution', '待确认整批占比的倾向、比例及比较方式。'));
    } else {
      const identical = requirements.some((row) => row.kind === 'batch_share' && row.tendencyId === distribution.tendencyId
        && row.targetShare === distribution.targetShare && (row.tolerance ?? 0) === (distribution.tolerance ?? 0)
        && shareComparator(row.comparator) === shareComparator(distribution.comparator));
      if (!identical) requirements.push({ ...distribution, kind: 'batch_share', id: 'task-distribution', label: '已确认整批分布' });
    }
  }
  const ids = new Set();
  return requirements.filter((row) => {
    if (!hasText(row.id) || ids.has(row.id)) {
      diagnostics.push(diagnostic('invalid_requirement_id', '指标须有唯一的编号。', { requirementId: row.id }));
      return false;
    }
    ids.add(row.id);
    return true;
  });
}

function requestCoverage(values, byId, requirements, diagnostics) {
  if (!hasText(values.requestText)) return;
  const tendencies = [...byId.values()].map(({ source }) => source);
  const { clauses, parsed } = analyzeRequest(values.requestText, tendencies, values);
  const counts = new Map();
  const expressed = new Map();
  for (const clause of clauses) {
    const interpretation = parsed.get(clause.id);
    const authored = requirements.some((row) => row.kind !== 'clarify' && row.requestQuote === clause.text && byId.has(row.tendencyId));
    if (interpretation.blocked || !interpretation.covered && !authored) {
      diagnostics.push(diagnostic('unresolved_request_clause', '这段任务文字仍需对应已确认的指标或输入字段。', { requestQuote: clause.text }));
    }
    for (const proposal of interpretation.requirements) {
      const constraints = expressed.get(proposal.id) ?? [];
      constraints.push(proposal);
      expressed.set(proposal.id, constraints);
      if (proposal.kind !== 'preserve_finding' && !requirements.some((row) => row.kind === proposal.kind && row.tendencyId === proposal.tendencyId)) {
        diagnostics.push(diagnostic('missing_requested_requirement', '任务明示的要求还没有对应的已确认指标。', {
          requestQuote: clause.text, tendencyId: proposal.tendencyId, kind: proposal.kind,
        }));
      }
    }
    for (const [field, value] of Object.entries(interpretation.patch)) {
      const seen = counts.get(field) ?? new Set();
      seen.add(value);
      counts.set(field, seen);
    }
  }
  for (const [field, seen] of counts) {
    if (seen.size > 1) diagnostics.push(diagnostic('conflicting_request_field', '任务文字中同一数量字段存在多个提议值，待澄清。', { field }));
    else if ([...seen][0] !== values[field]) diagnostics.push(diagnostic('confirmed_value_supersedes_request',
      '任务文字中的数值与已确认配置不同，本次采用已确认值。', { field }, 'warning'));
  }
  for (const constraints of expressed.values()) {
    const [first, ...others] = constraints;
    if (others.some((item) => ['lower', 'upper', 'targetShare', 'comparator', 'tolerance']
      .some((field) => (item[field] ?? null) !== (first[field] ?? null)))) {
      diagnostics.push(diagnostic('conflicting_request_values', '任务文字中同一倾向的同类指标给出了多个取值，待明确各自适用范围。', {
        tendencyId: first.tendencyId, requestQuotes: constraints.map(({ requestQuote }) => requestQuote),
      }));
    }
  }
}

function countRule(values, diagnostics) {
  const { targetCount, candidateLimit } = values;
  if (!integer(targetCount) || !integer(candidateLimit)) {
    diagnostics.push(diagnostic('invalid_count_limits', '目标交付数与累计候选上限须分别确认为非负安全整数。'));
    return null;
  }
  if (targetCount > candidateLimit) diagnostics.push(diagnostic('minimum_unavoidable_shortfall',
    '候选上限低于目标交付数，按当前取值至少存在相应的交付缺口。', { minimumShortfall: targetCount - candidateLimit }, 'warning'));
  return {
    id: 'task-counts', schemaVersion: RULE_VERSION, kind: 'task_counts', tendencyId: null,
    targetCount, candidateLimit, candidateCountBasis: 'all_candidates_across_all_rounds_including_unchanged',
    selectionCountBasis: 'unique_newly_selected_qualified_image_text_pairs_across_rounds',
    counterDomain: 'nonnegative_safe_integer',
    unchangedImage: { candidates: 1, newSamples: 0 },
    stop: ['target_reached', 'candidate_limit_reached', 'material_unavailable'],
    reportOnShortfall: ['selectedCount', 'generatedCandidateCount', 'missingCount', 'reason'],
  };
}

const axialSlice = /^(?:single[-_ ]axial[-_ ]slice|axial[-_ ]slice|(?:单张|单幅|单个|单)?轴位(?:\s*(?:CT|MR|MRI)\s*)?(?:切片|图像|层面)|轴位单(?:切片|层面))$/iu;
const norm = (text) => text.normalize('NFKC').toLowerCase().replace(/\s+/gu, '');
const observed = (value) => typeof value === 'string' ? value : value?.value;

function modalityId(value) {
  const text = norm(value);
  if (/^(?:ct|computedtomography(?:\(ct\))?|计算机断层(?:扫描|成像)?)$/u.test(text)) return 'ct';
  if (/^(?:mr|mri|magneticresonanceimaging(?:\(mri\))?|磁共振(?:成像)?)$/u.test(text)) return 'mr';
  return text;
}

function assessReferences(values, entry, hasDiameter, diagnostics) {
  const { source } = entry;
  const scopedReferences = values.references.filter((ref) => Array.isArray(ref.applicableTendencyIds) && ref.applicableTendencyIds.includes(source.id));
  const candidates = scopedReferences.map((ref) => {
    const pending = [];
    const unsupported = [];
    for (const key of ['id', 'imageRef', 'annotationRef', 'lesionRef', 'modality', 'cancerType', 'scope']) {
      if (!hasText(ref[key])) pending.push(key);
    }
    if (hasText(ref.scope) && !axialSlice.test(ref.scope.trim())) unsupported.push('unsupported_reference_scope');
    const modality = observed(source.context?.modality);
    const disease = observed(source.context?.diseaseOrLesion ?? source.context?.cancerType);
    if (hasText(modality) && hasText(ref.modality) && modalityId(modality) !== modalityId(ref.modality)) unsupported.push('reference_modality_mismatch');
    if (hasText(disease) && hasText(ref.cancerType) && !norm(disease).includes(norm(ref.cancerType)) && !norm(ref.cancerType).includes(norm(disease))) {
      unsupported.push('reference_disease_or_lesion_mismatch');
    }
    const spacing = ref.pixelSpacingMm;
    if (hasDiameter && spacing == null) pending.push('pixelSpacingMm');
    if (spacing != null && (!Array.isArray(spacing) || spacing.length !== 2 || spacing.some((value) => !Number.isFinite(value) || value <= 0))) {
      diagnostics.push(diagnostic('invalid_physical_spacing', '物理像素间距须以毫米给出两个有限正值。', { tendencyId: source.id, referenceId: ref.id }));
    }
    if (pending.length) diagnostics.push(diagnostic('incomplete_reference', '参考影像尚缺完成同病灶复测所需的输入。', {
      tendencyId: source.id, referenceId: ref.id, missingFields: pending,
    }, 'warning'));
    if (unsupported.length) diagnostics.push(diagnostic('inapplicable_reference', '参考影像超出当前的轴位切片范围，或与来源指明的模态、癌种或病灶不符。', {
      tendencyId: source.id, referenceId: ref.id, reasons: unsupported,
    }, 'warning'));
    return { id: ref.id ?? null, status: unsupported.length ? 'unsupported' : pending.length ? 'pending' : 'unverified', pending, unsupported };
  });
  if (!candidates.length) diagnostics.push(diagnostic('applicable_reference_pending', '该倾向待绑定一张带可定位病灶标注的适用参考切片。', { tendencyId: source.id }, 'warning'));
  const status = candidates.length && candidates.every((entry) => entry.status === 'unsupported') ? 'unsupported' : 'pending';
  const materialStatus = candidates.some((entry) => entry.status === 'unverified') ? 'awaiting_T3_check'
    : status === 'unsupported' ? 'out_of_scope' : 'missing_reference_inputs';
  return { status, materialStatus, candidates };
}

function ruleIdentifier(tendencyId, kind, requirementId = '') {
  return `${kind}-${digest([tendencyId, requirementId]).slice(0, 20)}`;
}

function ruleBase(entry, kind, requirement) {
  const { source, adoptedText, tendencyVersion, rewriteApplied } = entry;
  return {
    id: ruleIdentifier(source.id, kind, requirement?.id), schemaVersion: RULE_VERSION, kind,
    tendencyId: source.id, tendencyVersion, ...(requirement && { requirementId: requirement.id, confirmedRequirement: requirement }),
    sourceType: source.sourceType, sourceRef: source.sourceRef, originalText: source.originalText, adoptedText,
    valueAuthority: requirement ? 'confirmed_requirement' : 'confirmed_tendency',
    tags: source.tags ?? [], sourceContext: source.context ?? null, sourceApproval: source.approval ?? null, rewriteApplied,
    originalAssertion: source.context?.assertion ?? null,
    applicability: {
      sameLesion: true, sourceModality: observed(source.context?.modality) ?? null,
      sourceDiseaseOrLesion: observed(source.context?.diseaseOrLesion) ?? null,
      sourceSequenceOrPhase: observed(source.context?.sequenceOrPhase) ?? null,
      sourceConditions: source.context?.applicability ?? null, referenceIds: [],
    },
    outcomes: ['pass', 'fail', 'needs_review'],
  };
}

function measurementRule(entry, row, diagnostics) {
  const { lower, upper, unit } = row;
  const details = { tendencyId: entry.source.id, requirementId: row.id };
  if (!diameterMetric(row.metric)) {
    diagnostics.push(diagnostic('unsupported_measurement_metric', '当前可核验的定量指标为候选同病灶的最大轴位长径。', details));
    return null;
  }
  if (!millimetre(unit) || [row.lowerUnit, row.upperUnit].some((value) => value != null && !millimetre(value))) {
    diagnostics.push(diagnostic('incompatible_measurement_unit', '长径的两个端点和实测值均须使用兼容的毫米单位。', details));
    return null;
  }
  if (!Number.isFinite(lower) || !Number.isFinite(upper) || lower < 0 || upper < 0) {
    diagnostics.push(diagnostic('invalid_measurement_interval', '待确认最大轴位长径的两个有限非负端点。', details));
    return null;
  }
  if (lower > upper) {
    diagnostics.push(diagnostic('inverted_measurement_interval', '最大轴位长径区间的下界大于上界。', details));
    return null;
  }
  return {
    ...ruleBase(entry, 'measurement_range', row), metric: DIAMETER_METRIC, interval: { lower, upper, unit: 'mm', closed: true },
    observation: {
      type: 'external_candidate_measurement', scope: 'single_axial_slice', unit: 'mm',
      method: '以候选侧同一病灶更新后的标注外轮廓为准，按候选切片二维物理像素间距转换轮廓点坐标，实测两点间最大欧氏距离。',
      requiredInputs: ['sourceLesionAnnotation', 'candidateLesionAnnotation', 'lesionCorrespondence', 'candidateAxialSlice', 'candidatePixelSpacingMm'],
      sourceImageUse: 'verify_source_lesion_and_augmentation_eligibility', sourceMustMeetTargetRange: false,
      missingObservationOutcome: 'needs_review',
    },
  };
}

export function shareBounds(rule) {
  const lower = rule.comparator === 'le' ? 0 : Math.max(0, rule.targetShare - rule.tolerance);
  const upper = rule.comparator === 'ge' ? 1 : Math.min(1, rule.targetShare + rule.tolerance);
  return { lower, upper };
}

function distributionRule(entry, row, diagnostics) {
  const { targetShare, tolerance = 0 } = row;
  const comparator = shareComparator(row.comparator);
  const effectiveTolerance = tolerance ?? 0;
  if (!fraction(targetShare) || !fraction(effectiveTolerance) || !comparator || row.unit != null && row.unit !== 'fraction') {
    diagnostics.push(diagnostic('invalid_batch_share', '待确认占比、比较方式和可选容差。比例和容差均使用 0 至 1。', {
      tendencyId: entry.source.id, requirementId: row.id,
    }));
    return null;
  }
  return {
    ...ruleBase(entry, 'batch_share', row), targetShare, comparator, tolerance: effectiveTolerance, unit: 'fraction',
    numerator: 'unique_selected_pairs_verified_to_match_this_complete_tendency', denominator: 'all_unique_selected_pairs',
    emptySet: 'undefined', unresolvedMembership: 'needs_review', aggregateAcrossRounds: true,
  };
}

function findingRule(entry, row, hasDiameter, diagnostics) {
  const { source, adoptedText } = entry;
  const kind = row?.kind ?? 'preserve_finding';
  const userCriterion = row?.criterion;
  const applied = findingReview(adoptedText, { editedCriterion: userCriterion, measurement: hasDiameter });
  const sourceLanguage = findingReview(source.originalText, { measurement: hasDiameter }).sourceLanguage;
  const details = { tendencyId: source.id, ...(row && { requirementId: row.id }) };
  const problems = [];
  if (applied.unsupportedBiology) problems.push(['finding_not_observable', '该生物学描述待补充直接可核验的影像表现及出处。']);
  if (source.context?.status === 'needs_context') problems.push(['source_context_pending', '原文语境仍待补充，需先澄清适用条件。']);
  if (source.locationSuggestion?.status === 'clarification_required' && !hasText(userCriterion)) {
    problems.push(['case_location_pending', '病例位置可能涉及征象关系或适用条件，需提供保留这些信息的明确判据。']);
  }
  if (applied.needsCriterion || kind === 'strengthen_finding' && !hasText(userCriterion)) {
    problems.push(['imaging_criterion_required', kind === 'strengthen_finding'
      ? '强化需要已确认的影像判据，说明对同一病灶如何比较原图、候选图及核实强化方向。'
      : '待提交能覆盖整条描述、条件及同病灶关系的可核验影像判据。']);
  }
  for (const [code, message] of problems) diagnostics.push(diagnostic(code, message, details));
  return {
    ...ruleBase(entry, kind, row), status: problems.length ? 'needs_clarification' : 'ready_for_independent_review',
    baseline: kind === 'strengthen_finding' ? 'compare_source_and_candidate_under_same_review_conditions' : 'recognizable_variant_of_source_finding',
    review: {
      method: 'compare_annotated_same_lesion_on_source_and_candidate_under_matched_conditions',
      criterion: hasText(userCriterion) ? userCriterion : null,
      criterionBasis: hasText(userCriterion) ? 'confirmed_criterion' : 'deterministic_observable_finding_subset',
      observableChecks: applied.findings, originalAssertion: source.context?.assertion ?? null, sourceLanguage,
      wholeStatement: true, preserveConjunctionAndAlternatives: true, preserveNegationAndUncertainty: true, useOriginalApplicability: true,
      qualification: '在同一候选的同一病灶一次核对完整原句及确认表述；按原文核对并列、选择、否定、可能性和适用条件。联合表达全部满足才通过，明确不符排除，无法判读待复核。',
      requiredInputs: ['sourceSlice', 'sourceLesionAnnotation', 'candidateSlice', 'candidateLesionAnnotation', 'lesionCorrespondence'],
    },
    diagnostics: problems.map(([code]) => code),
  };
}

function checkOverlap(rules, diagnostics) {
  const grouped = new Map();
  for (const rule of rules) {
    if (!['measurement_range', 'batch_share'].includes(rule.kind)) continue;
    const key = `${rule.kind}:${rule.tendencyId}`;
    const bounds = rule.kind === 'batch_share' ? shareBounds(rule) : rule.interval;
    const previous = grouped.get(key) ?? { lower: -Infinity, upper: Infinity };
    const intersection = { lower: Math.max(previous.lower, bounds.lower), upper: Math.min(previous.upper, bounds.upper) };
    const epsilon = rule.kind === 'batch_share' ? Number.EPSILON : 0;
    if (intersection.lower - intersection.upper > epsilon) diagnostics.push(diagnostic('incompatible_requirements',
      '同一倾向的同类已确认约束没有共同取值。', { tendencyId: rule.tendencyId, requirementId: rule.requirementId }));
    grouped.set(key, intersection);
  }
}

export function buildRules(snapshot, diagnostics) {
  const values = snapshot.confirmed_values;
  for (const key of ['readingInput', 'readingOutput', 'trainingModel']) {
    if (!hasText(values[key])) diagnostics.push(diagnostic('missing_task_field', '待填写本次读片任务的输入、输出与训练模型架构。', { field: key }));
  }
  const entries = adoptedTendencies(snapshot, diagnostics);
  const rows = requirementRows(values, diagnostics);
  const rules = [];
  const count = countRule(values, diagnostics);
  if (count) rules.push(count);
  requestCoverage(values, entries, rows, diagnostics);
  const rowsBySource = new Map([...entries.keys()].map((id) => [id, []]));
  for (const row of rows) {
    if (row.kind === 'clarify') {
      diagnostics.push(diagnostic('unconfirmed_requirement', '仍有待澄清的已保存任务要求。', {
        requirementId: row.id, tendencyId: row.tendencyId, requestQuote: row.requestQuote, reason: row.criterion ?? row.label,
      }));
    } else if (!rowsBySource.has(row.tendencyId)) {
      diagnostics.push(diagnostic('unbound_requirement', '指标必须绑定本次采用的一个完整倾向。', { requirementId: row.id, tendencyId: row.tendencyId }));
    } else rowsBySource.get(row.tendencyId).push(row);
  }

  const tendencies = [];
  for (const entry of entries.values()) {
    const { source, adoptedText, tendencyVersion, rewriteApplied } = entry;
    const sourceRows = rowsBySource.get(source.id);
    const sourceRules = [];
    for (const row of sourceRows) {
      if (row.kind === 'measurement_range') {
        const rule = measurementRule(entry, row, diagnostics);
        if (rule) sourceRules.push(rule);
      } else if (row.kind === 'batch_share') {
        const rule = distributionRule(entry, row, diagnostics);
        if (rule) sourceRules.push(rule);
      } else if (!['preserve_finding', 'strengthen_finding'].includes(row.kind)) {
        diagnostics.push(diagnostic('unsupported_requirement', '已确认的该指标类型待澄清。', { requirementId: row.id, tendencyId: source.id }));
      }
    }
    const hasDiameter = sourceRules.some(({ kind }) => kind === 'measurement_range');
    const viewRows = sourceRows.filter(({ kind }) => ['preserve_finding', 'strengthen_finding'].includes(kind));
    const needsFullReview = findingReview(adoptedText, { measurement: hasDiameter });
    const qualifiedSource = Object.values(needsFullReview.sourceLanguage).some(Boolean)
      || ['negated', 'uncertain', 'conditional', 'comparative'].includes(source.context?.assertion?.value);
    if (!viewRows.some(({ kind }) => kind === 'preserve_finding') && (!hasDiameter || needsFullReview.unsupportedBiology
      || needsFullReview.needsCriterion || needsFullReview.findings.length || qualifiedSource || source.context?.status === 'needs_context')) {
      sourceRules.push(findingRule(entry, undefined, hasDiameter, diagnostics));
    }
    for (const row of viewRows) sourceRules.push(findingRule(entry, row, hasDiameter, diagnostics));
    checkOverlap(sourceRules, diagnostics);
    const referenceChecks = assessReferences(values, entry, hasDiameter, diagnostics);
    for (const rule of sourceRules) {
      rule.applicability.referenceIds = referenceChecks.candidates.filter(({ status }) => status !== 'unsupported').map(({ id }) => id).filter(Boolean);
      if (rule.kind === 'batch_share') rule.membershipRuleIds = sourceRules.filter(({ kind }) => kind !== 'batch_share').map(({ id }) => id);
    }
    const issues = diagnostics.filter(({ tendencyId }) => tendencyId === source.id);
    const pending = issues.some(({ severity }) => severity === 'error');
    const status = pending ? 'needs_clarification' : referenceChecks.status === 'unsupported' ? 'unsupported_reference' : 'rules_available';
    tendencies.push({
      tendencyId: source.id, tendencyVersion, sourceType: source.sourceType, sourceRef: source.sourceRef,
      originalText: source.originalText, adoptedText, rewriteApplied, tags: source.tags ?? [],
      status, capabilityStatus: referenceChecks.status, materialStatus: referenceChecks.materialStatus, referenceChecks: referenceChecks.candidates,
      ruleIds: sourceRules.map(({ id }) => id), diagnosticCodes: [...new Set(issues.map(({ code }) => code))],
    });
    rules.push(...sourceRules);
  }
  return { rules, tendencies };
}
