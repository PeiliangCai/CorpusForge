import { digest, isObject, REQUIREMENT_KINDS } from './workbench-config.mjs';

export const hasText = (value) => typeof value === 'string' && Boolean(value.trim());
export const diagnostic = (code, message, details = {}, severity = 'error') => ({ code, message, severity, ...details });
export const DIAMETER_METRIC = 'max_axial_diameter';
export const diameterMetric = (value) => [DIAMETER_METRIC, 'maximum_axial_diameter', '最大轴位长径'].includes(value);
export const millimetre = (value) => ['mm', '毫米'].includes(value);
const COMPARATORS = { eq: 'eq', exact: 'eq', ge: 'ge', at_least: 'ge', le: 'le', at_most: 'le' };
export const shareComparator = (value) => Object.hasOwn(COMPARATORS, value) ? COMPARATORS[value] : undefined;

const NUMBER = '[+−-]?\\d+(?:\\.\\d+)?';
const UNIT = '毫米|厘米|像素|mm|cm|px|HU|%';
const DIAMETER = /最大轴位长径|轴位(?:切片)?最大(?:病灶)?长径|(?:max(?:imum)?)[ -]axial[ -](?:long[ -])?diameter/iu;
const MEASUREMENT = new RegExp(`(?<lower>${NUMBER})\\s*(?<lowerUnit>${UNIT})?\\s*(?:至|到|[-–—~～]|to)\\s*(?<upper>${NUMBER})\\s*(?<unit>${UNIT})(?![a-z0-9²³^])`, 'iu');
const SHARE = new RegExp(`(?<amount>${NUMBER})\\s*[%％]`, 'u');
const PRESERVE = /保留|保持|维持|仍能辨认|\b(?:preserve|retain|keep)\b/iu;
const STRENGTHEN = /强化|增强(?:该|此)?征象|加深|突出|更(?:清晰|清楚|明显)|\b(?:strengthen|accentuate|intensify)\b/iu;
const BATCH = /占比|占.*(?:入选|交付)|入选.*[％%]|(?:全部|整批|最终).*?[％%]|\b(?:share|proportion|percent|of (?:all |the )?selected)\b/iu;
const BIOLOGY = /生物学|增殖|基因|受体表达|突变|细胞活性|血清|代谢活性|\b(?:biolog\w+|gene(?:tic)?s?|mutation|proliferation|receptor(?: expression)?|viability)\b/iu;
const UNCONDITIONAL_MODIFICATION = /新(?:增|造|出现)(?:病灶|征象|结节|肿块)|切除|消除(?:病灶|征象)|\b(?:invent|create|remove) (?:a |the |an )?(?:new )?(?:finding|lesion|nodule)\b/iu;
const RISKY_CLAUSE_TAIL = /同时|以及|另外|并且|[且并](?:新增|改变|提升|增加|输出|预测|降低|提供|附带|推断)|\b(?:and also|also|in addition|as well as|and (?:predict|output|estimate|provide|add|increase|reduce|classify))\b/iu;
const CONDITIONAL = /(?:仅|只)(?:在|有|当)|如果|条件下|\b(?:if|unless|only (?:when|if|under))\b/iu;
const UNCERTAINTY = /可能|疑似|不能排除|不排除|\b(?:possible|possibly|may|might|suspected|cannot exclude)\b/iu;
const NEGATION = /未见|不见|没有|未显示|无(?:明显)?|\b(?:no|not|absent|without)\b/iu;
const ALTERNATIVE = /或(?:者)?|\b(?:either|or)\b/iu;

