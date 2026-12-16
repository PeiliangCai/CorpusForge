import { createHash, randomUUID } from 'node:crypto';
import {
  canonicalJson, configurationIssues, digest, includeProposalDefaults, initialValues, isObject,
  jsonCopy, requiredText, requireRevision, updateValues, WorkbenchError,
} from './workbench-config.mjs';
import {
  capabilityReportSummary, hasEngineeringEvidence, isEngineeringSource, isGenerationReady, makeSnapshot,
  matchingConfirmation, packageHandoff, readHandoff, serializeHandoff, snapshotDigest, versionBinding,
} from './handoff.mjs';
import { validateT3CapabilityReport } from './capability-validation.mjs';
import { applyLocationSuggestions, mergeProposal, resolveProposal } from './workbench-proposal.mjs';
import { importLocatedExcerpt } from './evidence-source-excerpt.mjs';

const now = () => new Date().toISOString();
const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex');
const SHA256 = /^[a-f0-9]{64}$/u;

function emptyDraft(requestText) {
  return { values: initialValues(requestText), tendencies: [], background: [], imports: [], feedbackReports: [], proposalDiagnostics: [] };
}

function feedbackIds(content) {
  return content.feedbackReports.map(({ id }) => id);
}

function retainedSelectionDigest({ tendencies, background, documents, diagnostics, batchId }) {
  // Native T1 stamps every download with a new export time and event sequence.
  const records = items => items.map(({ retention, ...item }) => {
    if (!retention) return item;
    const { selectedAt: _time, runEventSeq: _sequence, ...selection } = retention;
    return { ...item, retention: selection };
  });
  return digest({ batchId, diagnostics, tendencies: records(tendencies), background: records(background),
    documents: documents.map(({ selectedAt: _time, selectionRunEventSeq: _sequence, packageSha256: _package, ...item }) => item) });
}

function draftIssues(content) {
  return [...configurationIssues(content.values), ...(content.proposalConflicts ?? []).map(({ id }) => ({
    code: 'unresolved_proposal', conflictId: id, message: '请采用本次建模建议或确认保留手工值。',
  }))];
}

function capabilityStatus(run, report) {
  if (report) return report.disposition === 'partial' ? 'pending' : report.disposition;
  const original = run.result?.capabilityStatus ?? null;
  // A stored native pass remains part of the model result and archived handoffs.
  return original === 'pass' ? 'pending' : original;
}

function capabilitySource(run, event, reportBytes) {
  let report;
  try {
    report = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(reportBytes));
  } catch {
    throw new WorkbenchError(400, 'invalid_json', 'T3 能力报告须为 UTF-8 JSON 文件。');
  }
  const { purpose, sha256: sourceDigest } = report?.t2_handoff ?? {};
  if (!['review', 'preflight'].includes(purpose) || (purpose === 'preflight' && run.purpose !== 'preflight')
    || typeof sourceDigest !== 'string' || !SHA256.test(sourceDigest)) {
    throw new WorkbenchError(422, 'invalid_capability_report', '能力报告须引用本次运行的原始复查包或工程预检包。',
      { field: 't2_handoff' });
  }
  const originalBundle = packageHandoff(run, event, purpose);
  let sourceBytes = serializeHandoff(originalBundle);
  if (sha256(sourceBytes) !== sourceDigest) sourceBytes = serializeHandoff(originalBundle, true);
  if (sha256(sourceBytes) !== sourceDigest) {
    throw new WorkbenchError(422, 'invalid_capability_report', '报告中的源包 SHA-256 与本次运行的原始交接包不符。',
      { field: 't2_handoff.sha256' });
  }
  return { originalBundle, sourceBytes, sourceDigest };
}

function appendDistinct(existing, incoming) {
  const ids = new Set(existing.map(({ id }) => id));
  for (const item of incoming) {
    if (ids.has(item.id)) continue;
    existing.push(item);
    ids.add(item.id);
  }
}

function validateSources(items) {
  if (!Array.isArray(items) || items.some((item) => !item?.id || !item.sourceRef || typeof item.originalText !== 'string'
    || !item.originalText.trim() || !['doctor', 'user', 'literature'].includes(item.sourceType))) {
    throw new WorkbenchError(422, 'invalid_source', '来源未提供完整原文、出处或倾向编号。');
  }
}

function relevantRules(rules, tendencyId) {
  return rules.filter((rule) => rule.tendencyId === tendencyId || rule.tendency_id === tendencyId);
}

