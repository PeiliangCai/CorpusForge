import { canonicalJson, digest, isObject } from './workbench-config.mjs';
import {
  check, exactFields, hasText, isSha256, nonnegativeInteger, nonnegativeNumber, pair, positiveNumber, same, sha256, t3Float,
} from './capability-report-format.mjs';

const FINDING_METHOD = 'compare_annotated_same_lesion_on_source_and_candidate_under_matched_conditions';
const DIAMETER_INCREASE = /^(?:候选(?:图像|图)?同一病灶的最大轴位长径比原图至少增加\s*|candidate max_axial_diameter\s*-\s*source max_axial_diameter\s*>=\s*)([0-9]+(?:\.[0-9]+)?)\s*(?:mm|毫米)[。.]?$/iu;
const LOCAL_CONSTRAINTS = ['valid_local_warp', 'unchanged_outside_allowed_region', 'preserved_other_lesions'];
const SPATIAL_COUNTS = ['other_lesion_label_mismatch_pixels', 'outside_allowed_image_pixels', 'outside_allowed_mask_pixels',
  'protected_image_pixels', 'target_overlap_protected_pixels'];
const SETTING_COUNTS = ['budget', 'population_size', 'top_k', 'n_controls', 'max_displacement_px', 'margin_px'];

function findingReady(rule, baseline) {
  return rule.status === 'ready_for_independent_review' && rule.baseline === baseline && rule.review?.method === FINDING_METHOD
    && ['wholeStatement', 'preserveConjunctionAndAlternatives', 'preserveNegationAndUncertainty', 'useOriginalApplicability']
      .every((key) => rule.review[key] === true);
}

function strengtheningMinimum(rule) {
  const criterion = rule.review?.criterion;
  if (rule.valueAuthority !== 'confirmed_requirement' || !findingReady(rule, 'compare_source_and_candidate_under_same_review_conditions')
    || rule.review.criterionBasis !== 'confirmed_criterion' || typeof criterion !== 'string' || criterion !== rule.confirmedRequirement?.criterion) {
    return null;
  }
  const minimum = Number(DIAMETER_INCREASE.exec(criterion.normalize('NFKC').trim())?.[1]);
  return positiveNumber(minimum) ? minimum : null;
}

export function probeRules(rules) {
  const ranges = [];
  const strengthening = [];
  const visualIds = [];
  const batchIds = [];
  let supported = true;
  for (const rule of rules) {
    if (rule.kind === 'batch_share') {
      batchIds.push(rule.id);
      continue;
    }
    if (rule.applicability?.sameLesion !== true) {
      supported = false;
      continue;
    }
    if (rule.kind === 'measurement_range') {
      const { interval, observation } = rule;
      if (rule.metric === 'max_axial_diameter' && interval?.unit === 'mm' && interval.closed === true
        && nonnegativeNumber(interval.lower) && nonnegativeNumber(interval.upper) && interval.lower <= interval.upper
        && observation?.type === 'external_candidate_measurement' && observation.scope === 'single_axial_slice'
        && observation.unit === 'mm' && observation.sourceMustMeetTargetRange === false) {
        ranges.push([interval.lower, interval.upper]);
      } else supported = false;
    } else if (rule.kind === 'preserve_finding' && findingReady(rule, 'recognizable_variant_of_source_finding')) {
      visualIds.push(rule.id);
    } else if (rule.kind === 'strengthen_finding') {
      visualIds.push(rule.id);
      const minimum = strengtheningMinimum(rule);
      if (minimum === null) supported = false;
      else strengthening.push({ rule_id: rule.id, required_minimum_delta_mm: minimum });
    } else supported = false;
  }
  const interval = ranges.length ? [Math.max(...ranges.map(([lower]) => lower)), Math.min(...ranges.map(([, upper]) => upper))] : null;
  return {
    supported: supported && Boolean(interval || visualIds.length) && (!interval || interval[0] <= interval[1]),
    ranges, interval, strengthening, visualIds, batchIds, numeric: Boolean(interval || strengthening.length),
  };
}

