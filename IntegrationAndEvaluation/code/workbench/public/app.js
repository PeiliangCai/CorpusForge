import { api, intakePath, jobPath, modelPath, send, taskPath, t1Path } from './api.js';
import {
  action, diagnosticList, enc, formattedDate, h, option, pill, stages, status, submit,
} from './components.js';
import { materialBindingChoices, publicPreparation, renderModel, taskMaterialId } from './model.js';
import { renderResults, runValid, sampleDialog } from './results.js';
import { liveT1, renderSource, terminalT1 } from './source.js';

const regions = Object.fromEntries(['breadcrumb', 'workflow', 'mobile-workflow', 'overview', 'notice', 'stage', 'dialog']
  .map((id) => [id, document.getElementById(id)]));
const state = {
  stage: 't1', detail: null, draft: null, dirty: false, editing: false, acknowledged: false, actor: '',
  tasks: [], intake: null, papers: [], t1History: [], paper: null, paperId: '', t1RunId: '', t1Run: null,
  sourcePage: 1, lines: null, selectedLines: new Set(), t1ModelId: '', t1Request: null, t1Catalog: null, t1Cancer: '', t1Image: '',
  taskId: '', runId: '', run: null, runUnavailable: false, materialId: '', job: null, jobSettings: {}, screeningRound: '',
  bindings: [{}], manualSource: {}, notice: null, loading: true, busy: false,
};
const routeKeys = { stage: 'stage', taskId: 'task', runId: 'run', materialId: 'material', paperId: 'paper', t1RunId: 'extraction' };
const inputIdentity = ['data-config', 'data-change', 'data-action', 'data-value', 'data-binding-index', 'data-binding-key',
  'data-job-setting', 'data-default-status', 'data-default-value', 'name', 'id', 'value'];
const prefix = 'corpusforge.workbench.v1.';
const currentMarkup = new WeakMap();
let polling = 0;
let navigationEpoch = 0;
let dialogTrigger = null;
let queuedLocation = null;

function stored(key) {
  try { return JSON.parse(localStorage.getItem(prefix + key)); }
  catch { return null; }
}

function store(key, value) {
  try {
    if (value === null) localStorage.removeItem(prefix + key);
    else localStorage.setItem(prefix + key, JSON.stringify(value));
  } catch { /* Current work remains in memory when browser storage is unavailable. */ }
}

function routeLocation(restoreActive) {
  const url = new URL(window.location.href);
  const route = Object.fromEntries(Object.entries(routeKeys).map(([key, param]) => [key, url.searchParams.get(param) ?? '']));
  if (restoreActive && !Object.values(route).some(Boolean)) return stored('active') ?? route;
  return route;
}

function rememberRoute(mode = 'replace') {
  if (queuedLocation) return;
  const route = Object.fromEntries(Object.keys(routeKeys).map((key) => [key, state[key]]));
  const url = new URL(window.location.href);
  for (const [key, param] of Object.entries(routeKeys)) {
    if (route[key]) url.searchParams.set(param, route[key]);
    else url.searchParams.delete(param);
  }
  if (url.href !== window.location.href || !history.state?.corpusforge) {
    history[mode === 'push' ? 'pushState' : 'replaceState']({ corpusforge: true }, '', url);
  }
  store('active', route);
  if (state.taskId) store(`view.${state.taskId}`, route);
}

function setNotice(text, tone = 'neutral', details) {
  state.notice = text ? { text, tone, details } : null;
}

function showError(error) {
  const stale = error.status === 409 && ['revision_conflict', 'stale_revision'].includes(error.code);
  const message = stale ? '这项任务已在另一处保存。重新打开任务可以读取当前修订。' : error.message;
  const issues = Array.isArray(error.details) ? error.details : [];
  if (regions.dialog.open) {
    const inline = regions.dialog.querySelector('[data-dialog-error]');
    if (inline) {
      inline.innerHTML = `<div class="hint" role="alert" data-tone="danger">${h(message)}${diagnosticList(issues)}</div>`;
      return;
    }
  }
  setNotice(message, 'danger', issues);
}

function mount(node, markup) {
  if (currentMarkup.get(node) === markup) return;
  const open = new Map([...node.querySelectorAll('details[data-disclosure]')]
    .map((entry) => [entry.dataset.disclosure, entry.open]));
  const active = document.activeElement;
  const focus = node.contains(active) && active !== node
    ? inputIdentity.filter((key) => active.hasAttribute(key)).map((key) => [key, active.getAttribute(key)]) : [];
  const selection = focus.length && active.tagName === 'TEXTAREA' ? [active.selectionStart, active.selectionEnd] : null;
  const scroll = node.querySelector('.source-lines')?.scrollTop ?? 0;
  node.innerHTML = markup;
  currentMarkup.set(node, markup);
  for (const entry of node.querySelectorAll('details[data-disclosure]')) {
    if (open.has(entry.dataset.disclosure)) entry.open = open.get(entry.dataset.disclosure);
  }
  const lines = node.querySelector('.source-lines');
  if (lines) lines.scrollTop = scroll;
  if (!focus.length) return;
  const element = [...node.querySelectorAll('button, input, select, textarea, a')]
    .find((entry) => focus.every(([key, value]) => entry.getAttribute(key) === value));
  if (element && !element.disabled) {
    element.focus({ preventScroll: true });
    if (selection) element.setSelectionRange(...selection);
  }
}