function feedbackRequest(body) {
  const { generationRunId, reviewedRunId, tendencyId, ruleId, rulesVersion, originalText } = body;
  requiredText(generationRunId, '原生成版本');
  requiredText(reviewedRunId, '当前核验版本');
  requiredText(tendencyId, '退回的倾向编号');
  requiredText(rulesVersion, '核验规则版本');
  requiredText(originalText, '倾向原句');
  const candidateRef = requiredText(body.candidateRef, '候选引用');
  const difference = requiredText(body.difference, '规则与原意的差异');
  const reportRef = requiredText(body.reportRef, '退回记录引用');
  const request = { generationRunId, reviewedRunId, candidateRef, tendencyId, ruleId, rulesVersion, originalText, difference };
  return { ...request, reportRef, requestDigest: digest(request) };
}

function checkedBuildResult(value) {
  if (!isObject(value) || typeof value.modelValid !== 'boolean' || !Array.isArray(value.rules)
    || value.rules.some((rule) => !isObject(rule)) || !Array.isArray(value.diagnostics)
    || !['pass', 'pending', 'unsupported'].includes(value.capabilityStatus)
    || (value.modelValid && !isObject(value.model))) {
    throw new WorkbenchError(502, 'invalid_model_result', '建模器返回了不完整的产物或校验状态。');
  }
  return jsonCopy({ model: null, ...value });
}

export class Workbench {
  constructor({ store, evidence, modeling, modelingOptions, excerptOrigin } = {}) {
    this.store = store;
    this.evidence = evidence;
    this.excerptOrigin = excerptOrigin;
    this.modeling = modeling;
    this.modelingOptions = modelingOptions;
    this.running = new Map();
  }

  async evidenceModule() {
    return this.evidence ?? import('./evidence.mjs');
  }

  async modelModule() {
    try {
      return this.modeling ?? await import('./modeling.mjs');
    } catch (error) {
      throw new WorkbenchError(503, 'modeling_unavailable', '建模模块无法加载。请检查本地安装及建模配置。', { cause: error.code });
    }
  }

  tasks() {
    return this.store.tasks();
  }

  createTask({ taskType, mode, requestText = '' }) {
    const task_type = requiredText(taskType, '任务类型');
    if (!['fixture', 'real'].includes(mode) || typeof requestText !== 'string') {
      throw new WorkbenchError(422, 'invalid_task', '请选择真实任务或工程示例，读片需求应为文本。');
    }
    const task = { id: randomUUID(), config_id: randomUUID(), task_type, mode, created_at: now() };
    this.store.transaction(() => this.store.createTask(task, emptyDraft(requestText.trim())));
    return this.task(task.id, 1);
  }

  async createExample() {
    const adapter = await this.evidenceModule();
    const tendency = await adapter.makeManualTendency({
      fixture: true, sourceType: 'user', sourceRef: { locator: '工程样例 FIX-01（合成描述）' },
      text: '本合成病例的同一病灶呈椭圆形，边界清楚。',
      modality: 'CT', diseaseOrLesion: '合成结节', sequenceOrPhase: '单张轴位切片',
    });
    validateSources([tendency]);
    const requestText = '工程样例。对合成轴位 CT 参考切片做局部增广。在同一病灶保留椭圆形与边界清楚，目标交付 5 组图文对，累计候选上限 12。';
    const task = {
      id: randomUUID(), config_id: randomUUID(), task_type: '读片图文对数据增广', mode: 'fixture', created_at: now(),
    };
    const draft = emptyDraft(requestText);
    draft.tendencies.push(tendency);
    draft.values = updateValues(draft.values, {
      readingInput: '合成轴位 CT 单切片及其病灶标注引用', readingOutput: '合成影像—描述图文对', trainingModel: '工程示例模型',
      targetCount: 5, candidateLimit: 12,
      references: [{
        id: 'FIX-01', imageRef: 'fixture://slice/FIX-01', annotationRef: 'fixture://mask/FIX-01',
        lesionRef: 'FIX-lesion-1', modality: 'CT', cancerType: '合成结节', scope: '单张轴位切片',
        pixelSpacingMm: [0.7, 0.7], description: '合成引用，仅用于工作台与版本验证。', applicableTendencyIds: [tendency.id],
      }],
      tendencyDecisions: [{ tendencyId: tendency.id, selected: true }],
    }, draft.tendencies);
    draft.previousProposal = { requirements: [], fields: { targetCount: 5, candidateLimit: 12 }, autoRequirementIds: [], autoFields: ['targetCount', 'candidateLimit'] };
    this.store.transaction(() => this.store.createTask(task, draft));
    return this.task(task.id, 1);
  }

  task(taskId, requestedRevision) {
    const task = this.store.task(taskId);
    const revision = this.store.revision(taskId, requestedRevision ?? task.revision);
    const event = this.store.confirmation(taskId, revision.revision);
    const { values: config, ...content } = revision.content;
    return {
      task, revision: revision.revision, readOnly: task.revision !== revision.revision,
      config, ...content, confirmation: event, snapshot: event ? makeSnapshot(task, revision, event) : null,
      issues: draftIssues(revision.content), history: this.store.revisions(taskId),
      runs: this.store.runs(taskId), feedback: this.store.feedbackList(taskId),
    };
  }