export function verifySettings(settings) {
  check(exactFields(settings, ['method', 'seed', 'alpha', ...SETTING_COUNTS]) && ['mhoa', 'mscea', 'hybrid'].includes(settings.method)
    && nonnegativeInteger(settings.seed) && SETTING_COUNTS.every((key) => nonnegativeInteger(settings[key]) && settings[key] > 0)
    && settings.n_controls >= 3 && (settings.alpha === null || positiveNumber(settings.alpha) && settings.alpha <= 1), 'settings');
}

function expectedObjective(rules) {
  if (rules.strengthening.length) return {
    maximize: rules.interval ? 'negative_absolute_distance_from_interval_midpoint_mm' : 'same_lesion_long_diameter_increase_mm',
    violation: rules.interval ? 'maximum_of_interval_and_long_diameter_increase_shortfalls_mm' : 'long_diameter_increase_shortfall_mm',
    hard_constraints: [...LOCAL_CONSTRAINTS, 'changed_candidate_image'],
  };
  if (!rules.numeric) return {
    maximize: 'changed_target_mask_pixels', violation: 'unchanged_image_indicator',
    hard_constraints: [...LOCAL_CONSTRAINTS, 'changed_candidate_image'],
  };
  return undefined;
}

function close(left, right) {
  return Math.abs(left - right) <= Math.max(1e-10, 1e-9 * Math.max(Math.abs(left), Math.abs(right)));
}

function trialIdentifier(binding, row, settings, localization) {
  const { method, seed, alpha, ...values } = settings;
  const input = {
    binding, material: row.reference_id, source: row.material.slice_sha256, tendency: row.tendency.version,
    lesion: row.source_lesion.id, method, seed, settings: { ...values, alpha: null }, batch_id: null, round_id: null,
    ...(localization && { localization_prediction_sha256: localization.prediction_sha256 }),
  };
  if (alpha === null) return digest(input);
  // T3 serializes an explicit alpha as a Python float in the trial identity.
  return sha256(canonicalJson(input).replace('"alpha":null', `"alpha":${t3Float(alpha)}`));
}

function verifyBounds(decision, variable, shape, settings, field) {
  const names = [variable.coordinateCountSymbolId, variable.lowerSymbolId, variable.upperSymbolId];
  check(isObject(decision) && decision.symbol_id === variable.symbolId && decision.t2_domain === variable.domain
    && decision.effective_domain === 'integer' && decision.parameterization === 'absolute_control_positions'
    && decision.coordinate_order === 'row_then_column_for_each_control' && decision.units === 'pixels'
    && isSha256(decision.region_masks_sha256) && exactFields(decision.parameters, names), field);
  const points = decision.controls_rc;
  check(Array.isArray(points) && points.length > 0 && points.length <= settings.n_controls
    && points.every((point) => pair(point, nonnegativeInteger)) && new Set(points.map(String)).size === points.length, field);
  const count = decision.parameters[names[0]];
  const lower = decision.parameters[names[1]];
  const upper = decision.parameters[names[2]];
  const coords = points.flat();
  check(count === coords.length && Array.isArray(lower) && Array.isArray(upper) && lower.length === count && upper.length === count
    && coords.every((coordinate, index) => nonnegativeInteger(lower[index]) && nonnegativeInteger(upper[index])
      && lower[index] <= coordinate && coordinate <= upper[index] && upper[index] < shape[index % 2]
      && coordinate - lower[index] <= settings.max_displacement_px && upper[index] - coordinate <= settings.max_displacement_px), field);
  return { points, lower, upper };
}