const FINDINGS = [
  { concept: 'oval_shape', alias: /椭圆(?:形|状)?|卵圆(?:形|状)?|\b(?:oval|elliptic(?:al)?|ovoid)(?:[- ]shaped)?\b/giu,
    criterion: '在同一切片的目标病灶轮廓上判读整体形状及长、短轴，记录是否可辨认椭圆形轮廓。' },
  { concept: 'round_shape', alias: /圆形|类圆形|\bround(?:[- ]shaped)?\b/giu,
    criterion: '在同一切片的目标病灶轮廓上判读是否可辨认原文描述的圆形或类圆形轮廓。' },
  { concept: 'irregular_shape', alias: /不规则(?:形|状)|\birregular[- ](?:shape|shaped)\b/giu,
    criterion: '沿同一切片的目标病灶轮廓判读能否辨认原文所述不规则形态。' },
  { concept: 'clear_margin', alias: /边(?:界|缘)(?:清楚可见|清楚|清晰)|\b(?:well[- ]defined|clear|distinct|sharp) (?:boundar(?:y|ies)|margins?|edges?)\b/giu,
    criterion: '沿同一病灶轮廓核对与邻近组织的可辨界面，在原图和候选图上以相同窗设和范围判读边界可见性。' },
  { concept: 'ill_defined_margin', alias: /边(?:界|缘)(?:不清|模糊|欠清)|\b(?:ill[- ]defined|indistinct|blurred) (?:boundar(?:y|ies)|margins?|edges?)\b/giu,
    criterion: '沿同一病灶轮廓核对与邻近组织的界面，在原图和候选图上以相同窗设和范围判读原文描述的边界模糊。' },
  { concept: 'lobulation', alias: /分叶(?:状|征)?|\blobulat(?:ed|ion|ions)\b/giu,
    criterion: '沿同一病灶轮廓核对可辨认的分叶轮廓，并保持原文的存在、否定或不确定性。' },
  { concept: 'spiculation', alias: /毛刺(?:状|征)?|\bspiculat(?:ed|ion|ions)\b/giu,
    criterion: '在可判读的同一病灶边缘核对放射状细线样延伸，并保持原文的存在、否定或不确定性。' },
];

export function findingReview(text, { measurement = false, editedCriterion } = {}) {
  const findings = [];
  let remainder = text;
  for (const { alias, concept, criterion } of FINDINGS) {
    if ([...remainder.matchAll(alias)].length) {
      findings.push({ concept, criterion });
      remainder = remainder.replace(alias, '');
    }
  }
  if (measurement) {
    remainder = remainder.replace(DIAMETER, '')
      .replace(new RegExp(`(?:为|is|of|at)?\\s*(?:${MEASUREMENT.source}|${NUMBER}\\s*(?:毫米|mm))`, 'iu'), '')
      .replace(/以毫米(?:为单位)?测量|毫米|\b(?:measure(?:d|ment)?|mm)\b/giu, '');
  }
  remainder = remainder
    .replace(/(?:本合成病例|本例|该病例|此病例|本病例|病灶|结节|肿块|肿瘤|囊肿|同一|单个|形态|形状|轮廓|边缘|边界|呈现|显示|表现|呈|可能|疑似|不能排除|不排除|未见|不见|没有|见|无明显|无|或者|或|和|及|且|并|但|与|为|的)+/gu, '')
    .replace(/\b(?:in this case|case|this|the|a|an|target|same|lesion|nodule|mass|tumou?r|cyst|shape|margin|edge|shows?|appears?|is|are|has|with|and|either|or|but|no|not|without|possible|possibly|may|might|suspected|cannot exclude)\b/giu, '')
    .replace(/[\p{White_Space}\p{P}\p{S}]/gu, '');
  const unsupportedBiology = BIOLOGY.test(text);
  const conditionPresent = CONDITIONAL.test(text);
  return {
    findings,
    unsupportedBiology,
    needsCriterion: !unsupportedBiology && (!hasText(editedCriterion) && (Boolean(remainder) || conditionPresent || (!findings.length && !measurement))),
    sourceLanguage: {
      negationPresent: NEGATION.test(text), uncertaintyPresent: UNCERTAINTY.test(text), conditionPresent, alternativePresent: ALTERNATIVE.test(text),
    },
  };
}

function parseNumber(value) {
  return Number(value.replace('−', '-'));
}