  changeDraft(taskId, expectedRevision, operation) {
    requireRevision(expectedRevision);
    const next = this.store.transaction(() => {
      const { task, revision } = this.store.current(taskId, expectedRevision);
      const content = jsonCopy(revision.content);
      operation(content, task);
      if (canonicalJson(content) === canonicalJson(revision.content)) return expectedRevision;
      return this.store.revise(taskId, expectedRevision, content, now());
    });
    return this.task(taskId, next);
  }

  save(taskId, { revision, config }) {
    return this.changeDraft(taskId, revision, (content) => {
      content.values = updateValues(content.values, config, content.tendencies, feedbackIds(content));
    });
  }

  async addSource(taskId, body) {
    const { revision, sourceType, text, sourceRef } = body;
    const task = this.store.current(taskId, requireRevision(revision)).task;
    if (!['doctor', 'user'].includes(sourceType) || (!isObject(sourceRef) && typeof sourceRef !== 'string')) {
      throw new WorkbenchError(422, 'invalid_source', '请提供医生或用户描述及其出处。');
    }
    requiredText(text, '增广倾向原文');
    if (typeof sourceRef === 'string') requiredText(sourceRef, '出处');
    const adapter = await this.evidenceModule();
    let item;
    try {
      item = await adapter.makeManualTendency({ ...body, fixture: task.mode === 'fixture' || body.fixture === true });
    } catch (error) {
      throw new WorkbenchError(422, 'invalid_source', '无法保存该来源，请核对原文、出处和适用条件。', { reason: error.message });
    }
    validateSources([item]);
    return this.changeDraft(taskId, revision, (content) => {
      if (task.mode === 'real' && (body.fixture === true || isEngineeringSource(item))) {
        throw new WorkbenchError(422, 'engineering_source', '工程来源只能加入工程任务。');
      }
      if (content.tendencies.some(({ id }) => id === item.id)) return;
      content.tendencies.push(item);
      const choices = [...content.values.tendencyDecisions, { tendencyId: item.id, selected: true }];
      content.values = updateValues(content.values, { tendencyDecisions: choices }, content.tendencies, feedbackIds(content));
    });
  }

  removeSource(taskId, { revision, tendencyId }) {
    return this.changeDraft(taskId, revision, (content) => {
      if (!content.tendencies.some(({ id }) => id === tendencyId)) {
        throw new WorkbenchError(404, 'tendency_not_found', '找不到该倾向。');
      }
      const { requirements, references, tendencyDecisions, distribution } = content.values;
      if (requirements.some((item) => item.tendencyId === tendencyId) || distribution?.tendencyId === tendencyId
        || references.some((reference) => reference.applicableTendencyIds.includes(tendencyId))) {
        throw new WorkbenchError(409, 'source_in_use', '请先移除该倾向在指标、分布及参考图中的引用。');
      }
      content.tendencies = content.tendencies.filter(({ id }) => id !== tendencyId);
      content.values = updateValues(content.values, { tendencyDecisions: tendencyDecisions.filter((item) => item.tendencyId !== tendencyId) },
        content.tendencies, feedbackIds(content));
    });
  }

  async importEvidence(taskId, revision, name, buffer, retainedSource) {
    requireRevision(revision);
    if (retainedSource) this.store.task(taskId);
    else this.store.current(taskId, revision);
    const source_digest = sha256(buffer);
    const adapter = await this.evidenceModule();
    let result;
    try {
      result = await adapter.importRetainedPackage(buffer);
    } catch (error) {
      throw new WorkbenchError(422, 'invalid_retained_package', '无法读取 T1 保留包。', { reason: error.message });
    }
    validateSources(result.tendencies);
    validateSources(result.background);
    const { documents = [], diagnostics = [], batchId } = result;
    if (!result.tendencies.length && !result.background.length) {
      throw new WorkbenchError(422, 'empty_retained_package', '保留包中没有可导入的倾向或背景。', diagnostics);
    }
    const selectionDigest = retainedSource && retainedSelectionDigest({ ...result, documents, diagnostics });
    if (retainedSource) {
      const current = this.task(taskId);
      if (current.imports.some(item => item.retainedSource === retainedSource && item.selectionDigest === selectionDigest)) return current;
    }
    return this.changeDraft(taskId, revision, (content, task) => {
      if (content.imports.some((item) => item.source_digest === source_digest)) return;
      const summary = { name: requiredText(name, '文件名'), source_digest, batchId: batchId ?? null,
        documents, diagnostics, imported_at: now(), engineeringOnly: isEngineeringSource(result),
        ...(retainedSource ? { retainedSource, selectionDigest } : {}) };
      if (task.mode === 'real' && hasEngineeringEvidence({ ...result, imports: [summary] })) {
        throw new WorkbenchError(422, 'engineering_source', '工程保留包只能加入工程任务。', diagnostics);
      }
      appendDistinct(content.tendencies, result.tendencies);
      appendDistinct(content.background, result.background);
      content.imports.push(summary);
      content.values = updateValues(content.values, {}, content.tendencies, feedbackIds(content));
    });
  }