function workflowStatus(stage) {
  if (stage === 't1') {
    const extraction = state.t1Run?.run?.state;
    if (liveT1.has(extraction) || ['failed', 'interrupted'].includes(extraction)) return status(extraction);
    return state.detail?.background?.length || state.detail?.tendencies?.length ? ['已绑定来源', 'positive'] : ['选择来源', 'neutral'];
  }
  if (stage === 't2') {
    const model = state.run?.config_revision === state.detail?.revision ? state.run : null;
    if (model?.status === 'completed' && model.result?.modelValid) return ['模型已验证', 'positive'];
    if (model?.status === 'completed') return ['模型待处理', 'warning'];
    if (model?.status) return status(model.status);
    if (state.detail?.confirmation) return ['已确认', 'positive'];
    return state.detail ? ['待确认', 'neutral'] : ['未就绪', 'neutral'];
  }
  const phase = state.job?.phases?.[stage]?.status;
  if (stage === 't5' && state.job?.downloads?.zip) return status(state.job.status === 'delivered' ? 'delivered' : 'partial_delivery');
  if (phase === 'blocked') {
    const [label, tone] = status(state.job.status);
    return tone !== 'neutral' ? [label, tone] : status(phase);
  }
  if (phase) return status(phase);
  if (stage === 't3' && runValid(state.run) && state.run.config_revision === state.detail?.revision) return ['可试算', 'neutral'];
  return ['未就绪', 'neutral'];
}

function renderWorkflow(mobile) {
  return `${mobile ? '' : '<p class="workflow-title">工作流程</p>'}<ol class="stage-list">
    ${Object.entries(stages).map(([key, stage]) => {
      const [label, tone] = workflowStatus(key);
      return `<li><button type="button" class="stage-link" data-action="stage" data-value="${key}"${state.stage === key ? ' aria-current="step"' : ''}
        ${mobile ? `aria-label="${key.toUpperCase()} ${stage.name}，${h(label)}"` : ''}>
        <span class="stage-num">${key.toUpperCase()}</span>
        <span class="stage-label"><strong>${mobile ? stage.short : stage.name}</strong>
        ${mobile ? '' : `<span class="stage-status" data-tone="${tone}">${h(label)}</span>`}</span>
      </button></li>`;
    }).join('')}
  </ol>`;
}

function renderOverview() {
  const detail = state.detail;
  const reviewingRun = state.run && ['t3', 't4', 't5'].includes(state.stage);
  const config = reviewingRun ? state.run.snapshot?.confirmed_values ?? detail?.config : detail?.config;
  const visibleJob = reviewingRun || state.job?.revision === detail?.revision ? state.job : null;
  const counts = visibleJob?.counts;
  const target = counts?.target ?? config?.targetCount ?? '—';
  const limit = counts?.limit ?? config?.candidateLimit;
  const generated = limit == null ? '—' : `${counts?.generated ?? 0} / ${limit}`;
  const delivery = visibleJob?.downloads?.zip ? counts.selected : detail ? '0' : '—';
  const metrics = [['目标图文对', target], ['已生成 / 上限', generated], ['可交付图文对', delivery]];
  const indicator = detail ? visibleJob?.active ? pill('流水线运行中', 'active') : detail.confirmation
    ? pill(`修订 ${detail.revision} · 已确认`, 'positive') : pill(`修订 ${detail.revision} · 草稿`) : '';
  const older = reviewingRun && state.run.config_revision !== detail?.revision ? pill(`运行修订 ${state.run.config_revision}`) : '';
  return `<div class="overview">
    <div class="heading-row">
      <div><h1>${h(detail?.task.task_type ?? '医学影像数据增广')}</h1>${detail ? '' : '<p class="overview-descriptor">从论文证据、读片要求和影像素材到可核验的图文交付。</p>'}</div>
      ${detail ? `<div class="task-metadata">${indicator}${older}<code class="task-id" title="${h(detail.task.id)}">任务 ${h(detail.task.id.slice(0, 8))}</code></div>` : ''}
    </div>
    <div class="metric-strip" aria-label="当前任务进度">
      ${metrics.map(([label, value], index) => `<div class="metric${index === 2 && Number(value) > 0 ? ' has-delivery' : ''}">
        <span>${label}</span><strong>${h(value)}</strong></div>`).join('')}
    </div>
  </div>`;
}

