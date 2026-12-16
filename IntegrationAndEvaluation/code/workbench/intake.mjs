import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { makeManualTendency } from '../../../ConstraintModelingAgent/code/src/evidence-tendency.mjs';
import { analyzeRequest, mergeRequest } from '../../../ConstraintModelingAgent/code/src/modeling-request.mjs';
import { canonicalJson, initialValues, isObject, requiredText, requireRevision, updateValues, WorkbenchError } from '../../../ConstraintModelingAgent/code/src/workbench-config.mjs';
import { bindReference, colonDraftDefaults, colonFindingKey, colonMaterialId, startMaterialCatalog } from './intake-materials.mjs';
import { callT1, openT1, proxyT1, readBody, t1Failure, t1Id, t1Status } from './intake-t1.mjs';

const intakePath = '/api/workflow/intake';
const t1Path = '/api/workflow/t1';
const taskPath = /^\/api\/workflow\/intake\/tasks\/([A-Za-z0-9_-]{1,160})\/(excerpt|retained-package|prepare|bind)$/u;
const med03Preset = 'med03-report-size';
const med03Artifact = new URL('../evidence/task-integration/t1-med03-excerpt.json', import.meta.url);
const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex');
const same = (left, right) => canonicalJson(left) === canonicalJson(right);
const measurementText = '同一病灶最大轴位长径，毫米。';
const measurementDefinition = '同一轴位上的同一病灶轮廓前景像素中心按行列物理间距计算最远欧氏距离。';

function fail(status, code, message, details) {
  throw new WorkbenchError(status, code, message, details);
}

function check(condition, code, message) {
  if (!condition) fail(422, code, message);
}

function json(response, status, payload) {
  response.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  response.end(JSON.stringify(payload));
}

function hasOnly(input, fields) {
  return isObject(input) && Object.keys(input).every(key => fields.includes(key));
}

async function jsonBody(request) {
  if (request.headers['content-type']?.split(';')[0].trim().toLowerCase() !== 'application/json') fail(415, 'json_required', '请以 JSON 提交。');
  const bytes = await readBody(request, 32_768);
  let value;
  try { value = JSON.parse(bytes); }
  catch { fail(400, 'invalid_json', 'JSON 请求格式有误。'); }
  check(isObject(value), 'json_object_required', 'JSON 请求必须为对象。');
  return value;
}