  async importSourceExcerpt(taskId, { revision, ...selection }) {
    this.store.current(taskId, requireRevision(revision));
    const { item, summary } = await importLocatedExcerpt(this.excerptOrigin, selection);
    validateSources([item]);
    return this.changeDraft(taskId, revision, (content) => {
      if (content.imports.some(({ source_digest }) => source_digest === summary.source_digest)) return;
      content.background.push(item);
      content.imports.push({ ...summary, imported_at: now(), engineeringOnly: false });
    });
  }

  async propose(taskId, { revision }) {
    const before = this.store.current(taskId, requireRevision(revision));
    const { values: config, tendencies } = before.revision.content;
    requiredText(config.requestText, '自然语言读片需求');
    const { proposeRequirements } = await this.modelModule();
    if (typeof proposeRequirements !== 'function') {
      throw new WorkbenchError(503, 'modeling_unavailable', '需求结构化处理器尚未配置。');
    }
    const result = await proposeRequirements({ text: config.requestText, tendencies: jsonCopy(tendencies), config: jsonCopy(config),
      mode: before.task.mode }, { ...this.modelingOptions, mode: before.task.mode });
    if (!isObject(result) || !Array.isArray(result.requirements) || (result.defaults && !Array.isArray(result.defaults))
      || (result.diagnostics && !Array.isArray(result.diagnostics)) || (result.locationSuggestions && !Array.isArray(result.locationSuggestions))) {
      throw new WorkbenchError(502, 'invalid_proposal', '需求结构化处理器没有返回可编辑的指标建议。');
    }
    return this.changeDraft(taskId, revision, (content, task) => {
      if (task.mode === 'real' && isEngineeringSource(result)) {
        throw new WorkbenchError(422, 'engineering_proposal', '工程建模建议只能用于工程任务。');
      }
      content.proposalDiagnostics = [...(result.diagnostics ?? [])];
      applyLocationSuggestions(content, result.locationSuggestions ?? []);
      if (!result.requirements.length && content.proposalDiagnostics.some(({ severity }) => severity === 'error')) return;
      const patch = mergeProposal(content, result);
      const withDefaults = includeProposalDefaults(content.values, result.defaults);
      content.values = updateValues(withDefaults, patch, content.tendencies, feedbackIds(content));
    });
  }

  resolveProposal(taskId, body) {
    return this.changeDraft(taskId, body.revision, (content) => resolveProposal(content, body));
  }

  confirm(taskId, { revision, actor, acknowledge }) {
    requireRevision(revision);
    if (actor != null && typeof actor !== 'string') throw new WorkbenchError(422, 'invalid_actor', '确认记录署名应为文本。');
    const operator = actor?.trim();
    if (acknowledge !== true) {
      throw new WorkbenchError(422, 'confirmation_required', '请明确确认本版需求和默认项处理。');
    }
    this.store.transaction(() => {
      const { task, revision: row } = this.store.current(taskId, revision);
      const issues = draftIssues(row.content);
      if (issues.length) throw new WorkbenchError(422, 'configuration_incomplete', '当前配置仍有待确认项。', issues);
      const snapshot = makeSnapshot(task, row);
      if (task.mode === 'real' && hasEngineeringEvidence(snapshot)) {
        throw new WorkbenchError(422, 'engineering_source', '工程来源不能作为真实任务的确认输入。');
      }
      if (this.store.confirmation(taskId, revision)) return;
      this.store.confirm({
        id: randomUUID(), type: task.mode === 'fixture' ? 'fixture_preflight_confirmed' : 'confirmed',
        task_id: taskId, config_id: snapshot.config_id, config_revision: revision,
        config_digest: snapshot.config_digest, mode: task.mode, actor: operator || '本机操作者',
        actor_source: operator ? 'operator_supplied' : 'local_operator', confirmed_at: now(),
      });
    });
    return this.task(taskId, revision);
  }