function render() {
  mount(regions.breadcrumb, `研究工作台 <span aria-hidden="true">/</span> <strong>${stages[state.stage].name}</strong>`);
  mount(regions.workflow, renderWorkflow(false));
  mount(regions['mobile-workflow'], renderWorkflow(true));
  mount(regions.overview, renderOverview());
  mount(regions.notice, state.notice ? `<div class="notice" data-tone="${state.notice.tone}">
    <div>${h(state.notice.text)}${diagnosticList(state.notice.details)}</div>
    <button type="button" aria-label="关闭通知" data-action="dismiss">×</button>
  </div>` : '');
  regions.stage.setAttribute('aria-busy', String(state.loading || state.busy));
  if (state.loading) {
    mount(regions.stage, '<div class="loading" role="status">正在读取任务和资料库…</div>');
    return;
  }
  mount(regions.stage, state.stage === 't1' ? renderSource(state) : state.stage === 't2' ? renderModel(state) : renderResults(state));
}

function openDialog(title, body, trigger = document.activeElement) {
  const node = regions.dialog;
  if (!node.open) dialogTrigger = trigger;
  node.innerHTML = `<header class="dialog-header"><h2 id="dialog-title">${h(title)}</h2>${action('关闭', 'close', { ghost: true })}</header>
    <div class="dialog-content">${body}</div>`;
  if (!node.open) node.showModal();
  const focus = node.querySelector('[autofocus]');
  if (focus) focus.focus();
}

function newTask() {
  openDialog('新建研究任务', `<form data-submit="new-task" class="stack">
    <label class="field"><span>任务名称</span><input name="title" maxlength="100" placeholder="例如 结肠 CT 图文对研究" autofocus></label>
    <p class="small muted">先绑定论文或影像倾向。读片要求在需求阶段配置并确认。</p>
    <div data-dialog-error></div>
    <div class="actions">${submit('创建任务', { primary: true })}${action('取消', 'close')}</div>
  </form>`);
}

async function taskHistory() {
  state.tasks = await api('/api/tasks');
  const list = state.tasks.map((item) => `<li><button type="button" class="button task-choice" data-action="select-task"
    data-value="${h(item.id)}"${state.taskId === item.id ? ' aria-current="true"' : ''}>
    <strong>${h(item.task_type)}</strong><span class="detail-meta">${item.mode === 'fixture' ? '工程预检 · ' : ''}修订 ${h(item.revision)} · ${h(formattedDate(item.created_at))}</span>
  </button></li>`).join('');
  openDialog('任务记录', `<div class="stack">
    ${list ? `<ul class="task-list">${list}</ul>` : '<p class="empty">还没有研究任务。</p>'}
    <div class="actions">${action('新建任务', 'new', { primary: true })}</div>
    <div data-dialog-error></div>
  </div>`);
}

function resetDraft(detail, recover = false) {
  state.detail = detail;
  state.acknowledged = false;
  state.actor = '';
  state.editing = false;
  state.dirty = false;
  state.bindings = [{}];
  state.manualSource = {};
  if (!detail) { state.draft = null; return; }
  state.draft = { config: structuredClone(detail.config), defaultEdits: {} };
  const saved = recover ? stored(`draft.${detail.task.id}`) : null;
  if (saved?.revision === detail.revision && saved.draft?.config) {
    state.draft = saved.draft;
    state.dirty = true;
    state.editing = Boolean(detail.confirmation);
  }
}

function updateDraft(detail) {
  store(`draft.${detail.task.id}`, null);
  resetDraft(detail);
  state.materialId = state.materialId || taskMaterialId(detail);
}

function persistedDraft() {
  if (state.detail) store(`draft.${state.taskId}`, state.dirty ? {
    revision: state.detail.revision, draft: state.draft,
  } : null);
}

async function refreshLibraries() {
  const results = await Promise.allSettled([api(`${t1Path}/papers`), api(`${t1Path}/runs`), api(`${t1Path}/catalog`)]);
  if (results[0].status === 'fulfilled') state.papers = results[0].value.papers ?? [];
  if (results[1].status === 'fulfilled') state.t1History = results[1].value.runs ?? [];
  if (results[2].status === 'fulfilled') state.t1Catalog = results[2].value;
}

async function readPaper(id) {
  if (!id || !state.intake?.t1?.available) return null;
  return api(`${t1Path}/papers/${enc(id)}`);
}

async function readT1Run(id) {
  if (!id || !state.intake?.t1?.available) return null;
  try { return await api(`${t1Path}/runs/${enc(id)}`); }
  catch (error) {
    if (error.status === 404 && state.paper?.read_only && state.paper.outputs.some((row) => row.id === id)) return null;
    throw error;
  }
}

async function readJob(task, run) {
  try { return await api(jobPath(task, run)); }
  catch (error) {
    if (error.status === 404 && error.code === 'workflow_job_not_found') return null;
    throw error;
  }
}

async function readRunSelection(taskId, runId, epoch = navigationEpoch) {
  state.runUnavailable = false;
  if (!taskId || !runId) { state.run = null; state.job = null; return; }
  const [run, job] = await Promise.allSettled([api(modelPath(taskId, runId)), readJob(taskId, runId)]);
  if (epoch !== navigationEpoch || state.taskId !== taskId || state.runId !== runId) return;
  if (run.status === 'fulfilled') state.run = run.value;
  else { state.run = null; state.runUnavailable = true; showError(run.reason); }
  if (job.status === 'fulfilled') state.job = job.value;
  else { state.job = null; showError(job.reason); }
  if (state.job?.materialId) state.materialId = state.job.materialId;
}