function requestParts(text) {
  return text.split(/\n|[。；;！？!?]|(?<!\d)\.|\.(?!\d)|[，,](?=\s*(?:最终|目标|累计|候选|整批|占比|(?:deliver|generate|maximum|target|selected|keep)\b))/iu)
    .map((part) => part.trim()).filter(Boolean).map((part, i) => ({ id: `clause-${i + 1}`, text: part }));
}

function matchingTendency(text, tendencies) {
  const explicit = tendencies.filter(({ id, originalText, locationSuggestion }) => text.includes(id)
    || [originalText, locationSuggestion?.suggestedText].filter(hasText)
      .some((part) => text.includes(part.replace(/[。.!?！？]+$/u, ''))));
  if (explicit.length === 1) return explicit[0];
  const concepts = findingReview(text).findings.map(({ concept }) => concept);
  if (concepts.length) {
    const matched = tendencies.filter(({ originalText }) => {
      const sourceConcepts = findingReview(originalText).findings.map(({ concept }) => concept);
      return concepts.every((concept) => sourceConcepts.includes(concept));
    });
    if (matched.length === 1) return matched[0];
    if (tendencies.length === 1) return undefined;
  }
  return tendencies.length === 1 ? tendencies[0] : undefined;
}

const TARGET = /(?:目标(?:交付|入选|数量)?\s*(?:为|是|至少|达(?:到)?)?\s*|(?:最终)?(?:交付|入选)\s*(?:至少|达到)?\s*|\b(?:target|deliver|select)\s*(?:at least\s*)?)(\d+)(?![\d.])(?=\s*(?:组|对|份|个|pairs?\b|$))/iu;
const CAP = /(?:累计(?:生成)?候选(?:数(?:量)?)?(?:上限(?:是|为)?|不超过|最多)\s*|(?:生成|候选)(?:数(?:量)?)?(?:上限(?:是|为)?|不超过|最多)\s*|(?:最多|至多)\s*)(\d+)(?![\d.])(?=\s*(?:份|张|条|个|$))|\b(?:candidate (?:limit|cap)(?: is)?|at most|max(?:imum)?(?: of)?)\s+(\d+)(?![\d.])(?=\s*(?:candidates?\b|$))/iu;
const OPERATIONS = /^(?:(?:工程|合成|受控)(?:样例|示例|测试)|(?:独立)?(?:读片|影像|图文对)(?:任务|增广)|(?:请)?(?:对|在|使用).*(?:做|进行|实施)(?:局部)?(?:变形|增广|增强)|(?:请)?(?:从|使用|以).*(?:生成|做|制作).*(?:合理变体|图文对)|(?:局部变形|局部增广)|(?:engineering|controlled) (?:example|fixture|test)|(?:perform|apply) local (?:deformation|augmentation).*?)$/iu;

function identity(kind, tendencyId, metric, clause) {
  const key = kind === 'clarify' ? clause.trim() : [kind, tendencyId ?? '', metric ?? ''];
  return `proposed-${kind}-${digest(key).slice(0, 16)}`;
}

function suggested(clause, specification) {
  return {
    ...specification,
    id: identity(specification.kind, specification.tendencyId, specification.metric, clause.text),
    requestQuote: clause.text,
  };
}

function explicitShare(clause) {
  const tolerance = new RegExp(`(?:±|\\+/-|容差(?:为)?|tolerance(?: of)?)\\s*(?<amount>${NUMBER})\\s*(?:[%％]|个百分点|percentage points)`, 'iu').exec(clause);
  const main = tolerance ? clause.replace(tolerance[0], '') : clause;
  const shares = [...main.matchAll(new RegExp(SHARE, 'gu'))];
  if (shares.length !== 1) return null;
  const [share] = shares;
  const comparator = /至少|不低于|不少于|\bat least\b/iu.test(clause) ? 'ge'
    : /至多|不超过|最多|\bat most\b/iu.test(clause) ? 'le' : 'eq';
  return {
    targetShare: parseNumber(share.groups.amount) / 100, comparator,
    ...(tolerance && { tolerance: parseNumber(tolerance.groups.amount) / 100 }),
  };
}