  checkedRunSnapshot(taskId, snapshot, { current = true } = {}) {
    if (!isObject(snapshot) || snapshot.task_id !== taskId) {
      throw new WorkbenchError(422, 'snapshot_required', '请使用本任务已确认的完整快照。');
    }
    const revision = requireRevision(snapshot.config_revision);
    const task = this.store.task(taskId);
    if (current) this.store.current(taskId, revision);
    const row = this.store.revision(taskId, revision);
    const event = this.store.confirmation(taskId, revision);
    if (!event) throw new WorkbenchError(422, 'unconfirmed_snapshot', '该配置修订没有确认事件。');
    const stored = makeSnapshot(task, row, event);
    if (snapshotDigest(snapshot) !== snapshot.config_digest || !matchingConfirmation(snapshot, event)
      || canonicalJson(stored) !== canonicalJson(snapshot)) {
      throw new WorkbenchError(422, 'snapshot_mismatch', '提交快照与后端确认事件及配置摘要不符。');
    }
    const issues = draftIssues(row.content);
    if (issues.length) throw new WorkbenchError(422, 'configuration_incomplete', '配置仍有待确认项。', issues);
    if (stored.mode === 'real' && hasEngineeringEvidence(stored)) {
      throw new WorkbenchError(422, 'engineering_source', '工程来源不能进入正式建模。');
    }
    return { snapshot: stored, event };
  }

  async startRun(taskId, { snapshot, purpose, requestKey, restartRunId }) {
    if (!['modeling', 'preflight'].includes(purpose)) {
      throw new WorkbenchError(422, 'invalid_run_purpose', '请选择正式建模或工程预检。');
    }
    const key = requiredText(requestKey, '运行请求编号');
    if (key.length > 128) throw new WorkbenchError(422, 'invalid_request_key', '运行请求编号过长。');
    const request_digest = digest({ snapshot, purpose, restartRunId: restartRunId ?? null });
    const reserved = this.store.transaction(() => {
      const previous = this.store.runByKey(taskId, key);
      if (previous) {
        if (previous.request_digest !== request_digest) {
          throw new WorkbenchError(409, 'request_key_conflict', '运行请求编号已用于另一份输入。');
        }
        return { run: previous, existing: true };
      }
      const checked = this.checkedRunSnapshot(taskId, snapshot);
      if ((checked.snapshot.mode === 'fixture') !== (purpose === 'preflight')) {
        throw new WorkbenchError(422, 'run_mode_mismatch', '工程任务进入预检，真实任务进入正式建模。');
      }
      if (restartRunId) {
        const related = this.store.run(taskId, restartRunId);
        if (related.status === 'running') throw new WorkbenchError(409, 'restart_requires_stop', '重启前请先停止原运行。');
      }
      const run = this.store.startRun({
        id: randomUUID(), task_id: taskId, snapshot: checked.snapshot, purpose, request_key: key,
        request_digest, restart_run_id: restartRunId ?? null, started_at: now(),
      });
      return { run, existing: false, event: checked.event };
    });
    const { run } = reserved;
    if (reserved.existing) return this.run(taskId, run.id);

    const controller = new AbortController();
    this.running.set(run.id, controller);
    try {
      const { buildModel } = await this.modelModule();
      if (typeof buildModel !== 'function') throw new WorkbenchError(503, 'modeling_unavailable', '已确认任务的建模处理器尚未配置。');
      if (controller.signal.aborted) return this.run(taskId, run.id);
      const input = jsonCopy(run.snapshot);
      const result = checkedBuildResult(await buildModel({ ...input, revision: input.config_revision,
        digest: input.config_digest, confirmedValues: input.confirmed_values }, {
        ...this.modelingOptions, signal: controller.signal, purpose, mode: input.mode, runId: run.id,
        confirmationEvent: reserved.event,
      }));
      if (input.mode === 'real' && isEngineeringSource(result)) {
        throw new WorkbenchError(422, 'engineering_model', '受控建模产物只能用于工程预检。');
      }
      this.store.finishRun(taskId, run.id, 'completed', result, null, now());
    } catch (error) {
      const diagnostic = { code: error.code ?? 'modeling_failed', message: error.message, severity: 'error', details: error.details };
      this.store.finishRun(taskId, run.id, 'failed', null, diagnostic, now());
    } finally {
      this.running.delete(run.id);
    }
    return this.run(taskId, run.id);
  }

  run(taskId, runId) {
    return this.store.transaction(() => this.viewRun(this.store.run(taskId, runId)));
  }

