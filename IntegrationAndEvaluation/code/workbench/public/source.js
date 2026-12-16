import {
  action, checked, details, disabled, download, enc, field, fileControl, h, hint, option, pill,
  quote, referenceText, sectionHead, stageAction, status, statusPill, submit,
} from './components.js';

export const liveT1 = new Set(['queued', 'parsing', 'extracting', 'reconciling']);
export const terminalT1 = new Set(['completed', 'partial', 'failed', 'cancelled', 'interrupted']);

function taskSource(detail) {
  if (!detail) return `<article class="surface accent">
    <h3>开始一个研究任务</h3>
    <p class="small muted">新建任务后，可以绑定论文来源、确认读片要求并追踪交付。</p>
    <div class="actions">${action('新建研究任务', 'new', { primary: true })}${action('恢复任务', 'tasks', { ghost: true })}</div>
  </article>`;
  const sources = [...(detail.background ?? []), ...(detail.tendencies ?? [])];
  return `<article class="surface">
    <div class="panel-heading"><h3>本任务的来源</h3>${pill(`${sources.length} 条`, sources.length ? 'positive' : 'neutral')}</div>
    ${sources.length ? `<ul class="line-list">
      ${sources.slice(0, 3).map((source) => `<li class="stack-tight">
        <p class="small">${h(referenceText(source) || (source.sourceType === 'literature' ? '论文原文' : '操作者描述'))}</p>
        ${quote(source.originalText)}
      </li>`).join('')}
    </ul>` : '<p class="small muted">还没有绑定来源。可在论文中选择原句，或导入保留包。</p>'}
    <div class="actions">${stageAction('去配置需求', 't2', sources.length > 0)}</div>
  </article>`;
}

function publicMaterial(state) {
  const material = state.intake?.materials?.find((item) => item.id === 'colon_219' && item.publicDraft);
  if (!material) return '';
  const selected = state.materialId === material.id;
  return `<article class="surface">
    <div class="panel-heading"><h3>公开研究病例</h3>${material.available ? '' : pill('素材不可用', 'warning')}</div>
    <figure class="material-media">
      <img src="/assets/colon-219.png" width="512" height="512" alt="colon_219 结肠 CT 原片与公开病灶标注">
      <figcaption>MSD Task10_Colon · <a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noopener noreferrer">CC BY-SA 4.0</a></figcaption>
    </figure>
    <p class="small"><strong>colon_219</strong> · 结肠 CT 轴位切片 · 第 42 层（从 0 计）</p>
    <p class="detail-meta">影像提供方 · Memorial Sloan Kettering Cancer Center</p>
    <div class="actions">${action(selected ? '已选为任务素材' : '选用此研究病例', 'choose-material', {
      value: material.id, unavailable: selected || !material.available || state.busy,
    })}</div>
  </article>`;
}

function paperPicker(state) {
  const caps = state.intake?.t1?.capabilities;
  const paper = state.paper?.paper ?? state.papers.find(({ id }) => id === state.paperId);
  const pdfUrl = paper ? `/api/workflow/t1/papers/${enc(paper.id)}/pdf` : '';
  const choices = option('', '从资料库选择论文', state.paperId)
    + state.papers.map((item) => option(item.id, `${item.id.startsWith('paper-') ? '' : `${item.id} · `}${item.title}`, state.paperId)).join('');
  return `<div class="panel-heading"><h3>论文资料库</h3>${paper ? download('下载 PDF', pdfUrl) : ''}</div>
    <div class="stack">
      <div class="select-action compact">
        ${field('资料库论文', `<select data-change="paper"${disabled(state.busy || state.papers.length === 0)}>${choices}</select>`)}
        ${caps?.paper_upload ? fileControl('上传论文', 'upload-paper', 'application/pdf,.pdf', state.busy) : ''}
      </div>
      ${paper ? `<div class="paper-heading">
        <h4>${h(paper.title)}</h4>
        <div class="source-meta">
          ${paper.uploaded ? pill('已上传') : pill(paper.id)}
          ${paper.pages ? `<span>${h(paper.pages)} 页</span>` : '<span>等待读取 PDF 文本</span>'}
        </div>
      </div>` : ''}
      ${state.intake?.t1?.available ? '' : hint('暂时无法读取 T1 论文。也可以导入已有保留包。', 'warning')}
    </div>`;
}

function presetCard(state, preset) {
  if (!preset?.originalText) return '';
  const exists = state.detail?.background?.some((row) => row.sourceRef?.documentId === preset.paperId
    && row.sourceRef.physicalPage === preset.physicalPage && row.sourceRef.fileSha256 === preset.fileSha256 && row.originalText === preset.originalText);
  return `<div class="preset">
    <div class="preset-title"><strong>${h(preset.label || '结肠 CT 报告字段')}</strong>${pill(`PDF 第 ${preset.physicalPage} 页`)}
      ${preset.printedPage ? `<span class="detail-meta">印刷页 ${h(preset.printedPage)}</span>` : ''}</div>
    ${quote(preset.originalText)}
    ${preset.citation?.credit ? `<p class="detail-meta">${h(preset.citation.credit)}${preset.citation.license ? ` · ${h(preset.citation.license)}` : ''}</p>` : ''}
    <div class="actions">
      ${action(exists ? '原句已绑定' : '绑定论文原句', 'bind-preset', { primary: true, value: preset.id, unavailable: state.busy || exists })}
    </div>
  </div>`;
}

