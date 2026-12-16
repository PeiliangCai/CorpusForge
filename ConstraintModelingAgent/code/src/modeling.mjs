import { archiveT2Case, inspectTrueOptModel, trueOptRelease } from '../trueopt/adapter.mjs';
import { askPi } from '../pi/index.mjs';
import { digest, isObject } from './workbench-config.mjs';
import { analyzeRequest, diagnostic, hasText, mergeRequest, PROPOSAL_PROMPT, verifiedProposal } from './modeling-request.mjs';
import { buildRules, verifiedSnapshot } from './modeling-rules.mjs';
import { compileAlgebra } from './modeling-algebra.mjs';

const DEFAULT_AUGMENTATION = { id: 'augmentation-mode', label: '增广方式', field: 'augmentationMode', value: 'preserve_finding', status: 'pending' };

function executionReport(pi, accepted, diagnostics, mode) {
  if (accepted) return { mode: pi.mode, pi, support: 'confirmed_values_and_deterministic_validation' };
  const status = pi.status === 'completed' ? 'rejected_output' : pi.status;
  if (['failed', 'invalid_configuration', 'mode_mismatch', 'rejected_output'].includes(status)) {
    diagnostics.push(diagnostic('pi_unavailable', 'Pi 的配置或输出无法使用，已按确定性支持范围处理。', { status }, 'warning'));
  } else if (status === 'not_configured' && mode === 'real') {
    diagnostics.push(diagnostic('pi_not_configured', '未配置真实 Pi 模型服务，已按确定性支持范围处理。', {}, 'warning'));
  }
  return { mode: 'offline_deterministic', support: 'bounded_request_and_rule_subset', pi: { ...pi, status } };
}

function proposeLocations(value, tendencies, diagnostics) {
  if (!Array.isArray(value?.locationSuggestions)) return [];
  const byId = new Map(tendencies.map((source) => [source.id, source]));
  const suggestions = [];
  for (const item of value.locationSuggestions) {
    const source = byId.get(item?.tendencyId);
    const verified = source?.locationSuggestion;
    if (!source || item.originalText !== source.originalText || verified?.status !== 'proposed' || item.suggestedText !== verified.suggestedText) {
      diagnostics.push(diagnostic('case_location_pending', 'Pi 的病例位置建议无法核实，待确认位置与征象或适用条件的关系。', {
        ...(source && { tendencyId: source.id }),
      }, 'warning'));
    } else if (!suggestions.some(({ tendencyId }) => tendencyId === source.id)) {
      suggestions.push({ tendencyId: source.id, originalText: source.originalText, suggestedText: verified.suggestedText, reason: verified.reason });
    }
  }
  return suggestions;
}

export async function proposeRequirements({ text, tendencies = [], config = {}, mode } = {}, options = {}) {
  options.signal?.throwIfAborted();
  mode ??= options.mode ?? 'real';
  if (!hasText(text)) return {
    requirements: [], defaults: [{ ...DEFAULT_AUGMENTATION }], configPatch: {},
    diagnostics: [diagnostic('missing_request', '请填写自然语言读片需求。')],
    execution: { mode: 'offline_deterministic', support: 'bounded_request_and_rule_subset' },
    engineeringOnly: mode === 'fixture',
  };
  const selectedIds = new Set(config.tendencyDecisions?.filter(({ selected }) => selected === true).map(({ tendencyId }) => tendencyId));
  const available = tendencies.filter((source) => hasText(source?.id) && hasText(source?.originalText));
  const sources = selectedIds.size ? available.filter(({ id }) => selectedIds.has(id)) : available;
  const analyzed = analyzeRequest(text, sources, config);
  const sourceInputs = sources.map(({ id, originalText, tags, locationSuggestion }) => ({
    id, originalText, tags, locationSuggestion: locationSuggestion?.status === 'proposed' ? locationSuggestion.suggestedText : null,
  }));
  const input = {
    clauses: analyzed.clauses, tendencies: sourceInputs,
    filledFields: ['readingInput', 'readingOutput', 'trainingModel', 'targetCount', 'candidateLimit'].filter((name) => config[name] != null && config[name] !== ''),
  };
  const response = await askPi(`${PROPOSAL_PROMPT} Optionally include "locationSuggestions": [{"tendencyId":string,"originalText":string,"suggestedText":string}]. Only echo a supplied case-only location suggestion when it removes the case location and preserves the full clinical statement.`, input, { ...options, mode });
  const interpreted = response.value && verifiedProposal(response.value, analyzed.clauses, sources);
  const proposal = mergeRequest(analyzed, interpreted, config);
  return {
    ...proposal,
    defaults: [{ ...DEFAULT_AUGMENTATION }],
    locationSuggestions: interpreted ? proposeLocations(response.value, sources, proposal.diagnostics) : [],
    execution: executionReport(response.execution, Boolean(interpreted), proposal.diagnostics, mode),
    engineeringOnly: mode === 'fixture',
  };
}