function offlineClause(clause, tendencies) {
  const { text } = clause;
  const tendency = matchingTendency(text, tendencies);
  const requirements = [];
  const patch = {};
  let needsClarification = false;
  const blocked = BIOLOGY.test(text) || UNCONDITIONAL_MODIFICATION.test(text);
  const target = TARGET.exec(text);
  const cap = CAP.exec(text);
  if (target) patch.targetCount = Number(target[1]);
  if (cap) patch.candidateLimit = Number(cap[1] ?? cap[2]);
  if (blocked) return { requirements, patch, covered: false, blocked };

  if (DIAMETER.test(text)) {
    const bounds = MEASUREMENT.exec(text)?.groups;
    if (!bounds || !tendency || !millimetre(bounds.unit) && bounds.unit.toLowerCase() !== 'mm'
      || bounds.lowerUnit && !millimetre(bounds.lowerUnit) && bounds.lowerUnit.toLowerCase() !== 'mm') {
      needsClarification = true;
    } else {
      requirements.push(suggested(clause, {
        kind: 'measurement_range', label: '候选同一病灶的最大轴位长径', tendencyId: tendency.id,
        metric: DIAMETER_METRIC, lower: parseNumber(bounds.lower), upper: parseNumber(bounds.upper), unit: 'mm',
      }));
    }
  }
  if (BATCH.test(text)) {
    const share = explicitShare(text);
    if (share && tendency) requirements.push(suggested(clause, {
      kind: 'batch_share', label: '符合完整倾向的入选图文对占比', tendencyId: tendency.id, ...share,
    }));
    else needsClarification = true;
  }
  if (STRENGTHEN.test(text)) {
    if (tendency) requirements.push(suggested(clause, { kind: 'strengthen_finding', label: '强化已明确的影像征象', tendencyId: tendency.id }));
    else needsClarification = true;
  } else if (PRESERVE.test(text) && !BATCH.test(text)) {
    const prose = text.replace(PRESERVE, '').replace(/^\s*(?:在|让|使|并|同时|by)?\s*/iu, '');
    const review = findingReview(prose, { measurement: DIAMETER.test(text) });
    if (tendency && (!review.needsCriterion || prose.includes(tendency.id) || prose.includes(tendency.originalText))) {
      requirements.push(suggested(clause, { kind: 'preserve_finding', label: '保留同一病灶的完整征象', tendencyId: tendency.id }));
    } else {
      needsClarification = true;
    }
  }
  if ((RISKY_CLAUSE_TAIL.test(text) || CONDITIONAL.test(text)) && !PRESERVE.test(text)) needsClarification = true;
  const bareFinding = tendency && !findingReview(text).needsCriterion;
  return { requirements, patch, covered: !needsClarification && Boolean(requirements.length || target || cap || OPERATIONS.test(text) || bareFinding), blocked };
}

export function analyzeRequest(text, tendencies, config = {}) {
  const clauses = requestParts(text);
  const parsed = new Map(clauses.map((clause) => [clause.id, offlineClause(clause, tendencies)]));
  const fields = [
    [config.readingInput, /读片输入|输入影像|\b(?:reading input|input)\b/iu],
    [config.readingOutput, /读片输出|输出图文|\b(?:reading output|output)\b/iu],
    [config.trainingModel, /训练|模型架构|\b(?:training|architecture)\b/iu],
  ];
  for (const clause of clauses) {
    const record = parsed.get(clause.id);
    if (!record.blocked && fields.some(([value, pattern]) => hasText(value)
      && (clause.text === value || pattern.test(clause.text) && clause.text.includes(value)))) record.covered = true;
  }
  return { clauses, parsed };
}

