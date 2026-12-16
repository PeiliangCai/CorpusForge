import { canonicalJson, isObject, updateValues, WorkbenchError } from './workbench-config.mjs';

const proposedFields = ['readingInput', 'readingOutput', 'trainingModel', 'targetCount', 'candidateLimit', 'distribution'];
const blank = (field) => ['readingInput', 'readingOutput', 'trainingModel'].includes(field) ? '' : null;
const same = (left, right) => canonicalJson(left) === canonicalJson(right);

export function applyLocationSuggestions(content, suggestions = []) {
  const reported = new Set();
  for (const item of suggestions) {
    const tendency = content.tendencies.find(({ id }) => id === item?.tendencyId);
    const verified = tendency?.locationSuggestion;
    if (!tendency || item.originalText !== tendency.originalText || verified?.status !== 'proposed'
      || item.suggestedText !== verified.suggestedText || reported.has(tendency.id)) {
      content.proposalDiagnostics.push({
        code: 'location_suggestion_needs_clarification', severity: 'warning',
        message: '定位建议未能与完整原句及适用语境相符，请保留原句并澄清。', tendencyId: item?.tendencyId,
      });
      continue;
    }
    tendency.locationSuggestion = { ...verified, proposedBy: 'pi', rationale: typeof item.reason === 'string' ? item.reason : null };
    reported.add(tendency.id);
  }
}

function previousProposal(content) {
  return content.previousProposal ?? { requirements: [], fields: {}, autoRequirementIds: [], autoFields: [] };
}

export function mergeProposal(content, result) {
  if (result.requirements.some((item) => !isObject(item) || typeof item.id !== 'string' || !item.id.trim()
    || typeof item.label !== 'string' || !item.label.trim())) {
    throw new WorkbenchError(502, 'invalid_proposal', '指标建议必须各有稳定编号。');
  }
  const old = previousProposal(content);
  const incoming = result.requirements.map((item) => ({ ...item, id: item.id.trim(), label: item.label?.trim() }));
  if (new Set(incoming.map(({ id }) => id)).size !== incoming.length) {
    throw new WorkbenchError(502, 'invalid_proposal', '建模建议的指标编号重复。');
  }
  const oldRequirements = new Map(old.requirements.map((item) => [item.id, item]));
  const nextRequirements = new Map(incoming.map((item) => [item.id, item]));
  const currentRequirements = new Map(content.values.requirements.map((item) => [item.id, item]));
  const autoRequirementIds = [];
  const autoFields = [];
  const conflicts = [];
  const outstanding = new Set((content.proposalConflicts ?? []).map(({ id }) => id));

  function choose(kind, key, current, prior, proposed, automated) {
    const id = `${kind}:${key}`;
    if ((automated && same(current, prior)) || (current === null && prior === null)) {
      if (proposed !== null) (kind === 'requirement' ? autoRequirementIds : autoFields).push(key);
      return proposed;
    }
    if (!same(current, proposed) && (!same(prior, proposed) || outstanding.has(id))) {
      conflicts.push({ id, kind, key, current, previous: prior, proposed });
    }
    return current;
  }

  const requirements = [];
  for (const id of new Set([...currentRequirements.keys(), ...nextRequirements.keys(), ...oldRequirements.keys()])) {
    const item = choose('requirement', id, currentRequirements.get(id) ?? null, oldRequirements.get(id) ?? null,
      nextRequirements.get(id) ?? null, old.autoRequirementIds.includes(id));
    if (item) requirements.push(item);
  }
  const fields = {};
  const patch = { requirements };
  for (const key of proposedFields) {
    const proposed = result.configPatch && Object.hasOwn(result.configPatch, key) ? result.configPatch[key] : old.fields[key] ?? null;
    const current = content.values[key] === blank(key) ? null : content.values[key];
    patch[key] = choose('field', key, current, old.fields[key] ?? null, proposed, old.autoFields.includes(key)) ?? blank(key);
    if (proposed !== null) fields[key] = proposed;
  }
  content.previousProposal = { requirements: incoming, fields, autoRequirementIds, autoFields };
  content.proposalConflicts = conflicts;
  return patch;
}

export function resolveProposal(content, { conflictId, resolution }) {
  const conflict = content.proposalConflicts?.find(({ id }) => id === conflictId);
  if (!conflict) throw new WorkbenchError(404, 'proposal_conflict_not_found', '找不到该建模建议差异。');
  if (!['adopt', 'keep'].includes(resolution)) throw new WorkbenchError(422, 'invalid_resolution', '请选择采用建议或保留手工值。');
  const { key, kind, proposed } = conflict;
  const baseline = previousProposal(content);
  if (resolution === 'adopt') {
    const patch = kind === 'field' ? { [key]: proposed ?? blank(key) } : {
      requirements: [...content.values.requirements.filter(({ id }) => id !== key), ...(proposed ? [proposed] : [])],
    };
    content.values = updateValues(content.values, patch, content.tendencies, content.feedbackReports.map(({ id }) => id));
  }
  const list = kind === 'field' ? 'autoFields' : 'autoRequirementIds';
  baseline[list] = baseline[list].filter((item) => item !== key);
  if (resolution === 'adopt' && proposed !== null) baseline[list].push(key);
  content.previousProposal = baseline;
  content.proposalConflicts = content.proposalConflicts.filter(({ id }) => id !== conflictId);
}