  viewRun(run) {
    const { request_key: _key, request_digest: _requestDigest, ...details } = run;
    const reports = this.store.capabilityReports(run.id);
    const effectiveReport = reports.find(({ controlsDispatch }) => controlsDispatch)?.summary;
    const status = capabilityStatus(run, effectiveReport);
    const completed = run.status === 'completed';
    const current = this.store.task(run.task_id).revision === run.config_revision;
    const confirmation = this.store.confirmation(run.task_id, run.config_revision);
    return {
      ...details,
      binding: completed ? versionBinding(run) : null,
      capability_status: status,
      capability_reports: reports.map(({ summary }) => summary),
      current_capability_report_sha256: effectiveReport?.sha256 ?? null,
      generation_ready: completed && current && matchingConfirmation(run.snapshot, confirmation) && isGenerationReady(run, status),
    };
  }

  stopRun(taskId, runId) {
    this.store.run(taskId, runId);
    this.store.finishRun(taskId, runId, 'stopped', null, null, now());
    this.running.get(runId)?.abort();
    return this.run(taskId, runId);
  }

  reportCapability(taskId, runId, reportBytes, expectedRevision) {
    if (!(reportBytes instanceof Uint8Array)) {
      throw new WorkbenchError(400, 'invalid_json', '请提交 T3 能力报告的 JSON 文件字节。');
    }
    const reportDigest = sha256(reportBytes);
    return this.store.transaction(() => {
      const run = this.store.run(taskId, runId);
      if (run.status !== 'completed') throw new WorkbenchError(409, 'run_not_completed', '请先完成该次建模运行。');
      const existing = this.store.capabilityReport(runId, reportDigest);
      if (existing) return { report: existing.summary, run: this.viewRun(run) };

      if (expectedRevision !== undefined) this.store.current(taskId, requireRevision(expectedRevision));
      const { event } = this.checkedRunSnapshot(taskId, run.snapshot);
      const source = capabilitySource(run, event, reportBytes);
      const validated = validateT3CapabilityReport({ ...source, reportBytes });
      const summary = capabilityReportSummary(validated, now());
      // Binding already identifies the source version. Its two accepted encodings convey the same trial.
      const { t2_handoff: _source, ...trial } = validated.report;
      this.store.saveCapabilityReport(runId, {
        summary, reportBytes, sourceBytes: source.sourceBytes, contentDigest: digest(trial),
      });
      return { report: summary, run: this.viewRun(run) };
    });
  }

  archivedCapabilityReport(taskId, runId, reportDigest) {
    this.store.run(taskId, runId);
    const archive = SHA256.test(reportDigest) ? this.store.capabilityReport(runId, reportDigest) : null;
    if (!archive) throw new WorkbenchError(404, 'capability_report_not_found', '找不到该次运行的能力报告。');
    return archive;
  }

  handoff(taskId, runId, purpose = 'review') {
    if (!['review', 'preflight', 'dispatch'].includes(purpose)) {
      throw new WorkbenchError(422, 'invalid_handoff_purpose', '请选择复查、工程预检或生成派发。');
    }
    return this.store.transaction(() => this.#buildHandoff(taskId, runId, purpose));
  }

  #buildHandoff(taskId, runId, purpose) {
    const run = this.store.run(taskId, runId);
    if (run.status !== 'completed') throw new WorkbenchError(409, 'run_not_completed', '当前运行没有可导出的建模产物。');
    const { event } = this.checkedRunSnapshot(taskId, run.snapshot, { current: purpose === 'dispatch' });
    const latest = purpose === 'dispatch' ? this.store.latestCapabilityReport(runId) : null;
    const status = capabilityStatus(run, latest?.summary);
    if (purpose === 'dispatch' && !isGenerationReady(run, status)) {
      throw new WorkbenchError(422, 'generation_not_ready', '生成派发要求真实输入、有效模型及通过的方法能力校验。', {
        mode: run.snapshot.mode, modelValid: run.result.modelValid, capabilityStatus: status,
      });
    }
    if (purpose === 'preflight' && run.purpose !== 'preflight') {
      throw new WorkbenchError(422, 'run_mode_mismatch', '工程预检包必须对应工程预检运行。');
    }
    const bundle = packageHandoff(run, event, purpose, latest);
    if (latest) {
      readHandoff(bundle, { consumer: 'T3', purpose });
      this.store.saveCapabilityDispatch(runId, bundle.bundle_digest, latest.summary.sha256, now());
    }
    return bundle;
  }

  t5Batch(taskId, runId) {
    const run = this.store.run(taskId, runId);
    return this.store.t5Batch(taskId, run.config_revision);
  }