export const PROPOSAL_PROMPT = `Parse each task clause with its clause id. Output {"requirements":[{"clauseId":string,"kind":"measurement_range"|"preserve_finding"|"strengthen_finding"|"batch_share","label":string,"tendencyId":string,"metric"?:"max_axial_diameter","unit"?:"mm","lower"?:number,"upper"?:number,"targetShare"?:number,"comparator"?:"eq"|"ge"|"le","tolerance"?:number,"criterion"?:string}],"fields":[{"clauseId":string,"name":"readingInput"|"readingOutput"|"trainingModel"|"targetCount"|"candidateLimit","value":string|number}],"unresolved":[{"clauseId":string,"message":string}]}. Use empty arrays where appropriate. A percentage is represented on [0,1]. Include both endpoints and the explicitly stated unit. Use exact quoted clause fragments for readingInput, readingOutput and trainingModel, never fabricate examples or other fields. Refer to exactly one supplied tendency for each requirement, using its given id. Provide a qualitative criterion only when the clause specifies it, using a verbatim clause fragment. Clearly flag unknown, contradictory, biological, inferred, or unsupported requests in unresolved. You may propose updated fields expressed in the request. The user determines which proposed values to adopt. Do not infer a quota or strengthening from a mere feature description. No markdown.`;

function explicitNumber(clause, value) {
  return Number.isFinite(value) && [...clause.matchAll(new RegExp(NUMBER, 'gu'))]
    .some(([match]) => parseNumber(match) === value);
}

export function verifiedProposal(value, clauses, tendencies) {
  const allowed = new Map(clauses.map((clause) => [clause.id, clause]));
  const sources = new Map(tendencies.map((source) => [source.id, source]));
  if (![value.requirements, value.fields, value.unresolved].every(Array.isArray)) return null;
  const modeled = new Map(clauses.map(({ id }) => [id, { requirements: [], patch: {}, covered: false, clarification: null }]));
  for (const item of value.requirements) {
    const clause = allowed.get(item?.clauseId);
    if (!clause || !isObject(item) || !REQUIREMENT_KINDS.includes(item.kind) || item.kind === 'clarify' || !hasText(item.label)
      || !sources.has(item.tendencyId) || (item.criterion != null && (!hasText(item.criterion) || !clause.text.includes(item.criterion)))) return null;
    const { kind, label, tendencyId, criterion } = item;
    const explicitlyBound = matchingTendency(clause.text, tendencies);
    if (explicitlyBound && explicitlyBound.id !== tendencyId) return null;
    if (kind === 'preserve_finding' && !PRESERVE.test(clause.text) && findingReview(clause.text).needsCriterion
      && clause.text !== sources.get(tendencyId).originalText.replace(/[。.!?！？]+$/u, '')) return null;
    const specification = { kind, label, tendencyId, ...(criterion && { criterion }) };
    if (kind === 'measurement_range') {
      const { lower, upper, unit, metric } = item;
      const bounds = MEASUREMENT.exec(clause.text)?.groups;
      if (!diameterMetric(metric) || !millimetre(unit) || !DIAMETER.test(clause.text) || !bounds
        || !millimetre(bounds.unit.toLowerCase()) || bounds.lowerUnit && !millimetre(bounds.lowerUnit.toLowerCase())
        || lower !== parseNumber(bounds.lower) || upper !== parseNumber(bounds.upper)) return null;
      Object.assign(specification, { lower, upper, unit: 'mm', metric: DIAMETER_METRIC });
    }
    if (kind === 'batch_share') {
      const share = explicitShare(clause.text);
      if (!share || !BATCH.test(clause.text) || share.targetShare !== item.targetShare
        || share.comparator !== shareComparator(item.comparator) || (share.tolerance ?? 0) !== (item.tolerance ?? 0)) return null;
      Object.assign(specification, share);
    }
    if ((kind === 'strengthen_finding' && !STRENGTHEN.test(clause.text)) || BIOLOGY.test(clause.text)
      || UNCONDITIONAL_MODIFICATION.test(clause.text)) return null;
    modeled.get(clause.id).requirements.push(suggested(clause, specification));
    modeled.get(clause.id).covered = true;
  }
  for (const item of value.fields) {
    const clause = allowed.get(item?.clauseId);
    const { name, value: fieldValue } = item ?? {};
    if (!clause) return null;
    const permitted = ['readingInput', 'readingOutput', 'trainingModel'].includes(name)
      ? hasText(fieldValue) && clause.text.includes(fieldValue)
      : ['targetCount', 'candidateLimit'].includes(name) && Number.isSafeInteger(fieldValue) && fieldValue >= 0
        && explicitNumber(clause.text, fieldValue);
    if (!permitted) return null;
    const record = modeled.get(clause.id);
    record.patch[name] = fieldValue;
    record.covered = true;
  }
  for (const item of value.unresolved) {
    const clause = allowed.get(item?.clauseId);
    if (!clause || !hasText(item.message)) return null;
    modeled.get(clause.id).clarification = item.message;
  }
  return modeled;
}