function defaultStage(detail) {
  if (detail?.runs?.some((item) => item.purpose === 'modeling' && item.status === 'completed')) return 't3';
  return detail?.confirmation || detail?.tendencies?.length || detail?.background?.length ? 't2' : 't1';
}

async function loadWorkspace(route, { mode = 'replace', detail: availableDetail } = {}) {
  const epoch = ++navigationEpoch;
  const id = route.taskId || '';
  if (id !== state.taskId) persistedDraft();
  state.taskId = id;
  let detail = null;
  if (id) {
    try { detail = availableDetail ?? await api(taskPath(id)); }
    catch (error) {
      if (epoch !== navigationEpoch) return;
      showError(error);
      state.taskId = '';
    }
  }
  if (epoch !== navigationEpoch) return;
  const defaultPaper = state.papers.find((row) => row.id === state.intake?.presets?.[0]?.paperId) ?? state.papers[0];
  const paperId = route.paperId || defaultPaper?.id || '';
  state.stage = Object.hasOwn(stages, route.stage) ? route.stage : defaultStage(detail);
  state.materialId = route.materialId || taskMaterialId(detail);
  state.runId = detail?.runs?.some((run) => run.id === route.runId) ? route.runId
    : detail?.runs?.find((run) => run.config_revision === detail.revision)?.id || detail?.runs?.[0]?.id || '';
  state.paperId = paperId;
  state.t1RunId = route.t1RunId || '';
  state.paper = null;
  state.t1Run = null;
  state.run = null;
  state.job = null;
  state.jobSettings = {};
  state.screeningRound = '';
  state.lines = null;
  state.sourcePage = 1;
  state.selectedLines = new Set();
  resetDraft(detail, Boolean(detail && detail !== availableDetail));
  const [paper] = await Promise.allSettled([readPaper(paperId), readRunSelection(state.taskId, state.runId, epoch)]);
  if (epoch !== navigationEpoch) return;
  if (paper.status === 'fulfilled') state.paper = paper.value;
  else if (state.stage === 't1') showError(paper.reason);
  if (state.t1RunId) {
    const run = await readT1Run(state.t1RunId).catch((error) => {
      if (state.stage === 't1' && epoch === navigationEpoch) showError(error);
      return null;
    });
    if (epoch !== navigationEpoch) return;
    state.t1Run = run;
  }
  state.loading = false;
  rememberRoute(mode);
  render();
  schedulePoll();
}

function goStage(stage, focus = true) {
  if (!Object.hasOwn(stages, stage) || state.stage === stage) return;
  state.stage = stage;
  state.acknowledged = false;
  setNotice(null);
  rememberRoute('push');
  render();
  if (focus) {
    regions.stage.focus({ preventScroll: true });
    window.scrollTo({ top: 0, behavior: 'instant' });
  }
}

async function busy(work) {
  if (state.busy || state.loading) return;
  state.busy = true;
  const epoch = navigationEpoch;
  let failed = false;
  setNotice(null);
  render();
  try { await work(); }
  catch (error) {
    if (epoch === navigationEpoch) {
      failed = true;
      showError(error);
    }
  }
  finally {
    state.busy = false;
    render();
    schedulePoll();
    if (queuedLocation) applyQueuedLocation();
    else if (failed && !regions.dialog.open) regions.notice.scrollIntoView({ block: 'nearest' });
  }
}

function requireTask() {
  if (state.detail) return true;
  newTask();
  return false;
}

function writePath(config, path, value) {
  const keys = path.split('.');
  const key = keys.pop();
  const parent = keys.reduce((current, name) => current[name], config);
  parent[key] = value;
}

function inputValue(element) {
  if (element.type === 'checkbox') return element.checked;
  if (element.type === 'number') return Number.isFinite(element.valueAsNumber) ? element.valueAsNumber : null;
  return element.value;
}

function markDirty(shouldRender = false) {
  state.dirty = true;
  state.acknowledged = false;
  persistedDraft();
  if (shouldRender) { render(); return; }
  const statusLine = document.getElementById('draft-status');
  if (statusLine) { statusLine.textContent = '有未保存的修改。'; statusLine.classList.add('dirty'); }
  const checkbox = regions.stage.querySelector('[name=acknowledge]');
  if (checkbox) { checkbox.disabled = true; checkbox.checked = false; }
  const confirmButton = document.getElementById('confirm-button');
  if (confirmButton) confirmButton.disabled = true;
}

async function saveDraft() {
  if (!state.dirty) return;
  const config = { ...state.draft.config, defaultDecisions: Object.entries(state.draft.defaultEdits).map(([id, entry]) => ({ id, ...entry })) };
  const detail = await send(taskPath(state.taskId), { revision: state.detail.revision, config }, 'PUT');
  updateDraft(detail);
}