const OPERATION = {
  measurement_range: 'bound_measured_candidate_length', preserve_finding: 'review_complete_finding',
  strengthen_finding: 'compare_confirmed_strength_criterion', batch_share: 'compare_share_of_all_selected',
};
const PLAN_PROMPT = `Create a modeling plan from this immutable confirmed snapshot. Return {"binding":{"taskId":string,"configId":string,"revision":number,"digest":string},"deformation":"local_deformation","deliveryObjective":"minimize_delivery_shortfall","interpretations":[{"tendencyId":string,"tendencyVersion":string,"originalText":string,"adoptedText":string,"checks":[{"ruleId":string,"operation":string}],"focus":[string]}]}. Echo the binding, version, original and adopted text exactly. For each tendency, order its checks in the order they should be performed and include every allowed rule once. Match measurement_range to bound_measured_candidate_length, preserve_finding to review_complete_finding, strengthen_finding to compare_confirmed_strength_criterion, and batch_share to compare_share_of_all_selected. For focus, copy self-contained verbatim parts of the original or adopted text with their qualifiers, for navigation only. No new or edited values, observations, rules, medical criteria or assessments. The entire statement and all confirmed requirements remain in force.`;

function modelBinding(snapshot) {
  return { taskId: snapshot.task_id, configId: snapshot.config_id, revision: snapshot.config_revision, digest: snapshot.config_digest };
}

function sameFields(value, fields) {
  return isObject(value) && Object.keys(value).length === fields.length && fields.every((name) => Object.hasOwn(value, name));
}

function verifiedInterpretations(candidate, binding, tendencies, rules) {
  const fields = ['tendencyId', 'tendencyVersion', 'originalText', 'adoptedText', 'checks', 'focus'];
  if (!sameFields(candidate, ['binding', 'deformation', 'deliveryObjective', 'interpretations']) || !sameFields(candidate.binding, Object.keys(binding))
    || candidate.deformation !== 'local_deformation' || candidate.deliveryObjective !== 'minimize_delivery_shortfall'
    || Object.entries(binding).some(([key, value]) => candidate.binding[key] !== value)
    || !Array.isArray(candidate.interpretations) || candidate.interpretations.length !== tendencies.length) return null;
  const lookup = new Map(tendencies.map((tendency) => [tendency.tendencyId, tendency]));
  const kinds = new Map(rules.map(({ id, kind }) => [id, kind]));
  const plan = new Map();
  for (const item of candidate.interpretations) {
    const expected = lookup.get(item?.tendencyId);
    if (!expected || plan.has(expected.tendencyId) || !sameFields(item, fields)
      || ['tendencyVersion', 'originalText', 'adoptedText'].some((key) => item[key] !== expected[key])
      || !Array.isArray(item.checks) || item.checks.length !== expected.ruleIds.length
      || expected.ruleIds.some((id) => !item.checks.some((check) => check?.ruleId === id))
      || item.checks.some((check) => !sameFields(check, ['ruleId', 'operation']) || OPERATION[kinds.get(check.ruleId)] !== check.operation)
      || !Array.isArray(item.focus)
      || item.focus.some((quote) => !hasText(quote) || ![expected.originalText, expected.adoptedText].some((value) => value.includes(quote)))) return null;
    plan.set(expected.tendencyId, { checks: item.checks, focus: [...new Set(item.focus)] });
  }
  return plan;
}

async function planVerification(snapshot, rules, tendencies, options, diagnostics) {
  const binding = modelBinding(snapshot);
  const planInput = {
    binding,
    task: {
      type: snapshot.task_type, requestText: snapshot.confirmed_values.requestText,
      trainingModel: snapshot.confirmed_values.trainingModel,
      targetCount: snapshot.confirmed_values.targetCount, candidateLimit: snapshot.confirmed_values.candidateLimit,
      augmentationMode: snapshot.confirmed_values.augmentationMode,
    },
    tendencies: tendencies.map(({ tendencyId, tendencyVersion, originalText, adoptedText, ruleIds, status }) => ({
      tendencyId, tendencyVersion, originalText, adoptedText, ruleIds, status,
    })),
    rules: rules.map(({ id, tendencyId, kind, interval, comparator, targetShare, tolerance, review, status }) => ({
      id, tendencyId, kind, interval, comparator, targetShare, tolerance, criterion: review?.criterion, status,
    })),
  };
  const result = await askPi(PLAN_PROMPT, planInput, { ...options, mode: snapshot.mode });
  const plan = result.value && verifiedInterpretations(result.value, binding, tendencies, rules);
  const lookup = new Map(rules.map((rule) => [rule.id, rule]));
  const ordered = rules.filter(({ tendencyId }) => tendencyId === null);
  for (const tendency of tendencies) {
    const selected = plan?.get(tendency.tendencyId);
    if (selected) {
      tendency.ruleIds = selected.checks.map(({ ruleId }) => ruleId);
      tendency.verificationPlan = { checks: selected.checks, exactFocusQuotes: selected.focus, focusUse: 'navigation_only' };
    }
    ordered.push(...tendency.ruleIds.map((id) => lookup.get(id)));
  }
  return { rules: ordered, execution: executionReport(result.execution, Boolean(plan), diagnostics, snapshot.mode) };
}

