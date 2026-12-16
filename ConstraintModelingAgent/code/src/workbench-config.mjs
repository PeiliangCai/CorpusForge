import { createHash } from 'node:crypto';

export class WorkbenchError extends Error {
  constructor(status, code, message, details) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function jsonCopy(value) {
  return JSON.parse(JSON.stringify(value));
}

export function canonicalJson(value) {
  return JSON.stringify(value, (_, item) => {
    if (item && typeof item === 'object' && !Array.isArray(item)) {
      return Object.fromEntries(Object.keys(item).sort().map((key) => [key, item[key]]));
    }
    return item;
  });
}

export function digest(value) {
  return createHash('sha256').update(canonicalJson(value)).digest('hex');
}

export function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function requiredText(value, label) {
  if (typeof value !== 'string' || !value.trim()) {
    throw new WorkbenchError(422, 'required_field', `${label}不能为空。`);
  }
  return value.trim();
}

export function requireRevision(value) {
  if (!Number.isSafeInteger(value) || value < 1) {
    throw new WorkbenchError(422, 'revision_required', '请提供所操作的配置修订号。');
  }
  return value;
}

const TEXT_FIELDS = ['requestText', 'readingInput', 'readingOutput', 'trainingModel'];
const COUNT_FIELDS = ['targetCount', 'candidateLimit'];
export const REQUIREMENT_KINDS = [
  'measurement_range', 'preserve_finding', 'strengthen_finding', 'batch_share', 'clarify',
];
const NUMERIC_REQUIREMENT_FIELDS = ['lower', 'upper', 'targetShare', 'tolerance'];
const ROOT_DEFAULT_FIELDS = new Set([...TEXT_FIELDS, ...COUNT_FIELDS, 'augmentationMode']);
const REQUIREMENT_DEFAULT_FIELDS = new Set([
  ...NUMERIC_REQUIREMENT_FIELDS, 'unit', 'metric', 'criterion', 'comparator',
]);
const DEFAULT_AUGMENTATION = {
  id: 'augmentation-mode', label: '增广方式', field: 'augmentationMode',
  value: 'preserve_finding', status: 'pending',
};

export function initialValues(requestText = '') {
  return {
    requestText, readingInput: '', readingOutput: '', trainingModel: '',
    targetCount: null, candidateLimit: null, augmentationMode: null,
    distribution: null, references: [], requirements: [], tendencyDecisions: [],
    defaults: [{ ...DEFAULT_AUGMENTATION }], defaultValues: {}, feedbackResolutions: [],
  };
}

function objectArray(value, label) {
  if (!Array.isArray(value) || value.some((entry) => !isObject(entry))) {
    throw new WorkbenchError(422, 'invalid_field', `${label}必须为对象列表。`);
  }
  return value;
}

function uniqueBy(items, key, label) {
  const ids = new Set();
  for (const item of items) {
    if (ids.has(item[key])) throw new WorkbenchError(422, 'duplicate_id', `${label}编号重复。`);
    ids.add(item[key]);
  }
  return items;
}

function referenceList(value, tendencyIds) {
  const references = objectArray(value, '参考影像').map((reference) => {
    const item = { ...reference, id: requiredText(reference.id, '参考影像编号') };
    for (const key of ['imageRef', 'annotationRef', 'lesionRef', 'modality', 'cancerType', 'scope', 'description']) {
      if (item[key] === undefined) continue;
      if (typeof item[key] !== 'string') {
        throw new WorkbenchError(422, 'invalid_reference', '参考影像的定位和说明应为文本。');
      }
      item[key] = item[key].trim();
    }
    if (item.npzSha256 != null && typeof item.npzSha256 !== 'string') {
      throw new WorkbenchError(422, 'invalid_reference_sha256', '原图 NPZ 的 SHA-256 应为 64 位十六进制文本。');
    }
    const npzSha256 = item.npzSha256?.trim().toLowerCase();
    if (npzSha256 && !/^[a-f0-9]{64}$/u.test(npzSha256)) {
      throw new WorkbenchError(422, 'invalid_reference_sha256', '原图 NPZ 的 SHA-256 应为 64 位十六进制文本。');
    }
    if (npzSha256) item.npzSha256 = npzSha256;
    else delete item.npzSha256;
    const ids = item.applicableTendencyIds ?? [];
    if (!Array.isArray(ids) || ids.some((id) => !tendencyIds.has(id))) {
      throw new WorkbenchError(422, 'unknown_tendency', '参考图的适用倾向必须来自当前配置。');
    }
    item.applicableTendencyIds = [...new Set(ids)];
    if (item.pixelSpacingMm != null) {
      const spacing = item.pixelSpacingMm;
      if (!Array.isArray(spacing) || spacing.length !== 2 || spacing.some((entry) => !Number.isFinite(entry) || entry <= 0)) {
        throw new WorkbenchError(422, 'invalid_pixel_spacing', '二维像素间距应为两个大于零的数值（毫米）。');
      }
    }
    return item;
  });
  return uniqueBy(references, 'id', '参考影像');
}

function requirementList(value, tendencyIds) {
  const requirements = objectArray(value, '指标').map((requirement) => {
    const item = {
      ...requirement,
      id: requiredText(requirement.id, '指标编号'),
      label: requiredText(requirement.label, '指标名称'),
    };
    if (!REQUIREMENT_KINDS.includes(item.kind)) {
      throw new WorkbenchError(422, 'invalid_requirement_kind', `指标「${item.label}」类型无效。`);
    }
    if (item.tendencyId && !tendencyIds.has(item.tendencyId)) {
      throw new WorkbenchError(422, 'unknown_tendency', `指标「${item.label}」引用了配置中不存在的倾向。`);
    }
    for (const key of NUMERIC_REQUIREMENT_FIELDS) {
      if (item[key] != null && !Number.isFinite(item[key])) {
        throw new WorkbenchError(422, 'invalid_number', `指标「${item.label}」的数值无效。`);
      }
    }
    return item;
  });
  return uniqueBy(requirements, 'id', '指标');
}

function selectionList(tendencies, choices) {
  const previous = new Map(choices.map((choice) => [choice.tendencyId, choice]));
  return tendencies.map((tendency) => {
    const choice = previous.get(tendency.id);
    const applyRewrite = choice?.applyRewrite === true;
    const suggestion = tendency.locationSuggestion;
    if (applyRewrite && (suggestion?.status !== 'proposed' || !suggestion.suggestedText)) {
      throw new WorkbenchError(422, 'unavailable_rewrite', '该倾向没有可采用的位置改写。', { tendencyId: tendency.id });
    }
    return {
      tendencyId: tendency.id,
      selected: choice?.selected === true,
      applyRewrite,
      text: applyRewrite ? suggestion.suggestedText : tendency.originalText,
    };
  });
}

function defaultTarget(values, entry) {
  if (!entry.field) return [values.defaultValues, entry.id];
  if (ROOT_DEFAULT_FIELDS.has(entry.field)) return [values, entry.field];
  const match = /^requirements\.(.+)\.([^.]+)$/u.exec(entry.field);
  if (match && REQUIREMENT_DEFAULT_FIELDS.has(match[2])) {
    return [values.requirements.find(({ id }) => id === match[1]), match[2]];
  }
  throw new WorkbenchError(422, 'invalid_default_field', `默认项「${entry.label}」的生效字段无效。`);
}

function same(left, right) {
  return canonicalJson(left) === canonicalJson(right);
}

function validDefaultValue(entry, value) {
  if (value === undefined || value === null || value === '') return false;
  if (entry.field === 'augmentationMode') return ['preserve_finding', 'task_defined'].includes(value);
  if (typeof entry.value === 'number') return Number.isFinite(value);
  return typeof value === typeof entry.value;
}

function processDefaults(values, changes) {
  const decisions = new Map(changes.map((change) => [change.id, change]));
  values.defaults = values.defaults.filter((entry) => Boolean(defaultTarget(values, entry)[0]));
  for (const id of decisions.keys()) {
    if (!values.defaults.some((entry) => entry.id === id)) {
      throw new WorkbenchError(422, 'unknown_default', '默认项不存在于此修订。');
    }
  }
  values.defaults = values.defaults.map((entry) => {
    const decision = decisions.get(entry.id);
    const [target, field] = defaultTarget(values, entry);
    if (decision?.status === 'accepted' || decision?.status === 'overridden') {
      const confirmedValue = decision.status === 'accepted' ? entry.value : decision.value;
      if (!validDefaultValue(entry, confirmedValue)) {
        throw new WorkbenchError(422, 'invalid_default_value', `默认项「${entry.label}」的确认值无效。`);
      }
      Object.defineProperty(target, field, { value: confirmedValue, writable: true, enumerable: true, configurable: true });
      return { ...entry, status: decision.status, confirmedValue };
    }
    if (decision && decision.status !== 'pending') {
      throw new WorkbenchError(422, 'invalid_default_status', '默认项的处理状态无效。');
    }
    if (decision || (entry.status !== 'pending' && !same(target[field], entry.confirmedValue))) {
      const { confirmedValue: _previousValue, ...pending } = entry;
      return { ...pending, status: 'pending' };
    }
    return entry;
  });
}

function normalizeDistribution(values) {
  const distribution = values.distribution;
  if (distribution == null) return;
  if (!isObject(distribution)) {
    throw new WorkbenchError(422, 'invalid_distribution', '整批分布要求必须为结构化对象。');
  }
  const shares = values.requirements.filter((item) => item.kind === 'batch_share');
  if (shares.length === 0) return;
  const relevant = shares.find((item) => ['tendencyId', 'targetShare', 'tolerance', 'comparator']
    .every((key) => same(distribution[key] ?? null, item[key] ?? null)));
  if (!relevant) {
    throw new WorkbenchError(422, 'distribution_conflict', '任务级分布与整批占比指标冲突，请使用一处表达。');
  }
  values.distribution = null;
}

export function updateValues(current, patch, tendencies, feedbackIds = []) {
  if (!isObject(patch)) throw new WorkbenchError(422, 'invalid_config', '配置必须为对象。');
  const values = jsonCopy(current);
  const tendencyIds = new Set(tendencies.map(({ id }) => id));
  for (const field of TEXT_FIELDS) {
    if (!Object.hasOwn(patch, field)) continue;
    if (typeof patch[field] !== 'string') throw new WorkbenchError(422, 'invalid_text', '读片需求字段必须为文本。');
    values[field] = patch[field].trim();
  }
  for (const field of COUNT_FIELDS) {
    if (Object.hasOwn(patch, field)) values[field] = patch[field];
  }
  if (Object.hasOwn(patch, 'distribution')) values.distribution = patch.distribution;
  if (Object.hasOwn(patch, 'references')) values.references = referenceList(patch.references, tendencyIds);
  if (Object.hasOwn(patch, 'requirements')) values.requirements = requirementList(patch.requirements, tendencyIds);
  const choices = Object.hasOwn(patch, 'tendencyDecisions')
    ? objectArray(patch.tendencyDecisions, '倾向选择') : current.tendencyDecisions;
  uniqueBy(choices, 'tendencyId', '倾向选择');
  if (choices.some((choice) => !tendencyIds.has(choice.tendencyId))) {
    throw new WorkbenchError(422, 'unknown_tendency', '倾向选择引用了配置中不存在的条目。');
  }
  values.tendencyDecisions = selectionList(tendencies, choices);
  if (Object.hasOwn(patch, 'feedbackResolutions')) {
    const resolutions = objectArray(patch.feedbackResolutions, '退回说明').map(({ feedbackId, text }) => {
      if (!feedbackIds.includes(feedbackId) || typeof text !== 'string') {
        throw new WorkbenchError(422, 'invalid_resolution', '退回说明必须对应当前配置内的退回记录。');
      }
      return { feedbackId, text: text.trim() };
    });
    values.feedbackResolutions = uniqueBy(resolutions, 'feedbackId', '退回说明');
  }
  const defaultChanges = Object.hasOwn(patch, 'defaultDecisions')
    ? uniqueBy(objectArray(patch.defaultDecisions, '默认项处理'), 'id', '默认项处理') : [];
  processDefaults(values, defaultChanges);
  for (const field of COUNT_FIELDS) {
    if (values[field] !== null && (!Number.isSafeInteger(values[field]) || values[field] < 0)) {
      throw new WorkbenchError(422, 'invalid_count', '交付数量、累计候选上限须为非负整数。');
    }
  }
  values.requirements = requirementList(values.requirements, tendencyIds);
  normalizeDistribution(values);
  return values;
}

export function includeProposalDefaults(current, proposals = []) {
  const values = jsonCopy(current);
  for (const proposal of objectArray(proposals, '默认项')) {
    const { value, field } = proposal;
    const id = requiredText(proposal.id, '默认项编号');
    const label = requiredText(proposal.label, '默认项名称');
    const entry = { id, label, value, status: 'pending' };
    if (field) entry.field = field;
    if (id === DEFAULT_AUGMENTATION.id || field === DEFAULT_AUGMENTATION.field) continue;
    if (!validDefaultValue(entry, value)) {
      throw new WorkbenchError(422, 'invalid_default_value', `默认项「${label}」缺少可确认的值。`);
    }
    defaultTarget(values, entry);
    const existing = values.defaults.findIndex((item) => item.id === id);
    if (existing === -1) values.defaults.push(entry);
    else if (!same(values.defaults[existing].value, value) || values.defaults[existing].field !== field) {
      values.defaults[existing] = entry;
    }
  }
  return values;
}

export function configurationIssues(values) {
  const issues = [];
  if (!values.requestText) issues.push({ code: 'missing_request', message: '请填写自然语言读片需求。' });
  if (!values.tendencyDecisions.some(({ selected }) => selected)) {
    issues.push({ code: 'missing_source', message: '请至少采用一条有出处的增广倾向。' });
  }
  for (const entry of values.defaults) {
    const [target, field] = defaultTarget(values, entry);
    if (!target || !['accepted', 'overridden'].includes(entry.status)
      || !validDefaultValue(entry, entry.confirmedValue) || !same(target[field], entry.confirmedValue)
      || (entry.status === 'accepted' && !same(entry.value, entry.confirmedValue))) {
      issues.push({ code: 'unresolved_default', defaultId: entry.id, message: `请逐项处理默认值「${entry.label}」。` });
    }
  }
  if (!values.defaults.some((entry) => entry.id === DEFAULT_AUGMENTATION.id)) {
    issues.push({ code: 'unresolved_default', message: '缺少增广方式的默认值决定。' });
  }
  return issues;
}