async function upstreamBytes(response, limit) {
  if (Number(response.headers.get('content-length')) > limit) {
    await response.body?.cancel();
    fail(413, 't1_response_too_large', 'T1 文件超过可接入的大小。');
  }
  let length = 0;
  const chunks = [];
  if (!response.body) fail(502, 't1_response_invalid', 'T1 返回的内容为空。');
  for await (const chunk of response.body) {
    if ((length += chunk.length) > limit) fail(413, 't1_response_too_large', 'T1 文件超过可接入的大小。');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

async function readPreset() {
  const artifact = JSON.parse(await readFile(med03Artifact, 'utf8'));
  const { document_id: paperId, physical_page: physicalPage, original_text: originalText, citation,
    file_sha256: fileSha256, text_version, source_ir_sha256: sourceIrSha256, fragments } = artifact;
  const selection = { text_version, physical_page: physicalPage,
    fragments: fragments.map(({ block_id, exact_quote, occurrence }) => ({ block_id, exact_quote, occurrence })) };
  return { selection, sourceIrSha256, view: { id: med03Preset, paperId, physicalPage, printedPage: 23,
    label: 'MED03 · CT 报告中的病灶大小', originalText, citation, fileSha256 } };
}

function presetMatch(preset, excerpt) {
  return excerpt.document_id === preset.view.paperId && excerpt.physical_page === preset.view.physicalPage
    && excerpt.text_version === preset.selection.text_version && excerpt.file_sha256 === preset.view.fileSha256
    && excerpt.source_ir_sha256 === preset.sourceIrSha256 && excerpt.original_text === preset.view.originalText;
}

async function importExcerpt(t1, workbench, taskId, input, preset) {
  check(hasOnly(input, ['revision', 'presetId', 'paperId', 'selection']), 'invalid_source_excerpt_selection', '请选择论文和定位原句。');
  const revision = requireRevision(input.revision);
  const usePreset = input.presetId !== undefined;
  if (usePreset && !preset) fail(503, 'source_excerpt_preset_unavailable', '当前无法读取已登记的 MED03 原句。');
  if (usePreset) check(input.presetId === med03Preset && input.paperId === undefined && input.selection === undefined,
    'invalid_source_excerpt_preset', '请选择已登记的文献原句。');
  const paperId = usePreset ? preset.view.paperId : input.paperId;
  const selection = usePreset ? preset.selection : input.selection;
  check(t1Id(paperId) && isObject(selection), 'invalid_source_excerpt_selection', '请选择论文、物理页和准确原句。');
  workbench.task(taskId);
  const response = await callT1(t1, `/api/workbench/papers/${paperId}/source-excerpts`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(selection),
  });
  if (!response.ok) throw await t1Failure(response, 'T1 无法定位所选原句。');
  const bytes = await upstreamBytes(response, 128 * 1024);
  if (usePreset) {
    let excerpt;
    try { excerpt = JSON.parse(bytes); }
    catch { fail(502, 't1_response_invalid', '无法读取 T1 返回的文献原句。'); }
    if (!isObject(excerpt) || !presetMatch(preset, excerpt)) fail(409, 'source_excerpt_preset_changed', 'T1 当前论文或定位与已登记的 MED03 原句不同。');
  }
  const excerptSha256 = sha256(bytes);
  const imported = () => {
    const task = workbench.task(taskId);
    return task.imports.some(({ source_digest }) => source_digest === excerptSha256) ? task : null;
  };
  const existing = imported();
  if (existing) return existing;
  try { return await workbench.importSourceExcerpt(taskId, { revision, documentId: paperId, selection, excerptSha256 }); }
  catch (error) {
    if (error.code === 'stale_revision') {
      const retry = imported();
      if (retry) return retry;
    }
    throw error;
  }
}

async function importRetained(t1, workbench, taskId, input) {
  const references = [['runs', input.runId], ['batches', input.batchId]].filter(([, id]) => id !== undefined);
  check(hasOnly(input, ['revision', 'runId', 'batchId']) && references.length === 1 && t1Id(references[0][1]),
    'invalid_retained_source', '请选一个 T1 运行或批次的保留包。');
  const revision = requireRevision(input.revision);
  workbench.task(taskId);
  const [[resource, id]] = references;
  const response = await callT1(t1, `/api/workbench/${resource}/${id}/exports/retained_package`);
  if (!response.ok) throw await t1Failure(response, 'T1 无法导出当前保留包，请核对结果状态和保留条目。');
  const bytes = await upstreamBytes(response, 128 * 1024 * 1024);
  return workbench.importEvidence(taskId, revision, `t1-${id}-retained_package.tar.gz`, bytes, `${resource}/${id}`);
}

function measurementValues(input) {
  const { lower = colonDraftDefaults.lower, upper = colonDraftDefaults.upper,
    targetCount = colonDraftDefaults.targetCount, candidateLimit = colonDraftDefaults.candidateLimit } = input;
  check(Number.isFinite(lower) && Number.isFinite(upper) && lower >= 0 && upper >= lower
    && Number.isSafeInteger(targetCount) && targetCount > 0 && Number.isSafeInteger(candidateLimit) && candidateLimit > 0,
  'invalid_colon_draft_values', '毫米区间须为两个按序的非负数，交付与候选数量须为正整数。');
  return { lower, upper, targetCount, candidateLimit };
}

function preparePublicDraft(workbench, taskId, input, catalog, preset) {
  check(hasOnly(input, ['revision', 'materialId', 'actor', 'sourceId', 'lower', 'upper', 'targetCount', 'candidateLimit'])
    && input.materialId === colonMaterialId, 'invalid_public_draft', '请选择已登记的公开结肠 CT 草稿。');
  if (!preset) fail(503, 'source_excerpt_preset_unavailable', '当前无法读取已登记的 MED03 原句。');
  const revision = requireRevision(input.revision), actor = requiredText(input.actor, '操作者署名');
  check(actor.length <= 160, 'invalid_actor', '操作者署名过长。');
  const values = measurementValues(input);
  const entry = catalog.get(input.materialId);
  const detail = workbench.task(taskId);
  check(detail.task.mode === 'real', 'public_draft_real_task_required', '公开结肠 CT 素材适用于真实任务。');
  const literature = detail.background.find(item => (input.sourceId === undefined || item.id === input.sourceId) && presetMatch(preset, {
    document_id: item.sourceRef?.documentId, physical_page: item.sourceRef?.physicalPage, text_version: item.sourceRef?.textVersion,
    source_ir_sha256: item.sourceRef?.sourceIrSha256, file_sha256: item.sourceRef?.fileSha256, original_text: item.originalText,
  }));
  check(Boolean(literature), 'public_draft_excerpt_required', '请先将 MED03 的病灶大小报告字段原句导入本任务。');
  const tendency = makeManualTendency({ sourceType: 'user', text: measurementText,
    sourceRef: { locator: 'MSD Task10_Colon 样本 colon_219 的本机开发测量要求', submitted_by: actor,
      public_material_registry: entry.view.sourceUri, measurement_definition: measurementDefinition, measurement_specification: values,
      report_field_evidence_id: literature.id, report_field_excerpt_sha256: literature.sourceRef.excerptSha256 },
    modality: 'CT', diseaseOrLesion: '结肠肿瘤', sequenceOrPhase: '单张轴位切片' });
  const { id: referenceId, lesions: [{ id: lesionId }] } = entry.view.reference;
  const reference = bindReference(entry, { referenceId, lesionId, observations: [{ tendencyId: tendency.id, findingKey: colonFindingKey }] });
  const fmt = value => value.toLocaleString('en-US', { useGrouping: false, maximumSignificantDigits: 21 });
  const requestText = `候选同一病灶最大轴位长径为 ${fmt(values.lower)} 至 ${fmt(values.upper)} 毫米。目标交付 ${values.targetCount} 组图文对。累计候选上限 ${values.candidateLimit}。`;
  const basePatch = { requestText, readingInput: '公开单张轴位结肠 CT 及同层病灶标注', readingOutput: 'measurement',
    trainingModel: '本机开发用途，独立训练模型待指定', targetCount: values.targetCount, candidateLimit: values.candidateLimit,
    references: [reference], tendencyDecisions: [{ tendencyId: tendency.id, selected: true }] };
  const proposal = mergeRequest(analyzeRequest(requestText, [tendency], basePatch), null, basePatch);
  check(proposal.requirements.length === 1 && proposal.requirements[0].kind === 'measurement_range',
    'invalid_colon_draft_values', '当前区间无法表示为 T2 支持的毫米测量指标。');
  const patch = { ...basePatch, requirements: proposal.requirements };
  const alreadyPrepared = detail.tendencies.some(item => item.id === tendency.id) && Object.keys(patch).every(key => key === 'tendencyDecisions'
    ? detail.config.tendencyDecisions.some(item => item.tendencyId === tendency.id && item.selected && !item.applyRewrite)
    : same(detail.config[key], patch[key]));
  if (alreadyPrepared) return detail;
  return workbench.changeDraft(taskId, revision, content => {
    const blank = updateValues(initialValues(), {}, content.tendencies);
    if (detail.history.some(item => item.confirmation_id) || detail.runs.length || !same(content.values, blank)
      || content.proposalConflicts?.length || content.previousProposal || content.feedbackReports.length) {
      fail(409, 'public_draft_existing_configuration', '此任务已有需求配置或确认历史。请新建空任务使用公开草稿，或在本任务绑定已登记素材。');
    }
    content.tendencies.push(tendency);
    content.values = updateValues(content.values, patch, content.tendencies);
    content.proposalDiagnostics = proposal.diagnostics;
  });
}

function bindMaterials(workbench, taskId, input, catalog) {
  check(hasOnly(input, ['revision', 'materialId', 'bindings']) && Array.isArray(input.bindings) && input.bindings.length > 0
    && input.bindings.length <= 64 && input.bindings.every(item => hasOnly(item, ['referenceId', 'lesionId', 'tendencyId', 'findingKey'])
      && ['referenceId', 'lesionId', 'tendencyId', 'findingKey'].every(key => typeof item[key] === 'string' && item[key].trim() && item[key].length <= 200)),
  'invalid_material_bindings', '请选择参考影像、标注病灶、当前倾向及相应的登记观察。');
  const revision = requireRevision(input.revision), entry = catalog.get(input.materialId), detail = workbench.task(taskId);
  const selected = new Set(detail.config.tendencyDecisions.filter(item => item.selected).map(item => item.tendencyId));
  const byReference = new Map(detail.config.references.map(reference => [reference.id, reference]));
  for (const item of input.bindings) {
    check(selected.has(item.tendencyId), 'unselected_material_tendency', '请先在本任务中选择待绑定的倾向。');
    const record = entry.records.find(itemRecord => itemRecord.reference.id === item.referenceId)?.record;
    check(record?.material_kind === (detail.task.mode === 'fixture' ? 'synthetic' : 'annotated_axial_ct'),
      'material_task_mode_mismatch', '所选 CT 素材类型与任务模式不符。');
    byReference.set(item.referenceId, bindReference(entry, { referenceId: item.referenceId, lesionId: item.lesionId,
      existing: byReference.get(item.referenceId), observations: [item] }));
  }
  const references = [...byReference.values()];
  if (same(references, detail.config.references)) return detail;
  return workbench.save(taskId, { revision, config: { references } });
}

export async function startIntake({ dataDir, python = 'python3', environment = process.env,
  t1Origin = environment.CORPUSFORGE_T1_ORIGIN, t1DataDir = environment.CORPUSFORGE_T1_DATA_DIR,
  materialRegistry = environment.CORPUSFORGE_MATERIAL_REGISTRY } = {}) {
  const directory = resolve(dataDir);
  const [preset, catalog, t1] = await Promise.all([readPreset().catch(() => null),
    startMaterialCatalog({ dataDir: directory, python, materialRegistry }), openT1({ dataDir: directory, t1Origin, t1DataDir, environment })]);
  return { t1Origin: t1.origin, close: t1.close, resolveMaterial: catalog.resolveMaterial,
    async handle(request, response, url, { workbench } = {}) {
      if (url.pathname.startsWith(`${t1Path}/`)) {
        await proxyT1(t1, request, response, url, url.pathname.slice(t1Path.length));
        return true;
      }
      if (url.pathname === intakePath && request.method === 'GET') {
        json(response, 200, { t1: await t1Status(t1), presets: preset ? [preset.view] : [], materials: catalog.list(), materialIssues: catalog.issues });
        return true;
      }
      const match = taskPath.exec(url.pathname);
      if (!match || request.method !== 'POST') return false;
      if (!workbench) fail(503, 't2_unavailable', '本机 T2 服务当前不可用。');
      const [, taskId, action] = match;
      const input = await jsonBody(request);
      let detail;
      if (action === 'excerpt') detail = await importExcerpt(t1, workbench, taskId, input, preset);
      else if (action === 'retained-package') detail = await importRetained(t1, workbench, taskId, input);
      else if (action === 'prepare') detail = preparePublicDraft(workbench, taskId, input, catalog, preset);
      else detail = bindMaterials(workbench, taskId, input, catalog);
      json(response, 200, detail);
      return true;
    } };
}