function verifyProposalCounts(trial, rules, field) {
  const counts = trial.proposal_counts;
  const base = ['proposals', 'invalid_warp', 'non_target_abnormal', 'unchanged_image'];
  const numeric = ['measured', 'numeric_feasible', 'target_interval_failed', ...(rules.strengthening.length ? ['strengthening_failed'] : [])];
  check(exactFields(counts, [...base, ...(rules.numeric ? numeric : ['spatially_valid', 'engineering_feasible'])])
    && Object.values(counts).every(nonnegativeInteger) && counts.proposals === trial.evaluations, field);
  const spatial = counts.proposals - counts.invalid_warp - counts.non_target_abnormal;
  const feasible = rules.numeric ? counts.numeric_feasible : counts.engineering_feasible;
  check(spatial >= 0 && counts.unchanged_image <= spatial && feasible >= trial.candidate_count
    && trial.candidate_count - trial.changed_candidate_count <= counts.unchanged_image, field);
  if (rules.numeric) {
    check(counts.measured === spatial && feasible + counts.target_interval_failed <= spatial
      && (rules.strengthening.length ? feasible + counts.strengthening_failed <= spatial : feasible + counts.target_interval_failed === spatial), field);
  } else {
    check(counts.spatially_valid === spatial && feasible === spatial - counts.unchanged_image, field);
  }
  check(isObject(trial.invalid_warp_reasons) && Object.entries(trial.invalid_warp_reasons)
    .every(([reason, value]) => hasText(reason) && nonnegativeInteger(value) && value > 0)
    && Object.values(trial.invalid_warp_reasons).reduce((sum, value) => sum + value, 0) === counts.invalid_warp, field);
}

function verifyNumericReadback(candidate, rules, trial, maxDiameter, field) {
  const source = candidate.source_diameter_mm;
  const diameter = candidate.candidate_diameter_mm;
  const delta = candidate.delta_mm;
  check(nonnegativeNumber(source) && nonnegativeNumber(diameter) && Number.isFinite(delta)
    && source <= maxDiameter + 1e-10 && diameter <= maxDiameter + 1e-10
    && close(source, trial.source_diameter_mm) && close(delta, diameter - source)
    && (candidate.changed_target_mask_pixels > 0 || close(diameter, source)), field);
  const strengthening = rules.strengthening.map((rule) => ({ ...rule, passes: diameter - source >= rule.required_minimum_delta_mm }));
  check(same(candidate.strengthening_measurements, strengthening.length ? strengthening : undefined), field);
  const passes = rules.ranges.every(([lower, upper]) => lower <= diameter && diameter <= upper)
    && strengthening.every((rule) => rule.passes);
  check(candidate.passes_numeric_rules === passes, field);
}

function verifyReadback(candidate, row, rules, trial, bounds, localizationCheck, field) {
  check(isObject(candidate) && isSha256(candidate.candidate_id) && isSha256(candidate.content_sha256)
    && candidate.tendency_id === row.tendency.id && typeof candidate.matches_generation_record === 'boolean', field);
  const shape = row.material.shape_rc;
  const area = shape[0] * shape[1];
  const changed = candidate.changed_image_pixels;
  check(['changed_image_pixels', 'changed_target_mask_pixels', ...SPATIAL_COUNTS]
    .every((key) => nonnegativeInteger(candidate[key]) && candidate[key] <= area)
    && candidate.unchanged_image === (changed === 0) && candidate.outside_allowed_image_pixels <= changed
    && candidate.protected_image_pixels <= changed && candidate.outside_allowed_mask_pixels <= candidate.changed_target_mask_pixels, field);
  check(typeof candidate.region_masks_match_independent_reconstruction === 'boolean' && typeof candidate.other_lesions_are_protected === 'boolean'
    && candidate.spatial_checks_pass === (candidate.region_masks_match_independent_reconstruction && candidate.other_lesions_are_protected
      && SPATIAL_COUNTS.every((key) => candidate[key] === 0))
    && same(candidate.unresolved_visual_rule_ids, rules.visualIds) && same(candidate.batch_rule_ids_for_t4, rules.batchIds), field);
  const points = candidate.candidate_controls_rc;
  check(Array.isArray(points) && points.length === bounds.points.length && points.every((point) => pair(point, nonnegativeInteger))
    && points.flat().every((coordinate, index) => bounds.lower[index] <= coordinate && coordinate <= bounds.upper[index])
    && candidate.candidate_id === digest({ run: trial.run_id, positions: points })
    && (changed === 0 || !same(points, bounds.points)), field);
  localizationCheck(candidate);
  if (rules.numeric) {
    const maxDiameter = Math.hypot(...shape.map((value, axis) => (value - 1) * row.material.pixel_spacing_mm[axis]));
    verifyNumericReadback(candidate, rules, trial, maxDiameter, `${field}.numeric`);
  } else {
    check(candidate.passes_numeric_rules === null && candidate.quantitative_status === 'not_applicable'
      && !['source_diameter_mm', 'candidate_diameter_mm', 'delta_mm', 'strengthening_measurements'].some((key) => Object.hasOwn(candidate, key))
      && (row.material.pixel_spacing_mm !== null || candidate.physical_pixel_spacing_status === 'missing'), field);
  }
  if (!rules.numeric || rules.strengthening.length) check(candidate.source_finding_observation_recorded === true, field);
}