async function importSource(operation, fields, message) {
  await saveDraft();
  const detail = await send(intakePath(state.taskId, operation), { revision: state.detail.revision, ...fields });
  updateDraft(detail);
  setNotice(message, 'positive');
}

function preference(kind, value) {
  if (state[kind] === value) return;
  state[kind] = value;
  rememberRoute('replace');
}

async function changePaper(id) {
  preference('paperId', id);
  preference('t1RunId', '');
  state.paper = null;
  state.t1Run = null;
  state.lines = null;
  state.sourcePage = 1;
  state.selectedLines = new Set();
  state.t1Request = null;
  render();
  state.paper = await readPaper(id);
}

async function changeRun(id) {
  state.runId = id;
  state.run = null;
  state.job = null;
  state.jobSettings = {};
  state.screeningRound = '';
  await readRunSelection(state.taskId, id);
  rememberRoute('push');
}

function setMaterial(id) {
  if (state.materialId !== id) {
    state.bindings = [{}];
    state.jobSettings = {};
  }
  preference('materialId', id);
}

async function selectTask(id) {
  const known = stored(`view.${id}`) ?? {};
  regions.dialog.close();
  await loadWorkspace({ ...known, taskId: id }, { mode: 'push' });
}

async function startModel() {
  const detail = state.detail;
  if (!detail?.snapshot || state.dirty) return;
  const current = detail.runs.find((item) => item.config_revision === detail.revision);
  const restartRunId = current && ['failed', 'stopped', 'completed'].includes(current.status) ? current.id : undefined;
  const requestKey = `workbench-model-${detail.snapshot.config_digest.slice(0, 48)}${restartRunId ? `-${restartRunId}` : ''}`;
  const run = await send(`${taskPath(state.taskId)}/runs`, {
    snapshot: detail.snapshot, purpose: detail.task.mode === 'fixture' ? 'preflight' : 'modeling', requestKey, restartRunId,
  });
  state.detail = await api(taskPath(state.taskId));
  await changeRun(run.id);
  setNotice('已发起本确认版本的建模。', 'positive');
}

async function startJob(reviewRunId) {
  if (!state.runId || !state.detail) return;
  const original = state.job;
  const materialId = original?.inputsLocked ? original.materialId : state.materialId;
  const body = reviewRunId ? { reviewRunId } : {
    materialId,
    ...(original?.inputsLocked ? {} : state.jobSettings),
  };
  if (!reviewRunId && (!runValid(state.run) || state.run.config_revision !== state.detail.revision
    || !state.detail.confirmation || !materialId || original?.active)) return;
  state.job = await send(jobPath(state.taskId, state.runId), body);
  if (state.job?.materialId) preference('materialId', state.job.materialId);
  setNotice(reviewRunId ? '已开始用新版规则复核原候选。' : '已提交此运行的 T3–T5 任务。', 'positive');
}

async function startExtraction({ model, cancer, imageType }) {
  if (!state.paperId || !state.intake?.t1?.capabilities?.extraction_start) return;
  const catalog = await api(`${t1Path}/catalog`);
  const scope = catalog.default_scope;
  if (catalog.restricted_available) {
    if (cancer) scope.cancers = { mode: 'selected', ids: [cancer] };
    if (imageType) scope.image_types = { mode: 'selected', ids: [imageType] };
  }
  const profile = model || state.t1ModelId || undefined;
  const route = `${t1Path}/papers/${enc(state.paperId)}/runs`;
  const spec = JSON.stringify({ route, profile, scope });
  const key = state.t1Request?.spec === spec ? state.t1Request.key : crypto.randomUUID();
  state.t1Request = { key, spec };
  const response = await send(route, { scope, model_profile_id: profile, submission: { kind: 'single' } },
    'POST', { 'x-t1-request-id': key });
  preference('t1RunId', response.run.run_id);
  state.t1Run = { run: response.run };
  state.t1Request = null;
  setNotice('已提交论文抽取，进度会在这一阶段更新。', 'positive');
  const paper = await readPaper(state.paperId);
  if (paper) state.paper = paper;
}