function sourcePicker(state) {
  if (!state.paperId) return '';
  const paper = state.paper?.paper ?? state.papers.find(({ id }) => id === state.paperId);
  const inPage = state.lines?.physical_page ?? state.sourcePage ?? 1;
  const lines = state.lines?.lines ?? [];
  const hasSource = state.paper?.source_status === 'valid' || (!state.paper?.source_status
    && state.paper?.source_verified && Boolean(state.paper?.text_version));
  const viewLines = `<form class="select-action compact" data-submit="source-lines">
      ${field('PDF 页码', `<input name="page" type="number" required min="1"${paper?.pages ? ` max="${paper.pages}"` : ''} value="${inPage}"${disabled(state.busy || !hasSource)}>`)}
      ${submit('读取本页', { unavailable: state.busy || !hasSource })}
    </form>
    ${!hasSource ? '<p class="small muted">先在下方运行已配置的论文抽取，等待 PDF 解析结果。</p>' : ''}
    ${state.lines ? `<p class="detail-meta">第 ${inPage} 页${state.lines.physical_page_count ? ` / 共 ${state.lines.physical_page_count} 页` : ''}${state.lines.printed_page ? ` · 印刷页 ${h(state.lines.printed_page)}` : ''}，可选同页最多 16 行。</p>
      ${lines.length ? `<div class="source-lines" aria-label="本页定位原文">
        ${lines.map((line, index) => `<label class="check"><input type="checkbox" data-change="source-line" value="${index}"${checked(state.selectedLines.has(index))}>
          <span>${h(line.exact_quote)}</span></label>`).join('')}
      </div>` : '<p class="empty">这一页没有可定位的文本。</p>'}
      <div class="actions">${action('绑定所选原文', 'bind-lines', { primary: true, unavailable: !state.selectedLines.size || state.busy })}</div>` : ''}`;
  return details('按 PDF 页码选择原文', `source-lines-${state.paperId}`, `<div class="stack-tight">${viewLines}</div>`, Boolean(state.lines));
}

function runOutput(state) {
  const summary = state.t1Run?.run;
  const output = state.t1Run?.output ?? state.paper?.outputs?.find(({ id }) => id === state.t1RunId);
  if (!output && !summary) return '';
  const resultStatus = summary?.state ?? output?.state;
  const progress = summary?.progress;
  const ready = summary?.result_ready ?? output?.result_ready ?? terminalT1.has(resultStatus);
  const canRetain = state.intake?.t1?.capabilities?.persisted_retention;
  const canExport = state.intake?.t1?.capabilities?.retained_export ?? !state.paper?.read_only;
  const records = (output?.records ?? []).filter(({ deleted }) => !deleted);
  const retained = records.filter(({ retention }) => retention?.status === 'kept').length;
  const runId = summary?.run_id ?? output?.id;
  const preview = records.map((record) => {
    const text = record.fragments?.map(({ exact_quote }) => exact_quote).join('\n');
    const where = [...new Set(record.fragments?.map(({ physical_page }) => physical_page) ?? [])];
    const kept = record.retention?.status === 'kept';
    return details(`${kept ? '保留' : '排除'} · ${where.length ? `第 ${where.join('、')} 页` : '当前记录'} · ${text?.slice(0, 55) || record.id}`,
      `record-${record.id}`, `<div class="stack-tight">
        ${quote(text)}
        <p class="detail-meta">${record.evidence_role === 'background_suggestion' ? '背景资料' : '候选倾向'}
          ${record.association === 'paired' ? ' · 已定位关联图' : ''}</p>
        ${canRetain && record.retention ? `<div class="actions">${action(kept ? '排除该记录' : '保留该记录', 'retain', {
          value: record.id, unavailable: state.busy,
        })}</div>` : ''}
      </div>`);
  }).join('');
  const url = `/api/workflow/t1/runs/${enc(runId)}/exports/retained_package`;
  return `<div class="stack-tight">
    <div class="row"><strong class="small">抽取结果</strong>${statusPill(resultStatus)}
      ${summary?.fixture || output?.fixture ? pill('受控试验', 'warning') : ''}
    </div>
    ${progress ? `<p class="small muted">
      ${progress.total ? `已处理 ${h(progress.completed ?? 0)} / ${h(progress.total)} 项原文 · ` : ''}候选记录 ${h(progress.candidate_records ?? records.length)} 条
    </p>` : ''}
    ${summary?.error || output?.error ? hint(summary?.error || output.error, 'danger') : ''}
    ${preview ? details(`查看抽取记录（${records.length} 条，已保留 ${retained} 条）`, `records-${runId}`, `<div class="stack-tight">${preview}</div>`) : ''}
    ${canExport && ready && output ? `<div class="actions">
      ${action('导入本次保留包', 'bind-run', { primary: true, value: runId, unavailable: state.busy })}
      ${download('下载本次保留包', url)}
    </div>` : ''}
  </div>`;
}