  bindT5Batch(taskId, runId, { batchId, outputRef, operationId, dispatchDigest, inputsDigest }) {
    requiredText(batchId, '批次编号');
    requiredText(outputRef, '批次输出位置');
    requiredText(operationId, '批次操作编号');
    const validDigests = [operationId, dispatchDigest, inputsDigest].every((value) => typeof value === 'string' && SHA256.test(value));
    if (batchId.length > 256 || outputRef.length > 4096 || !validDigests) {
      throw new WorkbenchError(422, 'invalid_t5_batch', '批次编号、定位或摘要不符合要求。');
    }
    const request = { batch_id: batchId, output_ref: outputRef, operation_id: operationId,
      dispatch_digest: dispatchDigest, inputs_digest: inputsDigest };
    return this.store.transaction(() => {
      const run = this.store.run(taskId, runId);
      const existing = this.store.t5Batch(taskId, run.config_revision);
      if (existing) {
        if (existing.binding.run_id === runId && Object.entries(request).every(([key, value]) => existing[key] === value)) return existing;
        throw new WorkbenchError(409, 't5_batch_already_bound', '该确认修订已有 T5 批次，请恢复原批次。', {
          batchId: existing.batch_id, outputRef: existing.output_ref, dispatchDigest: existing.dispatch_digest, runId: existing.binding.run_id,
        });
      }
      const dispatch = this.#buildHandoff(taskId, runId, 'dispatch');
      if (!dispatch.capability_evidence || dispatch.bundle_digest !== dispatchDigest) {
        throw new WorkbenchError(409, 't5_dispatch_changed', 'T5 批次须使用当前已核验的正式派发。');
      }
      const record = { ...request, binding: dispatch.binding, bound_at: now() };
      this.store.saveT5Batch(runId, record);
      return record;
    });
  }

  reportFeedback(taskId, body) {
    requireRevision(body.revision);
    return this.#recordFeedback(taskId, body.revision, [feedbackRequest(body)])[0];
  }

  reportFeedbackBatch(taskId, { revision, reports }) {
    if (!Array.isArray(reports) || reports.length === 0
      || !reports.every((body) => isObject(body) && (body.revision === undefined || body.revision === revision))) {
      throw new WorkbenchError(422, 'invalid_feedback_batch', '请提交至少一条同版 T4 规则退回记录。');
    }
    const requests = reports.map(feedbackRequest);
    if (new Set(requests.map(({ reportRef }) => reportRef)).size !== requests.length
      || requests.some(({ generationRunId, reviewedRunId }) => generationRunId !== reviewedRunId
        || generationRunId !== requests[0].generationRunId)) {
      throw new WorkbenchError(422, 'invalid_feedback_batch', '批量退回必须关联同一次原生成运行，各条来源引用须唯一。');
    }
    return this.#recordFeedback(taskId, revision, requests, { sameVersion: true });
  }