export function verifyTrial(row, { binding, rules, settings, variable, localization, localizationCheck }, field) {
  const trial = row.trial;
  const trialField = `${field}.trial`;
  check(isObject(trial) && trial.run_id === trialIdentifier(binding, row, settings, localization)
    && same(trial.interval_mm, rules.interval) && same(trial.objective, expectedObjective(rules))
    && nonnegativeInteger(trial.evaluations) && Array.isArray(trial.independent_readback)
    && nonnegativeInteger(trial.candidate_count) && nonnegativeInteger(trial.changed_candidate_count)
    && trial.candidate_count <= settings.top_k && trial.candidate_count === trial.independent_readback.length
    && trial.changed_candidate_count <= trial.candidate_count, trialField);
  if (trial.evaluations === 0) {
    check(row.status === 'unavailable' && row.decision_variable === null && trial.candidate_count === 0, trialField);
    return null;
  }

  check(trial.evaluations === settings.budget, `${trialField}.evaluations`);
  const shape = row.material.shape_rc;
  const bounds = verifyBounds(row.decision_variable, variable, shape, settings, `${field}.decision_variable`);
  check(positiveNumber(trial.effective_alpha) && trial.effective_alpha <= 1
    && (settings.alpha === null ? close(trial.effective_alpha, 1 / Math.min(...shape)) : trial.effective_alpha === settings.alpha)
    && same(trial.initial_microscale_radius_rc, settings.method === 'mhoa' ? null : shape.map((axis) => Math.floor(axis * trial.effective_alpha))),
  `${trialField}.effective_alpha`);
  if (rules.numeric) check(nonnegativeNumber(trial.source_diameter_mm) && typeof trial.source_diameter_matches_generation === 'boolean', trialField);
  else check(!Object.hasOwn(trial, 'source_diameter_mm') && !Object.hasOwn(trial, 'source_diameter_matches_generation'), trialField);
  verifyProposalCounts(trial, rules, `${trialField}.proposal_counts`);
  for (const [index, candidate] of trial.independent_readback.entries()) {
    verifyReadback(candidate, row, rules, trial, bounds, localizationCheck, `${trialField}.independent_readback[${index}]`);
  }
  const candidates = trial.independent_readback;
  const changed = candidates.filter(({ unchanged_image }) => !unchanged_image);
  const matches = candidates.every(({ matches_generation_record }) => matches_generation_record);
  check(['candidate_id', 'content_sha256'].every((key) => new Set(candidates.map((candidate) => candidate[key])).size === candidates.length)
    && (!matches || changed.length === trial.changed_candidate_count), `${trialField}.independent_readback`);
  const independentFailure = !matches || trial.source_diameter_matches_generation === false
    || candidates.some(({ spatial_checks_pass, passes_numeric_rules }) => !spatial_checks_pass || passes_numeric_rules === false);
  if (independentFailure) {
    check(row.status === 'unavailable' && same(row.reasons, ['independent_probe_readback_failed']), `${field}.status`);
    return null;
  }
  if (!changed.length) {
    check(row.status === 'no_feasible_candidate_within_budget', `${field}.status`);
    return null;
  }
  check(row.status === (rules.numeric ? 'numeric_candidate_found' : 'candidate_pending_independent_review'), `${field}.status`);
  check(row.independent_finding_review_pending === (rules.visualIds.length > 0), `${field}.independent_finding_review_pending`);
  return changed[0];
}