const clickActions = {
  dismiss: () => { setNotice(null); render(); },
  close: () => regions.dialog.close(),
  stage: (stage) => goStage(stage),
  tasks: () => busy(taskHistory),
  new: () => newTask(),
  'select-task': (id) => busy(() => selectTask(id)),
  'choose-material': (id) => {
    setMaterial(id);
    setNotice('已选用公开研究病例，可在 T2 绑定到本版要求。', 'positive');
    render();
  },
  'bind-preset': (presetId) => requireTask() && busy(() =>
    importSource('excerpt', { presetId }, '论文原句已绑定到本任务，可继续配置读片要求。')),
  'bind-lines': () => {
    if (!requireTask() || !state.selectedLines.size || !state.lines) return;
    const fragments = [...state.selectedLines].sort((a, b) => a - b).map((index) => {
      const { block_id, exact_quote, occurrence } = state.lines.lines[index];
      return { block_id, exact_quote, occurrence };
    });
    return busy(() => importSource('excerpt', { paperId: state.paperId, selection: {
      text_version: state.lines.text_version, physical_page: state.lines.physical_page, fragments,
    } }, '所选论文原文已绑定到本任务。'));
  },
  'bind-run': (runId) => requireTask() && busy(() => importSource('retained-package', { runId }, '该次抽取的保留包已导入。')),
  retain: (id) => busy(async () => {
    const row = state.t1Run?.output?.records?.find((item) => item.id === id);
    if (!row) return;
    await send(`${t1Path}/runs/${enc(state.t1RunId)}/records/${enc(id)}/retention`, {
      expected_version: row.version, expected_retention_revision: row.retention.revision,
      status: row.retention.status === 'kept' ? 'excluded' : 'kept',
    });
    state.t1Run = await readT1Run(state.t1RunId);
  }),
  prepare: () => {
    const prefill = publicPreparation(state);
    if (!prefill) return;
    return busy(() => importSource('prepare', {
      materialId: prefill.material.id, sourceId: prefill.source.id, actor: state.actor || '本机操作者',
    }, '已写入公开案例草稿。请逐项核对，保存默认项决定并确认本版。'));
  },
  'edit-config': () => {
    state.editing = true;
    state.acknowledged = false;
    render();
    regions.stage.querySelector('[data-config=requestText]')?.focus();
  },
  save: () => busy(async () => {
    const wasDirty = state.dirty;
    await saveDraft();
    setNotice(wasDirty ? '当前草稿已保存。' : '当前草稿没有待保存的更改。', 'positive');
  }),
  proposal: () => busy(async () => {
    await saveDraft();
    const detail = await send(`${taskPath(state.taskId)}/proposal`, { revision: state.detail.revision });
    updateDraft(detail);
    setNotice('已回读指标建议，请核对可核验指标和待确认项。', 'positive');
  }),
  'adopt-proposal': (id) => resolveProposal(id, 'adopt'),
  'keep-proposal': (id) => resolveProposal(id, 'keep'),
  'add-requirement': () => {
    state.draft.config.requirements.push({ id: `criterion-${crypto.randomUUID()}`, label: '', kind: 'measurement_range' });
    markDirty(true);
    const starts = regions.stage.querySelectorAll('[data-config$=".label"]');
    starts.item(starts.length - 1)?.focus();
  },
  'remove-requirement': (index) => { state.draft.config.requirements.splice(Number(index), 1); markDirty(true); },
  'add-binding': () => { state.bindings.push({}); render(); },
  'remove-binding': (index) => { state.bindings.splice(Number(index), 1); render(); },
  model: () => busy(startModel),
  recheck: (id) => busy(() => startJob(id)),
  'review-origin': (id) => busy(() => changeRun(id)),
  sample: (id) => {
    const sample = state.job?.samples?.find((item) => item.id === id);
    if (sample) openDialog('候选图文与核验', sampleDialog(sample, state.job.rounds));
  },
};

function resolveProposal(conflictId, resolution) {
  return busy(async () => {
    await saveDraft();
    const detail = await send(`${taskPath(state.taskId)}/proposal/resolve`, { revision: state.detail.revision, resolution, conflictId });
    updateDraft(detail);
  });
}

function submitForm(name, values) {
  if (name === 'bind-batch') {
    if (!requireTask()) return;
    return busy(() => importSource('retained-package', { batchId: values.batch }, '批次保留包已导入。'));
  }
  if (name === 'new-task') return busy(async () => {
    const detail = await send('/api/tasks', { taskType: values.title?.trim() || '读片图文对数据增广', mode: 'real' });
    regions.dialog.close();
    await loadWorkspace({
      taskId: detail.task.id, stage: state.stage === 't2' ? 't2' : 't1',
      paperId: state.paperId, materialId: state.materialId,
    }, { detail, mode: 'push' });
    setNotice('任务已创建。', 'positive');
  });
  if (name === 'source-lines') return busy(async () => {
    state.sourcePage = Number(values.page);
    const query = new URLSearchParams({ page: values.page });
    if (state.paper?.text_version) query.set('text_version', state.paper.text_version);
    state.lines = await api(`${t1Path}/papers/${enc(state.paperId)}/source-lines?${query}`);
    state.selectedLines = new Set();
  });
  if (name === 'start-t1') return busy(() => startExtraction(values));
  if (name === 'manual-source') return busy(async () => {
    state.manualSource = values;
    await saveDraft();
    try {
      updateDraft(await send(`${taskPath(state.taskId)}/sources`, { revision: state.detail.revision, ...values }));
    } catch (error) {
      state.manualSource = values;
      throw error;
    }
    setNotice('原句已保存，请选择本版是否采用。', 'positive');
  });
  if (name === 'bind-material') {
    const selected = state.bindings.map((_row, index) => materialBindingChoices(state, index));
    if (selected.some(({ reference, lesion, finding, tendency }) => !reference || !lesion || !finding || !tendency)) return;
    const bindings = selected.map(({ reference, lesion, finding, tendency }) => ({
      referenceId: reference.id, lesionId: lesion.id, findingKey: finding.key, tendencyId: tendency.id,
    }));
    return busy(() => importSource('bind', { materialId: state.materialId, bindings }, '素材、病灶与倾向已绑定到当前草稿。'));
  }
  if (name === 'confirm') {
    if (!state.acknowledged || state.dirty || state.detail?.issues.length || !values.acknowledge) return;
    return busy(async () => {
      updateDraft(await send(`${taskPath(state.taskId)}/confirm`, { revision: state.detail.revision, acknowledge: true, actor: values.actor }));
      setNotice('此配置修订已确认，可以开始建模。', 'positive');
    });
  }
  if (name === 'start-job') return busy(() => startJob());
}