  #recordFeedback(taskId, revision, requests, { sameVersion = false } = {}) {
    requireRevision(revision);
    return this.store.transaction(() => {
      const history = this.store.feedbackList(taskId);
      const byRef = new Map(history.map((item) => [item.report_ref, item]));
      const replays = requests.map(({ reportRef, requestDigest }) => {
        const replay = byRef.get(reportRef);
        if (replay && replay.request_digest !== requestDigest) {
          throw new WorkbenchError(409, 'feedback_ref_conflict', '退回记录引用已绑定另一份差异。');
        }
        return replay && sameVersion ? this.store.feedback(taskId, replay.id) : replay;
      });
      if (replays.every(Boolean)) return replays;
      const { task, revision: row } = this.store.current(taskId, revision);
      const timestamp = now();
      const results = requests.map((request, index) => replays[index] ?? this.#feedbackRecord(task, revision, request, history,
        { sameVersion, timestamp }));
      const added = results.filter((_item, index) => !replays[index]);
      row.content.feedbackReports.push(...added);
      this.store.revise(taskId, revision, row.content, timestamp);
      for (const record of added) this.store.saveFeedback(record);
      return results;
    });
  }

  #feedbackRecord(task, revision, request, history, { sameVersion, timestamp }) {
    const { generationRunId, reviewedRunId, tendencyId, ruleId, rulesVersion, originalText,
      candidateRef, reportRef, difference, requestDigest } = request;
    const generation = this.store.run(task.id, generationRunId);
    const reviewed = generationRunId === reviewedRunId ? generation : this.store.run(task.id, reviewedRunId);
    if (generation.status !== 'completed' || reviewed.status !== 'completed') {
      throw new WorkbenchError(409, 'run_not_completed', '退回需关联已完成的原生成模型和已复核规则。');
    }
    if (sameVersion && reviewed.config_revision !== revision) {
      throw new WorkbenchError(422, 'feedback_binding_mismatch', '批量退回必须使用原生成运行的当前配置修订。');
    }
    if (task.mode === 'real' && !isGenerationReady(generation) && !this.store.hasCapabilityDispatch(generationRunId)) {
      throw new WorkbenchError(422, 'generation_not_ready', '真实退回需关联通过校验的原生成版本。');
    }
    const generationBinding = versionBinding(generation);
    const reviewedBinding = versionBinding(reviewed);
    const tendency = reviewed.snapshot.tendencies.find(({ id }) => tendencyId === id);
    const originalTendency = generation.snapshot.tendencies.find(({ id }) => tendencyId === id);
    if (rulesVersion !== reviewedBinding.rules_version || !originalTendency || !tendency || originalText !== tendency.originalText
      || (ruleId && !relevantRules(reviewed.result.rules, tendencyId).some(({ id }) => id === ruleId))) {
      throw new WorkbenchError(422, 'feedback_binding_mismatch', '退回所附原文、规则版本或原生成倾向与存档不符。');
    }
    if (reviewed !== generation) {
      const prior = history.some((item) => item.candidate_ref === candidateRef
        && item.generation_binding.run_id === generationRunId && item.rechecks.some((check) => check.run_id === reviewedRunId));
      if (!prior) throw new WorkbenchError(422, 'feedback_binding_mismatch', '使用新版规则退回前，请先绑定该候选的复核版本。');
    }
    return {
      id: randomUUID(), task_id: task.id, mode: task.mode,
      report_ref: reportRef, candidate_ref: candidateRef, request_digest: requestDigest,
      tendency_id: tendencyId, original_text: originalText, rule_id: ruleId ?? null, difference,
      generation_binding: generationBinding, reviewed_binding: reviewedBinding,
      intake_status: 'hold_requested', draft_revision: revision + 1, reported_at: timestamp,
    };
  }

  bindRecheck(taskId, feedbackId, { runId }) {
    requiredText(runId, '新版建模运行编号');
    return this.store.transaction(() => {
      const report = this.store.feedback(taskId, feedbackId);
      const existing = this.store.rechecks(feedbackId).find((item) => item.run_id === runId);
      if (existing) return existing;
      const run = this.store.run(taskId, runId);
      if (run.status !== 'completed') throw new WorkbenchError(409, 'run_not_completed', '请先完成已修订规则的建模运行。');
      this.checkedRunSnapshot(taskId, run.snapshot);
      const resolution = run.snapshot.confirmed_values.feedbackResolutions.find((item) => item.feedbackId === feedbackId);
      if (!run.result.modelValid || !run.snapshot.feedback_refs.includes(feedbackId)
        || run.config_revision < report.draft_revision || !resolution?.text) {
        throw new WorkbenchError(422, 'recheck_not_ready', '请填写处理说明，重新确认并运行有效的新规则。');
      }
      const previous = this.store.run(taskId, report.reviewed_binding.run_id);
      const oldRules = relevantRules(previous.result.rules, report.tendency_id);
      const newRules = relevantRules(run.result.rules, report.tendency_id);
      if (!newRules.length || canonicalJson(oldRules) === canonicalJson(newRules)) {
        throw new WorkbenchError(422, 'unchanged_rules', '退回所指倾向还没有可复核的新规则。');
      }
      const record = {
        id: randomUUID(), task_id: taskId, feedback_id: feedbackId, run_id: runId, mode: run.snapshot.mode,
        candidate_ref: report.candidate_ref, tendency_id: report.tendency_id, original_text: report.original_text,
        generation_binding: report.generation_binding, previous_review_binding: report.reviewed_binding,
        recheck_binding: versionBinding(run), previous_rules: oldRules, new_rules: newRules,
        resolution: resolution.text, status: 'awaiting_t4_review', bound_at: now(),
      };
      this.store.saveRecheck(record);
      return record;
    });
  }

  reportRecheck(taskId, feedbackId, recheckId, body) {
    const report_ref = requiredText(body.reportRef, '复核记录引用');
    const notes = requiredText(body.notes, '复核说明');
    const { outcome } = body;
    if (!['rules_aligned', 'difference_remains', 'needs_review'].includes(outcome)) {
      throw new WorkbenchError(422, 'invalid_review_outcome', '请选择规则复核结论。');
    }
    return this.store.transaction(() => {
      this.store.feedback(taskId, feedbackId);
      const recheck = this.store.rechecks(feedbackId).find((item) => item.id === recheckId);
      if (!recheck) throw new WorkbenchError(404, 'recheck_not_found', '找不到该复核任务。');
      const existing = recheck.reports.find((item) => item.report_ref === report_ref);
      if (existing) {
        if (existing.outcome === outcome && existing.notes === notes) return existing;
        throw new WorkbenchError(409, 'review_ref_conflict', '复核记录引用已用于另一份结果。');
      }
      const record = {
        id: randomUUID(), task_id: taskId, recheck_id: recheckId, mode: recheck.mode, report_ref, outcome, notes,
        binding: recheck.recheck_binding, reported_at: now(),
      };
      this.store.saveRecheckReport(record);
      return record;
    });
  }
}