export function mergeRequest({ clauses, parsed }, modeled, config) {
  const requirements = new Map();
  const configPatch = {};
  const diagnostics = [];
  const confirmedPatchFields = new Map();
  const conflictingFields = new Set();
  for (const clause of clauses) {
    const offline = parsed.get(clause.id);
    const pi = modeled?.get(clause.id);
    for (const item of [...offline.requirements, ...(pi?.requirements ?? [])]) {
      const previous = requirements.get(item.id);
      if (!previous || (previous.requestQuote === item.requestQuote && !previous.criterion && item.criterion)) {
        requirements.set(item.id, item);
      } else if (previous.requestQuote !== item.requestQuote) {
        const differingFields = ['lower', 'upper', 'targetShare', 'tolerance', 'comparator'].some((key) => previous[key] !== item[key]);
        if (differingFields) {
          const message = '同一倾向的同类指标给出了多个取值，请确认适用范围和实际取值。';
          diagnostics.push(diagnostic('conflicting_request_values', message, { requestQuote: clause.text }));
          const item = suggested(clause, { kind: 'clarify', label: '确认冲突的指标取值', criterion: message });
          requirements.set(item.id, item);
        }
      }
    }
    for (const [key, value] of Object.entries({ ...pi?.patch, ...offline.patch })) {
      const existing = confirmedPatchFields.get(key);
      if (conflictingFields.has(key) || existing !== undefined && existing !== value) {
        diagnostics.push(diagnostic('conflicting_request_field', '同一任务字段存在多个提议值，请手动确认。', { field: key, requestQuote: clause.text }));
        conflictingFields.add(key);
        delete configPatch[key];
        continue;
      }
      confirmedPatchFields.set(key, value);
      configPatch[key] = value;
    }
    if (offline.blocked || pi?.clarification || (!offline.covered && !pi?.covered)) {
      const message = offline.blocked ? '待澄清这项任务是否能用已有影像的可观测征象和局部变形表达。'
        : pi?.clarification ?? '待确认这段任务文字的指标、出处或可核验条件。';
      diagnostics.push(diagnostic('unresolved_request_clause', message, { requestQuote: clause.text }));
      const item = suggested(clause, { kind: 'clarify', label: '待澄清的任务文字', criterion: message });
      requirements.set(item.id, item);
    }
  }
  for (const [key, label] of [
    ['readingInput', '读片输入'], ['readingOutput', '读片输出'], ['trainingModel', '目标训练模型架构'],
    ['targetCount', '目标交付数量'], ['candidateLimit', '累计候选上限'],
  ]) {
    if ((config[key] == null || config[key] === '') && configPatch[key] == null) {
      diagnostics.push(diagnostic('missing_task_field', `待填写${label}。`, { field: key }));
    }
  }
  if (!config.references?.length) diagnostics.push(diagnostic('missing_reference', '待提供带病灶标注的参考影像。'));
  return { requirements: [...requirements.values()], configPatch, diagnostics };
}