async function handleFiles(type, file) {
  if (type === 'upload-paper') return busy(async () => {
    const response = await api(`${t1Path}/papers`, {
      method: 'POST', body: file, headers: {
        'Content-Type': 'application/pdf', 'x-t1-filename': enc(file.name), 'x-t1-request-id': crypto.randomUUID(),
      },
    });
    await refreshLibraries();
    if (!state.papers.some(({ id }) => id === response.paper.id)) state.papers.unshift(response.paper);
    await changePaper(response.paper.id);
    setNotice(response.reused ? '论文已在资料库中，已打开该论文。' : '论文已上传。可在下方选择运行论文抽取。', 'positive');
  });
  if (type === 'upload-package' && requireTask()) return busy(async () => {
    await saveDraft();
    const query = new URLSearchParams({ revision: state.detail.revision, name: file.name });
    const detail = await api(`${taskPath(state.taskId)}/imports?${query}`, {
      method: 'POST', body: file, headers: { 'Content-Type': 'application/gzip' },
    });
    updateDraft(detail);
    setNotice('T1 保留包已导入，可在 T2 核对原句和出处。', 'positive');
  });
}

function changeInput(element) {
  const type = element.dataset.change;
  const value = element.value;
  if (element.type === 'file' && element.files[0]) {
    const [file] = element.files;
    element.value = '';
    return handleFiles(type, file);
  }
  if (type === 'paper') return busy(() => changePaper(value));
  if (type === 't1-model') { state.t1ModelId = value; return; }
  if (type === 't1-cancer') {
    state.t1Cancer = value;
    if (value && !state.t1Catalog?.image_types.find((item) => item.id === state.t1Image)?.cancer_ids.includes(value)) state.t1Image = '';
    render();
    return;
  }
  if (type === 't1-image') { state.t1Image = value; return; }
  if (type === 't1-run') return busy(async () => {
    preference('t1RunId', value);
    state.t1Run = await readT1Run(value);
  });
  if (type === 'source-line') {
    const index = Number(value);
    if (element.checked && state.selectedLines.size >= 16) {
      element.checked = false;
      setNotice('每次最多绑定同一页的 16 行原文。', 'warning');
      render();
      return;
    }
    if (element.checked) state.selectedLines.add(index);
    else state.selectedLines.delete(index);
    const button = regions.stage.querySelector('[data-action=bind-lines]');
    if (button) button.disabled = !state.selectedLines.size;
    return;
  }
  if (type === 'material') { setMaterial(value); render(); return; }
  if (type === 'run') return busy(() => changeRun(value));
  if (type === 'screening-round') { state.screeningRound = value; render(); return; }
  if (type === 'binding') {
    const row = state.bindings[Number(element.dataset.bindingIndex)];
    const key = element.dataset.bindingKey;
    row[key] = value;
    if (key === 'referenceId') delete row.lesionId;
    if (key === 'referenceId' || key === 'lesionId') delete row.findingKey;
    render();
    return;
  }
  if (type === 'acknowledge') {
    state.acknowledged = Boolean(element.checked);
    const button = document.getElementById('confirm-button');
    if (button) button.disabled = !state.acknowledged || state.dirty || Boolean(state.detail?.issues.length);
    return;
  }
  if (element.dataset.defaultStatus) {
    const id = element.dataset.defaultStatus;
    const entry = state.draft.config.defaults.find((item) => item.id === id);
    state.draft.defaultEdits[id] = { status: value, value: state.draft.defaultEdits[id]?.value ?? entry.confirmedValue ?? entry.value };
    markDirty(true);
    return;
  }
  if (element.dataset.config !== undefined && element.hasAttribute('data-config-render')) {
    writePath(state.draft.config, element.dataset.config, inputValue(element));
    markDirty(true);
  }
}

document.addEventListener('click', (event) => {
  const button = event.target.closest('[data-action]');
  if (!button || button.disabled) return;
  const key = button.dataset.action;
  if ((state.busy || state.loading) && !['close', 'dismiss'].includes(key)) return;
  void clickActions[key]?.(button.dataset.value);
});

