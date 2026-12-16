import { createHash } from 'node:crypto';

export const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
export const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
export const nonempty = value => typeof value === 'string' && value.trim().length > 0;
export const SHA256 = /^[a-f0-9]{64}$/u;
export const hasEngineeringMarker = value => nonempty(value) && /fixture|example|demo|(?:^|[-_ ])test(?:$|[-_ ])|synthetic|示例|测试|样例|合成/iu.test(value);

const descriptors = [
  ['形态', /形态|形状|椭圆|圆形|不规则|分叶|棘状|毛刺|\bmorpholog\w*\b|\bshap\w*\b|\b(?:round|oval|ovoid|irregular|lobulat\w*|spiculat\w*)\b/iu],
  ['大小', /大小|尺寸|直径|径线|长径|短径|体积|毫米|厘米|\b(?:size|diameter|volume|dimensions?|mm|cm)\b/iu],
  ['边界', /边界|边缘|界面|轮廓|毛刺|\b(?:margin|border|boundary|contour|spiculat)\w*\b|\b(?:well|ill)[ -]defined\b/iu],
  ['内部组织特征', /内部组织|内部结构|内部|坏死|钙化|密度|信号|强化|回声|空洞|纹理|出血|囊性|\b(?:necros|calcif|attenuat|densit|signal|enhance|echogen|heterogen|homogen|texture|cavit|hemorrha|cystic)\w*\b/iu],
  ['周围组织关系', /周围组织|解剖关系|邻近|紧邻|贴近|毗邻|累及|侵犯|相连|包绕|浸润|\b(?:adjacen|abut|inva|infiltrat|encas|surround)\w*\b|\bsurrounding tissue\b/iu],
  ['生物学特征', /生物学|增殖|代谢|恶性|良性|分级|转移|侵袭性|生长速度|\b(?:biolog|proliferat|metabol|malignan|benign|metasta|aggressiv|growth)\w*\b/iu],
];

export function tendencyTags(text, labels = []) {
  const subject = [text, ...labels].join('\n');
  return [...new Set([...labels.map(label => label.trim()).filter(Boolean),
    ...descriptors.filter(([, pattern]) => pattern.test(subject)).map(([tag]) => tag)])];
}

const chineseSite = '(?:[左右](?:肺(?:上叶|中叶|下叶|尖|门)?|乳腺|肾(?:上极|下极)?|甲状腺(?:叶)?|半球|额叶|颞叶|顶叶|枕叶)|肝(?:左叶|右叶)|[左右]肝叶)';
const englishSite = '(?:left|right) (?:upper|middle|lower) (?:lung )?lobe';
const explicitCaseLocation = [
  new RegExp(`^\\s*(?:在)?(?:本例|该病例|此病例|本病例|病例\\s*\\d+)[，,\\s]*(?:的|位于|在|于)?\\s*(?<location>${chineseSite})(?:的)?\\s*(?<target>结节|病灶|肿块|肿瘤|囊肿)(?<rest>[^\\n]+)$`, 'u'),
  new RegExp(`^\\s*In this case,?\\s+(?:the|a) (?<location>${englishSite}) (?<target>nodule|lesion|mass|tumou?r|cyst)(?<rest>[^\\n]+)$`, 'iu'),
  new RegExp(`^\\s*In this case,?\\s+(?:the|a) (?<target>nodule|lesion|mass|tumou?r|cyst) in the (?<location>${englishSite})(?<rest>[^\\n]+)$`, 'iu'),
];
const specificSite = new RegExp(`${chineseSite}|${englishSite}`, 'iu');
const caseReference = /本例|该病例|此病例|本病例|病例\s*\d+|\b(?:this case|case\s+\d+)\b/iu;
const uncertainty = /可能|疑似|不确定|考虑|倾向于|(?:不|未|无法|不能)排除|\b(?:may|might|possibly|suspected|uncertain)\b|\b(?:cannot|can not|can['’]t) exclude\b/iu;
const anatomy = /周围|邻近|紧邻|毗邻|贴近|接触|关系|之间|相连|包绕|侵犯|累及|浸润|头侧|尾侧|内侧|外侧|向[左右上下]|方向|沿(?:着)?|\b(?:abut|adjacen|inva|infiltrat|encas|surround|contact|distanc|direction|medial|lateral)\w*\b|\b(?:between|along|arising from|close to)\b/iu;
const assumption = /仅[在于当]|只[在于有当]|如果|条件下|未见|未显示|没有|无明显|并无|并未|并不|不呈|不是|\b(?:only (?:if|in|when|under)|absence of|no|not|without|if|unless)\b/iu;

export function suggestLocation(text, context) {
  if (!specificSite.test(text)) return null;
  const caseSpecific = caseReference.test(text);
  const relatedText = [text, context.before, context.after, context.text, context.applicability?.original_wording, context.assertion?.original_wording,
    ...context.fragments.map(fragment => fragment.exact_quote)].filter(Boolean).join('\n');
  const relationUnclear = anatomy.test(relatedText) || uncertainty.test(relatedText) || assumption.test(relatedText) ||
    context.applicability?.status === 'specified' || ['negated', 'uncertain', 'conditional', 'comparative'].includes(context.assertion?.value);
  if (!caseSpecific && !relationUnclear) return null;
  const match = explicitCaseLocation.map(pattern => pattern.exec(text)).find(Boolean);
  const fields = { originalText: text, location: match?.groups.location ?? null, applied: false };
  if (relationUnclear || context.status === 'needs_context' || !match || specificSite.test(match.groups.rest)) {
    return { ...fields, status: 'clarification_required', suggestedText: null, reason: '需确认位置是否涉及征象、适用条件或与周围组织的关系。' };
  }
  const target = match.groups.target.replace(/^[a-z]/u, letter => letter.toUpperCase());
  return { ...fields, status: 'proposed', suggestedText: target + match.groups.rest, reason: '句首位置明确用于描述本病例，可编辑为通用表述。' };
}

function jsonCopy(value) {
  try {
    return JSON.parse(JSON.stringify(value));
  } catch {
    throw new TypeError('原始出处和语境必须可以保存为 JSON。');
  }
}

function canonicalCopy(value) {
  return JSON.parse(JSON.stringify(value, (_key, item) => object(item)
    ? Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]])) : item));
}