function extraction(state) {
  const caps = state.intake?.t1?.capabilities;
  if (!state.paperId || !caps) return '';
  const models = state.intake.t1.models;
  const activeModel = state.t1ModelId || models?.default_profile_id || '';
  const outputs = state.paper?.outputs ?? [];
  const running = liveT1.has(state.t1Run?.run?.state ?? outputs.find(({ id }) => id === state.t1RunId)?.state);
  const { t1Catalog, t1Cancer, t1Image } = state;
  const scope = t1Catalog?.restricted_available ? `<div class="split">
    ${field('癌种范围', `<select name="cancer" data-change="t1-cancer"${disabled(state.busy || running)}>
      ${option('', '全部癌种', t1Cancer)}
      ${(t1Catalog.cancers ?? []).map((item) => option(item.id, item.name, t1Cancer)).join('')}
    </select>`)}
    ${field('影像类型范围', `<select name="imageType" data-change="t1-image"${disabled(state.busy || running)}>
      ${option('', '全部影像类型', t1Image)}
      ${(t1Catalog.image_types ?? []).filter((item) => !t1Cancer || item.cancer_ids.includes(t1Cancer))
        .map((item) => option(item.id, item.name, t1Image)).join('')}
    </select>`)}
  </div>` : '';
  const modelChoices = models?.profiles?.length ? field('抽取模型', `<select name="model" data-change="t1-model"${disabled(state.busy || running)}>
    ${models.profiles.map((model) => option(model.profile_id, model.model_id, activeModel)).join('')}</select>`) : '';
  const history = outputs.length ? field('已有抽取运行', `<select data-change="t1-run"${disabled(state.busy)}>
    ${option('', '选择抽取结果', state.t1RunId)}
    ${outputs.map((output) => option(output.id, `${status(output.state)[0]} · ${output.origin === 'historical_compatibility_replay' ? '历史保留结果' : '抽取'} · ${output.id.slice(0, 16)}`, state.t1RunId)).join('')}
  </select>`) : '';
  const content = `<div class="stack">
    ${caps.extraction_start
      ? `<form class="stack-tight" data-submit="start-t1">
        ${modelChoices}${scope}
        <p class="small muted">使用服务已配置的模型${modelChoices ? '' : caps.model_runtime?.model_id ? ` ${h(caps.model_runtime.model_id)}` : ''}。${scope ? '' : '当前可用范围为整篇论文。'}</p>
        <div class="actions">${submit(running ? '正在抽取' : '运行论文抽取', { primary: true, unavailable: state.busy || running })}</div>
      </form>`
      : hint(caps.extraction_unavailable_reason === 'server_model_configuration_invalid'
        ? 'T1 的抽取模型配置无效。可以使用已登记原文或已有保留包。'
        : 'T1 当前没有可启动的抽取模型。可以使用已登记原文或已有保留包。')}
    ${history}${runOutput(state)}
  </div>`;
  return details('运行抽取或打开已有抽取结果', `extraction-${state.paperId}`, content, Boolean(state.t1RunId));
}

function retainedPackage(state) {
  const batchesById = new Map();
  for (const run of state.t1History) {
    const id = run.submission?.batch_id;
    if (id) batchesById.set(id, run.task_title || id);
  }
  const chooseBatch = batchesById.size ? `<form class="select-action" data-submit="bind-batch">
    ${field('已有 T1 批次', `<select name="batch" required>${option('', '选择保留包批次', '')}
      ${[...batchesById].map(([id, label]) => option(id, label)).join('')}</select>`)}
    ${submit('导入批次保留包', { unavailable: state.busy })}
  </form>` : '';
  return details('导入已有 T1 保留包', 'retained-package', `<div class="stack-tight">
    <p class="small muted">支持单篇和批量保留包。导入后可以查看原句并选择本版采用的倾向。</p>
    <div class="actions">${fileControl('上传保留包', 'upload-package', '.tar.gz,.tgz,application/gzip', state.busy)}</div>
    ${chooseBatch}
  </div>`);
}

export function renderSource(state) {
  const preset = state.intake?.presets?.find((item) => item.paperId === state.paperId);
  return `${sectionHead('t1')}
    <div class="stage-grid">
      <div class="stack">
        <article class="surface stack">${paperPicker(state)}
          ${presetCard(state, preset)}${sourcePicker(state)}
        </article>
        <article class="surface stack">
          <div><h3>抽取与保留包</h3></div>${extraction(state)}${retainedPackage(state)}
        </article>
      </div>
      <aside class="stack">${taskSource(state.detail)}${publicMaterial(state)}</aside>
    </div>`;
}