function makeModel(snapshot, rules, tendencies, algebra, inspection) {
  const values = snapshot.confirmed_values;
  return {
    schemaVersion: 't2-dynamic-model-1', binding: modelBinding(snapshot),
    task: { type: snapshot.task_type, readingInput: values.readingInput, readingOutput: values.readingOutput, trainingModel: values.trainingModel },
    augmentation: { mode: values.augmentationMode, scope: 'annotated_single_axial_slice', baseline: 'recognizable_variant_of_an_existing_finding' },
    objectives: {
      candidate: { goal: 'generate_an_image_variant_satisfying_confirmed_requirements', rules: rules.filter(({ kind }) => ['measurement_range', 'preserve_finding', 'strengthen_finding'].includes(kind)).map(({ id }) => id) },
      delivery: { goal: 'minimize_missing_qualified_image_text_pairs', target: values.targetCount, maximumCumulativeCandidates: values.candidateLimit, ruleId: 'task-counts' },
    },
    decisionVariables: [{
      symbolId: 'localDeformation', kind: 'T3_local_spatial_deformation', domain: 'real',
      coordinateCountSymbolId: 'deformationCoordinateCount', lowerSymbolId: 'deformationLower', upperSymbolId: 'deformationUpper',
      boundsSource: 'T3_method_and_source_lesion', boundsStatus: 'awaiting_T3_capability',
      appliedTo: 'one_annotated_source_lesion_and_its_local_region', outputs: ['candidate_slice', 'updated_corresponding_lesion_annotation'],
    }],
    externalObservations: rules.filter(({ observation }) => observation).map(({ id, tendencyId, tendencyVersion, observation }) => ({
      ruleId: id, tendencyId, tendencyVersion, ...observation,
    })),
    tendencies, algebraicModel: algebra,
    algebraicProjection: { purpose: 'typed_representation_and_formula_compilation', validation: inspection.valid ? 'valid' : 'invalid', upstream: trueOptRelease,
      ...(inspection.valid && { modelHash: inspection.modelHash, latex: inspection.latex }) },
  };
}

export async function buildModel(input, options = {}) {
  options.signal?.throwIfAborted();
  const { snapshot, diagnostics } = verifiedSnapshot(input, options);
  const engineeringOnly = (snapshot?.mode ?? input?.mode) === 'fixture';
  if (!snapshot || diagnostics.some(({ severity }) => severity === 'error')) return {
    model: null, modelValid: false, capabilityStatus: 'pending', rules: [], tendencies: [], diagnostics, engineeringOnly,
  };
  const initial = buildRules(snapshot, diagnostics);
  const { tendencies } = initial;
  const { rules, execution } = await planVerification(snapshot, initial.rules, tendencies, options, diagnostics);
  options.signal?.throwIfAborted();
  const algebraicModel = compileAlgebra(rules);
  const check = await inspectTrueOptModel(algebraicModel);
  for (const item of check.diagnostics) {
    diagnostics.push(diagnostic(`trueopt_${item.code}`, item.message, { path: item.path }, item.severity));
  }
  const model = makeModel(snapshot, rules, tendencies, algebraicModel, check);
  const modelValid = check.valid && !diagnostics.some(({ severity }) => severity === 'error');
  const unsupported = tendencies.some(({ capabilityStatus }) => capabilityStatus === 'unsupported')
    || diagnostics.some(({ code }) => ['finding_not_observable', 'unsupported_measurement_metric'].includes(code));
  const capabilityStatus = unsupported ? 'unsupported' : 'pending';
  diagnostics.push(diagnostic('t3_capability_unverified', 'T3 的参考素材、许可变形参数及当前方法的可行性仍待验证。', {}, 'info'));
  const result = { model, modelValid, capabilityStatus, rules, tendencies, diagnostics, execution, engineeringOnly };
  if (modelValid && options.artifactDirectory) {
    options.signal?.throwIfAborted();
    const archived = await archiveT2Case(options.artifactDirectory, {
      model: algebraicModel,
      context: {
        caseId: snapshot.task_id, requirementSnapshot: snapshot,
        evidence: [...snapshot.tendencies, ...(snapshot.unselected_tendencies ?? []), ...snapshot.background],
        verificationRules: { revision: digest({ config_digest: snapshot.config_digest, rules }), rules },
        ...(options.confirmationEvent && { confirmationEvent: options.confirmationEvent }),
        capabilities: { status: capabilityStatus, tendencies }, execution, diagnostics, engineeringOnly,
      },
    });
    options.signal?.throwIfAborted();
    result.artifact = { version: archived.version, artifactId: archived.artifact.manifest.artifactId,
      modelHash: archived.artifact.manifest.modelHash, schemaVersion: 't2-trueopt-archive-v1' };
  }
  return result;
}