document.addEventListener('submit', (event) => {
  const form = event.target;
  if (!form.dataset.submit) return;
  event.preventDefault();
  if (state.busy || state.loading) return;
  const values = Object.fromEntries(new FormData(form));
  void submitForm(form.dataset.submit, values);
});

document.addEventListener('change', (event) => {
  if (!state.busy && !state.loading) void changeInput(event.target);
});

document.addEventListener('input', (event) => {
  const target = event.target;
  if (state.busy || state.loading) return;
  if (target.dataset.config !== undefined) {
    writePath(state.draft.config, target.dataset.config, inputValue(target));
    markDirty();
  }
  if (target.dataset.defaultValue && state.draft?.defaultEdits[target.dataset.defaultValue]) {
    state.draft.defaultEdits[target.dataset.defaultValue].value = inputValue(target);
    markDirty();
  }
  if (target.name === 'actor') state.actor = target.value;
  if (target.form?.dataset.submit === 'manual-source' && target.name) state.manualSource[target.name] = target.value;
  if (target.dataset.jobSetting) {
    const key = target.dataset.jobSetting;
    const value = inputValue(target);
    if (value == null || value === '') delete state.jobSettings[key];
    else state.jobSettings[key] = value;
  }
});

regions.dialog.addEventListener('close', () => {
  if (dialogTrigger?.isConnected) dialogTrigger.focus({ preventScroll: true });
  dialogTrigger = null;
});

regions.dialog.addEventListener('click', (event) => {
  if (event.target !== regions.dialog) return;
  const bounds = regions.dialog.getBoundingClientRect();
  if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) {
    regions.dialog.close();
  }
});

function pollable() {
  return Boolean(state.t1RunId && (liveT1.has(state.t1Run?.run?.state) || state.t1Run?.run?.result_ready === false
    && terminalT1.has(state.t1Run?.run?.state) && ['completed', 'partial'].includes(state.t1Run?.run?.state)))
    || state.run?.status === 'running' || state.job?.active;
}

function schedulePoll() {
  clearTimeout(polling);
  if (pollable()) polling = setTimeout(poll, 1100);
}

async function poll() {
  if (state.busy || state.loading) { schedulePoll(); return; }
  const { taskId, runId, t1RunId, paperId } = state;
  const epoch = navigationEpoch;
  const refreshModel = state.run?.status === 'running';
  const refreshJob = state.job?.active;
  const refreshT1 = t1RunId && !state.t1Run?.run?.result_ready;
  const [model, job, extraction] = await Promise.allSettled([
    refreshModel ? api(modelPath(taskId, runId)) : Promise.resolve(null),
    refreshJob ? readJob(taskId, runId) : Promise.resolve(null),
    refreshT1 ? readT1Run(t1RunId) : Promise.resolve(null),
  ]);
  if (epoch !== navigationEpoch || state.busy) { schedulePoll(); return; }
  for (const result of [model, job, extraction]) {
    if (result.status === 'rejected' && !state.notice) showError(result.reason);
  }
  if (runId === state.runId) {
    if (model.status === 'fulfilled' && model.value) state.run = model.value;
    if (job.status === 'fulfilled' && job.value) state.job = job.value;
  }
  if (extraction.status === 'fulfilled' && extraction.value && t1RunId === state.t1RunId) {
    state.t1Run = extraction.value;
    if (terminalT1.has(extraction.value.run.state)) {
      const updated = await readPaper(paperId).catch(() => null);
      if (epoch === navigationEpoch && paperId === state.paperId && updated) state.paper = updated;
    }
  }
  if (epoch !== navigationEpoch || state.busy) { schedulePoll(); return; }
  if (taskId && ((refreshModel && state.run?.status !== 'running') || (refreshJob && !state.job?.active))) {
    const updated = await api(taskPath(taskId)).catch((error) => { showError(error); return null; });
    if (updated && epoch === navigationEpoch && !state.busy) {
      if (state.detail.revision === updated.revision) state.detail = updated;
      else {
        if (state.dirty) setNotice('筛选写入了新修订。原修订的编辑未提交，当前显示新修订。', 'warning');
        resetDraft(updated);
      }
    }
  }
  render();
  schedulePoll();
}

function applyQueuedLocation() {
  const route = queuedLocation;
  queuedLocation = null;
  setNotice(null);
  void loadWorkspace(route);
}

window.addEventListener('popstate', () => {
  queuedLocation = routeLocation(false);
  if (!state.busy && !state.loading) applyQueuedLocation();
});

async function boot() {
  render();
  const route = routeLocation(true);
  const [intake, tasks] = await Promise.allSettled([api('/api/workflow/intake'), api('/api/tasks')]);
  if (intake.status === 'fulfilled') state.intake = intake.value;
  else showError(intake.reason);
  if (tasks.status === 'fulfilled') state.tasks = tasks.value;
  else showError(tasks.reason);
  if (state.intake?.t1?.available) await refreshLibraries();
  await loadWorkspace(route);
  if (queuedLocation) applyQueuedLocation();
}

void boot().catch((error) => {
  state.loading = false;
  showError(error);
  render();
});