function suppliedObservation(value) {
  if (object(value)) return jsonCopy(value);
  if (nonempty(value)) return { value, status: 'provided', evidence: [] };
  return { value: null, status: 'unknown', evidence: [] };
}

function suppliedApplicability(value) {
  if (object(value)) return jsonCopy(value);
  if (nonempty(value)) return { status: 'specified', original_wording: value, evidence: [] };
  return { status: 'unknown', original_wording: '', evidence: [] };
}

export function makeManualTendency({ sourceType, text, sourceRef, context, tags = [], fixture = false, controlledFixture = false, origin,
  diseaseOrLesion, cancer, modality, sequenceOrPhase, applicability, assertion } = {}) {
  if (!['doctor', 'user'].includes(sourceType)) throw new TypeError('人工倾向来源必须是 doctor 或 user。');
  if (!nonempty(text)) throw new TypeError('请提供一条完整原文。');
  if (!Array.isArray(tags) || !tags.every(nonempty)) throw new TypeError('标签必须是非空文字数组。');
  if (nonempty(sourceRef)) sourceRef = { locator: sourceRef, uri: null };
  if (!object(sourceRef)) throw new TypeError('请提供可定位到医生交流或用户提交记录的出处。');
  const reference = jsonCopy(sourceRef);
  const locator = [reference.locator, reference.description, reference.label, reference.title, reference.uri, reference.url].find(nonempty);
  if (!locator) throw new TypeError('请提供可定位到医生交流或用户提交记录的出处。');
  const uri = [reference.uri, reference.url].find(nonempty) ?? null;
  const boundSource = { ...reference, uri, locator };
  if (context !== undefined && typeof context !== 'string' && !object(context)) throw new TypeError('语境必须是文字或对象。');
  const supplied = typeof context === 'string' ? { text: context } : (context ? jsonCopy(context) : {});
  if (supplied.fragments !== undefined && (!Array.isArray(supplied.fragments) || !supplied.fragments.every(fragment => object(fragment) && nonempty(fragment.exact_quote)))) {
    throw new TypeError('语境片段必须包含原文。');
  }
  const normalizedContext = {
    status: context ? 'provided' : 'not_provided', fragments: [], ...supplied,
    diseaseOrLesion: suppliedObservation(diseaseOrLesion ?? cancer ?? supplied.diseaseOrLesion ?? supplied.cancer),
    modality: suppliedObservation(modality ?? supplied.modality),
    sequenceOrPhase: suppliedObservation(sequenceOrPhase ?? supplied.sequenceOrPhase),
    applicability: suppliedApplicability(applicability ?? supplied.applicability),
    assertion: jsonCopy(assertion ?? supplied.assertion ?? { value: 'unknown', original_wording: '', evidence: [] }),
  };
  const sourceOrigin = nonempty(origin) ? origin : (nonempty(reference.origin) ? reference.origin : 'manual_entry');
  const isControlled = controlledFixture === true || reference.controlledFixture === true || reference.controlled_fixture === true;
  const isFixture = fixture === true || reference.fixture === true;
  const engineeringOnly = isFixture || isControlled || hasEngineeringMarker(sourceOrigin);
  return {
    id: `tendency-${digest([sourceType, canonicalCopy(boundSource), text, canonicalCopy(normalizedContext)])}`,
    sourceType, sourceRef: boundSource, originalText: text, context: normalizedContext, tags: tendencyTags(text, tags), role: 'primary_candidate',
    provenance: { origin: sourceOrigin, fixture: isFixture, controlledFixture: isControlled, engineeringOnly, coverageStatus: null },
    approval: { medicalQualityApproved: false, text: 'unconfirmed', image: 'unconfirmed', historicalReviews: [] },
    figures: { status: 'not_checked', declaredStatus: 'not_checked', paired: [], proposedFigureIds: [] },
    locationSuggestion: suggestLocation(text, normalizedContext),
  };
}
